"""Verben in allen Zeitformen: the tutor's verb table (seed/verben.txt), a few verbs a day in the daily practice.

Study first (Präsens · Präteritum · Perfekt side by side), then one Präteritum and one Perfekt question per verb.
Distractors are the learner's typical mistakes, built in code (no tokens): a strong verb made weak (gehte), the
present form, the Partizip stem (gang), -te/-ete mix-ups, the wrong auxiliary and the wrong Partizip ending.
A verb is learned after LEARN_AT right answers; it then counts as known for texts (like the der/die/das game).
"""
from __future__ import annotations

from datetime import datetime, timezone
import random
import sqlite3

from .practice import wrong_partizip

LEARN_AT = 4          # = both forms right on two days
PER_DAY = 6           # verbs per day: new ones in the tutor's order + 1 learned one to review
PARTICLES = ("ab", "an", "auf", "aus", "ein", "mit", "um", "vor", "zu", "fern", "kennen", "spazieren")
SEIN_WHY = "Perfekt mit sein: Bewegung oder Veränderung (auch sein, bleiben, werden, passieren)."
HABEN_WHY = "Perfekt mit haben: die meisten Verben."


def _split(form: str) -> tuple[str, str, str]:
    """'es passierte' → ('es ', 'passierte', ''), 'stand auf' → ('', 'stand', ' auf')."""
    words = form.split()
    pre = ""
    if words[0] == "es":
        pre, words = "es ", words[1:]
    return pre, words[0], (" " + " ".join(words[1:])) if words[1:] else ""


ALSO_RIGHT = {"hängen": {"hängte"}}      # transitive hängen is weak: never offer a correct form as 'wrong'


def _stem(v: dict) -> str:
    pre, core, _ = _split(v["praesens"])
    if pre:                                              # 'es passiert' → passier
        return core[:-1] if core.endswith("t") else core
    return core[:-1] if core.endswith("e") else core


def _e(stem: str) -> bool:
    return stem[-1:] in ("d", "t") or stem.endswith(("chn", "ckn", "gn", "ffn", "tm"))


def _weak(stem: str) -> str:
    return stem + ("ete" if _e(stem) else "te")


def kind_of(v: dict) -> str:
    """'weak' (Stamm + -te), 'mixed' (new stem + -te: brachte, dachte) or 'strong' (new stem: ging)."""
    core = _split(v["praeteritum"])[1]
    inf = v["infinitive"].removeprefix("sich ").split(" ")[0]
    inf_stem = inf[:-2] if inf.endswith("en") else inf[:-1]       # sammeln → sammel
    if core in (_weak(_stem(v)), _stem(v) + "te", inf_stem + "te"):
        return "weak"
    return "mixed" if core.endswith("te") else "strong"


def praet_why(v: dict) -> str:
    return {"weak": "Regelmäßig: Stamm + -te.",
            "mixed": "Gemischt: neuer Stamm + -te. Auswendig lernen.",
            "strong": "Unregelmäßig: neuer Stamm, kein -te. Auswendig lernen."}[kind_of(v)]


def praet_options(v: dict, rng: random.Random) -> list[str]:
    pre, core, tail = _split(v["praeteritum"])
    p_pre, p_core, _ = _split(v["praesens"])
    stem = _stem(v)
    part = v["perfekt"].split()[-1]
    last = tail.split()[-1] if tail else ""
    if last in PARTICLES and part.startswith(last):      # aufgestanden → gestanden
        part = part[len(last):]
    pstem = part[2:] if part.startswith("ge") else part
    pstem = pstem[:-2] if pstem.endswith("en") else pstem[:-1] if pstem.endswith("t") else pstem
    if kind_of(v) == "weak":
        toggled = core[:-3] + "te" if core.endswith("ete") else core[:-2] + "ete"
        cands = [toggled, p_core, stem + ("et" if _e(stem) else "t"), core + "e"]
        if p_pre:                                        # es passierte: passiert is the present
            cands = [toggled, p_core]
    else:
        cands = [_weak(stem), p_core, pstem, core + "te", _weak(core[:-1] if core.endswith("e") else core)]
    wrong = []
    for c in cands:
        if c and c != core and c not in wrong and c not in ALSO_RIGHT.get(v["infinitive"], ()):
            wrong.append(c)
    opts = [pre + x + tail for x in [core, *wrong[:3]]]
    rng.shuffle(opts)
    return opts


def perfekt_options(v: dict, rng: random.Random) -> list[str]:
    words = v["perfekt"].split()
    pre = ""
    if words[0] == "es":
        pre, words = "es ", words[1:]
    aux, mid, p2 = words[0], words[1:-1], words[-1]
    swap = {"habe": "bin", "bin": "habe", "hat": "ist", "ist": "hat"}[aux]
    bad = wrong_partizip(p2)
    build = lambda a, p: pre + " ".join([a, *mid, p])
    opts = list(dict.fromkeys([build(aux, p2), build(swap, p2), build(aux, bad), build(swap, bad)]))
    rng.shuffle(opts)
    return opts


def _rows(conn: sqlite3.Connection, where: str = "", order: str = "ord") -> list[dict]:
    return [dict(r) for r in conn.execute(f"SELECT * FROM verb_form {where} ORDER BY {order}")]


def pick(conn: sqlite3.Connection, n: int = PER_DAY) -> list[dict]:
    """New verbs in the tutor's order (started ones first), plus the learned verb not seen for longest."""
    learning = _rows(conn, f"WHERE correct < {LEARN_AT}", "(correct = 0 AND wrong = 0), ord")
    review = _rows(conn, f"WHERE correct >= {LEARN_AT}", "last_ts, ord")[:1]
    chosen = learning[:n - len(review)] + review
    return chosen if len(chosen) >= 3 else (chosen + review)[:n]


def build(conn: sqlite3.Connection, rng: random.Random, col: str | None = None) -> dict | None:
    verbs = pick(conn)
    if len(verbs) < 3:
        return None
    rounds = []
    for v in verbs:
        person = "es" if v["praesens"].startswith("es ") else "ich"
        base = {"infinitive": v["infinitive"], "gloss": v["gloss_en"], "person": person,
                "forms": [v["praesens"], v["praeteritum"], v["perfekt"]]}
        rounds.append({**base, "tense": "Präteritum", "answer": v["praeteritum"],
                       "options": praet_options(v, rng), "why": praet_why(v)})
        aux = v["perfekt"].split()[1 if person == "es" else 0]
        rounds.append({**base, "tense": "Perfekt", "answer": v["perfekt"], "options": perfekt_options(v, rng),
                       "why": SEIN_WHY if aux in ("bin", "ist") else HABEN_WHY})
    rng.shuffle(rounds)
    study = [{"infinitive": v["infinitive"], "gloss": v["gloss_en"], "praesens": v["praesens"],
              "praeteritum": v["praeteritum"], "perfekt": v["perfekt"], "kind": kind_of(v),
              "correct": min(v["correct"], LEARN_AT), "review": v["correct"] >= LEARN_AT} for v in verbs]
    total = conn.execute("SELECT COUNT(*), SUM(correct >= ?) FROM verb_form", (LEARN_AT,)).fetchone()
    return {"rounds": rounds, "verbs": study, "learn_at": LEARN_AT,
            "total": total[0], "learned": total[1] or 0}


def answer(conn: sqlite3.Connection, infinitive: str, correct: bool) -> dict:
    row = conn.execute("SELECT lemma_id, correct FROM verb_form WHERE infinitive = ?", (infinitive,)).fetchone()
    if row is None:
        raise KeyError(infinitive)
    now = datetime.now(timezone.utc)
    conn.execute(f"""UPDATE verb_form SET {'correct = correct + 1' if correct else 'wrong = wrong + 1'},
                     last_ts = ? WHERE infinitive = ?""", (now.strftime("%Y-%m-%d %H:%M:%S"), infinitive))
    count = row[1] + (1 if correct else 0)
    learned_now = bool(correct and count == LEARN_AT)
    if learned_now:
        from .artikel import _mark_known
        _mark_known(conn, row[0], now)
    return {"correct_count": count, "learned_now": learned_now}
