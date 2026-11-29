"""The vocabulary ladder end to end: introduction through texts, promotion/demotion, FSRS for step 4.
Everything is multiple choice: the learner wants the connection and the article, not perfect spelling."""

import json
import os
from datetime import datetime, timedelta, timezone

import pytest

from app import ladder, srs
from app.db import connect
from app.seed import seed_all

T0 = datetime(2026, 11, 23, 8, 0, tzinfo=timezone.utc)


@pytest.fixture()
def conn(tmp_path):
    c = connect(tmp_path / "t.db")
    seed_all(c)
    return c


def lemma_id(conn, lemma, article=None):
    return conn.execute("SELECT id FROM lemma WHERE lemma = ? AND article IS ?", (lemma, article)).fetchone()[0]


def add_text(conn, lid, words=("Der", "Baum", "war", "sehr", "alt")) -> int:
    """A read text whose sentence contains the word (tokens as the annotator stores them)."""
    toks = [{"t": w, "ws": " "} for w in words]
    toks[1]["id"] = lid
    toks[-1]["ws"] = ""
    toks.append({"t": ".", "ws": ""})
    lesson = conn.execute("SELECT id FROM lesson WHERE number = 1").fetchone()[0]
    cur = conn.execute("""INSERT INTO text (lesson_id, title, body, annotations, coverage, target_lemma_ids, kind)
                          VALUES (?, 'T', ?, ?, 1.0, ?, 'read')""",
                       (lesson, " ".join(words) + ".", json.dumps(toks), json.dumps([lid])))
    return cur.lastrowid


def step(conn, lid):
    return ladder.step_of(conn, lid)


def climb(conn, lid, n, at=T0):
    for _ in range(n):
        ladder.answer_mc(conn, lid, max(step(conn, lid), 2), ladder.mc_answer_for(conn, lid, max(step(conn, lid), 2)), at=at)


@pytest.fixture()
def baum(conn):
    lid = lemma_id(conn, "Baum", "der")
    tid = add_text(conn, lid)
    assert srs.introduce_word(conn, lid, sentence="Der Baum war sehr alt.", text_id=tid, at=T0)
    return lid


# ---- introduction ------------------------------------------------------------------------------

def test_new_words_enter_at_step_1_through_a_text_without_cards(conn, baum):
    assert step(conn, baum) == 1
    assert conn.execute("SELECT COUNT(*) FROM card WHERE lemma_id = ?", (baum,)).fetchone()[0] == 0
    assert not srs.introduce_word(conn, baum, at=T0)          # idempotent
    assert srs.words_introduced_today(conn, T0) == 1


def test_default_new_word_cap_is_eight(conn):
    assert conn.execute("SELECT daily_new_word_cap FROM settings").fetchone()[0] == 8
    assert srs.new_word_room(conn) == 8


# ---- promotion / demotion -------------------------------------------------------------------------

def test_two_correct_answers_promote(conn, baum):
    r = ladder.answer_mc(conn, baum, 2, ladder.mc_answer_for(conn, baum, 2), at=T0)
    assert r["correct"] and r["step"] == 2 and r["correct_at_step"] == 1 and not r["promoted"]
    r = ladder.answer_mc(conn, baum, 2, ladder.mc_answer_for(conn, baum, 2), at=T0)
    assert r["step"] == 3 and r["promoted"] and r["next_item"]["step"] == 3


def test_a_miss_drops_one_step_only_and_never_to_step_1(conn, baum):
    climb(conn, baum, 2)
    assert step(conn, baum) == 3
    climb(conn, baum, 1)                                        # one right at step 3 …
    r = ladder.answer_mc(conn, baum, 3, "die Baum", at=T0)      # … then a miss
    assert not r["correct"] and r["step"] == 2 and r["demoted"] and r["correct_at_step"] == 0
    r = ladder.answer_mc(conn, baum, 2, "wrong", at=T0)
    assert r["step"] == 2                                       # floor: step 2


def test_no_typing_before_steps_1_to_3_are_passed(conn, baum):
    for _ in range(3):
        assert not srs.queue(conn, at=T0 + timedelta(days=30))  # nothing to type yet
        climb(conn, baum, 1)
    climb(conn, baum, 1)                                        # 4th correct answer: step 3 passed
    assert step(conn, baum) == 4
    assert srs.queue(conn, at=T0 + timedelta(hours=1)) == []    # FSRS takes over: due tomorrow
    q = srs.queue(conn, at=T0 + timedelta(days=1, minutes=1))
    assert [c["lemma_id"] for c in q] == [baum]


def answer_for(conn, card_id):
    c = dict(conn.execute(srs.CARD_SELECT + " WHERE c.id = ?", (card_id,)).fetchone())
    return ladder.recall_answer(conn, c["lemma_id"], c["reps"])


def test_learned_words_come_back_as_multiple_choice(conn, baum):
    climb(conn, baum, 4)
    t1 = T0 + timedelta(days=1, minutes=1)
    card = srs.queue(conn, at=t1)[0]
    item = ladder.card_item(conn, card, seed=1)
    assert item["kind"] == "recall" and item["step"] == 4 and len(set(item["options"])) == 4
    assert item["direction"] == "en_de" and "der Baum" in item["options"]             # nouns: article tested
    assert sum(o.endswith(" Baum") for o in item["options"]) == 2                     # + one wrong article
    assert item["blanked"] == "Der ____ war sehr alt."                                # answer not given away
    r = srs.review(conn, card["id"], answer="der Baum", at=t1)
    assert r["correct"] and r["ladder"]["step"] == 4 and r["interval_days"] >= 1
    r = srs.review(conn, card["id"], answer="die Baum", at=t1 + timedelta(days=4))   # wrong article = wrong
    assert not r["correct"] and r["answer"] == "der Baum"
    assert step(conn, baum) == 3 and r["ladder"]["demoted"]                           # back to in-session choices
    assert srs.queue(conn, at=t1 + timedelta(days=30)) == []                          # not scheduled meanwhile
    climb(conn, baum, 2)
    assert step(conn, baum) == 4 and srs.queue(conn, at=t1 + timedelta(days=30))       # learned again


def test_other_words_alternate_directions(conn):
    lid = lemma_id(conn, "zeichnen")
    tid = add_text(conn, lid, words=("Ich", "zeichnen", "gern", "Bäume"))
    srs.introduce_word(conn, lid, text_id=tid, at=T0)
    climb(conn, lid, 4)
    card = conn.execute("SELECT id FROM card WHERE lemma_id = ?", (lid,)).fetchone()[0]
    dirs, t = [], T0 + timedelta(days=1)
    for gap in (0, 3, 9):
        t += timedelta(days=gap)
        c = dict(conn.execute(srs.CARD_SELECT + " WHERE c.id = ?", (card,)).fetchone())
        dirs.append(ladder.card_item(conn, c)["direction"])
        srs.review(conn, card, answer=answer_for(conn, card), at=t)
    assert dirs == ["en_de", "de_en", "en_de"]


def test_word_becomes_known_at_step_4_once_stable(conn, baum):
    climb(conn, baum, 4)
    card = conn.execute("SELECT id FROM card WHERE lemma_id = ?", (baum,)).fetchone()[0]
    t = T0 + timedelta(days=1)
    for gap in (0, 3, 10, 30):
        t += timedelta(days=gap)
        srs.review(conn, card, answer=answer_for(conn, card), at=t)
    assert step(conn, baum) == 4
    assert conn.execute("SELECT state FROM known_word WHERE lemma_id = ?", (baum,)).fetchone()[0] == "known"


def test_old_typing_step_5_becomes_step_4(conn, baum):
    conn.execute("UPDATE known_word SET ladder_step = 5 WHERE lemma_id = ?", (baum,))
    assert ladder.collapse_typing_steps(conn) == 1 and step(conn, baum) == 4
    assert ladder.collapse_typing_steps(conn) == 0


def test_reviewing_a1_word_never_demotes_it(conn):
    lid = lemma_id(conn, "Haus", "das")
    conn.execute("UPDATE known_word SET ladder_step = 3 WHERE lemma_id = ?", (lid,))
    ladder.answer_mc(conn, lid, 3, "nope", at=T0)
    assert conn.execute("SELECT state FROM known_word WHERE lemma_id = ?", (lid,)).fetchone()[0] == "known"


def test_retired_recognise_cards_are_not_scheduled(conn, baum):
    conn.execute("INSERT INTO card (lemma_id, direction, due, state) VALUES (?, 'recognise', ?, 1)",
                 (baum, srs.to_db(T0)))
    assert srs.queue(conn, at=T0 + timedelta(days=2)) == []
    rec = conn.execute("SELECT id FROM card WHERE direction = 'recognise'").fetchone()[0]
    with pytest.raises(ValueError):
        srs.review(conn, rec, rating=3, at=T0)


def test_every_item_shows_the_source_sentence(conn, baum):
    item = ladder.mc_item(conn, baum, seed=1)
    assert item["sentence"] == "Der Baum war sehr alt." and item["blank"] == "Baum"
    climb(conn, baum, 2)
    assert ladder.mc_item(conn, baum)["blanked"] == "Der ____ war sehr alt."


def test_review_api_roundtrip(client):
    conn = connect(os.environ["TRAINER_DB"])
    lid = lemma_id(conn, "Baum", "der")
    tid = add_text(conn, lid)
    srs.introduce_word(conn, lid, sentence="Der Baum war sehr alt.", text_id=tid)
    conn.commit()
    start = client.post("/api/review/start", json={"everyday": False}).json()
    mc = [i for i in start["items"] if i.get("kind") == "mc"]
    assert [i["lemma_id"] for i in mc] == [lid] and mc[0]["step"] == 2 and len(mc[0]["options"]) == 4
    right = mc[0]["word"]["gloss"]
    assert right in mc[0]["options"]
    r = client.post(f"/api/ladder/{lid}/answer", json={"step": 2, "choice": right}).json()
    assert r["correct"] and r["next_item"]["kind"] == "mc"
    assert client.post(f"/api/ladder/{lid}/answer", json={"step": 2, "choice": "x"}).json()["correct"] is False
    assert client.get("/api/ladder").json()["counts"]["2"] == 1
