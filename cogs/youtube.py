# ./discord-radio-bot-modular/cogs/youtube.py
"""/yt — play YouTube audio in voice.

Resolution happens in a worker thread (yt-dlp is a blocking subprocess); playback
then reuses the radio pipeline, so volume, pause/resume, /sleep, the watchdog and
/stop all behave identically to a station.
"""

import asyncio
import logging

import discord
from discord.ext import commands

from core.bot import RadioBot
from core.youtube import YouTubeError, format_duration, is_youtube_url, resolve

logger = logging.getLogger('discord_bot.cogs.youtube')


class YouTube(commands.Cog):
    """YouTube playback."""

    def __init__(self, bot: RadioBot):
        self.bot = bot
        logger.info("YouTube Cog initialized.")

    @commands.hybrid_command(name="yt", aliases=["youtube"],
                             description="Play audio from a YouTube link (or search words).")
    @discord.app_commands.describe(target="A YouTube link, or words to search for")
    async def yt(self, ctx: commands.Context, *, target: str):
        if not ctx.guild:
            await ctx.send("Not usable outside servers.", ephemeral=True)
            return
        if not getattr(ctx.author, "voice", None) or not ctx.author.voice or not ctx.author.voice.channel:
            await ctx.send("Join a voice channel first.", ephemeral=True)
            return

        playback = self.bot.get_cog('Playback')
        if not playback:
            await ctx.send("Playback engine isn't loaded — try again in a moment.")
            return

        if ctx.interaction:
            await ctx.defer(ephemeral=False)

        try:
            info = await asyncio.to_thread(resolve, target)
        except YouTubeError as e:
            await ctx.send(f"❌ {e}")
            return
        except Exception:
            logger.exception("Unexpected yt-dlp failure")
            await ctx.send("❌ Something went wrong while talking to YouTube.")
            return

        title = info['title'][:90]
        state = self.bot.guild_states.setdefault(ctx.guild.id, {})
        state['yt_target'] = target  # informational: what was asked for
        state['yt_url'] = info.get('webpage_url') or (target if is_youtube_url(target) else '')

        result = await playback.ensure_voice_and_play(
            ctx.guild.id,
            ctx.author.voice.channel.id,
            ctx.channel.id,
            info['url'],
            f"YT: {title}",
            ctx.author.id,
            is_manual_play=True,
            skip_probe=True,   # yt-dlp already validated the URL; a ranged probe can 403
        )

        if not result.startswith("▶️"):
            await ctx.send(result)
            return

        bits = []
        if info.get('is_live'):
            bits.append("🔴 LIVE")
        else:
            duration = format_duration(info.get('duration'))
            if duration:
                bits.append(f"⏱️ {duration}")
        if info.get('uploader'):
            bits.append(info['uploader'][:60])
        suffix = f"\n-# {' · '.join(bits)}" if bits else ""
        await ctx.send(f"▶️ **{title}**{suffix}\n`/stop` to end it.")


async def setup(bot: RadioBot):
    await bot.add_cog(YouTube(bot))
