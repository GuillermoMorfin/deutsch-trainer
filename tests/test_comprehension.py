"""Typed answers to text questions get English feedback; any correct wording counts; no Claude → model answer."""

import os

from app import comprehension
from app.db import connect
from app.llm import AnswerFeedback, LLMUnavailable


class FakeWriter:
    def __init__(self):
        self.prompts = []

    def answer_check(self, system, prompt):
        self.prompts.append((system, prompt))
        return AnswerFeedback(content_ok=True, grammar_ok=False, corrected="Weil er seine Tochter besucht.",
                              feedback="Right idea. Tochter is die Tochter, so it's seine Tochter.")


def _question(conn):
    lesson = conn.execute("SELECT id FROM lesson WHERE number = 1").fetchone()[0]
    tid = conn.execute("""INSERT INTO text (lesson_id, title, body, annotations, coverage, target_lemma_ids, kind)
                          VALUES (?, 'Becker', 'Am Dienstag fährt Herr Becker weg. Er besucht seine Tochter.',
                          '[]', 1.0, '[]', 'read')""", (lesson,)).lastrowid
    qid = conn.execute("""INSERT INTO question (text_id, type, prompt, answer) VALUES (?, 'short_answer',
                          'Warum fährt Becker am Dienstag weg?', 'Er besucht seine Tochter.')""", (tid,)).lastrowid
    conn.commit()
    return qid


def test_feedback_judges_content_and_german_separately(tmp_path):
    from app.seed import seed_all
    conn = connect(tmp_path / "t.db")
    seed_all(conn)
    qid = _question(conn)
    q = dict(conn.execute("SELECT * FROM question WHERE id = ?", (qid,)).fetchone())
    w = FakeWriter()
    r = comprehension.check_short_answer(conn, w, q, "Weil er sein Tochter besucht")
    assert r["content_ok"] and not r["grammar_ok"] and not r["correct"]
    assert r["corrected"] == "Weil er seine Tochter besucht." and "seine Tochter" in r["feedback"]
    system, prompt = w.prompts[0]
    assert "only" in system and "one example" in system                    # many right answers accepted
    assert "Er besucht seine Tochter." in prompt and "TEXT:" in prompt


def test_api_checks_typed_answers_and_falls_back_without_claude(client):
    from app.main import app, get_writer
    qid = _question(connect(os.environ["TRAINER_DB"]))
    app.dependency_overrides[get_writer] = FakeWriter
    try:
        r = client.post(f"/api/questions/{qid}/check", json={"answer": "Weil er sein Tochter besucht"}).json()
        assert r["content_ok"] and r["feedback"]
        assert client.post(f"/api/questions/{qid}/check", json={"answer": " "}).json()["correct"] is None

        def offline():
            raise LLMUnavailable("Claude Code: Failed to authenticate")
        app.dependency_overrides[get_writer] = offline
        r = client.post(f"/api/questions/{qid}/check", json={"answer": "Er besucht die Tochter"}).json()
        assert r["answer"] == "Er besucht seine Tochter." and "authenticate" in r["error"]
    finally:
        app.dependency_overrides.pop(get_writer, None)
