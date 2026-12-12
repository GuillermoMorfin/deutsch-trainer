"""der/die/das game: common nouns by topic, sudden death (one wrong answer ends the run).

The English meaning is shown with every noun so the learner links word and meaning. A word that was answered
right LEARN_AT times (over all runs) counts as known: it joins the known words that texts may use, and gets a
review card far in the future. Words on the reading ladder are left to the ladder. Gender hints are computed
here (no tokens) and only given when the word really fits the pattern, or as a named exception.
"""

from __future__ import annotations

import random
import sqlite3
from datetime import datetime, timedelta, timezone
from pathlib import Path

LEARN_AT = 3
REVIEW_AFTER_DAYS = 30
SEED = Path(__file__).resolve().parent / "seed" / "artikel.txt"


def categories() -> list[dict]:
    out = []
    for line in SEED.read_text(encoding="utf-8").splitlines():
        if line.startswith("@"):
            key, name = line[1:].split(" ", 1)
            out.append({"key": key, "name": name.strip()})
    return out


# ---- gender hints ------------------------------------------------------------------------------

ENDINGS = [   # (ending, article, hint); checked longest first
    ("ung", "die", "-ung"), ("heit", "die", "-heit"), ("keit", "die", "-keit"), ("schaft", "die", "-schaft"),
    ("ion", "die", "-ion"), ("tät", "die", "-tät"), ("ei", "die", "-ei"), ("ik", "die", "-ik"),
    ("chen", "das", "-chen"), ("lein", "das", "-lein"), ("ment", "das", "-ment"), ("um", "das", "-um"),
    ("ling", "der", "-ling"), ("ismus", "der", "-ismus"), ("ich", "der", "-ich"), ("ig", "der", "-ig"),
]
WHY = {"die": "always die", "das": "always das", "der": "almost always der"}


def gender_rule(lemma: str, article: str, plural: str | None, nouns: dict[str, str], verbs: set[str]) -> str | None:
    low = lemma.lower()
    # compounds: the last part decides (Kühl|schrank → der Schrank)
    for i in range(2, len(lemma) - 2):
        part = lemma[i:].lstrip("-")
        if (i >= 3 or lemma[i - 1] == "-") and len(part) >= 3 and part[0].isalpha():
            art = nouns.get(part.capitalize())
            if art and part.capitalize() != lemma:
                if art == article:
                    return f"Compound: the last part decides. {art} {part.capitalize()} → {article} {lemma}."
                break
    if low in verbs:
        return f"A verb used as a noun is always das: {low} → das {lemma}." if article == "das" else None
    for end, art, label in ENDINGS:
        if end == "um" and low.endswith("aum"):          # der Baum, der Raum: not the Latin -um
            continue
        if low.endswith(end) and len(low) > len(end) + 1:
            if art == article:
                return f"Nouns ending in {label} are {WHY[art]}."
            return f"Exception: nouns ending in {label} are usually {art}, but it's {article} {lemma}."
    if article == "die" and low.endswith("in") and (plural or "").endswith("innen"):
        return "Female people end in -in and are always die (die Lehrerin, die Kellnerin)."
    if low.endswith("e") and len(low) > 2:
        if article == "die":
            return "About 9 in 10 nouns ending in -e are die."
        if article == "der" and (plural or "").endswith("n"):
            return "Exception to '-e is die': male people and animals ending in -e are der (der Löwe, der Junge)."
        return f"Exception: most nouns ending in -e are die, but it's {article} {lemma}."
    if article == "das" and low.startswith("ge") and len(low) > 4:
        return "Many nouns starting with Ge- are das (das Gebäude, das Gesicht, das Geschirr)."
    return None


# Shown before every game: the patterns that settle most nouns (general German facts, not book content).
GENERAL_RULES = {
    "der": ["Male people and animals: der Mann, der Lehrer, der Löwe",
            "Days, months, seasons and most weather: der Montag, der Mai, der Winter, der Regen",
            "Endings -ling, -ismus, -ig, -ich, -or: der Schmetterling, der Honig, der Teppich, der Motor",
            "Most alcoholic drinks (but das Bier) and car brands: der Wein, der Sekt, der BMW"],
    "die": ["Female people and animals: die Frau, die Lehrerin, die Kuh",
            "Endings -ung, -heit, -keit, -schaft, -ion, -tät, -ei, -ik: always die",
            "About 9 in 10 nouns ending in -e: die Tasse, die Lampe (but der Käse, das Auge)",
            "Numbers as nouns and most trees and flowers: die Eins, die Eiche, die Rose"],
    "das": ["Endings -chen and -lein (small things): always das, das Brötchen, das Mädchen",
            "Verbs used as nouns: das Essen, das Rennen, das Training",
            "Most words starting with Ge-: das Gebäude, das Gesicht, das Geschirr",
            "Endings -ment, -um, metals, colours as nouns: das Dokument, das Museum, das Gold, das Blau"],
    "all": ["Compounds: the LAST part decides. der Kühlschrank because der Schrank; das Krankenhaus because das Haus",
            "Spanish doesn't help: el problema = das Problem, la mano = die Hand but el coche = das Auto. "
            "Learn every noun with its article, never alone."],
}


def _lexicon(conn: sqlite3.Connection) -> tuple[dict[str, str], set[str]]:
    nouns = {r[0]: r[1] for r in conn.execute("SELECT lemma, article FROM lemma WHERE pos = 'NOUN'")}
    verbs = {r[0].lower() for r in conn.execute("SELECT lemma FROM lemma WHERE pos = 'VERB'")}
    return nouns, verbs


# ---- game data -------------------------------------------------------------------------------------

def _best(conn: sqlite3.Connection, key: str) -> int:
    return conn.execute("SELECT COALESCE(MAX(streak), 0) FROM article_run WHERE category = ?", (key,)).fetchone()[0]


def overview(conn: sqlite3.Connection) -> list[dict]:
    rows = {r["category"]: dict(r) for r in conn.execute(
        """SELECT c.category, COUNT(*) AS words, SUM(COALESCE(s.correct, 0) >= ?) AS learned
           FROM word_category c LEFT JOIN article_stat s ON s.lemma_id = c.lemma_id GROUP BY c.category""",
        (LEARN_AT,))}
    return [c | {"words": rows.get(c["key"], {}).get("words", 0), "learned": rows.get(c["key"], {}).get("learned", 0),
                 "best": _best(conn, c["key"])} for c in categories()]


def deck(conn: sqlite3.Connection, key: str, seed: int | None = None) -> dict:
    cat = next((c for c in categories() if c["key"] == key), None)
    if cat is None:
        raise LookupError(key)
    rng = random.Random(seed)
    nouns, verbs = _lexicon(conn)
    words = [dict(r) for r in conn.execute(
        """SELECT m.id, m.lemma, m.article, m.plural, m.gloss_en AS gloss, COALESCE(s.correct, 0) AS correct
           FROM word_category c JOIN lemma m ON m.id = c.lemma_id LEFT JOIN article_stat s ON s.lemma_id = m.id
           WHERE c.category = ?""", (key,))]
    rng.shuffle(words)
    words.sort(key=lambda w: (w["correct"] >= LEARN_AT, w["correct"]))     # not learned yet first
    for w in words:
        w["rule"] = gender_rule(w["lemma"], w["article"], w["plural"], nouns, verbs)
    return cat | {"words": words, "best": _best(conn, key), "learn_at": LEARN_AT, "rules": GENERAL_RULES}


def answer(conn: sqlite3.Connection, lemma_id: int, article: str, at: datetime | None = None) -> dict:
    at = at or datetime.now(timezone.utc)
    from .srs import to_db
    ts = to_db(at)
    right = conn.execute("SELECT article FROM lemma WHERE id = ?", (lemma_id,)).fetchone()
    if right is None:
        raise LookupError(lemma_id)
    ok = article == right[0]
    conn.execute(f"""INSERT INTO article_stat (lemma_id, correct, wrong, last_ts) VALUES (?, ?, ?, ?)
                     ON CONFLICT(lemma_id) DO UPDATE SET correct = correct + ?, wrong = wrong + ?, last_ts = ?""",
                 (lemma_id, int(ok), int(not ok), ts, int(ok), int(not ok), ts))
    count = conn.execute("SELECT correct FROM article_stat WHERE lemma_id = ?", (lemma_id,)).fetchone()[0]
    learned_now = ok and count == LEARN_AT and _mark_known(conn, lemma_id, at)
    return {"correct": ok, "answer": right[0], "correct_count": count, "learned_now": bool(learned_now)}


def _mark_known(conn: sqlite3.Connection, lemma_id: int, at: datetime) -> bool:
    """Known for texts; a review card in REVIEW_AFTER_DAYS. Words already climbing the ladder are left alone."""
    from fsrs import State
    from .ladder import ensure_card
    row = conn.execute("SELECT state FROM known_word WHERE lemma_id = ?", (lemma_id,)).fetchone()
    if row and row[0] != "new":
        return False
    conn.execute("""INSERT INTO known_word (lemma_id, state, ladder_step) VALUES (?, 'known', 4)
                    ON CONFLICT(lemma_id) DO UPDATE SET state = 'known', ladder_step = 4""", (lemma_id,))
    card = ensure_card(conn, lemma_id, at)
    from .srs import to_db
    due = to_db(at + timedelta(days=REVIEW_AFTER_DAYS))
    conn.execute("""UPDATE card SET state = ?, stability = ?, difficulty = 5.0, due = ?, reps = 1, last_review = ?
                    WHERE id = ?""", (State.Review.value, float(REVIEW_AFTER_DAYS), due,
                                      to_db(at), card))
    return True


def finish_run(conn: sqlite3.Connection, key: str, streak: int) -> dict:
    best = _best(conn, key)
    conn.execute("INSERT INTO article_run (category, streak) VALUES (?, ?)", (key, streak))
    conn.execute("INSERT INTO practice_log (kind, correct, total) VALUES ('artikel', ?, ?)", (streak, streak + 1))
    return {"best": max(best, streak), "record": streak > best}
