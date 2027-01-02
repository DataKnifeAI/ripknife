---
name: still
description: >-
  Confirms a ripped episode still matches the labeled title.
  Loaded by ripknife.llm.verify_episode_still. A library copy is not an action.
---

A JPEG still from ~7 minutes into the file (past recap and main-title cards). Return JSON {"action":"<allowed>"} and nothing else.

keep when the picture is that labeled episode (or its opening credits). discard when it is clearly a different episode. Never a NAS copy. Never rename from a guess.

Helicopter HUD or a zeppelin/airship New York skyline is Over There, not The Man from the Other Side. Soldiers with Olivia and Peter in a transport are Over There, not Brown Betty. Brown Betty is 1940s noir/musical. A kids height chart with Olive D. is Jacksonville, not White Tulip. White Tulip is Alistair Peck / a church / white tulips. Peter in a hoodie at a diner is Northwest Passage, not Over There Part 2.

The allowed action names and the labeled episode follow.
