"""Feedback on typed answers to reading/listening questions (short_answer).

Claude (haiku: short and cheap) gets the text, the question, the model answer and the learner's answer. Any
correct wording counts; the model answer is one example. Content and German are judged separately, so a right
answer with a grammar slip is still right, and the slip is explained in English with the rule.
"""

from __future__ import annotations

import sqlite3

from .llm import AnswerFeedback, Writer

SYSTEM = """You check a short German answer from an adult learner at level A2.1 (native Spanish, speaks English) \
to a comprehension question about a text they just read.

- content_ok: true if the answer is correct according to the TEXT. Many wordings are right; the MODEL ANSWER is only \
one example. Keywords, a "weil" clause alone or a short phrase are fine for a short answer. Judge meaning, not style.
- grammar_ok: false only for real errors (endings, articles, verb position, Perfekt forms, spelling of known words). \
A missing final full stop or capital letter at the start is not an error.
- corrected: the learner's OWN answer with the minimum fixes. Keep their words and idea; never swap in the model \
answer. If there is nothing to fix, repeat it unchanged.
- feedback: 1-2 short, friendly English sentences. Say if the content is right (if wrong, what the text says). Name \
the main German mistake with its rule, e.g. "Tochter is die Tochter, so it's seine Tochter." No praise padding."""


def check_short_answer(conn: sqlite3.Connection, writer: Writer, question: dict, answer: str) -> dict:
    body = conn.execute("SELECT body FROM text WHERE id = ?", (question["text_id"],)).fetchone()[0]
    prompt = (f"TEXT:\n{body}\n\nQUESTION: {question['prompt']}\nMODEL ANSWER: {question['answer']}\n"
              f"LEARNER'S ANSWER: {answer.strip()}")
    fb: AnswerFeedback = writer.answer_check(SYSTEM, prompt)
    return {"correct": fb.content_ok and fb.grammar_ok, "content_ok": fb.content_ok, "grammar_ok": fb.grammar_ok,
            "corrected": fb.corrected.strip(), "feedback": fb.feedback.strip(), "answer": question["answer"]}
