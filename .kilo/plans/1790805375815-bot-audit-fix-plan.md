# Bot Audit Fix Plan

Full-codebase audit fixes for the Discord radio bot, executed in 3 phases (each phase is independently deployable). All findings below were verified against the actual code.

## Locked decisions
- Scope: all 3 phases (bugs → UX → hygiene).
- Station ordering: **alphabetical** everywhere so `/play <number>` stays stable.
- `/list` redesign: buttons + station dropdown; **dropdown plays the station instantly**; slash = ephemeral, prefix = public; interactions locked to the invoker; 10 stations/page (embed field limit).
- `/help`: same button treatment (no dropdown, 5 pages as today).
- Gemini SDK migration (`google-generativeai` → `google-genai`): **out of scope** (works today); only the hard import dependency is removed in Phase 1.

---

## Phase 1 — Real bugs

### 1.1 Reminders: guild_configs settings wipe each other
`cogs/reminders.py:235` and `:245` — `INSERT OR REPLACE INTO guild_configs (guild_id, reminder_role_id) VALUES (?, ?)` deletes the whole row and reinserts with the other column NULL, so `set_role` clears the channel whitelist and vice versa.
- Fix: SQLite upsert in both admin commands:
  `INSERT INTO guild_configs (guild_id, reminder_role_id) VALUES (?, ?) ON CONFLICT(guild_id) DO UPDATE SET reminder_role_id = excluded.reminder_role_id` (analogous for `reminder_channel_id`).

### 1.2 Shutdown cleanup is dead code
`core/bot.py:147` — `on_close()` is not a discord.py event; it never runs. `run.py` calls `bot.close()`.
- Fix: rename to `async def close(self)` override on `RadioBot` that runs the existing cleanup (save_state, save_prefixes, close http_session) then `await super().close()`. Remove `on_close`.

### 1.3 Raw exception text leaked to users
`cogs/error_handler.py:41` (prefix) and `:56` (slash) post ```py {original}``` into chat.
- Fix: show details only when `await bot.is_owner(user)`; otherwise send a generic message. Keep full `logger.error(..., exc_info=...)` in all cases.

### 1.4 Playback reconnect stampede
`cogs/playback.py` — three paths (`on_voice_state_update:284`, `after_playback_handler:169`, `check_voice_state_after_reconnect:520`) schedule `reconnect_after_delay` concurrently and reset `retries`, allowing overlapping reconnects / unbounded retry loops.
- Fix: per-guild single-flight guard. Keep a non-persisted `state['reconnect_task']`; when scheduling, cancel any live task and replace it (newest intent wins). In `_play_internal`, bail out early if `voice_client.is_playing()` or a reconnect task for the guild is already mid-flight and the URL/channel is unchanged. Do not reset `retries` in `on_voice_state_update` (only on successful start, as today).

### 1.5 Stale VoiceClient object in guild state
`cogs/playback.py` — `state['vc']` stores a live `VoiceClient` that goes stale after reconnects (`ensure_voice_and_play:224,239`, `on_voice_state_update`, `load_state` in core/bot.py).
- Fix: delete the `'vc'` key everywhere; always resolve live via `guild.voice_client` (metadata_loop:332 does this today via the stale ref).

### 1.6 Now Playing embed does a REST fetch per metadata change
`cogs/playback.py:74` — `await self.bot.fetch_user(requester_id)` every ~30s/guild.
- Fix: build mention from cache/ID only: `self.bot.get_user(requester_id)` or simply `f"<@{requester_id}>"`. No API call.

### 1.7 Emoji converter blocks the event loop; unbounded download
`cogs/emoji_converter.py` — `_process_gif` (CPU-heavy Pillow) runs on the loop at line 135/158; download at :102 has no timeout/size cap.
- Fix: `await asyncio.to_thread(self._process_gif, original_bytes, optimize=...)`; add `aiohttp.ClientTimeout(total=30)` and reject `Content-Length` > 25 MB (and a capped read).

### 1.8 Hard dependency on google-generativeai + blocking listmodels
- `cogs/dev_tools.py:7` — top-level `import google.generativeai`; move into a `try/except` guard (`genai = None`) and no-op the command with a clear message if missing; wrap the sync `genai.list_models()` call in `asyncio.to_thread`.
- `cogs/ai_assistant.py:13` — move `from cogs.ai_backends.gemini import GeminiBackend` inside the `provider == 'gemini'` branch so deepseek/local installs work without the gemini lib.

### 1.9 AI mention detection misses nickname mentions
`cogs/ai_assistant.py:233` — `startswith(self.bot.user.mention)` only matches `<@id>`, not `<@!id>`.
- Fix: strip prefix via `re.match(rf"^<@!?{self.bot.user.id}>\s*", message.content)`.

### 1.10 search_radio tool reads fields StationManager never stores
`core/stations.py:63-68, 85-90` flatten country/tags into `desc`; `cogs/ai_assistant.py:141-156` reads `data['country']`/`data['tags']` (always empty).
- Fix: StationManager stores `country` and `tags` as separate keys (PocketBase + JSON loaders), keeping `desc` as-is. AI tool then works unchanged.

### 1.11 Reminders/Confessions DB-setup race
`cogs/reminders.py:29` — loop can tick before `setup_database()` finishes.
- Fix: store the create_task handle (`self._db_ready`) and `await` it in `before_check_reminders`. Same pattern in confessions cog for consistency (no current consumer race, but cheap).

### 1.12 `/play` URL validation
`cogs/playback.py:412` — `startswith(('http://', 'https'))` accepts `httpsfoo`.
- Fix: `('http://', 'https://')`.

---

## Phase 2 — UX

### 2.1 `/list` modernization (replaces reaction pagination)
`cogs/utility.py:157-209` rewritten:
- `discord.ui.View` (timeout 180s, on_timeout disables children): [◀️ Prev] [▶️ Next] + `discord.ui.Select` listing the current page's stations (label = name, description = country/tags).
- Select → defer → call Playback's `_play_command_logic` with the clicker's voice state (same behavior/permission parity as `/play <name>`); user not in VC → ephemeral error message. Reply with the play result (ephemeral followup).
- Buttons edit the embed in place via `interaction.response.edit_message`; author-only via `interaction_check` (others get ephemeral "not your browser" notice).
- Slash invocation: ephemeral (`ctx.defer(ephemeral=True)`); prefix: public message (Discord limitation).
- Footer shows `Page x/y • station n-m of N`. Help text updated (no more "react with arrows").
- Stations rendered from the alphabetically sorted list (2.3).

### 2.2 `/help` modernization
Same view pattern (Prev/Next buttons, author-locked, 180s auto-disable), replacing reactions at `cogs/utility.py:102-155`. Page content unchanged (5 pages), footer text updated.

### 2.3 Alphabetical station ordering
`core/stations.py` — after loading (PocketBase and JSON), rebuild `self.stations` as an ordered dict sorted by lowercase name. Numbers in `/list` and `fuzzy_find_station` index lookup are then stable across station additions.

### 2.4 Persistent confession Approval buttons
`cogs/confessions.py` — `ApprovalView` Accept/Deny become `discord.ui.DynamicItem` buttons with custom_id `confession_approve:{target_id}:{accept|deny}` registered via `add_dynamic_items` (pattern already proven by the confession reply buttons). Handler reuses `_handle_response` logic (finds the newest `pending_approval` confession for `target_id`). Keep the in-process 24h timeout edit for the live session; after restarts the buttons keep working instead of dying.

### 2.5 AI history hygiene
`cogs/ai_assistant.py` — cap `conversation_history` to the 50 most recently used channels (simple LRU eviction). Keep per-channel shared history (group assistant semantics).

---

## Phase 3 — Hygiene

### 3.1 Intents
`config.py:56` — replace `Intents.all()` with `Intents.default()` + `message_content = True` + `members = True` (drops `presences`). Both privileged intents must already be enabled in the Developer Portal (they are, since the bot runs with all() today).

### 3.2 Bare excepts
Replace bare `except: break/return/pass` in `cogs/utility.py` (list loop, help loop) — largely superseded by 2.1/2.2; sweep remaining occurrences in `playback.py:313-316` (reaction cleanup — acceptable to keep but log at debug), `core/bot.py:82-83` (footer fallback).

### 3.3 Infra files
- `docker-compose.yml`: remove obsolete `version: '3.8'` line.
- `.env.example`: align default `AI_PROVIDER` with `config.py` (gemini) and remove quotes from values for copy-paste safety.

### 3.4 `/now` cleanup (small)
`cogs/playback.py:474-507` — replace the `"reshown"` string sentinel with a small result object or tuple; no behavior change.

---

## Out of scope (noted, not planned)
- Migration from deprecated `google-generativeai` SDK to `google-genai`.
- Metadata fetching via a second HTTP connection per guild (doubles stream listener count) — accepted tradeoff; ICY-from-FFmpeg is a larger redesign.
- `/say` access restrictions (pings already suppressed).
- Multi-round tool-call loops for AI backends (single round works today).
- PocketBase pagination beyond 500 stations.

## Validation
- After each phase: `python -m py_compile` on all touched files; import smoke test (`import cogs.<name>`) where deps allow.
- DB check script (temp sqlite): upsert from 1.1 preserves sibling column; reminder reschedule math unchanged.
- Manual checklist in a test server: `/list` page turns + dropdown plays; `/help` pages; `/reminders_admin set_role` then `set_channel` both survive; `/play 3` still resolves after adding a station; `/convert` on a large GIF does not freeze the bot (ping stays responsive); confession Accept works after a bot restart.
- Deploy note: rebuild Docker image (`requirements.txt` already requires discord.py ≥ 2.4 for DynamicItem; nothing new needed).

## Risks
- Playback single-flight change touches the most stateful code path; test manual stop/start, forced disconnect, and stream-error recovery sequences specifically.
- Alphabetical ordering changes what `/play <n>` means once (one-time renumber) — announce to users if it matters.
- Ephemeral `/list` means only the invoker can browse via slash; prefix users unaffected.
