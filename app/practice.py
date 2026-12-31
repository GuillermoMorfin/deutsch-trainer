"""Short practice formats that rotate between days, so vocabulary sessions don't feel identical.

Each day's vocab session uses 2-3 of these, never the same set as the previous session day:

  match    timed match-pairs: 6 German ↔ 6 English (recall of meaning)
  gender   der/die/das sorting: drag (or tap) nouns into the gender boxes
  plural   der Baum → die Bäume / Baume / Bäumen / Baums (plural patterns)
  perfekt  fahren → ist gefahren / hat gefahren / ist gefahrt / hat gefahrt (haben/sein + Partizip II)
  cloze    gaps in yesterday's text: pick the missing word

Every format has to need real German knowledge: meaning, gender, a form, or a word in context.
(Dropped: 'odd one out' by lesson theme, since the book's themes aren't real categories, and two
listening games, hear-the-word → pick the spelling and hear-the-word → pick the meaning. The learner found
both too basic: listening to one word isn't German comprehension; the Hören texts do that properly.)
Every day includes at least one of the learner's favourites (match, gender, plural).

They use words you have met (ladder words, known lesson words; A1 words fill gaps) and don't move
words on the ladder: they are extra exposure, logged in practice_log for the activity stats.
"""

from __future__ import annotations

import json
import random
from itertools import combinations
import sqlite3

from .db import row_to_dict
from .ladder import _sentences, display, gloss_column, gloss_of, tidy_quotes

FORMATS = {
    "match": "Paare finden",
    "gender": "der · die · das",
    "plural": "Der Plural",
    "perfekt": "Perfekt: hat oder ist?",
    "cloze": "Lücken im Text von gestern",
    "verben": "Verben: alle Zeitformen",
}
DAILY = ("verben",)                              # every day on top of the rotation (the tutor's verb list)
ORDER = [k for k in FORMATS if k not in DAILY]

_WORDS = """SELECT m.id, m.lemma, m.pos, m.article, m.plural, m.aux, m.partizip2, m.gloss_en, m.gloss_es, m.cognate, m.source, m.deck,
                   l.number AS lesson_number, l.theme, k.ladder_step
            FROM lemma m JOIN known_word k ON k.lemma_id = m.id LEFT JOIN lesson l ON l.id = m.lesson_id"""


def met_words(conn: sqlite3.Connection, pos: str | None = None) -> list[dict]:
    """Words the learner has met, weakest first; A1 base words after them as filler."""
    where = "AND m.pos = ?" if pos else "AND m.pos IN ('NOUN', 'VERB', 'ADJ', 'ADV')"
    args = (pos,) if pos else ()
    mine = [dict(r) for r in conn.execute(
        _WORDS + f""" WHERE (k.ladder_step >= 1 OR (k.state = 'known' AND m.source != 'a1')) {where}
        ORDER BY COALESCE(k.ladder_step, 6), m.id""", args)]
    a1 = [dict(r) for r in conn.execute(
        _WORDS + f" WHERE m.source = 'a1' AND k.state = 'known' {where} ORDER BY m.id", args)]
    return mine + a1


def _take(words: list[dict], n: int, rng: random.Random, *, prefer: int = 0) -> list[dict]:
    """n distinct words: the first `prefer` from the front (weakest), the rest at random."""
    head = words[:prefer]
    rest = words[prefer:]
    rng.shuffle(rest)
    out, seen = [], set()
    for w in head + rest:
        key = (w["lemma"].lower(), w["pos"])
        if key not in seen:
            out.append(w)
            seen.add(key)
        if len(out) == n:
            break
    return out


# Match is survival: boards of 10 pairs, 60 s for the first, 5 s less each board, until time runs out or the
# 2nd mistake. The pool is big enough for a long run; the front end reshuffles it if the learner gets through it all.
MATCH_PAIRS, MATCH_POOL, MATCH_START, MATCH_STEP, MATCH_MIN, MATCH_LIVES = 10, 120, 60, 5, 15, 2
GENDER_NOUNS = 14                    # sorted in two batches of 7
PLURAL_ROUNDS = 10


def build_match(conn, rng, col):
    words = [w for w in met_words(conn) if gloss_of(w, col)]
    pick, seen = [], set()
    for w in _take(words, len(words), rng, prefer=MATCH_PAIRS):   # weakest first, then random
        g = gloss_of(w, col).lower()
        if g not in seen:                    # distinct English meanings, or two cards would match
            pick.append(w)
            seen.add(g)
        if len(pick) == MATCH_POOL:
            break
    if len(pick) < MATCH_PAIRS:
        return None
    pairs = [{"id": w["id"], "de": display(w), "en": gloss_of(w, col)} for w in pick]
    return {"pairs": pairs, "boards": [pairs[i:i + MATCH_PAIRS] for i in range(0, len(pairs), MATCH_PAIRS)],
            "board": MATCH_PAIRS, "seconds": MATCH_START, "step": MATCH_STEP, "min_seconds": MATCH_MIN,
            "lives": MATCH_LIVES}


def build_gender(conn, rng, col):
    nouns = [w for w in met_words(conn, "NOUN") if w["article"]]
    pick = _take(nouns, GENDER_NOUNS, rng, prefer=6)
    if len(pick) < 6:
        return None
    return {"nouns": [{"id": w["id"], "lemma": w["lemma"], "article": w["article"], "gloss": gloss_of(w, col)}
                      for w in pick]}


UMLAUT = {"a": "ä", "o": "ö", "u": "ü", "au": "äu", "A": "Ä", "O": "Ö", "U": "Ü", "Au": "Äu"}
MODALS = {"können", "müssen", "wollen", "sollen", "dürfen", "mögen", "möchten"}


def umlauted(word: str) -> str:
    """Umlaut on the last a/o/u/au, but only in the last part of the word (Baum → Bäum, but never
    Hältestelle: compounds change only their last element)."""
    import re as _re
    stem = _re.sub(r"(e|er|el|en)$", "", word)
    m = None
    for m in _re.finditer(r"(?<![eE])(?:au|Au|[aouAOU])(?![iyuIY])", stem):   # never inside ai/ei/eu/ou
        pass
    if m is None or len(stem) - m.start() > 4:
        return word
    return word[:m.start()] + UMLAUT[m.group(0)] + word[m.end():]


def wrong_plurals(lemma: str, plural: str) -> list[str]:
    """Wrong plurals a learner would really produce, chosen by how the word ends (the endings that
    exist for that kind of noun, umlaut only where German uses it). Words ending in other vowels
    (Auto, Kino) only take -s, so they get no question."""
    low = lemma.lower()
    uml = umlauted(lemma)
    if low.endswith(("ung", "heit", "keit", "schaft", "ion", "tät")):
        cands = [lemma + "e", lemma + "s", lemma, lemma + "er"]
    elif low.endswith("in"):
        cands = [lemma + "en", lemma + "e", lemma + "s", lemma]
    elif low.endswith(("er", "el", "en")):
        cands = [lemma, uml, lemma + "n", lemma + "s", uml + "n"]
    elif low.endswith("e"):
        cands = [lemma, lemma + "s", lemma + "n", uml + "n"]
    elif low.endswith(("au", "ei", "eu")):
        cands = [lemma + "e", lemma + "s", lemma, lemma + "n"]
    elif low[-1] in "aiouy":
        return []
    else:
        cands = [lemma + "e", uml + "e", lemma + "er", uml + "er", lemma + "en",
                 lemma + ("e" if low.endswith("s") else "s"), lemma]
    out = []
    for f in cands:
        if f != plural and f not in out:
            out.append(f)
    return out


FEM_EN = ("ung", "heit", "keit", "schaft", "ion", "tät", "ik", "ur", "ei")


def plural_rule(article: str, lemma: str, plural: str) -> str | None:
    """A short reason for the plural, only when the word really follows a common pattern; None otherwise.
    Worked out from article + ending + the real plural, so it costs no tokens and is never wrong for the word."""
    low, pl = lemma.lower(), plural.lower()
    uml = umlauted(lemma).lower()
    if pl == low:
        if low.endswith(("chen", "lein")):
            return "-chen/-lein words never change: only the article becomes die."
        if article in ("der", "das") and low.endswith(("er", "el", "en")):
            return "der/das words ending in -er, -el or -en add nothing in the plural: just die."
        return None
    if article in ("der", "das") and uml != low and pl == uml and low.endswith(("er", "el", "en")):
        return "-er/-el words add no ending, but this one gets an umlaut (like Vater → Väter, Mutter → Mütter)."
    if article == "die" and low.endswith("in") and pl == low + "nen":
        return "Female -in → -innen, with a double n (die Ärztin → die Ärztinnen)."
    if low.endswith("nis") and pl == low + "se":
        return "-nis doubles the s: das Ergebnis → die Ergebnisse."
    if low.endswith(("um", "us")) and pl == low[:-2] + "en":
        return "Latin -um/-us is swapped for -en: das Museum → die Museen (like museos in Spanish, but with -en)."
    if pl == low + "s":
        if lemma.isupper() and len(lemma) <= 5:
            return "Abbreviations add -s: die WG → die WGs, der Pkw → die Pkws."
        if low[-1:] in "aiouy":
            return "Ends in -a, -i, -o, -u or -y (often a loanword): add -s, like English and Spanish (das Auto → die Autos)."
        return "A loanword: it keeps the -s plural from English."
    if article == "die":
        if low.endswith(FEM_EN) and pl == low + "en":
            return "die words ending in -ung, -heit, -keit, -schaft, -ion, -tät always add -en."
        if low.endswith(("e", "el", "er")) and pl == low + "n":
            return "Most die words take -(e)n; ending in -e (or -el/-er) → just add -n."
        if pl == low + "en":
            return "About 9 in 10 die words take -(e)n in the plural."
        if pl == uml + "e":
            return "A small group of one-syllable die words take umlaut + -e (die Hand → die Hände, die Stadt → die Städte)."
        return None
    if article == "der":
        if low.endswith("e") and pl == low + "n":
            return "der words ending in -e (often people or animals: der Junge, der Kollege) add -n."
        if pl == low + "en" and low.endswith(("ant", "ent", "ist", "at", "oge", "ad", "on")):
            return "der words ending in -ant, -ent, -ist, -at (der Student, der Polizist, der Automat) add -en."
        if pl == low + "en":
            return "A small group of der words add -en (der Mensch → die Menschen, der Herr → die Herren)."
        if pl == uml + "e" and uml != low:
            return "Many der words add -e, often with an umlaut on the last a/o/u (der Baum → die Bäume, der Zug → die Züge)."
        if pl == low + "e":
            return "Many der words add -e (der Tag → die Tage, der Brief → die Briefe)."
        if pl == uml + "er":
            return "A few der words take -er + umlaut, like das words (der Mann → die Männer)."
        return None
    if article == "das":
        if pl == uml + "er":
            return "Short das words often take -er, plus an umlaut when they can (das Haus → die Häuser, das Kind → die Kinder)."
        if pl == low + "e":
            return "das words also often add -e (das Jahr → die Jahre, das Spiel → die Spiele)."
        if low.endswith("e") and pl == low + "n":
            return "das words ending in -e add -n (das Auge → die Augen, das Ende → die Enden)."
    return None


def build_plural(conn, rng, col):
    nouns = [w for w in met_words(conn, "NOUN")
             if w["article"] and w["plural"] and w["plural"] not in ("-", "") and " " not in w["lemma"]]
    rounds = []
    for w in _take(nouns, PLURAL_ROUNDS + 6, rng, prefer=5):
        wrong = wrong_plurals(w["lemma"], w["plural"])
        rng.shuffle(wrong)
        if len(wrong) < 3:
            continue
        options = [w["plural"], *wrong[:3]]
        rng.shuffle(options)
        rounds.append({"prompt": f"{w['article']} {w['lemma']}", "gloss": gloss_of(w, col),
                       "answer": w["plural"], "options": options,
                       "rule": plural_rule(w["article"], w["lemma"], w["plural"])})
    return {"rounds": rounds[:PLURAL_ROUNDS]} if len(rounds) >= 4 else None


def wrong_partizip(p2: str) -> str:
    """The typical mix-ups: strong vs weak ending (gefahren ↔ gefahrt, gelüftet → gelüften) and
    ge- on -ieren verbs (probiert → geprobiert)."""
    if p2.endswith("iert") and not p2.startswith("ge"):
        return "ge" + p2
    if p2.endswith("en"):
        return p2[:-2] + "t"
    if p2.endswith("et"):
        return p2[:-2] + "en"
    if p2.endswith("t"):
        return p2[:-1] + "en"
    return p2 + "t"


def build_perfekt(conn, rng, col):
    verbs = [w for w in met_words(conn, "VERB")
             if w["aux"] in ("haben", "sein") and w["partizip2"] and w["lemma"] not in MODALS]
    sein = [w for w in verbs if w["aux"] == "sein" and w["lemma"] != "sein"]
    picks = _take(sein, 2, rng)                     # always some sein verbs, or 'hat' is a safe guess
    picks += [w for w in _take(verbs, 10, rng, prefer=3) if w not in picks][:6 - len(picks)]
    rng.shuffle(picks)
    rounds = []
    for w in picks:
        aux = "ist" if w["aux"] == "sein" else "hat"
        other = "hat" if aux == "ist" else "ist"
        bad = wrong_partizip(w["partizip2"])
        options = [f"{aux} {w['partizip2']}", f"{other} {w['partizip2']}", f"{aux} {bad}", f"{other} {bad}"]
        answer = options[0]
        rng.shuffle(options)
        rounds.append({"prompt": w["lemma"], "gloss": gloss_of(w, col), "answer": answer, "options": options,
                       "why": "Bewegung/Veränderung → sein" if aux == "ist" else "die meisten Verben → haben"})
    return {"rounds": rounds[:6]} if len(rounds) >= 4 else None


def build_cloze(conn, rng, col):
    from .session import warmup_text
    t = warmup_text(conn)
    if not t:
        return None
    row = row_to_dict(conn.execute("SELECT id, title, annotations, target_lemma_ids FROM text WHERE id = ?",
                                   (t["id"],)).fetchone())
    targets = set(row["target_lemma_ids"] or [])
    items, forms = [], {}
    for sent in _sentences(row["annotations"]):
        hits = [i for i, tok in enumerate(sent) if tok.get("id") in targets and tok["t"][:1].isalpha()]
        for i in hits:
            forms.setdefault(sent[i]["id"], set()).add(sent[i]["t"])
        if hits:
            k = rng.choice(hits)
            before = "".join(x["t"] + x.get("ws", "") for x in sent[:k]).lstrip()
            after = (sent[k].get("ws", "") + "".join(x["t"] + x.get("ws", "") for x in sent[k + 1:])).rstrip()
            before, after = tidy_quotes(before, after)
            items.append({"before": before, "after": after, "answer": sent[k]["t"], "lemma_id": sent[k]["id"]})
    if len({it["lemma_id"] for it in items}) < 4:
        return None
    rng.shuffle(items)
    chosen, used = [], set()
    for it in items:                       # one gap per word, max 5
        if it["lemma_id"] not in used:
            chosen.append(it)
            used.add(it["lemma_id"])
        if len(chosen) == 5:
            break
    all_forms = sorted({f for fs in forms.values() for f in fs})
    for it in chosen:
        others = [f for lid, fs in forms.items() if lid != it["lemma_id"] for f in fs]
        others = sorted(set(others))
        rng.shuffle(others)
        opts = [it["answer"], *others[:3]]
        rng.shuffle(opts)
        it["options"] = opts
        del it["lemma_id"]
    return {"text_id": row["id"], "text_title": row["title"], "items": chosen} if all_forms else None


BUILDERS = {"match": build_match, "gender": build_gender, "plural": build_plural,
            "perfekt": build_perfekt, "cloze": build_cloze}


def build(conn: sqlite3.Connection, kind: str, seed: int | None = None) -> dict | None:
    rng = random.Random(seed)
    if kind == "verben":
        from . import verben
        data = verben.build(conn, rng)
        return {"kind": kind, "title": FORMATS[kind], **data} if data else None
    data = BUILDERS[kind](conn, rng, gloss_column(conn))
    return {"kind": kind, "title": FORMATS[kind], **data} if data else None


def _today(conn: sqlite3.Connection) -> str:
    return conn.execute("SELECT date('now', 'localtime')").fetchone()[0]


FAVOURITES = ("match", "gender", "plural")     # the learner asked for more of these


def formats_for_day(conn: sqlite3.Connection, day: str | None = None) -> list[str]:
    """The day's formats: fixed once chosen; 2-3, never the same set as the previous session day,
    and always at least one favourite."""
    day = day or _today(conn)
    row = conn.execute("SELECT formats FROM practice_day WHERE day = ?", (day,)).fetchone()
    if row and all(k in FORMATS for k in json.loads(row[0])):
        return json.loads(row[0])
    prev_row = conn.execute("SELECT formats FROM practice_day WHERE day < ? ORDER BY day DESC LIMIT 1", (day,)).fetchone()
    prev = set(json.loads(prev_row[0])) if prev_row else set()
    minutes = conn.execute("SELECT session_minutes FROM settings WHERE id = 1").fetchone()[0]
    n = 3 if minutes >= 30 else 2
    eligible = [k for k in ORDER if build(conn, k, seed=0)]
    rng = random.Random(day)
    fav = set(FAVOURITES) & set(eligible)
    chosen = eligible[:n]
    for size in (n, 2):                                    # prefer the full number of games
        good = [set(c) for c in combinations(eligible, min(size, len(eligible)))
                if set(c) != prev and (set(c) & fav or not fav)]
        if good:
            fewest = min(len(c & prev) for c in good)       # as little overlap with yesterday as possible
            chosen = sorted(rng.choice([c for c in good if len(c & prev) == fewest]), key=ORDER.index)
            break
    conn.execute("INSERT OR REPLACE INTO practice_day (day, formats) VALUES (?, ?)", (day, json.dumps(chosen)))
    return chosen


def today(conn: sqlite3.Connection, seed: int | None = None) -> dict:
    kinds = formats_for_day(conn) + list(DAILY)
    games = [g for k in kinds if (g := build(conn, k, seed=seed))]
    return {"day": _today(conn), "formats": kinds, "games": games}


def log_result(conn: sqlite3.Connection, kind: str, correct: int, total: int) -> None:
    conn.execute("INSERT INTO practice_log (kind, correct, total) VALUES (?, ?, ?)", (kind, correct, total))
