# bd-match/1

Shared Blu-ray **matching** records (not ripknife configs).

Lookup order: `RIPKNIFE_DISC_DB` / `<config>/discs/<HASH>.json` → TheDiscDB → `.mpls` sort → LLM.

```json
{
  "schema": "bd-match/1",
  "contentHash": "A1B2…",
  "format": "blu-ray",
  "media": { "type": "series", "title": "Fringe", "year": 2008, "tmdb": 20848, "season": 2, "disc": 2 },
  "titles": [
    {
      "sourceFile": "00074.mpls",
      "segmentMap": "1",
      "duration": "0:43:58",
      "size": 6592026624,
      "item": { "type": "episode", "title": "Grey Matters", "season": 2, "episode": 10 }
    }
  ],
  "extensions": {
    "ripknife": {
      "makemkvTitle": 4,
      "stillHashes": { "begin": "", "mid": "", "end": "" }
    }
  }
}
```

Core fields are TheDiscDB-shaped. `extensions` is optional. No video, no NAS paths.
Do not write episode numbers until a human labels the finished files.
