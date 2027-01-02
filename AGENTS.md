# Agent instructions

Rip Blu-ray and DVD from a slot drive into a media library.

Follow org defaults: https://github.com/DataKnifeAI/.github/blob/main/AGENTS.md
Shared skills: https://github.com/DataKnifeAI/agent-skills

Do not add vendor-only instruction files (`CLAUDE.md`, `.cursorrules`, Copilot
copies, Cursor `.mdc`).

## This repository

- **MakeMKV** decodes, rips, and muxes. **Cuehash** maps. **Ripknife** automates
  disc-in → Cuehash lookup or build → MakeMKV → copy for Plex.
- Do not map episodes in Ripknife (no recovery-map LLM). Ask Cuehash for
  `discs/<CONTENTHASH>.json`; if missing, call Cuehash to build from decoded
  stills vs library hashes. Optional vision is a Cuehash hint only.
- Do not commit `.env`, API keys, or live secrets.

## Fix scripts, do not hand-patch runtime

When map, rip, watchers, or other Ripknife scripts fail (wrong kind, false `ambiguous`, placeholder `nas.share`, bad title selection, etc.):

1. **Fix the tool code** (and tests) under `ripknife/`, `scripts/`, `tests/` when the failure is a script defect. An operational cause (full output filesystem, missing disc, drive busy) is resolved in place and does not require a code change.
2. Stop the watcher before removing any ready manifest. An idle watcher still claims a matching ready YAML while a disc is loaded, so waiting for idle does not prevent that claim. If a rip is running, wait until it finishes, then stop the watcher. Leave a `*.yaml.claimed-*` file and its `*.resume.json` alone while that rip still owns them.
3. Clear stale job state (bad ready manifest, abandoned claim, partial output) only after the watcher is stopped. If that cleanup removes output, edit the existing `*.resume.json` so `resume_from_slot` is the first slot whose files are still missing, and leave `reinsert_count`, `sector_retries_used`, and `last_reason` unchanged. Do not delete the sidecar. A missing sidecar, or `resume_from_slot` of 1, makes `rip_start_at_for_manifest` return nothing, so the runner uses `RIPKNIFE_START_AT` and can skip the missing slot. Set `force_resume_slot` to true on that sidecar so the retry starts at the first missing slot, including slot 1. If the removed ready file is the copy a registry entry promotes (`staging/ready/<id>.yaml` from that entry's manifest), correct or remove the entry before retrying. With no failed manifest left for the disc, the next insert copies that source back into `staging/ready/` and skips mapping.
4. Sync the live install so a code fix is picked up, restart it, and **retry the automated path**. Do not start an older install that ignores `force_resume_slot` while a sidecar still has that flag. Finish those jobs on this version. An older runner already honors `resume_from_slot` when it is above 1, so do not set `RIPKNIFE_START_AT` for that. A slot of 1 on that older runner is one job started at slot 1; do not leave `RIPKNIFE_START_AT` set for any other job.

Do **not** hand-write or hand-edit `staging/ready/*.yaml`, force NAS paths, or otherwise bypass the agent just to get one disc through — unless the user explicitly asks for a one-off operator patch. Manual YAML is for true unblock-after-tools-exhausted cases the user requests, not the default recovery.

## Commit tool changes

When you update Ripknife (code under `ripknife/`, `scripts/`, `tests/`, `Makefile`, `configs/`, `skills/`, or other tracked repo files), **commit to git as part of the workflow**. Do not leave substantial tool changes uncommitted unless the user explicitly says not to commit.

Before committing:

1. Run git from the repository root (the checkout that contains `ripknife/`).
2. Stage only repo/tool files — never runtime artifacts or secrets.
3. Use caveman-commit / Conventional Commits: `<type>(<scope>): <imperative summary>`, ≤50 chars when possible.

## Never commit

- `.venv/`, `output/`, `logs/`, ripped `*.mkv`, `.tmp/`
- Staging workflow artifacts under `staging/` (pending/ready/done/failed job files)
- Secrets: `.env`, `.env.*`, `*credentials*`, API keys
- The personal library checkout (`ripknife-configs` or `RIPKNIFE_CONFIG_DIR`)
- Generated per-disc manifests (`staging/`, and anything under `configs/` except `examples/`, `defaults.yaml`, `youtube.yaml`, `registry.yaml`)

## Working storage vs library

- The checkout is working storage: `output/`, `staging/`, `.tmp/` (`TMPDIR`)
- The library share is separate. Roots come from `site.env` in the personal config dir or from `RIPKNIFE_ANIME_NAS`, `RIPKNIFE_SHOWS_NAS`, and `RIPKNIFE_MOVIES_NAS`
- systemd file logs: `/var/log/ripknife`; ad-hoc `make watch-all`: repo `logs/`

## Config split

- Tool repo `configs/` holds examples and `defaults.yaml` only
- Generated manifests are gitignored here. The rip reads `staging/ready`
- When a manifest is generated, archive a copy in the sibling `ripknife-configs` checkout (`generated/`) for reference. Do not push that repo from the watcher
- Personal manifests, `youtube.yaml`, `registry.yaml`, and `site.env` live in `RIPKNIFE_CONFIG_DIR`, or in a sibling directory named `ripknife-configs` when that checkout exists
- One manifest per disc

## Multi-disc movies

- One manifest per disc; output name: `Title (Year) - Disc N.mkv`
- When stitching parts: set `post.copy_to_nas: false` on each disc manifest
- Rip discs independently; stitch runs post-rip via `ripknife/stitch.py` (rip-watcher hook)
- Copy **only the stitched file** to the library after join — not per-disc masters
- Non-theatrical cuts: set `output.edition` → Plex `{edition-…}` on masters and the stitched file

## Library mapping

- **Any cartoon or animation** (Western cartoon, Japanese anime, CG series, animated feature) → `Anime/`
- Animated **series**: `nas.share: /path/to/library/Anime/<Show>` (never Shows)
- Animated **movies**: `nas.movies: true` and `nas.share: /path/to/library/Anime/Movies` (Plex Movies-type library; a TV-type Anime library ignores root MKVs)
- **Live-action TV** only → `/path/to/library/Shows/<Show>`
- **Live-action movies** → `/path/to/library/Movies/`
- Do not move already-copied series; this is future mapping/rip output only

## Drives

- Slot-loading drives: `eject -t` fails. Do not tell the operator to close a tray.
- `eject -x` sets spindle speed. It does not close the slot. `eject -x 0` restores speed.
- Do not copy a bad or gapped file to the library.
