import json
import re

import pytest

from app import generator, ladder, srs
from app.db import connect
from app.llm import Draft, GenerationError, Gloss, Question
from app.seed import seed_all


def targets_from_prompt(prompt: str) -> list[tuple[str, str | None]]:
    block = prompt.split("TARGET WORDS", 1)[1].split("\n\n", 1)[0]
    out = []
    for line in block.splitlines():
        m = re.match(r"- (?:(der|die|das) )?(\S+) \(", line)
        if m:
            out.append((m.group(2), m.group(1)))
    return out


def good_body(prompt: str) -> str:
    sentences = []
    for lemma, article in targets_from_prompt(prompt):
        for _ in range(3):
            if article:
                sentences.append(f"Das ist {article} {lemma}.")
            elif lemma[0].islower() and lemma.endswith(("en", "ern", "eln")):
                sentences.append(f"Ich möchte heute {lemma}.")
            else:
                sentences.append(f"Das ist sehr {lemma}.")
    # lesson 1 grammar: Perfekt, war/hatte, letzt-/nächst-/jed-
    grammar = ["Gestern bin ich gelaufen.", "Als Kind hatte ich einen Hund.", "Letzten Sommer war ich in Berlin.",
               "Gestern hat Marco gekocht.", "Jeden Tag war ich müde.", "Wir hatten Zeit."]
    body = " ".join(sentences + grammar + ["Marco ist heute in Berlin. Wir sind zusammen im Park."])
    while generator.word_count(body) < 270:      # reading texts are 250-450 words
        body += " Wir sind heute zusammen im Park. Das ist sehr gut."
    return body


class FakeWriter:
    def __init__(self, bad_drafts: int = 1, always_bad: bool = False):
        self.bad_drafts, self.always_bad = bad_drafts, always_bad
        self.prompts: list[str] = []
        self.systems: list[str] = []

    def write(self, system, prompt):
        self.prompts.append(prompt)
        self.systems.append(system)
        body = good_body(prompt)
        if self.always_bad or len(self.prompts) <= self.bad_drafts:
            body += " Das ist der Mann, der Quatsch macht."
        return Draft(title="Ein Tag mit Marco", body=body, summary="Marco spends a day in Berlin.")

    def questions(self, system, prompt):
        return [Question(type="true_false", prompt="Marco ist in Berlin.", options=["richtig", "falsch"],
                         answer="richtig"),
                Question(type="short_answer", prompt="Wo ist Marco?", options=[], answer="Er ist in Berlin.")]

    def gloss(self, prompt):
        return [Gloss(lemma="Quatsch", pos="NOUN", article="der", plural="-", aux="", partizip2="",
                      gloss_es="tonterías", gloss_en="nonsense")]


@pytest.fixture()
def conn(tmp_path):
    c = connect(tmp_path / "t.db")
    seed_all(c)
    return c


def test_repair_loop_fixes_unknown_words_and_blocked_grammar(conn):
    w = FakeWriter(bad_drafts=1)
    result = generator.generate_text(conn, w, seed=1)
    assert result.attempts == 2
    assert "Quatsch" in w.prompts[1] and "BLOCK_RELATIVSATZ" in w.prompts[1]
    assert result.report.coverage >= 0.96 and result.report.grammar == []
    t = conn.execute("SELECT * FROM text WHERE id = ?", (result.text_id,)).fetchone()
    assert t["title"] == "Ein Tag mit Marco" and t["summary"]
    tokens = json.loads(t["annotations"])
    targets = set(json.loads(t["target_lemma_ids"]))
    assert len(targets) == 6                     # 6 new words (cap 8 a day); nothing to repeat yet
    assert json.loads(t["report_json"])["scene"]["setting"]
    assert sum(1 for tok in tokens if tok.get("target")) >= 15
    assert 250 <= json.loads(t["report_json"])["words"] <= 450
    assert json.loads(t["report_json"])["target_grammar"] == {
        "PERFEKT_HABEN_SEIN": True, "PRAET_WAR_HATTE": True, "LETZT_NAECHST_JED": True}
    assert conn.execute("SELECT COUNT(*) FROM question WHERE text_id = ?", (result.text_id,)).fetchone()[0] == 2


def test_missing_target_grammar_triggers_a_repair(conn):
    class NoGrammarFirst(FakeWriter):
        def write(self, system, prompt):
            d = super().write(system, prompt)
            if len(self.prompts) == 1:  # first draft: no Perfekt / war / letzt-
                d.body = d.body.split(" Gestern bin ich")[0] + " Marco ist heute in Berlin."
            return d
    w = NoGrammarFirst(bad_drafts=0)
    result = generator.generate_text(conn, w, seed=11)
    assert result.attempts == 2
    assert "target grammar" in w.prompts[1] and "Perfekt" in w.prompts[1]
    assert "TARGET GRAMMAR of this lesson" in w.prompts[0]


def test_prompt_contains_lists_and_personal_context(conn):
    w = FakeWriter(bad_drafts=1)
    generator.generate_text(conn, w, seed=2)
    p, system = w.prompts[0], w.systems[0]
    # the big stable lists sit in the (cached) system prompt, the per-text part in the prompt
    assert "KNOWN WORDS" in system and "das Fahrrad" in system and "KNOWN WORDS" not in p
    assert "FORBIDDEN GRAMMAR" in system and "Relative clauses" in system
    assert "ESMT" in system and "Marco" in system
    assert "Lektion 1" in p and "SCENE:" in p
    assert w.systems[1] == system                     # repairs reuse the identical system prompt (cache hit)


def test_questions_with_blocked_grammar_are_retried_then_dropped(conn):
    class BadQuestions(FakeWriter):
        calls = 0

        def questions(self, system, prompt):
            BadQuestions.calls += 1
            good = Question(type="true_false", prompt="Marco ist in Berlin.", options=["richtig", "falsch"],
                            answer="richtig")
            bad = Question(type="short_answer", prompt="Was lernt die Person, die erzählt?", options=[],
                           answer="Du lernst Deutsch.")
            return [good, bad]

    w = BadQuestions(bad_drafts=0)
    result = generator.generate_text(conn, w, seed=8)
    assert BadQuestions.calls == 2  # one retry with feedback
    prompts = [r[0] for r in conn.execute("SELECT prompt FROM question WHERE text_id = ?", (result.text_id,))]
    assert prompts == ["Marco ist in Berlin."]


def test_gives_up_after_three_repairs(conn):
    w = FakeWriter(always_bad=True)
    with pytest.raises(GenerationError):
        generator.generate_text(conn, w, seed=3)
    assert len(w.prompts) == 1 + generator.MAX_REPAIRS
    assert conn.execute("SELECT COUNT(*) FROM text").fetchone()[0] == 0


def test_second_text_in_series_sees_the_first(conn):
    w = FakeWriter(bad_drafts=0)
    generator.generate_text(conn, w, seed=4)
    generator.generate_text(conn, w, seed=5)
    assert "RECENT TEXTS (do NOT reuse" in w.prompts[-1] and "Ein Tag mit Marco" in w.prompts[-1].split("RECENT TEXTS")[1]


def test_finish_reading_puts_targets_into_srs_with_sentence(conn):
    result = generator.generate_text(conn, FakeWriter(bad_drafts=0), seed=6)
    out = generator.finish_reading(conn, result.text_id, seconds=60)
    assert out["introduced"] == 6 and out["wpm"] > 0
    words = conn.execute("SELECT * FROM known_word WHERE source_text_id = ?", (result.text_id,)).fetchall()
    assert len(words) == 6 and all(w["ladder_step"] == 1 for w in words)
    assert all(w["source_sentence"].startswith("Das ist") or "möchte" in w["source_sentence"] for w in words)
    assert conn.execute("SELECT COUNT(*) FROM card").fetchone()[0] == 0      # no bare cards: the ladder starts
    # reading again doesn't introduce them twice
    assert generator.finish_reading(conn, result.text_id)["introduced"] == 0


def test_targets_prefer_least_seen_words(conn):
    first = {t["id"] for t in generator.select_targets(conn, 1, n=4, seed=1)}
    conn.executemany("INSERT INTO known_word (lemma_id, state, times_seen_in_text) VALUES (?, 'learning', 3)",
                     [(i,) for i in first])
    second = {t["id"] for t in generator.select_targets(conn, 1, n=4, seed=1)}
    assert not first & second


def test_api_flow_with_fake_writer(client):
    from app.main import app, get_writer
    app.dependency_overrides[get_writer] = lambda: FakeWriter(bad_drafts=0)
    try:
        r = client.post("/api/texts/generate", json={}).json()
        text = client.get(f"/api/texts/{r['text_id']}").json()
        assert text["tokens"] and text["questions"] and "answer" not in text["questions"][0]
        tid = next(t["id"] for t in text["tokens"] if t.get("id"))
        assert str(tid) in {str(k) for k in text["lemmas"]}
        q = text["questions"][0]
        assert client.post(f"/api/questions/{q['id']}/check", json={"answer": "Richtig"}).json()["correct"]
        assert client.post(f"/api/texts/{r['text_id']}/finish", json={"seconds": 40}).json()["introduced"] == 6
        assert len(client.get("/api/texts", params={"lesson": 1}).json()) == 1
    finally:
        app.dependency_overrides.clear()


def test_generate_without_claude_code_is_503(client, monkeypatch):
    import app.llm as llm
    monkeypatch.setattr(llm, "find_claude_cli", lambda: None)
    r = client.post("/api/texts/generate", json={})
    assert r.status_code == 503 and "Claude Code" in r.json()["detail"]
    assert client.get("/api/llm/status").json()["configured"] is False


FAKE_CLI = """#!/usr/bin/env python3
import json, os, sys
args = sys.argv[1:]
schema = json.loads(args[args.index("--json-schema") + 1])
prompt = sys.stdin.read()
log = {"args": args, "prompt": prompt, "has_key": "ANTHROPIC_API_KEY" in os.environ, "cwd": os.getcwd()}
open(os.environ["FAKE_CLI_LOG"], "w").write(json.dumps(log))
if "body" in schema["properties"]:
    out = {"title": "T", "body": "Das ist gut.", "summary": "s"}
else:
    out = {"items": []}
print(json.dumps({"type": "result", "is_error": False, "structured_output": out, "result": ""}))
"""


def test_claude_code_writer_runs_cli_safely(tmp_path, monkeypatch):
    from app.llm import ClaudeCodeWriter
    cli = tmp_path / "claude"
    cli.write_text(FAKE_CLI)
    cli.chmod(0o755)
    log = tmp_path / "log.json"
    monkeypatch.setenv("FAKE_CLI_LOG", str(log))
    monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-should-not-leak")
    draft = ClaudeCodeWriter(cli=str(cli)).write("SYS", "PROMPT über Berlin")
    assert draft.body == "Das ist gut."
    seen = json.loads(log.read_text())
    assert seen["prompt"] == "PROMPT über Berlin"           # prompt goes via stdin
    assert seen["has_key"] is False                          # never bills the API
    assert "--tools" in seen["args"] and seen["args"][seen["args"].index("--tools") + 1] == ""
    assert "German app" not in seen["cwd"]                   # runs outside the project


def test_claude_code_error_becomes_generation_error(tmp_path):
    from app.llm import ClaudeCodeWriter
    cli = tmp_path / "claude"
    cli.write_text("#!/bin/sh\necho '{\"is_error\": true, \"result\": \"usage limit reached\"}'\n")
    cli.chmod(0o755)
    with pytest.raises(GenerationError, match="usage limit"):
        ClaudeCodeWriter(cli=str(cli)).write("S", "P")


def test_word_state_override(client):
    wid = client.get("/api/words", params={"q": "Jubiläum"}).json()["items"][0]["id"]
    assert client.put(f"/api/words/{wid}/state", json={"state": "known"}).status_code == 200
    assert client.get("/api/words", params={"q": "Jubiläum"}).json()["items"][0]["state"] == "known"


def test_texts_must_be_250_to_450_words(conn):
    class Short(FakeWriter):
        def write(self, system, prompt):
            d = super().write(system, prompt)
            return Draft(title=d.title, body=d.body.split(" Wir sind heute zusammen im Park.")[0], summary=d.summary)

    w = Short(bad_drafts=0)
    with pytest.raises(GenerationError, match="Wörter"):
        generator.generate_text(conn, w, seed=2)
    assert "must have 250-450 words" in w.prompts[1]
    assert "250-450 words" in generator.SYSTEM


def test_new_words_per_day_and_recycled_targets(conn):
    conn.execute("UPDATE settings SET daily_new_word_cap = 5")
    first = generator.select_targets(conn, 1, n=6, seed=1)
    assert len(first) == 5
    for t in first:
        srs.introduce_word(conn, t["id"])
    again = generator.select_targets(conn, 1, n=6, seed=2)       # cap used up: only words still climbing
    assert 3 <= len(again) <= 4 and {t["id"] for t in again} <= {t["id"] for t in first}
    listen = generator.select_targets(conn, 1, n=2, kind="listen")
    assert {t["id"] for t in listen} <= {t["id"] for t in first}


def test_default_cap_gives_a_text_six_new_words(conn):
    assert len(generator.select_targets(conn, 1, n=6, seed=1)) == 6
    assert srs.new_word_room(conn) == 8


def _text_with_targets(conn, ids):
    lesson = conn.execute("SELECT id FROM lesson WHERE number = 1").fetchone()[0]
    conn.execute("INSERT INTO text (lesson_id, title, body, target_lemma_ids) VALUES (?, 'T', 'x', ?)",
                 (lesson, json.dumps(sorted(ids))))


def test_words_from_recent_texts_sit_the_next_texts_out(conn):
    """The learner saw 'Baum' and 'nächst' drive four texts in a row: recent targets now rest."""
    ids = [r[0] for r in conn.execute(
        "SELECT m.id FROM lemma m JOIN lesson l ON l.id = m.lesson_id WHERE l.number = 1 AND m.pos = 'NOUN' LIMIT 8")]
    for lid in ids:
        srs.introduce_word(conn, lid)
    _text_with_targets(conn, ids[:2])
    conn.execute("UPDATE settings SET daily_new_word_cap = 0")
    picked = {t["id"] for t in generator.select_targets(conn, 1, n=4, seed=3)}
    assert picked and not picked & set(ids[:2])
    listen = {t["id"] for t in generator.select_targets(conn, 1, n=2, seed=3, kind="listen")}
    assert listen and not listen & set(ids[:2])


def test_new_words_come_from_the_next_lesson_once_the_list_is_used_up(conn):
    for (lid,) in conn.execute("""SELECT m.id FROM lemma m JOIN lesson l ON l.id = m.lesson_id
                                  WHERE l.number = 1""").fetchall():
        srs.introduce_word(conn, lid)
    conn.execute("UPDATE known_word SET ladder_since = '2026-01-01 00:00:00'")      # not today: room is full
    new = [t for t in generator.select_targets(conn, 1, n=6, seed=1) if not ladder.step_of(conn, t["id"])]
    lessons = {conn.execute("SELECT l.number FROM lemma m JOIN lesson l ON l.id = m.lesson_id WHERE m.id = ?",
                            (t["id"],)).fetchone()[0] for t in new}
    assert len(new) == 6 and lessons == {2}


def test_consecutive_texts_get_different_scenes(conn):
    w = FakeWriter(bad_drafts=0)
    a = generator.generate_text(conn, w, seed=4)
    b = generator.generate_text(conn, w, seed=4, kind="listen")
    sa, sb = (json.loads(conn.execute("SELECT report_json FROM text WHERE id = ?", (r.text_id,)).fetchone()[0])["scene"]
              for r in (a, b))
    assert sa["setting"] != sb["setting"] and sa["character"] != sb["character"]
    assert sa["setting"] in w.prompts[0] and sb["format"] in w.prompts[-1]
