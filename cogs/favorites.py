# ./discord-radio-bot-modular/cogs/favorites.py
"""Per-user favourite stations (/fav, /unfav, /favs).

Uses stdlib sqlite3 through asyncio.to_thread instead of aiosqlite: identical
behaviour inside Docker, but it also runs on the dev box where aiosqlite is the
Docker-only dependency.
"""

import asyncio
import logging
import os
import sqlite3
import time

import discord
from discord.ext import commands

import config
from core.bot import RadioBot
from core import ui

logger = logging.getLogger('discord_bot.cogs.favorites')

FAVS_DB = os.path.join(config.DATA_DIR, 'favs.db')
MAX_FAVS = 25  # Discord select limit


def _connect() -> sqlite3.Connection:
    os.makedirs(os.path.dirname(FAVS_DB) or '.', exist_ok=True)
    conn = sqlite3.connect(FAVS_DB)
    conn.execute("""CREATE TABLE IF NOT EXISTS favorites (
                        user_id TEXT NOT NULL,
                        station_name TEXT NOT NULL,
                        station_id TEXT,
                        added INTEGER NOT NULL,
                        PRIMARY KEY (user_id, station_name))""")
    return conn


# --- sync helpers (run in a worker thread) ---
def _add(user_id: str, station_name: str, station_id: str) -> str:
    conn = _connect()
    try:
        count = conn.execute("SELECT COUNT(*) FROM favorites WHERE user_id=?",
                             (user_id,)).fetchone()[0]
        exists = conn.execute("SELECT 1 FROM favorites WHERE user_id=? AND station_name=?",
                              (user_id, station_name)).fetchone()
        if exists:
            return "exists"
        if count >= MAX_FAVS:
            return "full"
        conn.execute("INSERT OR REPLACE INTO favorites VALUES (?,?,?,?)",
                     (user_id, station_name, station_id, int(time.time())))
        conn.commit()
        return "added"
    finally:
        conn.close()


def _remove(user_id: str, station_name: str) -> bool:
    conn = _connect()
    try:
        cur = conn.execute("DELETE FROM favorites WHERE user_id=? AND station_name=?",
                           (user_id, station_name))
        conn.commit()
        return cur.rowcount > 0
    finally:
        conn.close()


def _list(user_id: str) -> list:
    conn = _connect()
    try:
        rows = conn.execute(
            "SELECT station_name, station_id FROM favorites WHERE user_id=? "
            "ORDER BY added DESC LIMIT ?", (user_id, MAX_FAVS)).fetchall()
        return rows
    finally:
        conn.close()


class Favorites(commands.Cog):
    """Save and replay your stations."""

    def __init__(self, bot: RadioBot):
        self.bot = bot
        logger.info("Favorites Cog initialized.")

    def _resolve(self, query: str):
        """Returns (canonical_name, station_data) for user input, or (None, None)."""
        if not query:
            return None, None
        name, data = self.bot.station_manager.get_by_id(query)
        if data:
            return name, data
        return self.bot.station_manager.fuzzy_find_station(query)

    def _current_station(self, guild_id):
        state = self.bot.guild_states.get(guild_id) or {}
        if state.get('local_file'):
            return None
        return state.get('stream_name')

    @commands.hybrid_command(name="fav", description="Save a station to your favourites.")
    @discord.app_commands.describe(station="Station name or ID. Omit to save what's playing.")
    async def fav(self, ctx: commands.Context, *, station: str = None):
        if not ctx.guild:
            await ctx.send("Not usable outside servers.", ephemeral=True)
            return

        query = station or self._current_station(ctx.guild.id)
        if not query:
            await ctx.send("Nothing is playing — give me a station name or ID.")
            return

        name, data = self._resolve(query)
        if not data:
            await ctx.send(f"I couldn't find a station matching `{query}`.")
            return

        station_name = name or query
        station_id = (data or {}).get('station_id', '')
        result = await asyncio.to_thread(_add, str(ctx.author.id), station_name, station_id)

        if result == "added":
            await ctx.send(embed=ui.notice("Saved to favourites",
                                           f"{ui.icon('star')} **{ui.escape_md(ui.clean_text(station_name))}**\n"
                                           f"Play it any time from `/favs`.",
                                           kind='gold'))
        elif result == "exists":
            await ctx.send(embed=ui.notice("Already saved",
                                           f"**{ui.escape_md(ui.clean_text(station_name))}** is already in your list.",
                                           kind='info'))
        else:
            await ctx.send(embed=ui.notice("Favourites full",
                                           f"You can keep **{MAX_FAVS}** stations. Free a slot with `/unfav`.",
                                           kind='warning'))

    @commands.hybrid_command(name="unfav", description="Remove a station from your favourites.")
    @discord.app_commands.describe(station="Station name or ID. Omit to remove what's playing.")
    async def unfav(self, ctx: commands.Context, *, station: str = None):
        if not ctx.guild:
            await ctx.send("Not usable outside servers.", ephemeral=True)
            return

        query = station or self._current_station(ctx.guild.id)
        if not query:
            await ctx.send("Nothing is playing — give me a station name or ID.")
            return

        name, _ = self._resolve(query)
        station_name = name or query
        removed = await asyncio.to_thread(_remove, str(ctx.author.id), station_name)
        if removed:
            await ctx.send(embed=ui.notice("Removed",
                                           f"**{ui.escape_md(ui.clean_text(station_name))}** is out of your favourites.",
                                           kind='live'))
        else:
            await ctx.send(embed=ui.notice("Not in favourites",
                                           f"**{ui.escape_md(ui.clean_text(station_name))}** wasn't saved.",
                                           kind='info'))

    @commands.hybrid_command(name="favs", description="List your favourite stations.")
    async def favs(self, ctx: commands.Context):
        if not ctx.guild:
            await ctx.send("Not usable outside servers.", ephemeral=True)
            return

        rows = await asyncio.to_thread(_list, str(ctx.author.id))
        if not rows:
            embed = ui.notice("No favourites yet",
                              f"Play something you like, then run `/fav` to pin it here.\n"
                              f"{ui.icon('star')} Your list is private and click-to-play.",
                              kind='gold')
            await ctx.send(embed=embed)
            return

        lines = []
        for i, (name, sid) in enumerate(rows[:25], start=1):
            resolved_name, data = self._resolve(sid or name) if sid else (name, self.bot_station(name))
            data = data or {}
            country = (data.get('country') or '').strip()
            badge = ui.flag(country) if country else ui.icon('dot')
            tags = ui.chips(data.get('tags') or [], limit=2)
            tail = f"  ·  {tags}" if tags else ''
            lines.append(f"`{i:02d}` {badge} **{ui.truncate(name, 60)}**{tail}")

        embed = ui.base_embed(
            title=f"{ui.icon('star')} Your Favourites",
            description=(f"**{len(rows)}** station(s) saved\n\n" + "\n".join(lines)),
            colour_name='gold',
            footer="Pick one from the menu below · /fav saves the current station")
        view = FavoritesView(self, rows, ctx.author.id)
        await ctx.send(embed=embed, view=view)

    def bot_station(self, name: str):
        """Station record for a favourite name, or {} when it vanished."""
        try:
            return self.bot.station_manager.get_station(name) or {}
        except Exception:
            return {}


class FavoritesView(discord.ui.View):
    """Pick a favourite to play."""

    def __init__(self, cog: Favorites, rows: list, author_id: int):
        super().__init__(timeout=120)
        self.cog = cog
        self.author_id = author_id
        options = []
        for name, sid in rows[:25]:
            label = ui.station_option_label(name, {})
            options.append(discord.SelectOption(label=label, value=(sid or name)[:100]))
        select = discord.ui.Select(placeholder="Play a favourite…", options=options)
        select.callback = self._on_select
        self.add_item(select)

    async def interaction_check(self, interaction: discord.Interaction) -> bool:
        if interaction.user.id != self.author_id:
            await interaction.response.send_message("This menu belongs to someone else.", ephemeral=True)
            return False
        return True

    async def _on_select(self, interaction: discord.Interaction):
        value = interaction.data['values'][0]
        name, data = self.cog._resolve(value)
        if not data:
            await interaction.response.send_message("That station is no longer available.", ephemeral=True)
            return
        if not interaction.user.voice or not interaction.user.voice.channel:
            await interaction.response.send_message("Join a voice channel first.", ephemeral=True)
            return

        await interaction.response.defer()
        playback = self.cog.bot.get_cog('Playback')
        if not playback:
            await interaction.followup.send("Playback engine isn't ready.", ephemeral=True)
            return
        result = await playback._play_command_logic(
            interaction.guild.id, interaction.user, interaction.channel.id,
            interaction.user.voice.channel, data.get('station_id') or name)
        await interaction.followup.send(result)


async def setup(bot: RadioBot):
    await bot.add_cog(Favorites(bot))
