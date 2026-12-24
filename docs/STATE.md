# Yuzu radio bot — state snapshot (2026-12-13)

Single-document handoff. If you are a new agent session, read this before touching
anything; it is the fastest path to correct context.

## Repo & branches

- Local repo: `E:/playground/hermes/projects/yuzu-radio` (renamed from `gemini/for_git` on 2026-12-13)
- Branch: **`main`** (local = GitHub = prod). `feature/ui-revamp` was merged in `25e0315`
  (design system + rendered cards) and can be deleted once you stop needing it.
- Pre-rebase lineage archived at `E:/playground/hermes/projects/revamp-orphan-backup.bundle`

## Deploy

```powershell
cd E:\playground\hermes\projects\yuzu-radio
.\scripts\deploy.ps1
```

Gate (225 checks) -> push `main` -> server branch `revamp-prod` -> `docker compose build`
-> `docker compose up -d` -> assert running image id == built tag.

Guards that must stay in the script:

1. refuses a dirty tree (`-AllowDirty` to override) — uncommitted work never deploys
2. verifies the server received the exact commit (`git ls-remote` vs HEAD)
3. builds and recreates in **two** steps (`up -d --build` plans with the pre-build image id
   and silently leaves the stale container running)
4. asserts the running container image id matches the freshly built tag

Rollback: `ssh rock@192.168.1.3 "cd /home/rock/Yuzu-radio && git checkout <prev-sha> && docker compose build && docker compose up -d"`.
Do **not** roll back with `git checkout main` on the server: `main@25a0940` is the
pre-revamp parachute, not the previous revamp commit.

## Live state (verified 2026-12-13)

- Prod: `rock@192.168.1.3`, `/home/rock/Yuzu-radio`, `revamp-prod @ 8895809`, container healthy
  (15 cogs, 26 commands; UI revamp live; restarts=0). `8895809` fixed `/list` play-by-name
  crashing on every station.
- 15 cogs, 26 slash commands
- Stations: 651 from PocketBase, curated to best-20 per country
- Health cache: 651 known / 612 alive / 39 dead (dead ones are skipped and never used as failover)
- `/yt` cache: `/mnt/hdd1/yuzu-ytcache` (1.8 TB HDD, 10 GiB cap) — LRU + 30-day expiry

## Where the code lives

| Path | Responsibility |
|---|---|
| `cogs/playback.py` | voice state machine, probe, watchdog, health loop, failover, `/play` autocomplete, now-playing embed |
| `cogs/controls.py` | `/volume` `/pause` `/resume` `/sleep` |
| `cogs/favorites.py` | `/fav` `/unfav` `/favs` (stdlib sqlite3 via to_thread) |
| `cogs/padoru.py` | `/padoru` — looping local mp3 (`local_loop=True`) |
| `cogs/youtube.py` + `core/ytcache.py` | `/yt` download-to-mp3, playlist prefetch, LRU cache |
| `cogs/utility.py` | `/list` browser + search modal, `/help`, `/ping` |
| `cogs/panel.py` | `/setup` — persistent, members-only-gated-nowhere control panel (`data/panels.json`) |
| `cogs/diagnostics.py` | `/stats` (owner only) |
| `cogs/ai_assistant.py` + `core/prefs.py` | AI with per-user taste memory |
| `core/station_health.py` | dead-link cache (`data/station_health.json`) |
| `core/votes.py` | 👍/👎 on the now-playing embed |
| `core/ui.py` | design system: palette, icon set, country flags, bars, embed primitives, tag normalisation |
| `core/cards.py` | Pillow-rendered PNG cards (now-playing artwork), returns None on any failure |

## Things that must not regress

- **`davey>=0.1.6,<0.2`** — davey 0.2.0 breaks DAVE: the session never becomes ready,
  frames go out unencrypted, Discord drops them. Symptom: bot "plays", total silence.
- **`yt-dlp[default]` + deno** in the image — YouTube needs both the runtime and the
  EJS challenge-solver scripts; without them extraction silently loses formats.
- **`config.BOT_OWNER_ID = 278205208797118464`** — owner mode is a literal, `bot.is_owner()` is a secondary OR.
- **`cogs/panel.py` persistent view** — `/setup` buttons only survive a redeploy because `setup()`
  calls `bot.add_view(cog.view)` and every button carries a stable `CUSTOM_IDS` value. Never rename
  a custom_id or move the view registration; both silently kill panels already posted in Discord.
- Server branches: `revamp-prod` = deploy target (checked out), `main` = rollback parachute.
- **`get_by_id()` returns `None` on a miss — never unpack it directly.** Use
  `Playback._resolve_station_input()` (id hit → fuzzy fallback) or check `if not hit:`.
  `8895809` fixed the one unguarded unpack; it had silently broken `/list`, `/favs` and
  AI play-by-name for every station since the Dec 13 autocomplete change.

## Visual language (branch `feature/ui-revamp`)

- **Every embed is built through `core/ui.py`** — palette names (`brand`, `live`,
  `paused`, `idle`, `info`, `warning`, `danger`, `gold`, `ai`, `pink`), `base_embed()`,
  `add_field()` (caps enforced), `notice()`, `error_embed()`, `bar()`, `page_bar()`,
  `health_bar()`, `country_badge()`, `chips()`. Default accent is yuzu amber `#FFB627`;
  `config.DEFAULT_EMBED_COLOR` still exists for legacy call sites.
- **Icons are emoji** (`ui.icon('play')`), never local images: they render on every
  client, cost no assets and survive a CDN outage. Discord cannot show SVG.
- **Flags come from the country label** (`ui.flag('The Republic Of Korea')` → 🇰🇷).
  Country labels are normalised (NFKD accent folding, leading "the", formal UNESCO
  names); unknown/International → 🌐. Add new countries to `_ISO` in `core/ui.py`.
- **Tags are canonicalised** (`ui.canonical_tag`): `60's`/`60s`/`60er` collapse,
  a bare `1980` becomes `1980s`. Use `ui.normalised_tags()`/`ui.chips()` so the card,
  description and Tags field never disagree.
- **Catalog text is escaped** before it reaches an embed: `ui.escape_md()` for text the
  caller prefixes (list rows, bold names), `ui.escape_block()` for text that starts a
  line (ICY metadata). `ui.clean_text()` collapses tabs (`87.8\tMix FM`).
- **PNG cards** (`core/cards.py`) are attached to the Now Playing message on send. They
  use DejaVu fonts (present in `python:3.11-slim`) and never draw emoji; every failure
  path returns `None` so the text embed is the fallback. On the edit path the card is
  re-attached only when the message has none (`attachments=[card]`, verified signature).
- **Download progress is an embed**, edited in place (throttled ~2 s), with a real bar.

## Open items

- `/setup` panel has **never been posted** in Discord (`data/panels.json` absent in the
  container). Someone with Manage Server must run `/setup` once in the channel.

- PocketBase `stations` currently allows **unauthenticated create + update** (delete is
  superuser-only). Should be closed to superuser-only; until then anyone can add rows.
- `yuzubot.lol` is parked at the registrar (Spaceship NS) — the site is not public.
- `/yt` googlevideo URLs are never persisted; a long pause may need a fresh `/yt`.
- `LOG_LEVEL` env is supported (default INFO); `[voice-diag]` logs a transport snapshot
  every 60 s while playing.

## Tests

```bash
python tests/test_stations.py         # 30
python tests/test_playback_state.py   # 16
python tests/test_ai_tool_loop.py     # 26
python tests/test_station_browser.py  # 29
python tests/test_player_extras.py    # 66
python tests/test_youtube.py          # 37
python tests/test_ytcache.py          # 28
python tests/test_panel.py            # 40
python tests/test_ui.py               # 85 (design system + card renderer)
```

357 total. Any failure blocks a deploy (the script gates on it).
