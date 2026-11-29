"""Variety for generated texts, picked in code (no extra Claude call, no extra tokens).

Each reading or listening text gets a *scene*: a text type, a setting and a side character. Scenes
used by recent texts are excluded, so consecutive texts never share a setting or a text type. The
lesson theme still decides what the text is about; the scene decides where, how and with whom.
The learner complained that texts kept circling the same objects (a tree, keys, a blanket fort),
so the prompt also lists recent titles as things NOT to reuse.
"""

from __future__ import annotations

import json
import random
import sqlite3

READ_FORMATS = [
    "a story told by the narrator (ich), with some dialogue",
    "an e-mail from the narrator to a friend, with a reply",
    "a diary entry of the narrator over two or three days",
    "a story about Marco, told in the third person",
    "a chat between friends in a group (short messages, \"Name: text\" per line)",
    "a forum post asking for advice, with two answers from other users",
    "a short interview for the ESMT student newsletter",
    "a blog post with tips, based on a personal experience",
    "a story told by a side character (ich = that character, not the learner)",
]

LISTEN_FORMATS = [
    "a phone call between two people",
    "a voicemail, then the call back",
    "a conversation in a shop, café or market between a customer and a seller",
    "a short local radio report with a short interview",
    "an announcement (train station, gym, university) and two people talking about it",
    "a podcast where a host interviews a guest about their life",
    "three friends planning something together (three speakers)",
    "a guided tour: a guide talks, a visitor asks questions",
    "voice messages sent back and forth in a chat",
    "a conversation at a doctor's, a physio or a Bürgeramt appointment",
]

SETTINGS = [
    "the Wochenmarkt at Kollwitzplatz on a Saturday morning",
    "a bike repair shop in Kreuzberg",
    "a running group meeting in Volkspark Friedrichshain",
    "a regional train to Potsdam or Leipzig",
    "the university library during exam week",
    "the flea market at Mauerpark on Sunday",
    "a Weihnachtsmarkt in December",
    "a physiotherapist after a small running injury",
    "a dinner party in Marco's WG in Prenzlauer Berg",
    "a rainy Sunday at home with a visitor",
    "a Spätkauf late in the evening",
    "the Berlin Marathon expo",
    "a Spanish cooking evening for German friends",
    "a group project at ESMT with a deadline",
    "a visit to a friend's grandparents in Brandenburg",
    "the Museumsinsel on a free-entry day",
    "a lake (Schlachtensee or Wannsee) in summer",
    "the Tempelhofer Feld on a windy afternoon",
    "a café where the learner meets a language tandem partner",
    "a birthday party at a neighbour's",
    "a bike tour along the Spree to the Oberbaumbrücke",
    "a second-hand bookshop",
    "a video call with a friend who lives abroad and wants to visit Berlin",
    "the Bürgeramt or another office appointment",
    "a football evening: watching a match in a bar",
    "a lost-and-found office or a lost bag",
    "a kitchen and a shared fridge in a WG",
    "a cinema evening and the discussion afterwards",
    "a gym or a climbing hall",
    "an old photo album or a box from the cellar at a friend's parents' home",
]

CHARACTERS = [
    "Lena, a classmate at ESMT from Hamburg",
    "Jonas, a member of the running group, a nurse who works nights",
    "Aylin, Marco's sister, a teacher in Neukölln",
    "Frau Schulz, the older neighbour who has lived in the building for 40 years",
    "Herr Becker, who owns the bike shop",
    "Sofia, a language-tandem partner from Valencia who learns German too",
    "Tom, a running coach from the club",
    "Oma Hilde, Lena's grandmother in Brandenburg",
    "Kemal, who runs the Spätkauf around the corner",
    "Julia, a German student who wants to learn Spanish",
    "Paul, a new flatmate in Marco's WG",
    "Mia, a colleague from a group project, always late",
]

RECENT = 6          # scenes of the last N texts are not reused


def recent_scenes(conn: sqlite3.Connection, n: int = RECENT) -> list[dict]:
    out = []
    for (rep,) in conn.execute("SELECT report_json FROM text ORDER BY id DESC LIMIT ?", (n,)):
        try:
            scene = json.loads(rep or "{}").get("scene")
        except json.JSONDecodeError:
            scene = None
        if scene:
            out.append(scene)
    return out


def _fresh(pool: list[str], used: set[str], rng: random.Random) -> str:
    options = [p for p in pool if p not in used] or pool
    return rng.choice(options)


def pick_scene(conn: sqlite3.Connection, kind: str = "read", seed: int | None = None) -> dict:
    rng = random.Random(seed)
    recent = recent_scenes(conn)
    used = {v for s in recent for v in s.values() if isinstance(v, str)}
    formats = LISTEN_FORMATS if kind == "listen" else READ_FORMATS
    return {"format": _fresh(formats, used, rng), "setting": _fresh(SETTINGS, used, rng),
            "character": _fresh(CHARACTERS, used, rng)}


def recent_titles(conn: sqlite3.Connection, n: int = 8) -> list[str]:
    return [r[0] for r in conn.execute("SELECT title FROM text ORDER BY id DESC LIMIT ?", (n,))]
