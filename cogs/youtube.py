# ./discord-radio-bot-modular/cogs/youtube.py
"""/yt — download YouTube audio to the local mp3 cache, then play it from disk.

Why download instead of streaming googlevideo directly: a direct URL routinely
needs longer than the 2.75 s verification window ("didn't start in time"), is
IP-bound, and expires. A cached mp3 starts in milliseconds, repeat requests are
instant, and a playlist can be fetched ahead of time so tracks never stall.
"""

import asyncio
import logging

import discord
from discord.ext import commands

from core import ytcache
from core import ui
from core.bot import RadioBot
from core.youtube import YouTubeError, probe_target

logger = logging.getLogger('discord_bot.cogs.youtube')

MAX_PLAYLIST = 50  # tracks per /yt invocation (the cache is bounded separately)


class YouTube(commands.Cog):
    """YouTube playback backed by an LRU mp3 cache."""

    def __init__(self, bot: RadioBot):
        self.bot = bot
        self._workers = {}  # guild_id -> prefetch task
        logger.info(f"YouTube Cog initialized (cache: {ytcache.CACHE_DIR}, "
                    f"cap {ytcache.MAX_BYTES // 1024 ** 3} GiB).")

    def cog_unload(self):
        for task in list(self._workers.values()):
            task.cancel()
        self._workers.clear()

    # ------------------------------------------------------------------ helpers
    def _cancel_worker(self, guild_id: int) -> None:
        task = self._workers.pop(guild_id, None)
        if task and not task.done():
            task.cancel()
            logger.info(f"[{guild_id}] Cancelled previous YouTube prefetch.")

    def _channel(self, guild_id: int, state: dict):
        guild = self.bot.get_guild(guild_id)
        channel_id = state.get('text_channel_id')
        if not guild or not channel_id:
            return None
        channel = guild.get_channel(channel_id)
        return channel if isinstance(channel, discord.TextChannel) else None

    def _progress_embed(self, entry: dict, index: int, total: int, pct: float,
                        *, done: bool = False, note: str = '') -> discord.Embed:
        """The live download card: stage, bar and where the track sits in the queue."""
        title = ui.truncate(entry.get('title') or 'YouTube audio', 90)
        idx = f"track {index}/{total}" if total > 1 else "single track"
        if done:
            return ui.notice("Ready to play", f"**{title}**\n{ui.icon('disc')} {idx} · {note or 'cached on disk'}",
                             kind='live', footer="Local playback — no buffering, no expiry")
        return ui.base_embed(
            title=f"{ui.icon('download')} Preparing audio",
            description=(f"**{title}**\n{ui.icon('clock')} {idx}\n\n"
                         f"{ui.bar(pct, 16)} `{ui.pct_label(pct)}`"),
            colour_name='info',
            thumbnail=f"https://i.ytimg.com/vi/{entry.get('id')}/hqdefault.jpg" if entry.get('id') else None,
            footer="yt-dlp → mp3 · first play downloads, replays are instant")

    async def _download_entry(self, channel, entry: dict, index: int, total: int,
                              final_label: str = "ready") -> str:
        """Downloads one entry, editing a progress message while it runs."""
        box = {'pct': 0.0}
        message = None
        if channel is not None:
            try:
                message = await channel.send(embed=self._progress_embed(entry, index, total, 0.0))
            except discord.HTTPException:
                message = None

        stop = asyncio.Event()

        async def reporter():
            last = None
            while not stop.is_set():
                embed = self._progress_embed(entry, index, total, box['pct'])
                if embed.description != last and message is not None:
                    try:
                        await message.edit(embed=embed)
                    except discord.HTTPException:
                        pass
                    last = embed.description
                try:
                    await asyncio.wait_for(stop.wait(), timeout=2.0)
                except asyncio.TimeoutError:
                    pass

        reporter_task = asyncio.create_task(reporter())
        try:
            path = await asyncio.to_thread(
                ytcache.download_mp3, entry['id'], entry['url'],
                lambda pct: box.__setitem__('pct', float(pct)))
        finally:
            stop.set()
            await asyncio.gather(reporter_task, return_exceptions=True)

        if message is not None:
            try:
                await message.edit(embed=self._progress_embed(entry, index, total, 100.0,
                                                              done=True, note=final_label))
            except discord.HTTPException:
                pass
        return path

    def _start_prefetch(self, guild_id: int, entries: list, session: object, channel) -> None:
        """Downloads the rest of the playlist in the background, in order."""
        if not entries:
            return

        async def run():
            total = len(entries)
            for i, entry in enumerate(entries, start=1):
                state = self.bot.guild_states.get(guild_id) or {}
                if state.get('yt_session') is not session:
                    logger.info(f"[{guild_id}] Prefetch stopped: session superseded.")
                    return
                if ytcache.is_cached(entry['id']):
                    ytcache.touch(entry['id'])
                    continue
                try:
                    await self._download_entry(channel, entry, i, total, final_label="cached")
                except Exception as e:  # noqa: BLE001 — one bad track must not kill the queue
                    logger.warning(f"[{guild_id}] Prefetch failed for {entry.get('id')}: {e}")
            logger.info(f"[{guild_id}] Prefetch finished for {total} track(s).")

        self._workers[guild_id] = asyncio.create_task(run())

    # ------------------------------------------------------------------ commands
    @commands.hybrid_command(name="yt", aliases=["youtube"],
                             description="Play YouTube audio (link or search). Playlists queue up.")
    @discord.app_commands.describe(target="A YouTube link (video or playlist), or words to search for")
    async def yt(self, ctx: commands.Context, *, target: str):
        if not ctx.guild:
            await ctx.send("Not usable outside servers.", ephemeral=True)
            return
        if not getattr(ctx.author, 'voice', None) or not ctx.author.voice or not ctx.author.voice.channel:
            await ctx.send("Join a voice channel first.", ephemeral=True)
            return

        playback = self.bot.get_cog('Playback')
        if not playback:
            await ctx.send("Playback engine isn't loaded — try again in a moment.")
            return

        if ctx.interaction:
            await ctx.defer(ephemeral=False)

        guild_id = ctx.guild.id
        self._cancel_worker(guild_id)
        state = self.bot.guild_states.setdefault(guild_id, {})
        state.pop('yt_queue', None)
        state.pop('yt_session', None)

        # 1) classify the request (video, playlist, or search) — no download yet
        try:
            info = await asyncio.to_thread(probe_target, target, MAX_PLAYLIST)
        except YouTubeError as e:
            await ctx.send(embed=ui.error_embed("YouTube couldn't read that", str(e)))
            return
        except Exception:
            logger.exception("Unexpected YouTube probe failure")
            await ctx.send(embed=ui.error_embed("YouTube is unreachable", "Something went wrong while resolving that link.",
                                                hint="Try again in a moment, or use /play for radio."))
            return

        entries = info['entries']
        total = len(entries)
        first = entries[0]

        # 2) download the first track (a cache hit returns instantly)
        try:
            path = await self._download_entry(ctx.channel, first, 1, total)
        except RuntimeError as e:
            await ctx.send(embed=ui.error_embed("Download failed", str(e)))
            return

        # 3) play from disk: no network, no probe, no start-timeout
        session = object()
        state['yt_session'] = session
        state['yt_queue'] = entries[1:]
        result = await playback.ensure_voice_and_play(
            guild_id,
            ctx.author.voice.channel.id,
            ctx.channel.id,
            path,
            f"YT: {first['title'][:80]}",
            ctx.author.id,
            is_manual_play=True,
            local_file=path,
            local_loop=False,
            skip_probe=True,
        )
        if not result.startswith("▶️"):
            state['yt_queue'] = []
            await ctx.send(result)
            return

        # 4) announce, then fetch the rest in the background
        first_entry = entries[0]
        embed = ui.base_embed(
            title=f"{ui.icon('play')} Now playing from YouTube",
            description=f"**{ui.truncate(first_entry['title'], 90)}**",
            colour_name='live',
            thumbnail=f"https://i.ytimg.com/vi/{first_entry.get('id')}/hqdefault.jpg" if first_entry.get('id') else None,
            footer="/stop ends it · /yt adds another · replays load from cache")
        if info['kind'] == 'playlist':
            ui.add_field(embed, f"{ui.icon('list')} Playlist", ui.truncate(info['title'], 90), inline=False)
        duration = first_entry.get('duration')
        if duration:
            ui.add_field(embed, f"{ui.icon('clock')} Length", ui.duration(duration), inline=True)
        if first_entry.get('uploader'):
            ui.add_field(embed, f"{ui.icon('mic')} Channel", ui.truncate(first_entry['uploader'], 60), inline=True)
        if total > 1:
            ui.add_field(embed, f"{ui.icon('download')} Queue", f"**{total - 1}** more queued\ndownloading to cache", inline=True)
        await ctx.send(embed=embed)

        if total > 1:
            self._start_prefetch(guild_id, entries[1:], session, ctx.channel)

    # ------------------------------------------------------------------ queue
    async def play_next(self, guild_id: int) -> bool:
        """Plays the next queued track. Called by the playback 'after' handler."""
        state = self.bot.guild_states.get(guild_id) or {}
        queue = list(state.get('yt_queue') or [])
        if not queue:
            return False

        entry = queue.pop(0)
        state['yt_queue'] = queue

        playback = self.bot.get_cog('Playback')
        if not playback:
            return False

        channel = self._channel(guild_id, state)
        path = ytcache.path_for(entry['id'])
        if not ytcache.is_cached(entry['id']):
            try:
                path = await self._download_entry(channel, entry, 1, len(queue) + 1)
            except Exception as e:  # noqa: BLE001 — skip a broken track, keep the queue moving
                logger.warning(f"[{guild_id}] Skipping {entry.get('id')}: {e}")
                if channel is not None:
                    try:
                        await channel.send(f"⚠️ Skipping `{entry['title'][:60]}` — {e}")
                    except discord.HTTPException:
                        pass
                return await self.play_next(guild_id)

        result = await playback.ensure_voice_and_play(
            guild_id,
            state.get('voice_channel_id'),
            state.get('text_channel_id'),
            path,
            f"YT: {entry['title'][:80]}",
            state.get('requester_id'),
            is_manual_play=True,
            local_file=path,
            local_loop=False,
            skip_probe=True,
        )
        if not result.startswith("▶️"):
            logger.warning(f"[{guild_id}] play_next failed to start: {result}")
            return False

        # Keep one track downloading ahead of the player.
        session = state.get('yt_session')
        worker = self._workers.get(guild_id)
        if session is not None and (worker is None or worker.done()):
            self._start_prefetch(guild_id, queue[1:], session, channel)
        return True


async def setup(bot: RadioBot):
    await bot.add_cog(YouTube(bot))
