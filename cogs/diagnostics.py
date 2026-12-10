# ./discord-radio-bot-modular/cogs/diagnostics.py
"""Owner-only diagnostics: /stats."""

import logging
import time

import discord
from discord.ext import commands

import config
from core.bot import RadioBot

logger = logging.getLogger('discord_bot.cogs.diagnostics')


class Diagnostics(commands.Cog):
    """Owner-only health and usage snapshot."""

    def __init__(self, bot: RadioBot):
        self.bot = bot
        self.started_at = time.time()

    def _is_owner(self, user) -> bool:
        """Hard-coded owner first (config.BOT_OWNER_ID), bot.is_owner() as secondary OR."""
        return (getattr(user, 'id', None) == getattr(config, 'BOT_OWNER_ID', None))

    async def cog_check(self, ctx: commands.Context) -> bool:
        if self._is_owner(ctx.author):
            return True
        try:
            return await self.bot.is_owner(ctx.author)
        except Exception:
            return False

    @commands.hybrid_command(name="stats", description="[Owner only] Bot diagnostics snapshot.")
    async def stats(self, ctx: commands.Context):
        if not self._is_owner(ctx.author) and not await self.bot.is_owner(ctx.author):
            await ctx.send("Owner only.", ephemeral=True)
            return

        sm = self.bot.station_manager
        playback = self.get_playback()
        health = getattr(playback, 'health', None) if playback else None

        uptime = int(time.time() - self.started_at)
        h, rem = divmod(uptime, 3600)
        m, s = divmod(rem, 60)

        states = self.bot.guild_states or {}
        playing = 0
        for guild_id, state in states.items():
            guild = self.bot.get_guild(guild_id)
            vc = guild.voice_client if guild else None
            if vc and vc.is_connected() and (vc.is_playing() or vc.is_paused()):
                playing += 1

        cache_age = time.time() - (sm.last_fetch or 0) if getattr(sm, 'last_fetch', 0) else None

        embed = discord.Embed(title="📊 Yuzu diagnostics", color=discord.Color.blurple())
        embed.add_field(name="Uptime", value=f"{h}h {m}m {s}s", inline=True)
        embed.add_field(name="Guilds", value=str(len(self.bot.guilds)), inline=True)
        embed.add_field(name="Active players", value=f"{playing}/{len(states)}", inline=True)

        embed.add_field(name="Stations", value=str(len(sm.get_all_stations())), inline=True)
        embed.add_field(name="Source", value=str(getattr(sm, 'source', '?')), inline=True)
        embed.add_field(name="Endpoint",
                        value=f"`{getattr(sm, 'last_pb_url', None) or 'local json'}`", inline=True)

        if health is not None:
            hs = health.stats()
            embed.add_field(name="Health cache",
                            value=f"known {hs['known']} · alive {hs['alive']} · dead {hs['dead']}",
                            inline=False)
        if cache_age is not None:
            embed.add_field(name="Cache age", value=f"{int(cache_age)}s", inline=True)

        try:
            embed.add_field(name="Voice", value=f"{discord.__version__} (discord.py)", inline=True)
            embed.add_field(name="Latency", value=f"{round(self.bot.latency * 1000)} ms", inline=True)
        except Exception:
            pass

        await ctx.send(embed=embed)

    def get_playback(self):
        try:
            return self.bot.get_cog('Playback')
        except Exception:
            return None


async def setup(bot: RadioBot):
    await bot.add_cog(Diagnostics(bot))
