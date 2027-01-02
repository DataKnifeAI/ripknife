# Ripknife

![Ripknife](docs/ripknife-hero.png)

Automation for backing up discs to a local library (Plex). **MakeMKV** decodes, rips, and muxes. **Cuehash** maps pressing → playlist → episode. **Ripknife** runs the pipeline.

Insert a disc. Ripknife looks up a Cuehash map. If none exists, it muxes hours, asks Cuehash to **build** the map from decoded stills, then copies named files. It does not invent episode titles.

```
disc in
  → Cuehash lookup (discs/<CONTENTHASH>.json)
      hit  → MakeMKV rip named titles (skip-if-exists) → copy
      miss → 7 min samples + library stills → save map → remux holes only
```

TV becomes one file per episode. Multi-disc movies are joined; only the join is copied.

## Map (Cuehash)

Cuehash does **not** rip. It uses decoded stills (remux or a 7 min sample), JPEG hashes vs named library files, and optional vision **hints**. Unique hash or a human writes `item`. Vision does not publish the row. Encrypted STREAM cannot name episodes.

Repo: [DataKnifeAI/cuehash](https://github.com/DataKnifeAI/cuehash). Clone it (or set `RIPKNIFE_DISC_DB`) next to `ripknife-configs`.

## Install

```bash
curl -fsSL https://raw.githubusercontent.com/DataKnifeAI/ripknife/main/scripts/install.sh | sh
```

Installs to `~/.local/share/ripknife` and starts the watchers. Point it at your library folders.

## Requirements

The installer is only Ripknife. The pipeline also needs:

| | Why |
|---|---|
| **MakeMKV** (`makemkvcon` on `PATH` or `~/.local/bin`) | Decode, rip, mux |
| **ffmpeg** / **ffprobe** | Stills, duration, verify, splits |
| **mkvpropedit** (MKVToolNix) | Episode title in the remux so Plex matches |
| **[Cuehash](https://github.com/DataKnifeAI/cuehash)** checkout | Maps (`RIPKNIFE_DISC_DB` or sibling `cuehash/`) |
| Optical drive | Tray disc |
| UDF mount (`BDMV/STREAM`) | ContentHash (lookup without a remux) |
| Python 3.10+ | Ripknife |

Optional: OpenRouter key for Cuehash vision **hints** only. `yt-dlp` for the YouTube path. `ddrescue` for damaged-disc recovery.

**Keys:** MakeMKV needs `app_Key` in `~/.MakeMKV/settings.conf` (beta key or a purchased license). Ripknife and Cuehash do not. OpenRouter is optional and is not a disc license.

## Developer

```bash
git clone https://github.com/DataKnifeAI/ripknife.git && cd ripknife && make dev
```

Logs in `logs/` (or `/var/log/ripknife`): `pipeline.log`, `map.log`, **`cuehash.log`**. Cuehash lookup/samples also show as `=== STAGE [insert] CUEHASH ===` on `pipeline.log`. Stop with `make watch-stop`. Pipeline: [docs/](docs/agent.md). Agent rules: [AGENTS.md](AGENTS.md).

## License

Apache License 2.0. See [LICENSE](LICENSE).
