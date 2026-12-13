# ./discord-radio-bot-modular/cogs/controls.py
"""Player controls that sit beside /play: volume, pause, resume and a sleep timer."""

import asyncio
import logging
import re
from typing import Optional

import discord
from discord.ext import commands

import config
from core.bot import RadioBot
from core import ui

logger = logging.getLogger('discord_bot.cogs.controls')

MAX_VOLUME = 200  # percent
_DURATION_RE = re.compile(r'(?i)\s*(\d+)\s*([smh]?)')


def parse_duration(text: str) -> Optional[int]:
    """Parses '30m', '1h', '90s', '45' (bare = minutes) into seconds.

    Returns None when nothing parseable is present.
    """
    if not text:
        return None
    total = 0
    found = False
    for value, unit in _DURATION_RE.findall(text):
        if not value:
            continue
        found = True
        n = int(value)
        unit = (unit or 'm').lower()
        total += n * {'s': 1, 'm': 60, 'h': 3600}[unit]
    return total if found and total > 0 else None


def format_duration(seconds: int) -> str:
    seconds = int(seconds)
    h, rem = divmod(seconds, 3600)
    m, s = divmod(rem, 60)
    if h:
        return f"{h}h {m}m"
    if m:
        return f"{m}m {s}s" if s else f"{m}m"
    return f"{s}s"


class Controls(commands.Cog):
    """Volume, pause/resume and sleep timer."""

    def __init__(self, bot: RadioBot):
        self.bot = bot
        logger.info("Controls Cog initialized.")

    # --- helpers ---
    def _playing_vc(self, guild):
        vc = guild.voice_client if guild else None
        if vc and vc.is_connected() and (vc.is_playing() or vc.is_paused()):
            return vc
        return None

    @commands.hybrid_command(name="volume", description="Show or set playback volume (0-200%).")
    @discord.app_commands.describe(level="Volume percent, e.g. 60. Omit to see the current level.")
    async def volume(self, ctx: commands.Context, level: Optional[int] = None):
        if not ctx.guild:
            await ctx.send("Not usable outside servers.", ephemeral=True)
            return

        state = self.bot.guild_states.setdefault(ctx.guild.id, {})
        vc = self._playing_vc(ctx.guild)

        if level is None:
            current = int(round(float(state.get('volume', 1.0)) * 100))
            embed = ui.notice("Volume", f"{ui.bar(current, 16)} `{current}%`\n"
                                        f"Set it with `/volume 1-{MAX_VOLUME}`, or use the buttons on `/setup`.",
                              kind='brand')
            await ctx.send(embed=embed)
            return

        level = max(0, min(MAX_VOLUME, int(level)))
        state['volume'] = level / 100.0
        self.bot.save_state()

        applied = False
        if vc and getattr(vc.source, 'volume', None) is not None:
            try:
                vc.source.volume = state['volume']
                applied = True
            except Exception as e:
                logger.warning(f"[{ctx.guild.id}] Could not apply volume: {e}")

        if applied:
            embed = ui.notice("Volume set", f"{ui.bar(level, 16)} `{level}%`\nApplied live.", kind='live')
        else:
            embed = ui.notice("Volume saved", f"{ui.bar(level, 16)} `{level}%`\n"
                                              f"{ui.icon('info')} Applies from the next track.",
                              kind='info')
        await ctx.send(embed=embed)

        panel = self.bot.get_cog('Panel')  # keep the shared /setup panel truthful
        if panel is not None:
            try:
                await panel.refresh(ctx.guild.id)
            except Exception as e:
                logger.warning(f"[{ctx.guild.id}] Panel refresh after /volume failed: {e}")

    @commands.hybrid_command(name="pause", description="Pauses the current stream.")
    async def pause(self, ctx: commands.Context):
        if not ctx.guild:
            await ctx.send("Not usable outside servers.", ephemeral=True)
            return
        vc = self._playing_vc(ctx.guild)
        if not vc or not vc.is_playing():
            await ctx.send("Nothing is playing right now.")
            return
        vc.pause()
        logger.info(f"[{ctx.guild.id}] Paused by {ctx.author}.")
        name = (self.bot.guild_states.get(ctx.guild.id) or {}).get('stream_name', 'the stream')
        await ctx.send(embed=ui.notice("Paused", f"{ui.icon('pause')} **{ui.truncate(name, 80)}** held mid-stream.\n"
                                                  f"`/resume` picks it back up.", kind='paused'))

    @commands.hybrid_command(name="resume", description="Resumes a paused stream.")
    async def resume(self, ctx: commands.Context):
        if not ctx.guild:
            await ctx.send("Not usable outside servers.", ephemeral=True)
            return
        vc = self._playing_vc(ctx.guild)
        if not vc or not vc.is_paused():
            await ctx.send("Playback is not paused.")
            return
        vc.resume()
        logger.info(f"[{ctx.guild.id}] Resumed by {ctx.author}.")
        name = (self.bot.guild_states.get(ctx.guild.id) or {}).get('stream_name', 'the stream')
        await ctx.send(embed=ui.notice("Resumed", f"{ui.icon('play')} **{ui.truncate(name, 80)}** is live again.",
                                       kind='live'))

    @commands.hybrid_command(name="sleep", description="Stops playback after a delay, e.g. /sleep 30m.")
    @discord.app_commands.describe(duration="How long to keep playing: 30m, 1h30m, 90s. Use 'off' to cancel.")
    async def sleep(self, ctx: commands.Context, duration: str = "30m"):
        if not ctx.guild:
            await ctx.send("Not usable outside servers.", ephemeral=True)
            return

        guild_id = ctx.guild.id
        state = self.bot.guild_states.setdefault(guild_id, {})
        loop = asyncio.get_running_loop()

        if duration.strip().lower() in ("off", "cancel", "stop", "none"):
            cancelled = self._cancel_sleep(guild_id)
            await ctx.send(embed=ui.notice("Sleep timer cancelled" if cancelled else "No sleep timer",
                                           "Playback will keep going." if cancelled else "Nothing was scheduled.",
                                           kind='info'))
            return

        seconds = parse_duration(duration)
        if not seconds:
            await ctx.send("Couldn't read that duration. Try `30m`, `1h`, or `90s`.")
            return

        self._cancel_sleep(guild_id)
        ends_at = loop.time() + seconds
        state['sleep_until'] = ends_at
        state['sleep_task'] = asyncio.create_task(self._sleep_then_stop(guild_id, seconds, ends_at))
        logger.info(f"[{guild_id}] Sleep timer set for {seconds}s.")
        import time as _time
        embed = ui.notice("Sleep timer set",
                          f"{ui.icon('moon')} Playback stops in **{format_duration(seconds)}**\n"
                          f"{ui.icon('clock')} {ui.relative(_time.time() + seconds)} · cancel with `/sleep off`",
                          kind='info')
        await ctx.send(embed=embed)

    def _cancel_sleep(self, guild_id: int) -> bool:
        state = self.bot.guild_states.get(guild_id)
        if not state:
            return False
        task = state.get('sleep_task')
        had = bool(task and not task.done())
        if had and task is not asyncio.current_task():
            task.cancel()
        state['sleep_task'] = None
        state['sleep_until'] = None
        return had

    async def _sleep_then_stop(self, guild_id: int, seconds: int, ends_at: float):
        try:
            await asyncio.sleep(seconds)
        except asyncio.CancelledError:
            return

        state = self.bot.guild_states.get(guild_id)
        if not state or state.get('sleep_until') != ends_at:
            return  # superseded by a newer timer or cancelled

        state['sleep_task'] = None
        state['sleep_until'] = None
        playback = self.bot.get_cog('Playback')
        if not playback:
            logger.warning(f"[{guild_id}] Sleep timer fired but Playback cog is missing.")
            return
        await playback._stop_command_logic(guild_id)
        guild = self.bot.get_guild(guild_id)
        channel = guild.get_channel(state.get('text_channel_id')) if guild and state.get('text_channel_id') else None
        if channel:
            try:
                await channel.send("🌙 Sleep timer finished — playback stopped.")
            except discord.HTTPException:
                pass


async def setup(bot: RadioBot):
    await bot.add_cog(Controls(bot))
