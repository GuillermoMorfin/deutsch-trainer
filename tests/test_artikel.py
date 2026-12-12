"""der/die/das game: categories, hints, learning after 3 right answers, best runs."""

from datetime import datetime, timedelta, timezone

import pytest

from app import artikel, ladder, srs
from app.db import connect
from app.seed import seed_all

T0 = datetime(2026, 12, 12, 9, 0, tzinfo=timezone.utc)


@pytest.fixture()
def conn(tmp_path):
    c = connect(tmp_path / "t.db")
    seed_all(c)
    return c


def lid(conn, lemma, article):
    return conn.execute("SELECT id FROM lemma WHERE lemma = ? AND article = ?", (lemma, article)).fetchone()[0]


def test_every_category_has_enough_common_nouns(conn):
    cats = artikel.overview(conn)
    assert len(cats) >= 12 and all(c["words"] >= 25 for c in cats)
    d = artikel.deck(conn, "kueche")
    assert all(w["article"] in ("der", "die", "das") and w["gloss"] for w in d["words"])
    assert set(d["rules"]) == {"der", "die", "das", "all"}                     # study screen before the game


def test_game_words_stay_out_of_lessons_and_everyday_checks(conn):
    row = conn.execute("SELECT lesson_id, deck FROM lemma WHERE lemma = 'Korkenzieher'").fetchone()
    assert tuple(row) == (None, None)


@pytest.mark.parametrize("lemma, article, plural, has", [
    ("Kühlschrank", "der", "Kühlschränke", "Compound"), ("Wohnung", "die", "Wohnungen", "-ung"),
    ("Brötchen", "das", "Brötchen", "-chen"), ("Tasse", "die", "Tassen", "-e are die"),
    ("Löwe", "der", "Löwen", "male people and animals"), ("Käse", "der", "-", "Exception"),
    ("Kellnerin", "die", "Kellnerinnen", "-in"), ("Museum", "das", "Museen", "-um"), ("Essen", "das", "-", "verb"),
])
def test_gender_hints(conn, lemma, article, plural, has):
    nouns, verbs = artikel._lexicon(conn)
    assert has in artikel.gender_rule(lemma, article, plural, nouns, verbs)


def test_no_false_hints(conn):
    nouns, verbs = artikel._lexicon(conn)
    assert artikel.gender_rule("Baum", "der", "Bäume", nouns, verbs) is None      # not the Latin -um
    assert artikel.gender_rule("Messer", "das", "Messer", nouns, verbs) is None    # nothing to say: just learn it


def test_three_right_answers_make_a_word_known_for_texts(conn):
    w = lid(conn, "Korkenzieher", "der")
    for k in range(2):
        assert not artikel.answer(conn, w, "der", at=T0)["learned_now"]
    assert artikel.answer(conn, w, "die", at=T0)["correct"] is False             # misses don't count down
    r = artikel.answer(conn, w, "der", at=T0)
    assert r["learned_now"] and r["correct_count"] == 3
    assert conn.execute("SELECT state FROM known_word WHERE lemma_id = ?", (w,)).fetchone()[0] == "known"
    assert srs.queue(conn, at=T0 + timedelta(days=20)) == []                       # back for review in a month
    assert [c["lemma_id"] for c in srs.queue(conn, at=T0 + timedelta(days=31))] == [w]
    from app.generator import known_word_list
    assert "der Korkenzieher" in known_word_list(conn)


def test_words_on_the_reading_ladder_are_left_to_the_ladder(conn):
    w = lid(conn, "Baum", "der")
    conn.execute("INSERT INTO known_word (lemma_id, state, ladder_step) VALUES (?, 'learning', 2)", (w,))
    for _ in range(3):
        artikel.answer(conn, w, "der", at=T0)
    assert ladder.step_of(conn, w) == 2


def test_unlearned_words_come_first(conn):
    w = lid(conn, "Gabel", "die")
    conn.execute("INSERT INTO article_stat (lemma_id, correct) VALUES (?, 5)", (w,))
    words = artikel.deck(conn, "kueche", seed=1)["words"]
    assert words[-1]["id"] == w


def test_best_run_per_category(conn):
    assert artikel.finish_run(conn, "tiere", 7) == {"best": 7, "record": True}
    assert artikel.finish_run(conn, "tiere", 4) == {"best": 7, "record": False}
    assert artikel.overview(conn)[[c["key"] for c in artikel.overview(conn)].index("tiere")]["best"] == 7


def test_artikel_api(client):
    cats = client.get("/api/artikel").json()["categories"]
    d = client.get(f"/api/artikel/{cats[0]['key']}").json()
    w = d["words"][0]
    r = client.post("/api/artikel/answer", json={"lemma_id": w["id"], "article": w["article"]}).json()
    assert r["correct"] and r["answer"] == w["article"]
    assert client.post("/api/artikel/answer", json={"lemma_id": w["id"], "article": "xyz"}).status_code == 422
    assert client.get("/api/artikel/nope").status_code == 404
    assert client.post("/api/artikel/run", json={"category": cats[0]["key"], "streak": 3}).json()["record"]
