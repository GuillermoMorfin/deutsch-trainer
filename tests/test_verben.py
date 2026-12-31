import random

import pytest

from app import practice, verben
from app.db import connect
from app.seed import SEED_DIR, seed_all


@pytest.fixture()
def conn(tmp_path):
    c = connect(tmp_path / "t.db")
    seed_all(c)
    return c


def test_seed_has_the_tutor_list_and_reseeding_keeps_stats(conn):
    n = conn.execute("SELECT COUNT(*) FROM verb_form").fetchone()[0]
    assert n == 190
    conn.execute("UPDATE verb_form SET correct = 2 WHERE infinitive = 'gehen'")
    seed_all(conn)
    assert conn.execute("SELECT correct FROM verb_form WHERE infinitive = 'gehen'").fetchone()[0] == 2
    assert conn.execute("SELECT COUNT(*) FROM verb_form WHERE infinitive IN ('fühlen', 'sich fühlen')").fetchone()[0] == 2


def test_every_verb_has_unique_plausible_options(conn):
    rng = random.Random(0)
    for v in verben._rows(conn):
        for opts, ans in ((verben.praet_options(v, rng), v["praeteritum"]),
                          (verben.perfekt_options(v, rng), v["perfekt"])):
            assert ans in opts and len(opts) == len(set(opts)) >= 3, v["infinitive"]


def test_typical_mistakes_are_the_distractors(conn):
    rows = {v["infinitive"]: v for v in verben._rows(conn)}
    rng = random.Random(0)
    assert {"gehte", "gang", "gehe"} <= set(verben.praet_options(rows["gehen"], rng))
    assert "arbeitte" in verben.praet_options(rows["arbeiten"], rng)
    assert "habe gegangen" in verben.perfekt_options(rows["gehen"], rng)
    assert "hängte" not in verben.praet_options(rows["hängen"], rng)      # also correct (transitive)
    assert verben.kind_of(rows["bringen"]) == "mixed" and verben.kind_of(rows["sammeln"]) == "weak"


def test_daily_practice_always_has_verbs_in_tutor_order(conn):
    games = practice.today(conn, seed=1)["games"]
    g = next(x for x in games if x["kind"] == "verben")
    assert [v["infinitive"] for v in g["verbs"]] == ["sein", "haben", "werden", "machen", "tun", "gehen"]
    assert len(g["rounds"]) == 12 and {r["tense"] for r in g["rounds"]} == {"Präteritum", "Perfekt"}


def test_learned_after_four_right_answers_then_reviewed(conn):
    for _ in range(verben.LEARN_AT - 1):
        assert not verben.answer(conn, "sein", True)["learned_now"]
    assert verben.answer(conn, "sein", True)["learned_now"]
    picked = [v["infinitive"] for v in verben.pick(conn)]
    assert picked[-1] == "sein" and picked[0] == "haben"


def test_answer_route(tmp_path, monkeypatch):
    monkeypatch.setenv("TRAINER_DB", str(tmp_path / "api.db"))
    from fastapi.testclient import TestClient
    from app.main import app
    with TestClient(app) as client:
        assert client.post("/api/verben/answer", json={"infinitive": "gehen", "correct": True}).json()["correct_count"] == 1
        assert client.post("/api/verben/answer", json={"infinitive": "nix", "correct": True}).status_code == 404
