# ./cogs/panel.py
"""Persistent playback control panel (`/setup`).

A single message in a channel with buttons that **anyone** in the guild can press
(the `/list` browser is author-locked on purpose; this panel deliberately is not).
Buttons survive bot restarts because the view is registered as a persistent view
with stable custom_ids — see `setup()` at the bottom of this file.

Design rules kept from the rest of the bot:
- every action relays to `cogs/playback.py`'s frozen API, never re-implements it;
- a panel edit must never break playback, so refresh is wrapped in try/except;
- panel state lives in `data/panels.json` (bind-mounted, survives a rebuild).
"""

import json
import logging
import os
import random
from typing import Callable, Dict, List, Optional, Tuple

import discord
from discord.ext import commands

import config
from core.bot import RadioBot
from core import ui
from cogs.controls import MAX_VOLUME  # 200 — one source of truth for the cap

logger = logging.getLogger('discord_bot.cogs.panel')

PANEL_FILE = os.path.join(config.DATA_DIR, 'panels.json')
VOLUME_STEP = 10  # percent per button press

# Stable custom_ids: changing one orphans every panel already posted in Discord.
CUSTOM_IDS = {
    'play_pause': 'yuzu:panel:play_pause',
    'stop': 'yuzu:panel:stop',
    'next': 'yuzu:panel:next',
    'vol_down': 'yuzu:panel:vol_down',
    'vol_up': 'yuzu:panel:vol_up',
    'now': 'yuzu:panel:now',
    'remove': 'yuzu:panel:remove',
}


# --------------------------------------------------------------------------- #
# Pure helpers (no Discord objects -> unit-testable without a gateway)
# --------------------------------------------------------------------------- #

def clamp_volume(percent: float) -> int:
    """Clamps a volume percentage into [0, MAX_VOLUME]."""
    try:
        value = int(round(float(percent)))
    except (TypeError, ValueError):
        return 100
    return max(0, min(MAX_VOLUME, value))


def step_volume(current_percent: float, delta: int = VOLUME_STEP) -> int:
    """Returns the next clamped volume percentage."""
    return clamp_volume(float(current_percent) + delta)


def playback_status(state: Optional[Dict], *, connected: bool,
                    playing: bool, paused: bool) -> str:
    """One-line human status for the panel embed."""
    state = state or {}
    name = state.get('stream_name')
    if playing and name:
        return f"🎵 Playing **{name}**"
    if paused and name:
        return f"⏸️ Paused **{name}**"
    if connected:
        return "🔌 Connected to voice — nothing playing"
    return "💤 Idle"


def build_panel_embed(bot_name: str, state: Optional[Dict], *,
                      connected: bool, playing: bool, paused: bool) -> discord.Embed:
    """Renders the panel embed for the current guild state."""
    state = state or {}
    status = playback_status(state, connected=connected, playing=playing, paused=paused)
    volume_pct = clamp_volume(float(state.get('volume', 1.0)) * 100)

    colour = discord.Color.green()
    if paused:
        colour = discord.Color.orange()
    elif not playing:
        colour = discord.Color.dark_grey()

    embed = discord.Embed(title="🎛️ Station Control", colour=colour,
                          description=f"{status}\n{ui.bar(volume_pct, 18)} `{volume_pct}%`")
    embed.add_field(name="Volume", value=f"🔊 **{volume_pct}%**", inline=True)
    channel_name = state.get('voice_channel_name')
    embed.add_field(name="Voice", value=f"🔈 {channel_name}" if channel_name else "—",
                    inline=True)
    if playing or paused:
        embed.add_field(name="Uptime", value=f"⏱️ {ui.uptime_since(state.get('playing_since'))}",
                        inline=True)
    country = (state.get('country') or '').strip()
    if country:
        embed.add_field(name="Region", value=ui.country_badge(country), inline=True)
    tags = ui.chips(state.get('tags') or [], limit=3)
    if tags:
        embed.add_field(name="Tags", value=tags, inline=True)
    embed.set_footer(text=f"Anyone can use these buttons · {bot_name}")
    return embed


def pick_next_station(entries: List[Tuple[str, Dict]],
                      current: Optional[str] = None,
                      is_dead: Optional[Callable[[str], bool]] = None,
                      rng: Optional[random.Random] = None) -> Optional[Tuple[str, Dict]]:
    """Chooses a random playable station, preferring a different one than `current`.

    Dead stations are skipped when `is_dead` is supplied; if every candidate is
    dead the unfiltered pool is used rather than refusing to play anything.
    """
    playable = [(name, data) for name, data in entries if data and data.get('url')]
    if not playable:
        return None
    pool = [item for item in playable if item[0] != current] or playable
    if is_dead is not None:
        alive = [item for item in pool if not is_dead(item[0])]
        pool = alive or pool
    chooser = rng or random
    return chooser.choice(pool)


def load_panels(path: str = PANEL_FILE) -> Dict[str, Dict]:
    """Loads the guild_id -> {channel_id, message_id} map, tolerating a bad file."""
    try:
        with open(path, 'r', encoding='utf-8') as fh:
            raw = json.load(fh)
        if not isinstance(raw, dict):
            return {}
        out = {}
        for guild_id, rec in raw.items():
            if not isinstance(rec, dict):
                continue
            try:
                out[str(guild_id)] = {
                    'channel_id': int(rec['channel_id']),
                    'message_id': int(rec['message_id']),
                }
            except (KeyError, TypeError, ValueError):
                continue
        return out
    except FileNotFoundError:
        return {}
    except (OSError, json.JSONDecodeError) as exc:
        logger.warning(f"Could not read {path}: {exc} — starting with no panels.")
        return {}


def save_panels(panels: Dict[str, Dict], path: str = PANEL_FILE):
    """Atomically writes the panel map."""
    tmp = f"{path}.tmp"
    try:
        os.makedirs(os.path.dirname(path) or '.', exist_ok=True)
        with open(tmp, 'w', encoding='utf-8') as fh:
            json.dump(panels, fh, indent=2)
        os.replace(tmp, path)
    except OSError as exc:
        logger.error(f"Could not save {path}: {exc}")


# --------------------------------------------------------------------------- #
# Persistent view
# --------------------------------------------------------------------------- #

class ControlPanelView(discord.ui.View):
    """timeout=None + explicit custom_ids = survives restarts."""

    def __init__(self, cog: 'Panel'):
        super().__init__(timeout=None)
        self.cog = cog

    async def interaction_check(self, interaction: discord.Interaction) -> bool:
        # Deliberately open to everyone in the guild — this is the shared remote.
        return interaction.guild is not None

    @discord.ui.button(style=discord.ButtonStyle.success, emoji="▶️",
                       custom_id=CUSTOM_IDS['play_pause'], row=0)
    async def play_pause(self, interaction: discord.Interaction, button: discord.ui.Button):
        await self.cog.handle_action(interaction, 'play_pause')

    @discord.ui.button(style=discord.ButtonStyle.danger, emoji="⏹️",
                       custom_id=CUSTOM_IDS['stop'], row=0)
    async def stop(self, interaction: discord.Interaction, button: discord.ui.Button):
        await self.cog.handle_action(interaction, 'stop')

    @discord.ui.button(label="Next", style=discord.ButtonStyle.primary, emoji="🔀",
                       custom_id=CUSTOM_IDS['next'], row=0)
    async def next(self, interaction: discord.Interaction, button: discord.ui.Button):
        await self.cog.handle_action(interaction, 'next')

    @discord.ui.button(style=discord.ButtonStyle.secondary, emoji="🔉",
                       custom_id=CUSTOM_IDS['vol_down'], row=1)
    async def vol_down(self, interaction: discord.Interaction, button: discord.ui.Button):
        await self.cog.handle_action(interaction, 'vol_down')

    @discord.ui.button(style=discord.ButtonStyle.secondary, emoji="🔊",
                       custom_id=CUSTOM_IDS['vol_up'], row=1)
    async def vol_up(self, interaction: discord.Interaction, button: discord.ui.Button):
        await self.cog.handle_action(interaction, 'vol_up')

    @discord.ui.button(label="Now Playing", style=discord.ButtonStyle.secondary, emoji="📻",
                       custom_id=CUSTOM_IDS['now'], row=1)
    async def now(self, interaction: discord.Interaction, button: discord.ui.Button):
        await self.cog.handle_action(interaction, 'now')

    @discord.ui.button(label="Remove", style=discord.ButtonStyle.secondary, emoji="✖️",
                       custom_id=CUSTOM_IDS['remove'], row=2)
    async def remove(self, interaction: discord.Interaction, button: discord.ui.Button):
        await self.cog.handle_action(interaction, 'remove')


# --------------------------------------------------------------------------- #
# Cog
# --------------------------------------------------------------------------- #

class Panel(commands.Cog):
    """Posts and maintains the shared control panel."""

    def __init__(self, bot: RadioBot):
        self.bot = bot
        self.panels: Dict[str, Dict] = load_panels()
        self.view = ControlPanelView(self)
        logger.info(f"Panel Cog initialized ({len(self.panels)} saved panel(s)).")

    # --- helpers ---

    def _rec(self, guild_id: int) -> Optional[Dict]:
        return self.panels.get(str(guild_id))

    def _snapshot(self, guild: discord.Guild) -> Dict[str, object]:
        """Reads the live playback state once, so one edit stays internally consistent."""
        state = self.bot.guild_states.get(guild.id, {}) or {}
        vc = guild.voice_client
        connected = bool(vc and vc.is_connected())
        playing = bool(connected and vc.is_playing())
        paused = bool(connected and vc.is_paused())
        if connected and vc.channel is not None:
            state = {**state, 'voice_channel_name': vc.channel.name}
        try:
            station = self.bot.station_manager.get_station(state.get('stream_name')) or {}
            state = {**state, 'country': station.get('country'), 'tags': station.get('tags')}
        except Exception:
            pass
        return {
            'state': state,
            'embed': build_panel_embed(
                self.bot.user.name if self.bot.user else "Yuzu", state,
                connected=connected, playing=playing, paused=paused),
        }

    async def refresh(self, guild_id: int) -> bool:
        """Edits the guild's panel message to match live state. Never raises."""
        rec = self._rec(guild_id)
        if not rec:
            return False
        try:
            guild = self.bot.get_guild(guild_id)
            channel = guild.get_channel(rec['channel_id']) if guild else None
            if not isinstance(channel, discord.TextChannel):
                return False
            message = await channel.fetch_message(rec['message_id'])
            embed = self._snapshot(guild)['embed']
            await message.edit(embed=embed, view=self.view)
            return True
        except discord.NotFound:
            logger.info(f"[{guild_id}] Panel message vanished; forgetting it.")
            self.panels.pop(str(guild_id), None)
            save_panels(self.panels)
            return False
        except (discord.HTTPException, AttributeError, KeyError) as exc:
            logger.warning(f"[{guild_id}] Panel refresh failed: {exc}")
            return False

    async def post_panel(self, channel: discord.TextChannel, guild: discord.Guild):
        """Posts a panel (replacing any tracked one) and remembers it."""
        old = self._rec(guild.id)
        if old and old['channel_id'] == channel.id:
            try:
                stale = await channel.fetch_message(old['message_id'])
                await stale.delete()
            except (discord.NotFound, discord.Forbidden, discord.HTTPException):
                pass  # replacing is best-effort; a stray old panel is not fatal
        message = await channel.send(embed=self._snapshot(guild)['embed'], view=self.view)
        self.panels[str(guild.id)] = {'channel_id': channel.id, 'message_id': message.id}
        save_panels(self.panels)
        logger.info(f"[{guild.id}] Control panel posted in #{channel.name} ({message.id}).")
        return message

    # --- actions ---

    async def _random_station_play(self, interaction: discord.Interaction) -> str:
        """Starts a random station in the bot's VC (or the clicker's)."""
        guild = interaction.guild
        playback = self.bot.get_cog('Playback')
        if playback is None:
            return "Playback is unavailable right now."

        vc = guild.voice_client
        if vc and vc.is_connected():
            voice_channel = vc.channel
        else:
            voice = getattr(interaction.user, 'voice', None)
            voice_channel = voice.channel if voice else None
        if voice_channel is None:
            return "Join a voice channel first, then press the button again."

        state = self.bot.guild_states.get(guild.id, {}) or {}
        dead = playback.health.is_dead if hasattr(playback, 'health') else None
        choice = pick_next_station(
            self.bot.station_manager.get_all_ordered(),
            current=state.get('stream_name'), is_dead=dead)
        if choice is None:
            return "No playable stations in the catalog right now."

        station_name, _ = choice
        try:
            return await playback._play_command_logic(
                guild.id, interaction.user, interaction.channel_id,
                voice_channel, station_name)
        except Exception as exc:  # never let a button press crash the view
            logger.exception(f"[{guild.id}] Panel play failed for '{station_name}': {exc}")
            return "Something went wrong while starting that station."

    async def handle_action(self, interaction: discord.Interaction, action: str):
        """Single entry point for every button: ack, act, refresh, report."""
        try:
            await interaction.response.defer(ephemeral=True)
        except (discord.InteractionResponded, discord.HTTPException):
            pass

        guild = interaction.guild
        note = "Done."
        try:
            if guild is None:
                note = "Panels only work inside a server."
            elif action == 'remove':
                if not (interaction.user.guild_permissions.manage_guild
                        or interaction.user.id == config.BOT_OWNER_ID):
                    note = "You need the Manage Server permission to remove the panel."
                else:
                    self.panels.pop(str(guild.id), None)
                    save_panels(self.panels)
                    await interaction.message.delete()
                    await interaction.followup.send("Panel removed.", ephemeral=True)
                    return
            elif action == 'stop':
                playback = self.bot.get_cog('Playback')
                note = await playback._stop_command_logic(guild.id) if playback else \
                    "Playback is unavailable right now."
            elif action in ('play_pause', 'next'):
                vc = guild.voice_client
                if action == 'play_pause' and vc and vc.is_connected():
                    if vc.is_playing():
                        vc.pause()
                        note = "⏸️ Paused."
                    elif vc.is_paused():
                        vc.resume()
                        note = "▶️ Resumed."
                    else:
                        note = await self._random_station_play(interaction)
                else:
                    note = await self._random_station_play(interaction)
            elif action in ('vol_up', 'vol_down'):
                state = self.bot.guild_states.setdefault(guild.id, {})
                current = clamp_volume(float(state.get('volume', 1.0)) * 100)
                new_pct = step_volume(current, VOLUME_STEP if action == 'vol_up' else -VOLUME_STEP)
                state['volume'] = new_pct / 100.0
                self.bot.save_state()
                vc = guild.voice_client
                source = getattr(vc, 'source', None) if vc else None
                if source is not None and getattr(source, 'volume', None) is not None:
                    try:
                        source.volume = state['volume']
                    except Exception as exc:
                        logger.warning(f"[{guild.id}] Panel could not apply volume: {exc}")
                note = f"🔊 Volume **{new_pct}%**."
            elif action == 'now':
                playback = self.bot.get_cog('Playback')
                if playback and guild.voice_client and guild.voice_client.is_playing():
                    await playback.send_or_edit_now_playing_embed(guild.id, force_new=True)
                    note = "Now-playing card refreshed."
                else:
                    note = "Nothing is playing right now."
            else:
                note = "Unknown action."
        except Exception as exc:
            logger.exception(f"[{guild.id if guild else 'dm'}] Panel action '{action}' failed: {exc}")
            note = "Something went wrong — try again."

        # Reflect live state on the panel itself, then answer the clicker privately.
        if guild is not None and action != 'remove':
            await self.refresh(guild.id)
        try:
            await interaction.followup.send(str(note), ephemeral=True)
        except discord.HTTPException as exc:
            logger.warning(f"Panel follow-up failed: {exc}")

    # --- command ---

    @commands.hybrid_command(
        name="setup",
        description="Post a shared control panel with play/stop/volume buttons.")
    @commands.has_guild_permissions(manage_guild=True)
    @discord.app_commands.default_permissions(manage_guild=True)
    @discord.app_commands.guild_only()
    async def setup(self, ctx: commands.Context):
        if not ctx.guild:
            await ctx.send("Not usable outside servers.", ephemeral=True)
            return
        if ctx.interaction and not ctx.interaction.response.is_done():
            await ctx.defer(ephemeral=False)

        channel = ctx.channel
        if not isinstance(channel, discord.TextChannel):
            await ctx.send("Post the panel in a text channel.", ephemeral=True)
            return

        message = await self.post_panel(channel, ctx.guild)
        await ctx.send(f"Control panel posted in {channel.mention} — anyone can use it. "
                       f"([jump]({message.jump_url}))")


async def setup(bot: RadioBot):
    cog = Panel(bot)
    await bot.add_cog(cog)
    # Persistent views must be re-registered on every boot or the buttons go dead
    # after a deploy. The custom_ids in CUSTOM_IDS are what survive the restart.
    bot.add_view(cog.view)
