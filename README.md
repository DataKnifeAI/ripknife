# Ripknife

![Ripknife](docs/ripknife-hero.png)

Automation for backing up discs to a local library (Plex). **MakeMKV** decodes, rips, and muxes. **Cuehash** maps pressing → playlist → episode. **Ripknife** runs the pipeline.

Insert a disc. Ripknife looks up a Cuehash map. If none exists, it muxes hours, asks Cuehash to **build** the map from decoded stills, then copies named files. It does not invent episode titles.

```
disc in
  → Cuehash lookup (discs/<CONTENTHASH>.json)
      hit  → MakeMKV rip named titles → copy
      miss → MakeMKV mux hours → Cuehash build → copy → save map
```

TV becomes one file per episode. Multi-disc movies are joined; only the join is copied.

## Map (Cuehash)

Cuehash does **not** rip. It uses decoded stills (remux or a 7 min sample), JPEG hashes vs named library files, and optional vision **hints**. Unique hash or a human writes `item`. Vision does not publish the row. Encrypted STREAM cannot name episodes.

Repo: [DataKnifeAI/cuehash](https://github.com/DataKnifeAI/cuehash). Clone it (or set `RIPKNIFE_DISC_DB`) next to `ripknife-configs`.

## Install

```bash
curl -fsSL https://raw.githubusercontent.com/DataKnifeAI/ripknife/main/scripts/install.sh | sh
```

Installs to `~/.local/share/ripknife` and starts the watchers. Point it at your library folders. An OpenRouter key is optional (Cuehash vision hints only). MakeMKV must be on `PATH` or `~/.local/bin`.

## Developer

```bash
git clone https://github.com/DataKnifeAI/ripknife.git && cd ripknife && make dev
```

Logs in `logs/`. Stop with `make watch-stop`. Pipeline: [docs/](docs/agent.md). Agent rules: [AGENTS.md](AGENTS.md).

## License

Apache License 2.0. See [LICENSE](LICENSE).
