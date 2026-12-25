"""The daily ~20-minute session (Nation's four strands) and Quick 5.

full : warm-up re-read (fluency) → new text + questions (input; it brings the day's new words)
       → today's focus, right after the text (the learner kept stopping before grammar/writing at the end):
         a rotation of lesson grammar / writing / grammar review → vocabulary: the ladder + 2-3 practice formats
quick: vocabulary (max 20) → 3 drill items

The new text is prepared in a background thread at session start, so it is usually ready
by the time the learner reaches it.
"""

from __future__ import annotations

import json
import sqlite3
import threading
from datetime import date
from typing import Callable

from . import generator, srs
from .db import connect, db_path, row_to_dict
from .llm import GenerationError, LLMUnavailable, Writer

_state = {"generating": False, "error": None}
_lock = threading.Lock()


def warmup_text(conn: sqlite3.Connection) -> dict | None:
    """The most recently read text from before today ("yesterday's text")."""
    return row_to_dict(conn.execute(
        """SELECT t.id, t.title FROM reading_log r JOIN text t ON t.id = r.text_id
           WHERE date(r.ts, 'localtime') < date('now', 'localtime') AND t.kind = 'read'
           ORDER BY r.id DESC LIMIT 1""").fetchone())


def unread_text(conn: sqlite3.Connection) -> dict | None:
    return row_to_dict(conn.execute(
        """SELECT t.id, t.title FROM text t JOIN lesson l ON l.id = t.lesson_id
           WHERE t.read_count = 0 AND t.kind = 'read' AND l.number = (SELECT current_lesson FROM settings WHERE id = 1)
           ORDER BY t.id DESC LIMIT 1""").fetchone())


def text_status(conn: sqlite3.Connection) -> dict:
    t = unread_text(conn)
    return {"text_id": t["id"] if t else None, "generating": _state["generating"], "error": _state["error"]}


def prepare_text(conn: sqlite3.Connection, writer_factory: Callable[[], Writer], *, wait: bool = False) -> dict:
    """Start writing a new text in the background unless an unread one exists or one is being written."""
    if unread_text(conn):
        return text_status(conn)
    with _lock:
        if _state["generating"]:
            return text_status(conn)
        _state.update(generating=True, error=None)

    def run():
        bg = connect(db_path())  # its own connection: never share a transaction with request threads
        try:
            generator.generate_text(bg, writer_factory())
        except (GenerationError, LLMUnavailable) as e:
            _state["error"] = str(e)
        except Exception as e:  # keep the session usable whatever happens
            _state["error"] = f"Unerwarteter Fehler: {e}"
        finally:
            bg.close()
            _state["generating"] = False

    th = threading.Thread(target=run, daemon=True)
    th.start()
    if wait:
        th.join()
    return text_status(conn)


# Session sizes by length. The extra time goes where it helps most: more cards and more drills,
# keeping the four strands roughly balanced. 'practice' = rotating formats in the vocab step.
SIZES = {
    20: {"review": 40, "practice": 2, "drills": 5},
    30: {"review": 60, "practice": 3, "drills": 6},
    40: {"review": 80, "practice": 3, "drills": 8},
}

# Today's focus rotates by day: the lesson's grammar (the point practised least lately, so the lesson's points
# are worked through in turn), a writing task (least-used task of the lesson), then review (the grammar the
# learner gets wrong most, else an earlier point not practised lately). Drill items rotate too (unseen first).
FOCUS_CYCLE = ("grammar", "write", "review")


def _recent_attempts(conn: sqlite3.Connection, code: str) -> int:
    return conn.execute("""SELECT COUNT(*) FROM drill_attempt a JOIN drill_item i ON i.id = a.item_id
                           WHERE i.grammar_code = ? AND a.ts >= datetime('now', '-14 days')""", (code,)).fetchone()[0]


def _accuracy(conn: sqlite3.Connection, code: str) -> float:
    r = conn.execute("""SELECT AVG(a.correct) FROM drill_attempt a JOIN drill_item i ON i.id = a.item_id
                        WHERE i.grammar_code = ?""", (code,)).fetchone()[0]
    return 1.0 if r is None else r


def _has_items(conn: sqlite3.Connection, code: str) -> bool:
    return conn.execute("SELECT 1 FROM drill_item WHERE grammar_code = ? LIMIT 1", (code,)).fetchone() is not None


def focus_step(conn: sqlite3.Connection, n: int, day: str | None = None) -> dict:
    day = day or conn.execute("SELECT date('now', 'localtime')").fetchone()[0]
    kind = FOCUS_CYCLE[date.fromisoformat(day).toordinal() % len(FOCUS_CYCLE)]
    if kind == "write":
        return {"kind": "write", "label": "Schreiben", "focus": "write"}
    raw = conn.execute("""SELECT l.grammar_points FROM lesson l
                          WHERE l.number = (SELECT current_lesson FROM settings WHERE id = 1)""").fetchone()
    lesson_codes = [c for c in (json.loads(raw[0]) if raw and raw[0] else []) if _has_items(conn, c)]
    name = lambda c: conn.execute("SELECT name FROM grammar_point WHERE code = ?", (c,)).fetchone()[0]
    code = None
    if kind == "grammar" and lesson_codes:
        code = min(lesson_codes, key=lambda c: (_recent_attempts(conn, c), lesson_codes.index(c)))
    if kind == "review" or code is None:
        kind = "review"
        unlocked = {r[0] for r in conn.execute("SELECT code FROM grammar_point WHERE unlocked = 1")}
        errs = [r[0] for r in conn.execute("""SELECT grammar_code FROM error_log WHERE grammar_code IS NOT NULL
                                              GROUP BY grammar_code ORDER BY SUM(count) DESC""")]
        code = next((c for c in errs if c in unlocked and _has_items(conn, c)), None)
        if code is None:
            earlier = [c for c in sorted(unlocked) if c not in lesson_codes and _has_items(conn, c)]
            code = min(earlier, key=lambda c: _recent_attempts(conn, c), default=None)
        if code is None and lesson_codes:          # nothing earlier to review yet: the lesson point you miss most
            code = min(lesson_codes, key=lambda c: _accuracy(conn, c))
    if code is None:
        return {"kind": "drill", "label": "Grammatik", "n": n, "focus": kind}
    label = "Grammatik" if kind == "grammar" else "Wiederholung"
    return {"kind": "drill", "label": label, "n": n, "code": code, "topic": name(code), "focus": kind}


def size_for(minutes: int) -> tuple[int, dict]:
    m = min(SIZES, key=lambda k: abs(k - minutes))
    return m, SIZES[m]


def plan(conn: sqlite3.Connection, mode: str = "full") -> dict:
    due = srs.due_count(conn)
    minutes, size = size_for(conn.execute("SELECT session_minutes FROM settings WHERE id = 1").fetchone()[0])
    if mode == "quick":
        steps = [{"kind": "review", "label": "Wortschatz", "limit": 20, "due": due, "practice": False},
                 {"kind": "drill", "label": "Grammatik", "n": 3}]
    else:
        warm = warmup_text(conn)
        steps = []
        if warm:
            steps.append({"kind": "warmup", "label": "Aufwärmen", "text_id": warm["id"], "title": warm["title"]})
        steps += [
            # new words arrive in the text; the vocab step right after practises them on the ladder
            {"kind": "text", "label": "Neuer Text", "new_words": srs.new_word_room(conn)},
            focus_step(conn, size["drills"]),
            {"kind": "review", "label": "Wortschatz", "limit": size["review"], "due": due, "practice": True},
        ]
    # steps already done today (inside or outside the session) are marked, so "Session fortsetzen" goes on from
    # the first open step: the learner once read a text from Lesen and never got to the writing step
    from .progress import done_today
    done = done_today(conn)
    for st in steps:
        st["done"] = bool(done.get(st["kind"], False))
    return {"mode": mode, "minutes": minutes if mode == "full" else 5, "steps": steps, **text_status(conn)}
