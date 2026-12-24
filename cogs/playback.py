# ./discord-radio-bot-modular/cogs/playback.py

import discord
from discord.ext import commands, tasks
import asyncio
import concurrent.futures
import functools
import logging
import os
import re
import datetime
import time
from typing import Dict, Any, Optional
import aiohttp

# Import configuration and the main bot class type hint
import config
from core.bot import RadioBot # Used for type hinting self.bot
from core.station_health import StationHealth, probe_url
from core.prefs import record_play
from core import votes as station_votes
from core import ui, cards

logger = logging.getLogger('discord_bot.cogs.playback')

# --- Local constants (config.py is frozen for this phase; new values defined here) ---
STREAM_PROBE_TIMEOUT = 6        # Seconds for the pre-flight stream health check (I6)
STREAM_PROBE_READ_BYTES = 2048  # Bytes sampled from the stream during the probe (I6)
PLAY_VERIFY_GRACE = 2.75        # Grace after voice_client.play() before verifying is_playing() (I4)
WATCHDOG_INTERVAL = 10          # Seconds between silent-stream checks (I8)
WATCHDOG_SILENT_THRESHOLD = 15  # Seconds with no audio before watchdog recovery (I8)
VOICE_CONNECT_TIMEOUT = 30.0    # Voice channel connect timeout (I10)

# --- Health scanning + failover ---
HEALTH_SCAN_INTERVAL = 240      # Seconds between background health scan passes
HEALTH_SCAN_BATCH = 25          # Stations probed per pass (full sweep ~1h at 640 stations)
HEALTH_PROBE_CONCURRENCY = 6    # Parallel probes per pass
FAILOVER_ATTEMPTS = 3           # Catalog alternatives tried after a station fails to start
DEFAULT_VOLUME = 1.0            # 100%

# Local audio files (e.g. /padoru) play from the container filesystem, not HTTP.
ASSETS_DIR = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), 'assets')


def build_local_audio_source(path: str, ffmpeg_factory=None, loop: bool = True):
    """FFmpeg source for a local file. `loop=False` plays it once (/yt tracks).

    discord.py assembles argv as [before_options..., '-i', source, options...].
    `-stream_loop` is an INPUT option, so it MUST sit in before_options; putting it
    in options (after -i) makes ffmpeg reject it and exit immediately, which
    surfaces as "/padoru: didn't start in time" with ~0 bytes of audio.
    """
    factory = ffmpeg_factory or discord.FFmpegPCMAudio
    if loop:
        return factory(path, before_options='-stream_loop -1', options='-vn -loglevel warning')
    return factory(path, options='-vn -loglevel warning')

class _CountedSource(discord.AudioSource):
    """Pass-through wrapper that counts what discord.py's player actually pulls.

    Distinguishes "we produced audio" from "the voice layer consumed it", which is
    the difference between a broken source and a broken voice transport.
    """

    def __init__(self, source):
        self._source = source
        self.bytes_read = 0
        self.reads = 0

    def read(self):
        data = self._source.read()
        if data:
            self.bytes_read += len(data)
            self.reads += 1
        return data

    def is_opus(self):
        try:
            return self._source.is_opus()
        except Exception:
            return False

    def cleanup(self):
        try:
            self._source.cleanup()
        except Exception:
            pass


class Playback(commands.Cog):
    """Handles voice connection, radio playback, related commands and tasks."""

    def __init__(self, bot: RadioBot):
        self.bot = bot
        self.health = StationHealth()
        self.metadata_loop.start()
        self.watchdog_loop.start()
        self.health_loop.start()
        logger.info(f"Playback Cog initialized (health cache: {self.health.stats()}).")

    def cog_unload(self):
        self.metadata_loop.cancel()
        self.watchdog_loop.cancel()
        self.health_loop.cancel()
        logger.info("Playback Cog unloaded, metadata, watchdog and health loops cancelled.")

    # --- Helper Methods ---
    async def cleanup_now_playing_message(self, guild_id: int):
        """Safely deletes the existing 'Now Playing' message."""
        state = self.bot.guild_states.get(guild_id)
        if not state: return

        message_id = state.get('now_playing_message_id')
        channel_id = state.get('text_channel_id')
        state['now_playing_message_id'] = None # Clear ID immediately

        if message_id and channel_id:
            try:
                guild = self.bot.get_guild(guild_id)
                if not guild: return
                channel = guild.get_channel(channel_id)
                if not channel or not isinstance(channel, discord.TextChannel): return
                message = await channel.fetch_message(message_id)
                await message.delete()
                logger.info(f"[{guild_id}] Deleted Now Playing message {message_id}.")
            except discord.NotFound: logger.debug(f"[{guild_id}] Now Playing message {message_id} not found.")
            except discord.Forbidden: logger.warning(f"[{guild_id}] No permission to delete message {message_id}.")
            except Exception as e: logger.error(f"[{guild_id}] Error deleting message {message_id}: {e}", exc_info=True)

    async def _refresh_panel(self, guild_id: int):
        """Keeps the shared /setup panel in sync; a panel fault never affects audio."""
        panel = self.bot.get_cog('Panel')
        if panel is None:
            return
        try:
            await panel.refresh(guild_id)
        except Exception as e:
            logger.warning(f"[{guild_id}] Panel refresh failed: {e}")

    def _now_playing_artwork(self, guild_id: int, state: dict):
        """Builds the now-playing embed plus its rendered card (card may be None)."""
        stream_name = state.get('stream_name', 'Unknown Stream')
        requester_id = state.get('requester_id')
        requester_mention = f"<@{requester_id}>" if requester_id else "Nobody in particular"
        metadata = state.get('current_metadata')
        station = self.bot.station_manager.get_station(stream_name) or {}
        is_local = bool(state.get('local_file'))

        meta = ui.station_meta(station)
        if is_local:
            meta = f"{ui.icon('repeat')} local file · looping"

        display_name = ui.escape_md(ui.truncate(ui.clean_text(stream_name), 200))
        embed = ui.base_embed(
            title=f"{ui.icon('headphones')} Now Playing",
            description=(f"**{display_name}**" + (f"\n{meta}" if meta else "")),
            colour_name='live',
            thumbnail=station.get('image_url'),
            footer=f"{getattr(self.bot.user, 'name', 'Yuzu')} Radio · /help · react {config.STOP_REACTION} to stop")

        since = state.get('playing_since')
        uptime = ui.uptime_since(since)
        volume_pct = int(round(float(state.get('volume', DEFAULT_VOLUME)) * 100))

        ui.add_field(embed, f"{ui.icon('signal')} Signal", "🟢 **LIVE**", inline=True)
        ui.add_field(embed, f"{ui.icon('clock')} Uptime", f"**{uptime}**", inline=True)
        ui.add_field(embed, f"{ui.icon('volume')} Volume",
                     f"**{volume_pct}%** {ui.bar(volume_pct, 6)}", inline=True)

        score = 0 if is_local else station_votes.score(stream_name)
        vote_value = "—" if is_local else (f"{ui.icon('fire')} **{score:+d}**" if score else "no votes yet")
        ui.add_field(embed, f"{ui.icon('fire')} Community", vote_value, inline=True)

        if metadata:
            ui.add_field(embed, f"{ui.icon('disc')} Current Track",
                         ui.truncate(ui.escape_block(metadata), 400), inline=False)

        country = (station.get('country') or '').strip()
        ui.add_field(embed, f"{ui.icon('mic')} Requested by", requester_mention, inline=True)
        if station.get('tags'):
            ui.add_field(embed, f"{ui.icon('tag')} Tags",
                         ui.chips(station.get('tags') or [], limit=4), inline=True)

        guild = self.bot.get_guild(guild_id)
        vc = guild.voice_client if guild else None
        art_state = 'paused' if (vc and vc.is_paused()) else 'playing'
        card = cards.card_file(
            stream_name,
            country=country,
            tags=station.get('tags') or [],
            volume_pct=volume_pct,
            uptime=uptime,
            state=art_state if not is_local else 'playing',
            score=None if is_local else score,
        )
        if card is not None:
            embed.set_image(url="attachment://now_playing.png")
        return embed, card

    async def send_or_edit_now_playing_embed(self, guild_id: int, force_new: bool = False):
        """Creates/sends or edits the 'Now Playing' embed."""
        state = self.bot.guild_states.get(guild_id)
        if not state or not state.get('should_play'):
            logger.debug(f"[{guild_id}] Send/Edit embed skipped: should_play=False.")
            await self.cleanup_now_playing_message(guild_id)
            await self._refresh_panel(guild_id)
            return

        guild = self.bot.get_guild(guild_id)
        channel_id = state.get('text_channel_id')
        if not guild or not channel_id: logger.error(f"[{guild_id}] Embed fail: Guild/Channel ID missing."); return
        channel = guild.get_channel(channel_id)
        if not channel or not isinstance(channel, discord.TextChannel): logger.warning(f"[{guild_id}] Embed fail: Channel {channel_id} invalid."); return

        embed, card = self._now_playing_artwork(guild_id, state)
        stream_name = state.get('stream_name', 'Unknown Stream')
        message_id = state.get('now_playing_message_id')
        message = None

        if not force_new and message_id:
            try:
                message = await channel.fetch_message(message_id)
                # Attach the rendered card when the message does not carry one yet
                # (first render after an upgrade); otherwise the existing image stays.
                missing = discord.utils.MISSING
                await message.edit(embed=embed, attachments=[card] if card else missing)
                logger.debug(f"[{guild_id}] Edited embed {message_id}.")
                await self._refresh_panel(guild_id)
                return # Edit successful
            except discord.NotFound: logger.info(f"[{guild_id}] Message {message_id} not found, sending new."); message_id = None; state['now_playing_message_id'] = None
            except discord.Forbidden: logger.warning(f"[{guild_id}] No permission edit message {message_id}."); # Try sending new below
            except Exception as e: logger.error(f"[{guild_id}] Error editing message {message_id}: {e}"); # Try sending new below

        if not message_id or force_new:
            await self.cleanup_now_playing_message(guild_id) # Clean old one first
            try:
                new_message = await channel.send(embed=embed, file=card) if card else await channel.send(embed=embed)
                state['now_playing_message_id'] = new_message.id
                logger.info(f"[{guild_id}] Sent new embed {new_message.id}")
                try: await new_message.add_reaction(config.STOP_REACTION)
                except Exception as react_error: logger.warning(f"[{guild_id}] Failed adding reaction: {react_error}")
                if not state.get('local_file'):
                    for emoji in (config.VOTE_UP_REACTION, config.VOTE_DOWN_REACTION):
                        try: await new_message.add_reaction(emoji)
                        except Exception: pass  # votes are optional decoration
            except discord.Forbidden: logger.warning(f"[{guild_id}] No permission send embed/add reaction in {channel.id}."); state['now_playing_message_id'] = None
            except Exception as e: logger.error(f"[{guild_id}] Error sending new embed: {e}", exc_info=True); state['now_playing_message_id'] = None
        await self._refresh_panel(guild_id)


    async def _notify_playback_failure(self, guild_id: int, message: str):
        """Posts a short, non-technical failure notice to the guild's text channel (I5)."""
        state = self.bot.guild_states.get(guild_id)
        if not state: return
        channel_id = state.get('text_channel_id')
        guild = self.bot.get_guild(guild_id)
        if not guild or not channel_id: logger.warning(f"[{guild_id}] Failure notice not sent: guild/text channel missing."); return
        channel = guild.get_channel(channel_id)
        if not channel or not isinstance(channel, discord.TextChannel): logger.warning(f"[{guild_id}] Failure notice not sent: channel {channel_id} invalid."); return
        try:
            await channel.send(message)
            logger.info(f"[{guild_id}] Posted playback failure notice.")
        except discord.HTTPException as e:
            logger.warning(f"[{guild_id}] Failed to post playback failure notice: {e}")

    async def _probe_stream(self, guild_id: int, stream_url: str) -> Optional[str]:
        """Pre-flight stream health check before joining voice (I6). Returns None if healthy, else a user-facing error."""
        state = self.bot.guild_states.get(guild_id) or {}
        if state.get('local_file'):
            return None  # Local assets: existence is verified at play time, no HTTP probe
        if state.get('skip_probe'):
            return None  # e.g. a yt-dlp URL: already validated, and ranged probes can 403
        if not self.bot.http_session or self.bot.http_session.closed:
            logger.warning(f"[{guild_id}] Stream probe skipped: HTTP session unavailable.")
            return None # Cannot probe; let normal playback error handling decide
        headers = {
            'User-Agent': 'Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36',
            'Icy-MetaData': '1',
        }
        try:
            async with self.bot.http_session.get(stream_url, headers=headers, timeout=aiohttp.ClientTimeout(total=STREAM_PROBE_TIMEOUT)) as response:
                status = response.status
                content_type = (response.headers.get('Content-Type') or '').lower()
                chunk = await response.content.read(STREAM_PROBE_READ_BYTES)
        except asyncio.TimeoutError:
            logger.info(f"[{guild_id}] Stream probe timed out for {stream_url}")
            return "That station looks offline right now (timed out), try another."
        except aiohttp.ClientError as e:
            logger.info(f"[{guild_id}] Stream probe connection error for {stream_url}: {e}")
            return "That station looks offline right now (connection failed), try another."

        if status in (401, 403):
            return f"That station rejected the connection (HTTP {status}) — it may be region-blocked. Try another."
        if not 200 <= status < 400:
            return f"That station looks offline right now (HTTP {status}), try another."
        content_type_ok = any(part in content_type for part in ('audio/', 'video/', 'application/octet-stream'))
        if content_type_ok or chunk:
            logger.debug(f"[{guild_id}] Stream probe healthy: HTTP {status}, type='{content_type}', bytes={len(chunk)}")
            return None
        logger.info(f"[{guild_id}] Stream probe unhealthy: HTTP {status}, type='{content_type}', no bytes received.")
        return "That station looks offline right now (no audio received), try another."

    def _resolve_station_input(self, key: str):
        """Resolves user input to (name, station_data), or (None, None).

        Order: exact station_id (autocomplete, /list, /favs all send ids), then the
        name/number/URL fuzzy match. `get_by_id()` returns None on a miss — unpacking
        it directly raised TypeError inside _play_command_logic, which the /list
        handler reported as "Something went wrong while trying to play that station"
        for every station picked from the browser.
        """
        hit = self.bot.station_manager.get_by_id(key)
        if hit:
            return hit
        return self.bot.station_manager.fuzzy_find_station(key)

    def _log_voice_diagnostics(self, guild_id: int, voice_client):
        """One-line transport snapshot.

        bytes_pulled > 0 proves the player is consuming our audio, which narrows a
        silent playback to the voice transport (DAVE/encryption) instead of the source.
        """
        try:
            state = self.bot.guild_states.get(guild_id) or {}
            counter = state.get('_source_counter')
            conn = getattr(voice_client, '_connection', None)
            dave_session = getattr(conn, 'dave_session', None)
            try:
                humans = len([m for m in voice_client.channel.members if not m.bot])
            except Exception:
                humans = -1
            logger.info(
                f"[voice-diag] bytes_pulled={getattr(counter, 'bytes_read', -1)} "
                f"reads={getattr(counter, 'reads', -1)} humans={humans} "
                f"dave_session={dave_session is not None} "
                f"dave_ready={bool(getattr(conn, 'dave_ready', False))} "
                f"session_ready={bool(getattr(dave_session, 'ready', False))} "
                f"downgraded={bool(getattr(conn, 'dave_downgraded', False))} "
                f"proto={getattr(conn, 'dave_protocol_version', None)} "
                f"self_mute={getattr(voice_client, 'self_mute', None)} "
                f"self_deaf={getattr(voice_client, 'self_deaf', None)} "
                f"opus_loaded={discord.opus.is_loaded()}"
            )
        except Exception:
            logger.exception("voice diagnostics failed")

    async def _advance_yt_queue(self, guild_id: int):
        """Hands control to the YouTube cog so the next cached track plays."""
        cog = self.bot.get_cog('YouTube')
        if not cog:
            logger.warning(f"[{guild_id}] No YouTube cog to advance the queue.")
            return
        try:
            played = await cog.play_next(guild_id)
            if not played:
                logger.info(f"[{guild_id}] /yt queue could not advance (empty or unplayable).")
        except Exception:
            logger.exception(f"[{guild_id}] /yt queue advance failed")

    def _cancel_sleep_task(self, guild_id: int):
        """Clears a pending /sleep timer; a new play, stop or leave supersedes it."""
        state = self.bot.guild_states.get(guild_id)
        if not state:
            return
        task = state.get('sleep_task')
        if task and not task.done() and task is not asyncio.current_task():
            task.cancel()
            logger.info(f"[{guild_id}] Cancelled pending sleep timer.")
        state['sleep_task'] = None
        state['sleep_until'] = None

    def _cancel_reconnect_task(self, guild_id: int):
        """Cancels any live reconnect task for a guild. Safe when called from that task itself (I7)."""
        state = self.bot.guild_states.get(guild_id)
        if not state: return
        task = state.get('reconnect_task')
        if task and not task.done() and task is not asyncio.current_task():
            task.cancel()
            state['reconnect_task'] = None
            logger.info(f"[{guild_id}] Cancelled live reconnect task (single-flight).")

    async def _schedule_reconnect(self, guild_id: int):
        """Single-flight reconnect scheduler: cancels any live task first, then stores a strong reference to the new one (I7)."""
        state = self.bot.guild_states.get(guild_id)
        if not state or not state.get('should_play'):
            logger.info(f"[{guild_id}] Reconnect not scheduled: no state or should_play=False.")
            return
        self._cancel_reconnect_task(guild_id)
        state['reconnect_task'] = asyncio.create_task(self.reconnect_after_delay(guild_id))
        logger.info(f"[{guild_id}] Scheduled reconnect task (attempt {state.get('retries', '?')}).")

    async def _play_internal(self, guild_id: int, voice_client: discord.VoiceClient) -> bool:
        """Internal logic to start FFmpeg playback. Returns True only if playback started."""
        state = self.bot.guild_states.get(guild_id)
        if not state or not state.get('should_play') or not state.get('url'):
            logger.warning(f"[{guild_id}] _play_internal skipped: invalid state or URL.")
            if state: state['should_play'] = False; self.bot.save_state() # Ensure state is saved if stopping
            return False

        stream_url = state['url']
        stream_name = state.get('stream_name', 'Unknown Stream')
        logger.info(f"[{guild_id}] Attempting FFmpeg playback for: {stream_name}")

        try:
            if voice_client.is_playing() or voice_client.is_paused(): voice_client.stop(); await asyncio.sleep(0.5)
            local_file = state.get('local_file')
            volume = float(state.get('volume', DEFAULT_VOLUME))
            if local_file:
                if not os.path.exists(local_file):
                    logger.error(f"[{guild_id}] Local audio missing: {local_file}")
                    state['should_play'] = False
                    self.bot.save_state()
                    await self._notify_playback_failure(guild_id, f"⚠️ Local audio `{os.path.basename(local_file)}` is missing from the image.")
                    return False
                # -stream_loop -1 (in before_options) makes the file repeat forever
                audio_source = build_local_audio_source(local_file, loop=bool(state.get('local_loop', True)))
                logger.info(f"[{guild_id}] Looping local audio: {os.path.basename(local_file)}")
            else:
                ffmpeg_options = {'before_options': '-reconnect 1 -reconnect_streamed 1 -reconnect_delay_max 5 -analyzeduration 5000000 -probesize 5000000', 'options': '-vn -loglevel warning'}
                audio_source = discord.FFmpegPCMAudio(stream_url, **ffmpeg_options)
            # Wrap in a volume transformer so /volume works on live streams and files alike
            source = discord.PCMVolumeTransformer(audio_source, volume=volume)
            counter = _CountedSource(source)
            state['_source_counter'] = counter
            play_epoch = state.get('play_epoch', 0)
            after_callback = functools.partial(self.after_playback_handler, guild_id, play_epoch) # Epoch makes superseded callbacks stale (I1)
            voice_client.play(counter, after=after_callback)

            logger.info(f"[{guild_id}] FFmpeg playback started for {stream_name}")
            state['retries'] = 0 # Retries reset ONLY on a successful start (I7)
            state['is_resuming'] = False # Clear resuming flag
            state['playing_since'] = time.time() # Drives the uptime field in the embed
            self.bot.save_state() # Save state after successful start

            await self.send_or_edit_now_playing_embed(guild_id, force_new=True)
            return True

        except Exception as e:
            logger.error(f"[{guild_id}] Error starting FFmpeg playback for '{stream_name}': {e}", exc_info=True)
            state['should_play'] = False
            self.bot.save_state()
            await self._notify_playback_failure(guild_id, f"⚠️ Couldn't start `{stream_name}` — the stream may be down. Try another station.") # I5a
            return False

    def after_playback_handler(self, guild_id: int, play_epoch: int, error: Optional[Exception]):
        """Callback after playback ends or errors. Handles state and reconnection. Stale (superseded) epochs never mutate state (I1)."""
        state = self.bot.guild_states.get(guild_id)
        if not state:
            logger.warning(f"[{guild_id}] after_playback_handler called but no state found.")
            return

        if state.get('play_epoch', 0) != play_epoch:
            # A newer play/stop superseded this source; do not touch current state or embed (I1)
            logger.info(f"[{guild_id}] Stale after-callback (epoch {play_epoch} != current {state.get('play_epoch', 0)}). Ignoring.")
            return

        should_play = state.get('should_play', False) # Check intent *before* modifying state
        logger.info(f"[{guild_id}] Playback finished/stopped in 'after' handler. Error: {error}, should_play flag was: {should_play}")

        # Use run_coroutine_threadsafe to schedule async cleanup
        cleanup_future = asyncio.run_coroutine_threadsafe(self.cleanup_now_playing_message(guild_id), self.bot.loop)
        try:
            cleanup_future.result(timeout=5) # Optional: wait briefly for task submission
        except concurrent.futures.TimeoutError:
            logger.warning(f"[{guild_id}] Timeout waiting for cleanup task submission in 'after' handler.")
        except Exception as e:
             logger.error(f"[{guild_id}] Error submitting cleanup task in 'after' handler: {e}")


        if error:
            logger.error(f"[{guild_id}] Playback Error reported in 'after' handler: {error}")
            if should_play:
                state['retries'] = state.get('retries', 0) + 1
                if state['retries'] <= config.MAX_RECONNECT_ATTEMPTS:
                    logger.warning(f"[{guild_id}] Playback error while should_play=True. Attempting reconnect {state['retries']}/{config.MAX_RECONNECT_ATTEMPTS} in {config.RECONNECT_DELAY}s.")
                    # Single-flight reconnect scheduler (I7), submitted from the player thread
                    reconnect_future = asyncio.run_coroutine_threadsafe(self._schedule_reconnect(guild_id), self.bot.loop)
                    try: reconnect_future.result(timeout=5)
                    except concurrent.futures.TimeoutError: logger.warning(f"[{guild_id}] Timeout waiting for reconnect task submission.")
                    except Exception as e: logger.error(f"[{guild_id}] Error submitting reconnect task: {e}")
                else:
                    logger.error(f"[{guild_id}] Max reconnect attempts ({config.MAX_RECONNECT_ATTEMPTS}) reached after error. Stopping playback permanently.")
                    state['should_play'] = False
                    self.bot.save_state() # Save the stopped state
                    notify_future = asyncio.run_coroutine_threadsafe(self._notify_playback_failure(guild_id, f"⚠️ Couldn't reconnect to `{state.get('stream_name', 'the stream')}` after {config.MAX_RECONNECT_ATTEMPTS} tries. Playback stopped — try again later."), self.bot.loop) # I5b
                    try: notify_future.result(timeout=5)
                    except concurrent.futures.TimeoutError: logger.warning(f"[{guild_id}] Timeout waiting for give-up notice submission.")
                    except Exception as e: logger.error(f"[{guild_id}] Error submitting give-up notice: {e}")
            else:
                logger.info(f"[{guild_id}] Playback error occurred, but should_play=False (manual stop during error?). Not attempting reconnect.")
                state['should_play'] = False; state['retries'] = 0; self.bot.save_state()
        else:
            # Playback finished without error (manual stop, or a track reaching its end)
            logger.info(f"[{guild_id}] Playback ended without error in 'after' handler "
                        f"(local_loop={state.get('local_loop')}, "
                        f"queued={len(state.get('yt_queue') or [])}).")
            if should_play and not state.get('local_loop', True) and state.get('yt_queue'):
                logger.info(f"[{guild_id}] Advancing the /yt queue "
                            f"({len(state['yt_queue'])} track(s) left).")
                try:
                    asyncio.run_coroutine_threadsafe(self._advance_yt_queue(guild_id), self.bot.loop)
                except Exception:
                    logger.exception(f"[{guild_id}] Failed to schedule /yt queue advance")
                return  # the queue owns playback state now
            if should_play and not state.get('local_loop', True) and state.get('yt_session'):
                # Last queued track finished: say so instead of going quiet.
                try:
                    asyncio.run_coroutine_threadsafe(
                        self._notify_playback_failure(guild_id, "✅ YouTube queue finished."),
                        self.bot.loop)
                except Exception:
                    pass
                state['yt_session'] = None
            state['should_play'] = False; state['retries'] = 0; self.bot.save_state()


    async def reconnect_after_delay(self, guild_id: int):
        """Waits and then attempts to reconnect and play."""
        await asyncio.sleep(config.RECONNECT_DELAY)
        state = self.bot.guild_states.get(guild_id)
        if not state or not state.get('should_play'):
            logger.info(f"[{guild_id}] Reconnect cancelled after delay (state changed).")
            return

        logger.info(f"[{guild_id}] Executing reconnect attempt {state.get('retries', '?')}")
        vc_id = state.get('voice_channel_id')
        txt_id = state.get('text_channel_id')
        url = state.get('url')
        name = state.get('stream_name')
        req_id = state.get('requester_id')

        if not all([vc_id, url, name]):
            logger.error(f"[{guild_id}] Reconnect failed: Missing state info. Stopping.")
            state['should_play'] = False; self.bot.save_state()
            await self._notify_playback_failure(guild_id, "⚠️ Couldn't resume playback — saved state was incomplete. Playback stopped.") # I5
            return

        result = await self.ensure_voice_and_play(guild_id, vc_id, txt_id, url, name, req_id, is_manual_play=False, local_file=state.get('local_file'), skip_probe=state.get('skip_probe', False))
        if not result.startswith("▶️") and state.get('should_play'):
            # Give-up paths that already posted a notice clear should_play; post only for otherwise-silent failures (I5)
            logger.warning(f"[{guild_id}] Reconnect attempt failed: {result}")
            await self._notify_playback_failure(guild_id, f"⚠️ Couldn't resume `{name}` automatically. Playback stopped — try playing it again.")


    async def ensure_voice_and_play(self, guild_id: int, voice_channel_id: Optional[int], text_channel_id: Optional[int], stream_url: str, stream_name: str, requester_id: Optional[int], is_manual_play: bool = False, local_file: Optional[str] = None, skip_probe: bool = False, local_loop: bool = True):
        """Connects/moves to VC and initiates playback. Main entry point for playing."""
        guild = self.bot.get_guild(guild_id)
        if not guild: logger.error(f"[{guild_id}] EnsureVP: Guild not found."); return "Error: Guild not found."
        if not voice_channel_id: logger.error(f"[{guild_id}] EnsureVP: Voice channel ID missing."); return "Error: Voice channel ID missing."

        voice_channel = guild.get_channel(voice_channel_id)
        if not voice_channel or not isinstance(voice_channel, discord.VoiceChannel):
            logger.error(f"[{guild_id}] EnsureVP: VC {voice_channel_id} not found/invalid."); return "Error: Voice channel not found."

        # --- Update state ---
        if guild_id not in self.bot.guild_states: self.bot.guild_states[guild_id] = {}
        self._cancel_reconnect_task(guild_id) # A fresh play supersedes any pending reconnect (I7)
        self._cancel_sleep_task(guild_id) # ...and any pending sleep timer
        self.bot.guild_states[guild_id].update({
            'url': stream_url, 'stream_name': stream_name, 'requester_id': requester_id,
            'text_channel_id': text_channel_id, 'voice_channel_id': voice_channel_id,
            'should_play': True, 'retries': self.bot.guild_states[guild_id].get('retries', 0),
            'now_playing_message_id': self.bot.guild_states[guild_id].get('now_playing_message_id'),
            'current_metadata': None, 'is_resuming': not is_manual_play,
            'local_file': local_file,
            'local_loop': local_loop,
            'skip_probe': skip_probe,
            'volume': self.bot.guild_states[guild_id].get('volume', DEFAULT_VOLUME),
            'play_epoch': self.bot.guild_states[guild_id].get('play_epoch', 0) + 1, # Supersedes the live source's callbacks (I1/I3)
            'starting_at': time.monotonic(), # Watchdog grace while connecting/verifying (I8)
        })
        logger.info(f"[{guild_id}] Updating state: should_play=True, VC={voice_channel_id}, URL={stream_url}")

        voice_client = guild.voice_client
        try:
            if voice_client and voice_client.is_connected():
                if voice_client.channel.id != voice_channel_id:
                    logger.info(f"[{guild_id}] Moving to VC: {voice_channel.name}")
                    await voice_client.move_to(voice_channel)
                else: logger.info(f"[{guild_id}] Already in correct VC: {voice_channel.name}")
            else:
                logger.info(f"[{guild_id}] Connecting to VC: {voice_channel.name}")
                voice_client = await voice_channel.connect(timeout=VOICE_CONNECT_TIMEOUT, reconnect=True)

            if not voice_client or not voice_client.is_connected(): raise Exception("VC connection failed.")

            started = await self._play_internal(guild_id, voice_client) # Start playback
            if not started:
                # _play_internal already posted a failure notice (I5a)
                return f"Error: Could not start playing `{stream_name}`. Try another station."

            await asyncio.sleep(PLAY_VERIFY_GRACE) # I4: give the source a moment before trusting it
            if voice_client.is_playing():
                logger.info(f"[{guild_id}] Playback verified playing for '{stream_name}'.")
                self._log_voice_diagnostics(guild_id, voice_client)
                return f"▶️ Now playing: `{stream_name}`"

            # Verification failed: return a real error (I4); reconnect paths post the notice (I5)
            logger.warning(f"[{guild_id}] Playback verification failed for '{stream_name}' (not playing after {PLAY_VERIFY_GRACE}s).")
            return f"Error: Stream `{stream_name}` didn't start in time. Try another station."

        except Exception as e:
            logger.error(f"[{guild_id}] Error in ensure_voice_and_play for '{stream_name}': {e}", exc_info=True)
            self.bot.guild_states[guild_id]['should_play'] = False; self.bot.save_state()
            await self._notify_playback_failure(guild_id, f"⚠️ Couldn't connect and play `{stream_name}`. Playback stopped — try again in a moment.") # I5
            return f"An error occurred connecting or playing: {e}"
        finally:
            self.bot.guild_states[guild_id]['starting_at'] = None # Clear the watchdog grace guard (I8)


    async def resume_playback(self, guild_id: int, voice_channel_id: Optional[int], text_channel_id: Optional[int], stream_url: Optional[str], stream_name: Optional[str], requester_id: Optional[int]):
        """Called by on_ready to handle auto-resume for a specific guild."""
        if not all([voice_channel_id, stream_url, stream_name]):
            logger.warning(f"[{guild_id}] Cannot auto-resume: Missing state info.")
            if guild_id in self.bot.guild_states:
                self.bot.guild_states[guild_id]['should_play'] = False
                self.bot.guild_states[guild_id]['is_resuming'] = False
            self.bot.save_state() # Ensure non-playable state is saved
            return

        logger.info(f"[{guild_id}] Attempting resume: VC={voice_channel_id}, Stream={stream_name}")
        await self.ensure_voice_and_play(guild_id, voice_channel_id, text_channel_id, stream_url, stream_name, requester_id, is_manual_play=False, skip_probe=False)


    # --- Listeners ---
    @commands.Cog.listener()
    async def on_voice_state_update(self, member, before, after):
        """Handle voice state changes, especially for the bot itself."""
        if member.id != self.bot.user.id: return # Only care about the bot's state
        guild_id = member.guild.id
        state = self.bot.guild_states.get(guild_id)

        if before.channel and not after.channel: # Bot disconnected
            logger.info(f"[{guild_id}] Bot disconnected from VC '{before.channel.name}'.")
            if state:
                if state.get('should_play'):
                    logger.warning(f"[{guild_id}] Bot disconnected unexpectedly while should_play=True! Attempting reconnect.")
                    await self._schedule_reconnect(guild_id) # Single-flight (I7); retries reset only on successful start
                else:
                    logger.info(f"[{guild_id}] Bot disconnect expected. Resetting state.")
                    self.bot.save_state()
                    await self.cleanup_now_playing_message(guild_id)

        elif not before.channel and after.channel: # Bot connected
            logger.info(f"[{guild_id}] Bot connected to VC '{after.channel.name}'.")

        elif before.channel != after.channel: # Bot moved
             logger.info(f"[{guild_id}] Bot moved from '{before.channel.name}' to '{after.channel.name}'.")

    @commands.Cog.listener()
    async def on_reaction_add(self, reaction: discord.Reaction, user: discord.User | discord.Member):
        """Handle stop reaction."""
        if user.bot or not reaction.message.guild: return
        guild_id = reaction.message.guild.id
        state = self.bot.guild_states.get(guild_id)

        if state and str(reaction.emoji) == config.STOP_REACTION and reaction.message.id == state.get('now_playing_message_id'):
            logger.info(f"[{guild_id}] Stop reaction from {user.name}.")
            vc = reaction.message.guild.voice_client
            if vc and vc.is_connected():
                state['should_play'] = False # Set intent *before* stopping
                state['play_epoch'] = state.get('play_epoch', 0) + 1 # Stales the source's after-callback (I1/I2)
                self._cancel_reconnect_task(guild_id)
                self.bot.save_state()
                logger.info(f"[{guild_id}] Stopping playback via reaction.")
                if vc.is_playing() or vc.is_paused(): vc.stop() # After-callback is stale; cleanup is explicit below (I2)
                await self.cleanup_now_playing_message(guild_id)
                try: await reaction.remove(user)
                except discord.HTTPException: pass # Ignore permission errors removing reaction
                try: await reaction.message.channel.send(f"⏹️ Playback stopped by {user.mention}.", delete_after=10)
                except discord.HTTPException: pass
            else: # Bot not connected, but reaction exists
                logger.info(f"[{guild_id}] Stop reaction but bot not connected. Cleaning state/message.")
                state['should_play'] = False; state['play_epoch'] = state.get('play_epoch', 0) + 1
                self._cancel_reconnect_task(guild_id)
                self.bot.save_state(); await self.cleanup_now_playing_message(guild_id)

        # --- 👍/👎 station votes from the Now Playing embed ---
        if state and reaction.message.id == state.get('now_playing_message_id'):
            emoji = str(reaction.emoji)
            if emoji in (config.VOTE_UP_REACTION, config.VOTE_DOWN_REACTION):
                station = state.get('stream_name')
                if station and not state.get('local_file'):
                    direction = 'up' if emoji == config.VOTE_UP_REACTION else 'down'
                    totals = station_votes.record_vote(station, direction)
                    logger.info(f"[{guild_id}] {direction} vote for '{station}' → {totals}")

    # --- Tasks ---
    @tasks.loop(seconds=config.METADATA_FETCH_INTERVAL)
    async def metadata_loop(self):
        """Fetches and updates ICY metadata for active streams."""
        if not self.bot.http_session or self.bot.http_session.closed:
             logger.warning("Metadata loop: HTTP session closed/missing."); return

        active_guild_ids = list(self.bot.guild_states.keys())
        for guild_id in active_guild_ids:
            state = self.bot.guild_states.get(guild_id)
            guild = self.bot.get_guild(guild_id)
            vc = guild.voice_client if guild else None # Resolve the live client each iteration (I9)
            if state and state.get('should_play') and state.get('url') and vc and vc.is_playing() \
                    and not state.get('local_file'):
                stream_url = state['url']
                logger.debug(f"[{guild_id}] Fetching metadata for: {stream_url}")
                metadata = None
                try:
                    headers = {'Icy-Metadata': '1'}
                    async with self.bot.http_session.get(stream_url, headers=headers, timeout=aiohttp.ClientTimeout(total=5)) as response:
                        if 200 <= response.status < 300 and 'icy-metaint' in response.headers:
                            metaint = int(response.headers['icy-metaint'])
                            await response.content.readexactly(metaint) # Skip audio data
                            length_byte = await response.content.readexactly(1)
                            metadata_length = length_byte[0] * 16
                            if metadata_length > 0:
                                metadata_bytes = await response.content.readexactly(metadata_length)
                                metadata_text = metadata_bytes.decode('utf-8', errors='ignore').strip()
                                match = re.search(r"StreamTitle='([^;]*)';", metadata_text)
                                if match: metadata = match.group(1).strip()
                                else: logger.debug(f"[{guild_id}] No StreamTitle in metadata: {metadata_text}")
                        # else: logger.debug(f"[{guild_id}] No metaint header or bad status {response.status}")

                    current_meta = state.get('current_metadata')
                    if metadata != current_meta: # Check if metadata actually changed or appeared/disappeared
                        logger.info(f"[{guild_id}] Updating metadata: '{metadata}' (was: '{current_meta}')")
                        state['current_metadata'] = metadata
                        await self.send_or_edit_now_playing_embed(guild_id) # Edit the existing embed

                except (asyncio.TimeoutError, aiohttp.ClientError, asyncio.IncompleteReadError) as e: logger.debug(f"[{guild_id}] Network/Timeout error fetching metadata: {e}")
                except Exception as e: logger.exception(f"[{guild_id}] Unexpected error fetching metadata for {stream_url}: {e}")

    @metadata_loop.before_loop
    async def before_metadata_loop(self):
        await self.bot.wait_until_ready() # Wait for bot connection


    @tasks.loop(seconds=WATCHDOG_INTERVAL)
    async def watchdog_loop(self):
        """Detects silent streams (should_play=True but no audio) and recovers them (I8)."""
        now = time.monotonic()
        for guild_id, state in list(self.bot.guild_states.items()):
            try:
                if not state.get('should_play'): continue
                guild = self.bot.get_guild(guild_id)
                vc = guild.voice_client if guild else None # Resolve the live client each iteration (I9)
                if vc and vc.is_connected() and (vc.is_playing() or vc.is_paused()):
                    state['last_playing_at'] = now # Refreshed whenever audio is observed
                    # Periodic transport snapshot (once a minute) so a silent-but-playing
                    # guild can be diagnosed while the listener is actually present.
                    if now - state.get('_last_voice_diag', 0) >= 60:
                        state['_last_voice_diag'] = now
                        self._log_voice_diagnostics(guild_id, vc)
                    continue
                if state.get('starting_at') is not None: continue # Mid-connect/verify grace; never fire here (I8)
                last_playing_at = state.get('last_playing_at')
                if last_playing_at is None:
                    state['last_playing_at'] = now # Baseline before judging silence
                    continue
                if now - last_playing_at <= WATCHDOG_SILENT_THRESHOLD: continue

                state['last_playing_at'] = now # Avoid an immediate re-trigger
                state['retries'] = state.get('retries', 0) + 1 # Recovery counts against retries (I8)
                if state['retries'] > config.MAX_RECONNECT_ATTEMPTS:
                    logger.error(f"[{guild_id}] Watchdog: silent for over {WATCHDOG_SILENT_THRESHOLD}s and max reconnect attempts reached. Giving up.")
                    await self._notify_playback_failure(guild_id, f"⚠️ Lost the stream for `{state.get('stream_name', 'the station')}` and couldn't recover. Playback stopped — try `,play` again later.") # I5c
                    if vc and vc.is_connected(): await vc.disconnect(force=True)
                    state['should_play'] = False
                    self.bot.save_state()
                    await self.cleanup_now_playing_message(guild_id)
                    continue
                logger.warning(f"[{guild_id}] Watchdog: stream silent for over {WATCHDOG_SILENT_THRESHOLD}s. Recovery attempt {state['retries']}/{config.MAX_RECONNECT_ATTEMPTS}.")
                station = self.bot.station_manager.get_station(state.get('stream_name')) if state.get('stream_name') else None
                fresh_url = (station or {}).get('url')
                if fresh_url and fresh_url != state.get('url'):
                    logger.info(f"[{guild_id}] Watchdog: station URL changed in the station list; switching to the fresh URL.")
                    state['url'] = fresh_url
                await self._schedule_reconnect(guild_id) # Recovery uses the single-flight helper (I7/I8)
            except Exception as e:
                logger.exception(f"[{guild_id}] Watchdog error for guild: {e}")

    @watchdog_loop.before_loop
    async def before_watchdog_loop(self):
        await self.bot.wait_until_ready() # Wait for bot connection

    # --- Station health scanning (Tier 1: dead-link knowledge before play) ---
    @tasks.loop(seconds=HEALTH_SCAN_INTERVAL)
    async def health_loop(self):
        """Probes a rotating slice of the catalog so dead links are known in advance.

        A full sweep of ~640 stations takes ~26 passes (~1.7h) at HEALTH_SCAN_BATCH,
        which keeps the bot polite to stream hosts while converging quickly.
        """
        if not self.bot.http_session or self.bot.http_session.closed:
            return
        entries = self.bot.station_manager.get_all_ordered()
        if not entries:
            return

        batch = self.health.stalest([n for n, _ in entries], HEALTH_SCAN_BATCH)
        sem = asyncio.Semaphore(HEALTH_PROBE_CONCURRENCY)
        changes = 0

        async def probe_one(name: str):
            nonlocal changes
            data = self.bot.station_manager.get_station(name) or {}
            url = data.get('url')
            if not url or not url.startswith(('http://', 'https://')):
                return
            async with sem:
                alive = await probe_url(self.bot.http_session, url)
            before = self.health.is_dead(name)
            self.health.record(name, alive)
            if before != self.health.is_dead(name):
                changes += 1

        await asyncio.gather(*(probe_one(n) for n in batch), return_exceptions=True)
        self.health.save()
        if changes:
            logger.info(f"Health scan: {len(batch)} probed, {changes} status change(s). "
                        f"Cache: {self.health.stats()}")

    @health_loop.before_loop
    async def before_health_loop(self):
        await self.bot.wait_until_ready()
        await asyncio.sleep(30)  # let the station list load and the gateway settle


    # --- Commands ---

    @commands.hybrid_command(name="play", aliases=['p', 'stream'], description="Plays a radio stream URL or predefined name.")
    @discord.app_commands.describe(stream="The URL or predefined name of the stream (see /list)")
    async def play(self, ctx: commands.Context, *, stream: str):
        """Plays a live radio stream from URL or predefined name."""
        if not ctx.author.voice:
            await ctx.send("You need to be in a voice channel.", ephemeral=True)
            return
        if not ctx.guild:
             await ctx.send("This command only works in a server.", ephemeral=True)
             return

        if ctx.interaction: await ctx.defer(ephemeral=False)

        result = await self._play_command_logic(
            ctx.guild.id,
            ctx.author,
            ctx.channel.id,
            ctx.author.voice.channel, # Already checked ctx.author.voice exists
            stream # Pass the raw input here
        )
        await ctx.send(result)

    @play.autocomplete('stream')
    async def play_autocomplete(self, interaction: discord.Interaction, current: str):
        """Station suggestions for /play. Value is station_id so spaces survive."""
        try:
            if current and current.strip():
                matches = self.bot.station_manager.search_stations(current, limit=25)
            else:
                matches = self.bot.station_manager.get_all_ordered()[:25]
        except Exception:
            logger.exception("play autocomplete failed")
            return []

        choices = []
        for name, data in matches:
            country = (data.get('country') or '').strip()
            label = f"{name} — {country}" if country else name
            value = data.get('station_id') or name
            choices.append(discord.app_commands.Choice(name=str(label)[:100], value=str(value)[:100]))
        return choices

    # --- MODIFIED _play_command_logic ---
    async def _play_command_logic(self, guild_id, user, text_channel_id, voice_channel, stream_input):
        """Shared logic called by hybrid command handler."""
        if not voice_channel: return "You need to be in a voice channel."
        if not text_channel_id: logger.error(f"[{guild_id}] Play fail: No text channel."); return "Error: Missing text channel."

        # A radio play supersedes any /yt queue: those tracks are mp3 files, not stations.
        _st = self.bot.guild_states.setdefault(guild_id, {})
        _st.pop('yt_queue', None)
        _st['yt_session'] = None

        stream_lookup_key = stream_input.strip('<>') # Clean input for dictionary lookup
        stream_url = stream_lookup_key # Assume it's a URL initially
        stream_name = stream_lookup_key # Display name defaults to input

        # --- MODIFY DICTIONARY LOOKUP ---
        matched_name, station_data = self._resolve_station_input(stream_lookup_key)

        if station_data:
            stream_url = station_data.get("url")
            stream_name = matched_name # Use the canonical name found by fuzzy search
            
            if not stream_url:
                 logger.error(f"[{guild_id}] Stream '{stream_name}' is missing 'url'.")
                 return f"Error: Configuration for stream '{stream_name}' is invalid."
            logger.info(f"[{guild_id}] Matched stream: {stream_name}")
        elif not stream_url.startswith(('http://', 'https://')):
            return f"Input `{stream_input}` is not a valid URL or found in the station list (try using ID). See `{config.COMMAND_PREFIX}list`."
        # --- END MODIFY DICTIONARY LOOKUP ---

        # --- Play chain: the requested station first, then catalog fallbacks (Tier 1) ---
        chain = [(stream_name, stream_url, station_data)]
        if station_data:
            for alt_name, alt in self.bot.station_manager.failover_candidates(
                    exclude=matched_name, country=station_data.get('country'),
                    tags=station_data.get('tags'), limit=FAILOVER_ATTEMPTS,
                    is_dead=self.health.is_dead):
                chain.append((alt_name, alt.get('url'), alt))

        last_error = None
        for attempt, (name, url, data) in enumerate(chain):
            if not url:
                continue
            # Known-dead stations are still tried when the user named them explicitly,
            # but are never offered as a fallback.
            if attempt > 0 and self.health.is_dead(name):
                continue
            if attempt > 0:
                await self._notify_playback_failure(
                    guild_id, f"⚠️ `{stream_name}` isn't responding — switching to `{name}`.")

            # Pre-flight health probe BEFORE joining voice (I6)
            probe_error = await self._probe_stream(guild_id, url)
            if probe_error:
                logger.info(f"[{guild_id}] Pre-flight probe rejected '{name}': {probe_error}")
                self.health.mark_fail(name)
                self.health.save()
                last_error = probe_error
                continue

            self.health.mark_ok(name)
            self.health.save()
            result = await self.ensure_voice_and_play(
                guild_id, voice_channel.id, text_channel_id, url, name, user.id,
                is_manual_play=True, skip_probe=False)
            if result.startswith("▶️"):
                if attempt:
                    logger.info(f"[{guild_id}] Failover succeeded with '{name}'.")
                record_play(user.id, name)
                return result

            # Passed the probe but failed to start: blacklist it for next time.
            self.health.mark_fail(name)
            self.health.save()
            last_error = result

        return last_error or "Error: no playable station found."
    # --- END MODIFIED _play_command_logic ---

    # (stop, leave, now, list commands remain unchanged from previous version)
    @commands.hybrid_command(name="stop", description="Stops the current audio stream.")
    async def stop(self, ctx: commands.Context):
        """Stops the current audio stream."""
        if not ctx.guild: await ctx.send("Not usable outside servers.", ephemeral=True); return
        if ctx.interaction: await ctx.defer(ephemeral=False) # Defer public response

        result = await self._stop_command_logic(ctx.guild.id)
        await ctx.send(result)

    async def _stop_command_logic(self, guild_id):
        """Shared logic for stopping playback. Stop paths clean up explicitly; stale after-callbacks do nothing (I1/I2)."""
        state = self.bot.guild_states.get(guild_id)
        guild = self.bot.get_guild(guild_id)
        vc = guild.voice_client if guild else None

        if state:
            state['should_play'] = False
            state['play_epoch'] = state.get('play_epoch', 0) + 1 # Stales the live source's after-callback (I1)
            self._cancel_reconnect_task(guild_id)
            self._cancel_sleep_task(guild_id)
            logger.info(f"[{guild_id}] Stop command: should_play=False.")
            self.bot.save_state()
            await self.cleanup_now_playing_message(guild_id) # Explicit cleanup, not via the after-callback (I2)
            await self._refresh_panel(guild_id)

        if vc and vc.is_connected():
            if vc.is_playing() or vc.is_paused():
                vc.stop() # After-callback is stale per the epoch bump; cleanup already done above (I2)
                return "⏹️ Playback stopped."
            else: # Connected but not playing
                return "Nothing was playing, but I am connected."
        else: # Not connected
            return "Not currently connected to voice."


    @commands.hybrid_command(name="leave", aliases=['dc'], description="Disconnects the bot from the voice channel.")
    async def leave(self, ctx: commands.Context):
        """Disconnects the bot from the voice channel."""
        if not ctx.guild: await ctx.send("Not usable outside servers.", ephemeral=True); return
        if ctx.interaction: await ctx.defer(ephemeral=False)

        result = await self._leave_command_logic(ctx.guild.id, ctx.guild.voice_client)
        await ctx.send(result)

    async def _leave_command_logic(self, guild_id, vc):
        """Shared logic for leaving voice. Cleans up explicitly; stale after-callbacks do nothing (I1/I2)."""
        state = self.bot.guild_states.get(guild_id)

        if state:
            state['should_play'] = False
            state['play_epoch'] = state.get('play_epoch', 0) + 1 # Stales the live source's after-callback (I1)
            self._cancel_reconnect_task(guild_id)
            self._cancel_sleep_task(guild_id)
            logger.info(f"[{guild_id}] Leave command: should_play=False."); self.bot.save_state()
            await self.cleanup_now_playing_message(guild_id) # Explicit cleanup
            await self._refresh_panel(guild_id)

        if vc and vc.is_connected():
            channel_name = vc.channel.name
            logger.info(f"[{guild_id}] Disconnecting from '{channel_name}' via command.")
            await vc.disconnect(force=False) # Triggers on_voice_state_update
            return f"Left `{channel_name}`."
        else:
            return "Not connected."


    @commands.hybrid_command(name="now", aliases=['np'], description="Shows the currently playing stream.")
    async def now(self, ctx: commands.Context):
        """Shows the currently playing stream."""
        if not ctx.guild: await ctx.send("Not usable outside servers.", ephemeral=True); return
        
        result = await self._now_command_logic(ctx.guild.id, ctx.guild.voice_client)
        
        if result == "reshown":
             if ctx.interaction:
                if not ctx.interaction.response.is_done():
                    await ctx.interaction.response.send_message("Showing current stream info.", ephemeral=True)
             elif ctx.command:
                 try: await ctx.message.delete()
                 except discord.HTTPException: pass
        else:
             if ctx.interaction:
                 if not ctx.interaction.response.is_done():
                     await ctx.interaction.response.send_message(result, ephemeral=True)
             else:
                 await ctx.send(result)

    async def _now_command_logic(self, guild_id, vc):
        """Shared logic for showing now playing."""
        state = self.bot.guild_states.get(guild_id)
        if state and state.get('should_play') and vc and vc.is_playing():
            logger.info(f"[{guild_id}] Resending Now Playing embed via command.")
            await self.send_or_edit_now_playing_embed(guild_id, force_new=True)
            return "reshown"
        
        # If we are here, nothing is playing or bot not connected properly for playback
        if state and state.get('stream_name'):
             return f"Currently tasked to play `{state['stream_name']}`, but not actively playing audio right now."
        
        return "Not currently playing anything."


    # --- Auto-Reconnect Check ---
    async def check_voice_state_after_reconnect(self):
        """Checks voice connections after a gateway reconnect."""
        for guild_id, state in list(self.bot.guild_states.items()):
            guild = self.bot.get_guild(guild_id)
            if guild and state.get('should_play') and not state.get('is_resuming'):
                vc = guild.voice_client
                if not vc or not vc.is_connected():
                    logger.warning(f"[{guild_id}] Post-reconnect check: VC missing/disconnected while should_play=True. Triggering reconnect.")
                    await self._schedule_reconnect(guild_id) # Single-flight (I7); retries reset only on successful start
                elif not vc.is_playing() and state.get('url'):
                     logger.warning(f"[{guild_id}] Post-reconnect check: Connected but not playing while should_play=True. Attempting to restart play.")
                     await self._schedule_reconnect(guild_id) # Single-flight (I7); retries reset only on successful start


# --- Setup Function ---
async def setup(bot: RadioBot):
    await bot.add_cog(Playback(bot))