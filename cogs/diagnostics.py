# ./discord-radio-bot-modular/cogs/diagnostics.py
"""Owner-only diagnostics: /stats."""

import logging
import shutil
import sys
import time

import discord
from discord.ext import commands

import config
from core import ui
from core.bot import RadioBot
from core import votes


def _davey_ok() -> bool:
    """True when the DAVE/E2EE extension that keeps voice audible is installed."""
    try:
        import davey  # noqa: F401
        return True
    except Exception:
        return False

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

        raw_latency = self.bot.latency
        latency_ms = 9999 if raw_latency != raw_latency else round(raw_latency * 1000)
        grade_text, grade_colour = ui.latency_grade(latency_ms)
        embed = ui.base_embed(
            title=f"{ui.icon('chart')} Yuzu Diagnostics",
            description=f"{ui.icon('satellite')} Live snapshot · **v{getattr(config, 'VERSION', '2.0')}** · {ui.icon('clock')} up {ui.duration(uptime)}",
            colour_name=grade_colour,
            thumbnail=getattr(getattr(self.bot.user, 'display_avatar', None), 'url', None),
            footer=f"{ui.icon('shield')} Owner-only · gateway {discord.__version__}")

        ui.add_field(embed, f"{ui.icon('signal')} Latency", f"**{grade_text}**", inline=True)
        ui.add_field(embed, f"{ui.icon('radio')} Active players",
                     f"**{playing}** / {len(states)} guild(s)\n{len(self.bot.guilds)} server(s)", inline=True)
        ui.add_field(embed, f"{ui.icon('database')} Catalog",
                     f"**{ui.fmt_int(len(sm.get_all_stations()))}** stations\nsource `{getattr(sm, 'source', '?')}`", inline=True)

        if health is not None:
            hs = health.stats()
            ui.add_field(embed, f"{ui.icon('health')} Station health", ui.health_bar(hs['alive'], hs['known']), inline=True)
            ui.add_field(embed, f"{ui.icon('cross')} Dead links", f"**{hs['dead']}** blacklisted\nskipped by failover", inline=True)
            if cache_age is not None:
                ui.add_field(embed, f"{ui.icon('clock')} Health sweep",
                             f"last probe **{ui.duration(cache_age)}** ago", inline=True)

        ui.add_field(embed, f"{ui.icon('database')} PocketBase",
                     f"`{ui.truncate(getattr(sm, 'last_pb_url', None) or 'local json', 80)}`", inline=False)

        try:
            vote_totals = votes.totals()
            top_rows = ", ".join(f"{ui.truncate(n, 24)} {s:+d}" for n, s in votes.top(3)) or "no votes yet"
            ui.add_field(embed, f"{ui.icon('trophy')} Community votes",
                         f"{ui.icon('up')} {vote_totals['up']} · {ui.icon('down')} {vote_totals['down']} · "
                         f"{vote_totals['stations']} station(s)\n{top_rows}", inline=False)
        except Exception:
            pass

        ui.add_field(embed, f"{ui.icon('gear')} Runtime",
                     f"python {sys.version.split()[0]} · ffmpeg {'ok' if shutil.which('ffmpeg') else 'missing'}"
                     f" · davey {'ok' if _davey_ok() else 'missing'}", inline=False)

        await ctx.send(embed=embed)

    def get_playback(self):
        try:
            return self.bot.get_cog('Playback')
        except Exception:
            return None


async def setup(bot: RadioBot):
    await bot.add_cog(Diagnostics(bot))
