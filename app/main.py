"""Deutsch-Trainer API + static front end."""

from __future__ import annotations

import json
import sqlite3
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Literal

from fastapi import Depends, FastAPI, HTTPException, Query
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

from dotenv import load_dotenv

load_dotenv(Path(__file__).resolve().parent.parent / ".env")

from . import artikel, comprehension, drills, export, generator, ladder, optimize, practice, progress, session, speaking, srs, tts, writing  # noqa: E402
from . import progress as progress_mod  # noqa: E402  (get_lesson has a local named 'progress')
from .db import connect, row_to_dict, rows_to_dicts, transaction  # noqa: E402
from .llm import GenerationError, LLMUnavailable, Writer, default_writer  # noqa: E402
from .seed import seed_all

STATIC_DIR = Path(__file__).resolve().parent.parent / "static"

@asynccontextmanager
async def lifespan(app: FastAPI):
    conn = connect()
    seed_all(conn)
    conn.close()
    yield


app = FastAPI(title="Deutsch-Trainer", lifespan=lifespan)

# Front-end build stamp: changes when app.js/CSS change. An open tab that sees a new stamp reloads at its next
# screen change, so old screen code never meets new data (that once put 120 match pairs on one board).
APP_BUILD = str(int(max(f.stat().st_mtime for f in STATIC_DIR.glob("*.*"))))


@app.middleware("http")
async def build_header(request, call_next):
    response = await call_next(request)
    if request.url.path.startswith("/api/"):
        response.headers["X-App-Build"] = APP_BUILD
    return response


def get_db():
    """One connection per request. Requests run in a thread pool, and a shared sqlite3
    connection lets concurrent requests interleave cursors (seen: COUNT(*) returning None)."""
    conn = connect()
    try:
        yield conn
    finally:
        conn.close()


def _lesson_or_404(db: sqlite3.Connection, number: int) -> dict:
    row = row_to_dict(db.execute("SELECT * FROM lesson WHERE number = ?", (number,)).fetchone())
    if row is None:
        raise HTTPException(404, f"Lesson {number} not found")
    return row


LESSON_STATS_SQL = """
SELECT l.*,
       COUNT(m.id)                                              AS word_count,
       SUM(CASE WHEN k.state = 'known' THEN 1 ELSE 0 END)       AS known_count,
       SUM(CASE WHEN k.state = 'learning' THEN 1 ELSE 0 END)    AS learning_count
FROM lesson l
LEFT JOIN lemma m ON m.lesson_id = l.id
LEFT JOIN known_word k ON k.lemma_id = m.id
"""


def _with_mastery(d: dict) -> dict:
    wc = d.get("word_count") or 0
    d["known_count"] = d.get("known_count") or 0
    d["learning_count"] = d.get("learning_count") or 0
    d["mastery"] = round(d["known_count"] / wc, 3) if wc else 0.0
    return d


@app.get("/api/overview")
def overview(db: sqlite3.Connection = Depends(get_db)):
    settings = row_to_dict(db.execute("SELECT * FROM settings WHERE id = 1").fetchone())
    known = db.execute("SELECT COUNT(*) FROM known_word WHERE state = 'known'").fetchone()[0]
    learning = db.execute("SELECT COUNT(*) FROM known_word WHERE state = 'learning'").fetchone()[0]
    total = db.execute("SELECT COUNT(*) FROM lemma").fetchone()[0]
    due = srs.due_count(db)
    current = _with_mastery(row_to_dict(db.execute(
        LESSON_STATS_SQL + " WHERE l.number = ? GROUP BY l.id", (settings["current_lesson"],)).fetchone()))
    return {"settings": settings, "known_words": known, "learning_words": learning,
            "total_words": total, "cards_due": due, "current_lesson": current}


@app.get("/api/lessons")
def list_lessons(db: sqlite3.Connection = Depends(get_db)):
    rows = db.execute(LESSON_STATS_SQL + " GROUP BY l.id ORDER BY l.number").fetchall()
    return [_with_mastery(r) for r in rows_to_dicts(rows)]


@app.get("/api/lessons/{number}")
def get_lesson(number: int, db: sqlite3.Connection = Depends(get_db)):
    row = db.execute(LESSON_STATS_SQL + " WHERE l.number = ? GROUP BY l.id", (number,)).fetchone()
    if row is None:
        raise HTTPException(404, f"Lesson {number} not found")
    lesson = _with_mastery(row_to_dict(row))
    codes = lesson["grammar_points"]
    grammar = rows_to_dicts(db.execute(
        f"SELECT * FROM grammar_point WHERE code IN ({','.join('?' * len(codes))})", codes).fetchall()) if codes else []
    grammar.sort(key=lambda g: codes.index(g["code"]))
    words = rows_to_dicts(db.execute(
        """SELECT m.*, COALESCE(k.state, 'unseen') AS state FROM lemma m
           LEFT JOIN known_word k ON k.lemma_id = m.id
           WHERE m.lesson_id = ? ORDER BY m.pos, m.lemma""", (lesson["id"],)).fetchall())
    exercises = rows_to_dicts(db.execute(
        "SELECT * FROM book_exercise WHERE lesson_id = ? ORDER BY book DESC, id", (lesson["id"],)).fetchall())
    progress = row_to_dict(db.execute(
        "SELECT * FROM book_progress WHERE lesson_id = ?", (lesson["id"],)).fetchone())
    return {"lesson": lesson, "grammar": grammar, "words": words,
            "exercises": exercises, "book_progress": progress, "check": progress_mod.lesson_check(db, number)}


@app.get("/api/words")
def list_words(
    db: sqlite3.Connection = Depends(get_db),
    lesson: int | None = Query(None, description="lesson number; 0 = A1 base words"),
    q: str | None = None,
    pos: str | None = None,
    limit: int = Query(200, le=2000),
    offset: int = 0,
):
    where, args = [], []
    if lesson == 0:
        where.append("m.lesson_id IS NULL")
    elif lesson == -1:   # everyday deck
        where.append("m.deck = 'alltag'")
    elif lesson is not None:
        where.append("m.lesson_id = (SELECT id FROM lesson WHERE number = ?)")
        args.append(lesson)
    if q:
        where.append("(m.lemma LIKE ? OR m.gloss_es LIKE ? OR m.gloss_en LIKE ?)")
        args += [f"%{q}%"] * 3
    if pos:
        where.append("m.pos = ?")
        args.append(pos.upper())
    sql = """SELECT m.*, COALESCE(k.state, 'unseen') AS state FROM lemma m
             LEFT JOIN known_word k ON k.lemma_id = m.id"""
    if where:
        sql += " WHERE " + " AND ".join(where)
    total = db.execute(f"SELECT COUNT(*) FROM ({sql})", args).fetchone()[0]
    rows = db.execute(sql + " ORDER BY m.lemma COLLATE NOCASE LIMIT ? OFFSET ?", [*args, limit, offset]).fetchall()
    return {"total": total, "items": rows_to_dicts(rows)}


@app.get("/api/grammar")
def list_grammar(db: sqlite3.Connection = Depends(get_db)):
    return rows_to_dicts(db.execute(
        """SELECT g.*, l.number AS lesson_number FROM grammar_point g
           LEFT JOIN lesson l ON l.id = g.lesson_id
           ORDER BY g.lesson_id IS NULL DESC, l.number, g.id""").fetchall())


class SettingsUpdate(BaseModel):
    current_lesson: int | None = Field(None, ge=1, le=99)
    daily_new_word_cap: int | None = Field(None, ge=0, le=50)
    target_retention: float | None = Field(None, ge=0.7, le=0.97)
    session_minutes: Literal[20, 30, 40] | None = None
    umlaut_ascii_ok: bool | None = None
    everyday_per_day: Literal[0, 5, 10, 15] | None = None
    gloss_language: Literal["en", "es"] | None = None


@app.put("/api/settings")
def update_settings(body: SettingsUpdate, db: sqlite3.Connection = Depends(get_db)):
    changes = body.model_dump(exclude_none=True)
    if "current_lesson" in changes and not db.execute(
            "SELECT 1 FROM lesson WHERE number = ?", (changes["current_lesson"],)).fetchone():
        raise HTTPException(422, f"Lektion {changes['current_lesson']} gibt es nicht")
    with transaction(db):
        for k, v in changes.items():
            db.execute(f"UPDATE settings SET {k} = ? WHERE id = 1", (int(v) if isinstance(v, bool) else v,))
        if "current_lesson" in changes:
            n = changes["current_lesson"]
            # Manual setting mirrors the class: earlier lessons done, this one active, later locked.
            # Grammar is only ever unlocked, never re-locked (it has been taught).
            db.execute("""UPDATE lesson SET status = CASE
                            WHEN number < ? THEN 'done' WHEN number = ? THEN 'active' ELSE 'locked' END""", (n, n))
            db.execute("""UPDATE grammar_point SET unlocked = 1
                          WHERE lesson_id IN (SELECT id FROM lesson WHERE number <= ?)""", (n,))
    return overview(db)


class BookProgressUpdate(BaseModel):
    kursbuch_done: bool | None = None
    arbeitsbuch_done: bool | None = None
    missed_exercise_ids: list[int] | None = None
    missed_items_note: str | None = None


@app.put("/api/lessons/{number}/book-progress")
def update_book_progress(number: int, body: BookProgressUpdate, db: sqlite3.Connection = Depends(get_db)):
    lesson = _lesson_or_404(db, number)
    changes = body.model_dump(exclude_none=True)
    with transaction(db):
        for k, v in changes.items():
            if k == "missed_exercise_ids":
                v = json.dumps(sorted(set(v)))
            elif isinstance(v, bool):
                v = int(v)
            db.execute(f"UPDATE book_progress SET {k} = ? WHERE lesson_id = ?", (v, lesson["id"]))
    return row_to_dict(db.execute("SELECT * FROM book_progress WHERE lesson_id = ?", (lesson["id"],)).fetchone())


# ---- vocabulary review (FSRS) ----------------------------------------------------

class ReviewStart(BaseModel):
    everyday: bool = True                               # add today's everyday-word checks
    limit: int = Field(srs.MAX_REVIEWS_PER_SESSION, ge=1, le=100)
    practice_words: int | None = Field(None, ge=0, le=30)   # words at ladder steps 1-3 to practise now


def _interleave(a: list, b: list) -> list:
    """Multiple-choice words spread between the typing cards, so repeats come back spaced out."""
    out, i, j = [], 0, 0
    while i < len(a) or j < len(b):
        if i < len(a):
            out.append(a[i]); i += 1
        if j < len(b):
            out.append(b[j]); j += 1
    return out


def _card_items(db, limit: int) -> list[dict]:
    return [ladder.card_item(db, c) for c in srs.queue(db, limit=limit)]


@app.post("/api/review/start")
def review_start(body: ReviewStart, db: sqlite3.Connection = Depends(get_db)):
    """Today's vocabulary: words at ladder steps 1-3 (multiple choice, repeated in the session) and
    the scheduled cards (everyday checks, learned words at step 4), all multiple choice. New words never start
    here: they come from reader texts."""
    n_mc = body.practice_words if body.practice_words is not None else min(ladder.MC_PER_SESSION, max(3, body.limit // 4))
    with transaction(db):
        checks = srs.introduce_everyday(db) if body.everyday else []
        mc = [ladder.mc_item(db, lid) for lid in ladder.practice_words(db, n_mc)]
        cards = _card_items(db, max(1, body.limit - len(mc)))
    return {"items": _interleave(mc, cards), "checks": len(checks), "due_count": srs.due_count(db),
            "new_today": srs.words_introduced_today(db), "new_room": srs.new_word_room(db)}


@app.post("/api/review/more")
def review_more(db: sqlite3.Connection = Depends(get_db)):
    """When the queue runs dry: the next small batch of everyday checks, if today's limit allows."""
    with transaction(db):
        checks = srs.introduce_everyday(db)
        items = _card_items(db, srs.MAX_REVIEWS_PER_SESSION)
    return {"checks": len(checks), "items": items, "due_count": srs.due_count(db)}


@app.get("/api/review/queue")
def review_queue(limit: int = Query(srs.MAX_REVIEWS_PER_SESSION, ge=1, le=100),
                 db: sqlite3.Connection = Depends(get_db)):
    with transaction(db):
        items = _card_items(db, limit)
    return {"items": items, "due_count": srs.due_count(db)}


class LadderAnswer(BaseModel):
    step: int = Field(ge=1, le=3)
    choice: str = Field(max_length=200)


@app.post("/api/ladder/{lemma_id}/answer")
def ladder_answer(lemma_id: int, body: LadderAnswer, db: sqlite3.Connection = Depends(get_db)):
    try:
        with transaction(db):
            return ladder.answer_mc(db, lemma_id, body.step, body.choice)
    except KeyError:
        raise HTTPException(404, f"Word {lemma_id} not found")
    except ValueError as e:
        raise HTTPException(409, str(e))


@app.get("/api/ladder")
def ladder_overview(db: sqlite3.Connection = Depends(get_db)):
    return ladder.ladder_overview(db)


class ReviewAnswer(BaseModel):
    rating: int | None = Field(None, ge=1, le=4)
    answer: str | None = Field(None, max_length=200)
    duration_ms: int | None = Field(None, ge=0)


@app.post("/api/review/{card_id}")
def review_card(card_id: int, body: ReviewAnswer, db: sqlite3.Connection = Depends(get_db)):
    try:
        with transaction(db):
            return srs.review(db, card_id, rating=body.rating, answer=body.answer, duration_ms=body.duration_ms)
    except KeyError:
        raise HTTPException(404, f"Card {card_id} not found")
    except ValueError as e:
        raise HTTPException(422, str(e))


# ---- reader ---------------------------------------------------------------------------

def get_writer() -> Writer:
    return default_writer()


@app.get("/api/llm/status")
def llm_status():
    try:
        get_writer()
        return {"configured": True}
    except LLMUnavailable as e:
        return {"configured": False, "message": str(e)}


class GenerateRequest(BaseModel):
    lesson: int | None = Field(None, ge=1, le=99)
    kind: Literal["read", "listen"] = "read"


@app.post("/api/texts/generate")
def generate_text(body: GenerateRequest, db: sqlite3.Connection = Depends(get_db)):
    """Slow (30-90 s): writes, verifies and repairs a text, then writes its questions."""
    try:
        writer = app.dependency_overrides.get(get_writer, get_writer)()
        result = generator.generate_text(db, writer, lesson_number=body.lesson, kind=body.kind)
    except LLMUnavailable as e:
        raise HTTPException(503, str(e))
    except GenerationError as e:
        raise HTTPException(502, str(e))
    return {"text_id": result.text_id, "coverage": result.report.coverage, "attempts": result.attempts}


@app.get("/api/texts")
def list_texts(lesson: int | None = None, kind: Literal["read", "listen"] = "read",
               db: sqlite3.Connection = Depends(get_db)):
    sql = """SELECT t.id, t.title, t.summary, t.coverage, t.read_count, t.created_at, t.kind, l.number AS lesson_number,
                    (SELECT MAX(1.0 * correct / total) FROM listen_log g WHERE g.text_id = t.id) AS best_score,
                    (SELECT COUNT(*) FROM listen_log g WHERE g.text_id = t.id) AS attempts
             FROM text t JOIN lesson l ON l.id = t.lesson_id WHERE t.kind = ?"""
    args: list = [kind]
    if lesson is not None:
        sql += " AND l.number = ?"
        args.append(lesson)
    return rows_to_dicts(db.execute(sql + " ORDER BY t.id DESC", args).fetchall())


@app.get("/api/texts/{text_id}")
def get_text(text_id: int, db: sqlite3.Connection = Depends(get_db)):
    t = row_to_dict(db.execute(
        """SELECT t.*, l.number AS lesson_number, l.theme FROM text t JOIN lesson l ON l.id = t.lesson_id
           WHERE t.id = ?""", (text_id,)).fetchone())
    if t is None:
        raise HTTPException(404, f"Text {text_id} not found")
    ids = sorted({tok["id"] for tok in t["annotations"] if tok.get("id")})
    lemmas = {r["id"]: r for r in rows_to_dicts(db.execute(
        f"""SELECT m.id, m.lemma, m.pos, m.article, m.plural, m.aux, m.partizip2, m.gloss_es, m.gloss_en,
                   m.cognate, COALESCE(k.state, 'unseen') AS state, k.ladder_step
            FROM lemma m LEFT JOIN known_word k ON k.lemma_id = m.id
            WHERE m.id IN ({','.join('?' * len(ids))})""", ids).fetchall())} if ids else {}
    questions = [{k: q[k] for k in ("id", "type", "prompt", "options")} for q in rows_to_dicts(
        db.execute("SELECT * FROM question WHERE text_id = ? ORDER BY id", (text_id,)).fetchall())]
    return {"text": {k: t[k] for k in ("id", "title", "lesson_number", "theme", "coverage", "read_count",
                                       "target_lemma_ids", "wpm_log", "created_at", "kind")},
            "tokens": t["annotations"], "lemmas": lemmas, "questions": questions}


class QuestionAnswer(BaseModel):
    answer: str = Field(..., max_length=500)


@app.post("/api/questions/{question_id}/check")
def check_question(question_id: int, body: QuestionAnswer, db: sqlite3.Connection = Depends(get_db)):
    q = row_to_dict(db.execute("SELECT * FROM question WHERE id = ?", (question_id,)).fetchone())
    if q is None:
        raise HTTPException(404, f"Question {question_id} not found")
    if q["type"] == "short_answer":
        if not body.answer.strip():
            return {"correct": None, "answer": q["answer"]}             # "Lösung zeigen" without an answer
        try:
            writer = app.dependency_overrides.get(get_writer, get_writer)()
            return comprehension.check_short_answer(db, writer, q, body.answer)
        except (LLMUnavailable, GenerationError, ValueError) as e:       # no Claude: still show the model answer
            return {"correct": None, "answer": q["answer"], "error": str(e)}
    norm = lambda s: s.strip().lower().rstrip(".!")
    return {"correct": norm(body.answer) == norm(q["answer"]), "answer": q["answer"]}


class FinishReading(BaseModel):
    seconds: float | None = Field(None, ge=0)
    reread: bool = False


@app.post("/api/texts/{text_id}/finish")
def finish_text(text_id: int, body: FinishReading, db: sqlite3.Connection = Depends(get_db)):
    try:
        return generator.finish_reading(db, text_id, seconds=body.seconds, reread=body.reread)
    except KeyError:
        raise HTTPException(404, f"Text {text_id} not found")


class ListenResult(BaseModel):
    plays: int = Field(..., ge=0, le=20)
    correct: int = Field(..., ge=0)
    total: int = Field(..., ge=0)


@app.post("/api/texts/{text_id}/listen-result")
def listen_result(text_id: int, body: ListenResult, db: sqlite3.Connection = Depends(get_db)):
    if not db.execute("SELECT 1 FROM text WHERE id = ? AND kind = 'listen'", (text_id,)).fetchone():
        raise HTTPException(404, f"Listening task {text_id} not found")
    with transaction(db):
        db.execute("INSERT INTO listen_log (text_id, plays, correct, total, ts) VALUES (?, ?, ?, ?, ?)",
                   (text_id, body.plays, min(body.correct, body.total), body.total, srs.to_db(srs.now_utc())))
        db.execute("UPDATE text SET read_count = read_count + 1 WHERE id = ?", (text_id,))
    return {"ok": True}


class WordState(BaseModel):
    state: Literal["known", "learning", "new"]


@app.put("/api/words/{lemma_id}/state")
def set_word_state(lemma_id: int, body: WordState, db: sqlite3.Connection = Depends(get_db)):
    """Manual override, e.g. 'I already know this word' from the word list."""
    if not db.execute("SELECT 1 FROM lemma WHERE id = ?", (lemma_id,)).fetchone():
        raise HTTPException(404, f"Word {lemma_id} not found")
    with transaction(db):
        db.execute("""INSERT INTO known_word (lemma_id, state) VALUES (?, ?)
                      ON CONFLICT(lemma_id) DO UPDATE SET state = excluded.state""", (lemma_id, body.state))
    return {"lemma_id": lemma_id, "state": body.state}


# ---- grammar drills ------------------------------------------------------------------

@app.get("/api/drills/session")
def drill_session(n: int = Query(drills.DEFAULT_SESSION, ge=1, le=20), code: str | None = None,
                  db: sqlite3.Connection = Depends(get_db)):
    items = drills.session(db, n=n, code=code)
    return {"items": items, "code": code}


class DrillAnswer(BaseModel):
    answer: str | list[str]


@app.post("/api/drills/{item_id}/check")
def drill_check(item_id: int, body: DrillAnswer, db: sqlite3.Connection = Depends(get_db)):
    try:
        return drills.check(db, item_id, body.answer)
    except KeyError:
        raise HTTPException(404, f"Drill item {item_id} not found")


@app.post("/api/drills/{item_id}/override")
def drill_override(item_id: int, db: sqlite3.Connection = Depends(get_db)):
    try:
        return drills.override(db, item_id)
    except KeyError:
        raise HTTPException(404, f"No attempt for drill item {item_id}")


class DrillGenerate(BaseModel):
    code: str


@app.post("/api/drills/generate")
def drill_generate(body: DrillGenerate, db: sqlite3.Connection = Depends(get_db)):
    """Slow (~30 s): Claude writes new items for one grammar point; only verified ones are kept."""
    try:
        writer = app.dependency_overrides.get(get_writer, get_writer)()
        return {"added": drills.generate(db, writer, body.code)}
    except LLMUnavailable as e:
        raise HTTPException(503, str(e))
    except GenerationError as e:
        raise HTTPException(502, str(e))


@app.get("/api/drills/stats")
def drill_stats(db: sqlite3.Connection = Depends(get_db)):
    return drills.stats(db)


@app.get("/api/errors")
def errors(limit: int = Query(5, ge=1, le=50), db: sqlite3.Connection = Depends(get_db)):
    return drills.top_errors(db, limit)


# ---- writing ---------------------------------------------------------------------------

@app.get("/api/writing/prompt")
def writing_prompt(exclude: str | None = None, db: sqlite3.Connection = Depends(get_db)):
    return writing.next_prompt(db, exclude=exclude)


class WritingSubmit(BaseModel):
    prompt: str = Field(..., max_length=400)
    text: str = Field(..., max_length=writing.MAX_CHARS + 200)


@app.post("/api/writing")
def writing_submit(body: WritingSubmit, db: sqlite3.Connection = Depends(get_db)):
    """Slow (~15-30 s): Claude corrects the text; errors go to the error log."""
    try:
        writer = app.dependency_overrides.get(get_writer, get_writer)()
        return writing.submit(db, writer, task=body.prompt, text=body.text)
    except ValueError as e:
        raise HTTPException(422, str(e))
    except LLMUnavailable as e:
        raise HTTPException(503, str(e))
    except GenerationError as e:
        raise HTTPException(502, str(e))


@app.get("/api/writing")
def writing_history(limit: int = Query(10, ge=1, le=50), db: sqlite3.Connection = Depends(get_db)):
    return writing.history(db, limit)


# ---- speaking (plan for practice with a partner) ------------------------------------------

@app.get("/api/speaking")
def speaking_guide(lesson: int | None = Query(None, ge=1), db: sqlite3.Connection = Depends(get_db)):
    try:
        return speaking.guide(db, lesson)
    except LookupError:
        raise HTTPException(404, "Lektion nicht gefunden")


@app.post("/api/speaking/new")
def speaking_new(lesson: int | None = Query(None, ge=1), db: sqlite3.Connection = Depends(get_db)):
    """Write a new conversation plan for today (in the background; poll /api/speaking/status)."""
    number = lesson or db.execute("SELECT current_lesson FROM settings WHERE id = 1").fetchone()[0]
    if not db.execute("SELECT 1 FROM lesson WHERE number = ?", (number,)).fetchone():
        raise HTTPException(404, "Lektion nicht gefunden")
    return speaking.start_generation(_writer_factory, number)


@app.get("/api/speaking/status")
def speaking_status(lesson: int | None = Query(None, ge=1), db: sqlite3.Connection = Depends(get_db)):
    number = lesson or db.execute("SELECT current_lesson FROM settings WHERE id = 1").fetchone()[0]
    return speaking.status(number)


class SpeakingDone(BaseModel):
    lesson: int = Field(ge=1)
    minutes: int = Field(ge=1, le=180)
    note: str | None = Field(None, max_length=500)


@app.post("/api/speaking/log")
def speaking_done(body: SpeakingDone, db: sqlite3.Connection = Depends(get_db)):
    return speaking.log(db, lesson_number=body.lesson, minutes=body.minutes, note=body.note)


# ---- daily session + progress -------------------------------------------------------------

def _writer_factory():
    return app.dependency_overrides.get(get_writer, get_writer)()


@app.get("/api/session/plan")
def session_plan(mode: Literal["full", "quick"] = "full", db: sqlite3.Connection = Depends(get_db)):
    return session.plan(db, mode)


@app.post("/api/session/prepare-text")
def session_prepare_text(db: sqlite3.Connection = Depends(get_db)):
    """Starts writing today's text in the background (returns immediately)."""
    try:
        _writer_factory()  # fail fast if Claude Code isn't available
    except LLMUnavailable as e:
        return {**session.text_status(db), "error": str(e)}
    return session.prepare_text(db, _writer_factory)


@app.get("/api/session/text-status")
def session_text_status(db: sqlite3.Connection = Depends(get_db)):
    return session.text_status(db)


@app.get("/api/progress")
def get_progress(db: sqlite3.Connection = Depends(get_db)):
    return progress.summary(db)


# ---- phase 7: export + FSRS optimisation ---------------------------------------------------

@app.get("/api/export/quizlet")
def export_quizlet(lesson: int | None = None, state: Literal["new", "learning", "known"] | None = None,
                   download: bool = True, db: sqlite3.Connection = Depends(get_db)):
    from fastapi.responses import PlainTextResponse
    name, text = export.quizlet(db, lesson=lesson, state=state)
    headers = {"Content-Disposition": f'attachment; filename="{name}"'} if download else {}
    return PlainTextResponse(text, headers=headers)


@app.get("/api/fsrs")
def fsrs_status(db: sqlite3.Connection = Depends(get_db)):
    return optimize.status(db)


@app.post("/api/fsrs/optimize")
def fsrs_optimize(db: sqlite3.Connection = Depends(get_db)):
    try:
        return optimize.optimize(db)
    except RuntimeError as e:
        raise HTTPException(503, str(e))
    except ValueError as e:
        raise HTTPException(422, str(e))


@app.post("/api/fsrs/reset")
def fsrs_reset(db: sqlite3.Connection = Depends(get_db)):
    optimize.reset(db)
    return optimize.status(db)


# ---- natural voices (Piper, local) ---------------------------------------------------------

@app.get("/api/tts/voices")
def tts_voices():
    return tts.available()


@app.get("/api/tts")
def tts_audio(text: str = Query(..., min_length=1, max_length=600), voice: str = "thorsten",
              rate: float = Query(0.9, ge=0.5, le=1.5)):
    if voice not in {v["id"] for v in tts.available()}:
        raise HTTPException(404, f"Stimme {voice} ist nicht installiert")
    path = tts.synthesize(text, voice, rate)
    return FileResponse(path, media_type="audio/wav", headers={"Cache-Control": "public, max-age=31536000, immutable"})


@app.get("/api/health")
def health() -> dict[Literal["ok"], bool]:
    return {"ok": True}


# Front end: static files, with index.html for the root.
app.mount("/static", StaticFiles(directory=STATIC_DIR), name="static")


@app.get("/", include_in_schema=False)
def index():
    return FileResponse(STATIC_DIR / "index.html")


@app.get("/manifest.webmanifest", include_in_schema=False)
def manifest():
    return FileResponse(STATIC_DIR / "manifest.webmanifest", media_type="application/manifest+json")


@app.get("/sw.js", include_in_schema=False)
def service_worker():
    # Served from the root so its scope covers the whole app.
    return FileResponse(STATIC_DIR / "sw.js", media_type="application/javascript")


# ---- practice formats (rotate daily) ---------------------------------------------------------

class ArtikelAnswer(BaseModel):
    lemma_id: int
    article: Literal["der", "die", "das"]


class ArtikelRun(BaseModel):
    category: str = Field(max_length=40)
    streak: int = Field(ge=0, le=10000)


@app.get("/api/artikel")
def artikel_overview(db: sqlite3.Connection = Depends(get_db)):
    return {"categories": artikel.overview(db), "learn_at": artikel.LEARN_AT}


@app.get("/api/artikel/{key}")
def artikel_deck(key: str, db: sqlite3.Connection = Depends(get_db)):
    try:
        return artikel.deck(db, key)
    except LookupError:
        raise HTTPException(404, "unknown category")


@app.post("/api/artikel/answer")
def artikel_answer(body: ArtikelAnswer, db: sqlite3.Connection = Depends(get_db)):
    with transaction(db):
        try:
            return artikel.answer(db, body.lemma_id, body.article)
        except LookupError:
            raise HTTPException(404, "unknown word")


@app.post("/api/artikel/run")
def artikel_run(body: ArtikelRun, db: sqlite3.Connection = Depends(get_db)):
    with transaction(db):
        return artikel.finish_run(db, body.category, body.streak)


class VerbAnswer(BaseModel):
    infinitive: str = Field(max_length=60)
    correct: bool


@app.post("/api/verben/answer")
def verben_answer(body: VerbAnswer, db: sqlite3.Connection = Depends(get_db)):
    from . import verben
    try:
        with transaction(db):
            return verben.answer(db, body.infinitive, body.correct)
    except KeyError:
        raise HTTPException(404, "Unbekanntes Verb")


@app.get("/api/practice/today")
def practice_today(db: sqlite3.Connection = Depends(get_db)):
    with transaction(db):
        return practice.today(db)


class PracticeResult(BaseModel):
    kind: Literal["match", "listen", "gender", "plural", "perfekt", "cloze", "verben"]
    correct: int = Field(ge=0, le=100)
    total: int = Field(ge=1, le=100)


@app.post("/api/practice/result")
def practice_result(body: PracticeResult, db: sqlite3.Connection = Depends(get_db)):
    with transaction(db):
        practice.log_result(db, body.kind, min(body.correct, body.total), body.total)
    return {"ok": True}
