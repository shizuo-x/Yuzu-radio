# ./discord-radio-bot-modular/cogs/padoru.py
"""Merry Christmas: /padoru loops the bundled Padoru Padoru MP3 forever.

The audio is a local file in assets/padoru.mp3, so playback goes through the
same state machine as a stream but with `local_file` set: the pre-flight probe
and the ICY metadata loop both skip it, and FFmpeg loops it with -stream_loop -1.
"""

import logging
import os

import discord
from discord.ext import commands

from core.bot import RadioBot

logger = logging.getLogger('discord_bot.cogs.padoru')

ASSETS_DIR = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), 'assets')
PADORU_FILE = os.path.join(ASSETS_DIR, 'padoru.mp3')
PADORU_TITLE = 'Padoru Padoru 🎄'


class Padoru(commands.Cog):
    """Seasonal chaos, on demand."""

    def __init__(self, bot: RadioBot):
        self.bot = bot
        if not os.path.exists(PADORU_FILE):
            logger.warning(f"Padoru cog: audio missing at {PADORU_FILE} (/padoru will refuse).")
        else:
            logger.info(f"Padoru cog ready: {os.path.basename(PADORU_FILE)} "
                        f"({os.path.getsize(PADORU_FILE) // 1024} KB)")

    @commands.hybrid_command(name="padoru", description="Padoru padoru padoru padoru — loops forever.")
    async def padoru(self, ctx: commands.Context):
        if not ctx.guild:
            await ctx.send("Not usable outside servers.", ephemeral=True)
            return
        if not ctx.author.voice or not ctx.author.voice.channel:
            await ctx.send("Join a voice channel first — padoru needs an audience.", ephemeral=True)
            return
        if not os.path.exists(PADORU_FILE):
            await ctx.send("🎄 The Padoru audio isn't in the image (`assets/padoru.mp3`).")
            return

        playback = self.bot.get_cog('Playback')
        if not playback:
            await ctx.send("Playback engine isn't loaded — try again in a moment.")
            return

        if ctx.interaction:
            await ctx.defer(ephemeral=False)

        # Padoru supersedes any /yt queue.
        _state = self.bot.guild_states.setdefault(ctx.guild.id, {})
        _state.pop('yt_queue', None)
        _state['yt_session'] = None

        result = await playback.ensure_voice_and_play(
            ctx.guild.id,
            ctx.author.voice.channel.id,
            ctx.channel.id,
            PADORU_FILE,
            PADORU_TITLE,
            ctx.author.id,
            is_manual_play=True,
            local_file=PADORU_FILE,
        )
        if not result.startswith("▶️"):
            await ctx.send(result)
            return
        await ctx.send("🎄 **Padoru padoru padoru padoru** — looping forever. `/stop` to end the festivities.")


async def setup(bot: RadioBot):
    await bot.add_cog(Padoru(bot))
