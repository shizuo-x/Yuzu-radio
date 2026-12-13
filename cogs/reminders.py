# ./discord-radio-bot-modular/cogs/reminders.py

import discord
from discord.ext import commands, tasks
from discord import app_commands
import logging
import asyncio
import aiosqlite
import datetime
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError # For timezone handling
from typing import Optional, List

import config
from core.bot import RadioBot
from core import ui

logger = logging.getLogger('discord_bot.cogs.reminders')

COMMON_TIMEZONES = [
    "UTC", "US/Eastern", "US/Central", "US/Mountain", "US/Pacific",
    "Europe/London", "Europe/Berlin", "Europe/Paris",
    "Asia/Tokyo", "Asia/Dubai", "Asia/Kolkata", "Australia/Sydney"
]

class Reminders(commands.Cog):
    """Cog for creating, managing, and sending persistent reminders."""

    def __init__(self, bot: RadioBot):
        self.bot = bot
        self.bot.loop.create_task(self.setup_database())
        self.check_reminders_loop.start()
        logger.info("Reminders Cog initialized.")
    
    def cog_unload(self):
        self.check_reminders_loop.cancel()
        logger.info("Reminders Cog unloaded.")

    async def setup_database(self):
        """Creates the necessary database tables if they don't exist."""
        # (This function is unchanged)
        async with aiosqlite.connect(config.REMINDERS_DB_FILE) as db:
            await db.execute("""
                CREATE TABLE IF NOT EXISTS reminders (id INTEGER PRIMARY KEY AUTOINCREMENT, user_id BIGINT NOT NULL, guild_id BIGINT, channel_id BIGINT NOT NULL, reminder_content TEXT NOT NULL, due_at TIMESTAMP NOT NULL, created_at TIMESTAMP NOT NULL, is_repeating BOOLEAN NOT NULL DEFAULT FALSE, repeat_interval INTEGER, timezone TEXT)
            """); await db.execute("""
                CREATE TABLE IF NOT EXISTS guild_configs (guild_id BIGINT PRIMARY KEY, reminder_role_id BIGINT, reminder_channel_id BIGINT)
            """); await db.commit()
        logger.info(f"Database '{config.REMINDERS_DB_FILE}' is ready.")

    # --- UPDATED Main Task Loop ---
    @tasks.loop(seconds=config.REMINDER_CHECK_INTERVAL)
    async def check_reminders_loop(self):
        """Periodically checks the database for due reminders and processes them."""
        now_utc = datetime.datetime.now(datetime.timezone.utc)
        logger.debug(f"Checking for reminders due at or before {now_utc.isoformat()}")
        try:
            async with aiosqlite.connect(config.REMINDERS_DB_FILE) as db:
                db.row_factory = aiosqlite.Row
                async with db.execute("SELECT * FROM reminders WHERE due_at <= ?", (now_utc,)) as cursor:
                    due_reminders = await cursor.fetchall()
                if not due_reminders: return
                logger.info(f"Found {len(due_reminders)} due reminder(s) to process.")
                
                for reminder in due_reminders:
                    try:
                        channel = self.bot.get_channel(reminder['channel_id']) or await self.bot.fetch_channel(reminder['channel_id'])
                        user = self.bot.get_user(reminder['user_id']) or await self.bot.fetch_user(reminder['user_id'])
                        
                        try:
                            reminder_dt = datetime.datetime.fromisoformat(reminder['created_at'])
                        except (TypeError, ValueError):
                            reminder_dt = datetime.datetime.now(datetime.timezone.utc)
                        embed = ui.base_embed(
                            title=f"{ui.icon('alarm')} Reminder",
                            description=f"## {ui.truncate(reminder['reminder_content'], 1800)}",
                            colour_name='gold',
                            footer=f"set {ui.relative(reminder_dt.timestamp())}")
                        
                        next_due_at = None
                        if reminder['is_repeating'] and reminder['repeat_interval']:
                            current_due = datetime.datetime.fromisoformat(reminder['due_at'])
                            # Calculate the next time based on the *last* due time to prevent drift
                            next_due_at = current_due + datetime.timedelta(seconds=reminder['repeat_interval'])
                            # If the bot was offline and the next_due_at is still in the past, fast-forward
                            while next_due_at < now_utc:
                                next_due_at += datetime.timedelta(seconds=reminder['repeat_interval'])

                            ui.add_field(embed, f"{ui.icon('repeat')} Repeats",
                                         f"every {ui.duration(reminder['repeat_interval'])}", inline=True)
                            ui.add_field(embed, f"{ui.icon('clock')} Next", f"<t:{int(next_due_at.timestamp())}:R>", inline=True)
                        else:
                            ui.add_field(embed, f"{ui.icon('check')} One-time", "this reminder is now done", inline=True)

                        await channel.send(content=user.mention, embed=embed)
                        logger.info(f"Sent reminder {reminder['id']} to user {user.id} in channel {channel.id}.")

                        if next_due_at: # If we calculated a next time
                            await db.execute("UPDATE reminders SET due_at = ? WHERE id = ?", (next_due_at, reminder['id']))
                            logger.info(f"Rescheduled repeating reminder {reminder['id']} for {next_due_at.isoformat()}")
                        else:
                            await db.execute("DELETE FROM reminders WHERE id = ?", (reminder['id'],))
                            logger.info(f"Deleted one-time reminder {reminder['id']}.")

                    except (discord.NotFound, discord.Forbidden) as e:
                        logger.warning(f"Could not send reminder {reminder['id']}. Deleting. Error: {e}")
                        await db.execute("DELETE FROM reminders WHERE id = ?", (reminder['id'],))
                    except Exception as e:
                        logger.exception(f"Unexpected error processing reminder {reminder['id']}. Deleting.")
                        await db.execute("DELETE FROM reminders WHERE id = ?", (reminder['id'],))

                await db.commit()
        except Exception as e:
            logger.exception(f"A critical error occurred in the reminder checking loop: {e}")

    @check_reminders_loop.before_loop
    async def before_check_reminders(self):
        await self.bot.wait_until_ready()

    # --- UPDATED User Command ---
    reminders_group = app_commands.Group(name="reminders", description="Manage your personal reminders.")

    async def create_reminder(self, user_id: int, channel_id: int, guild_id: Optional[int], message: str, due_at_utc: datetime.datetime, timezone: str = "UTC", repeat_interval_sec: Optional[int] = None):
        """Internal method to create a reminder."""
        now_utc = datetime.datetime.now(datetime.timezone.utc)
        is_repeating = bool(repeat_interval_sec)
        
        async with aiosqlite.connect(config.REMINDERS_DB_FILE) as db:
            await db.execute("INSERT INTO reminders (user_id, guild_id, channel_id, reminder_content, due_at, created_at, is_repeating, repeat_interval, timezone) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)", (user_id, guild_id, channel_id, message, due_at_utc, now_utc, is_repeating, repeat_interval_sec, timezone))
            await db.commit()
        
        logger.info(f"Reminder created for User {user_id} at {due_at_utc.isoformat()}.")
        return due_at_utc

    @app_commands.command(name="remind", description="Set a reminder for yourself.")
    @app_commands.describe(message="What do you want to be reminded of?", time="Time in 24h format (e.g., 13:45, 09:00).", date="Date in YYYY-MM-DD format (e.g., 2025-12-25).", timezone="Your timezone. Defaults to UTC.", repeat="Should this reminder repeat?", repeat_interval_minutes="How often to repeat, in minutes (if repeating).")
    @app_commands.choices(timezone=[app_commands.Choice(name=tz, value=tz) for tz in COMMON_TIMEZONES])
    @app_commands.choices(repeat=[app_commands.Choice(name="Yes, make it repeat", value=1), app_commands.Choice(name="No, just one time", value=0)])
    async def remind(self, interaction: discord.Interaction, message: str, time: str, date: str, timezone: app_commands.Choice[str] = None, repeat: app_commands.Choice[int] = None, repeat_interval_minutes: Optional[app_commands.Range[int, 1]] = None):
        # Permission Check (Unchanged)
        if interaction.guild:
            async with aiosqlite.connect(config.REMINDERS_DB_FILE) as db:
                db.row_factory = aiosqlite.Row
                async with db.execute("SELECT * FROM guild_configs WHERE guild_id = ?", (interaction.guild.id,)) as cursor: guild_config = await cursor.fetchone()
            is_admin = interaction.user.guild_permissions.administrator
            has_role = False
            if guild_config and guild_config['reminder_role_id']:
                try: role = interaction.guild.get_role(guild_config['reminder_role_id'])
                except: role = None
                if role and role in interaction.user.roles: has_role = True
            is_in_channel = guild_config and guild_config['reminder_channel_id'] == interaction.channel.id
            if not (is_admin or has_role or is_in_channel):
                await interaction.response.send_message("❌ You don't have permission to set reminders here.", ephemeral=True); return
        
        await interaction.response.defer(ephemeral=True)

        # Input Validation and Parsing (Unchanged)
        try:
            dt_str = f"{date} {time}"; user_dt = datetime.datetime.strptime(dt_str, "%Y-%m-%d %H:%M")
            tz_str = timezone.value if timezone else "UTC"; user_tz = ZoneInfo(tz_str)
            aware_dt = user_dt.replace(tzinfo=user_tz); due_at_utc = aware_dt.astimezone(datetime.timezone.utc)
            now_utc = datetime.datetime.now(datetime.timezone.utc)
            if due_at_utc < now_utc: await interaction.followup.send("❌ Cannot set a reminder in the past.", ephemeral=True); return
        except (ValueError, TypeError): await interaction.followup.send("❌ Invalid date/time format. Use `YYYY-MM-DD` and `HH:MM`.", ephemeral=True); return
        except ZoneInfoNotFoundError: await interaction.followup.send("❌ Invalid timezone.", ephemeral=True); return
        
        is_repeating = bool(repeat.value) if repeat else False
        repeat_interval_sec = None
        if is_repeating:
            if not repeat_interval_minutes: await interaction.followup.send("❌ Repeating reminders need a `repeat_interval_minutes` value.", ephemeral=True); return
            repeat_interval_sec = repeat_interval_minutes * 60

        # --- Database Insertion (Unchanged) ---
        try:
            await self.create_reminder(interaction.user.id, interaction.channel.id, interaction.guild.id if interaction.guild else None, message, due_at_utc, tz_str, repeat_interval_sec)

            # --- FIX: New, more informative confirmation embed ---
            embed = ui.base_embed(
                title=f"{ui.icon('check')} Reminder set",
                description=f"{ui.icon('letter')} {ui.truncate(message, 500)}",
                colour_name='live',
                footer="I'll ping you here when it's due")
            ui.add_field(embed, f"{ui.icon('calendar')} When",
                         f"<t:{int(due_at_utc.timestamp())}:F>\n<t:{int(due_at_utc.timestamp())}:R>", inline=False)
            
            if is_repeating:
                ui.add_field(embed, f"{ui.icon('repeat')} Repeats", f"every {repeat_interval_minutes} min", inline=True)
            else:
                ui.add_field(embed, f"{ui.icon('check')} Repeats", "one-time only", inline=True)
            
            embed.set_footer(text=f"Timezone set to {tz_str}. Use /reminders list to see or delete your reminders.")

            await interaction.followup.send(embed=embed, ephemeral=True)
        except Exception as e:
            logger.exception("Failed to save reminder to database.")
            await interaction.followup.send(f"❌ An error occurred saving your reminder: {e}", ephemeral=True)

    # (reminders_list, reminders_delete, and admin commands are unchanged)
    async def get_user_reminders(self, user_id: int):
        """Internal method to get reminders for a user."""
        async with aiosqlite.connect(config.REMINDERS_DB_FILE) as db:
            db.row_factory = aiosqlite.Row
            async with db.execute("SELECT * FROM reminders WHERE user_id = ? ORDER BY due_at ASC", (user_id,)) as cursor:
                return await cursor.fetchall()

    async def delete_user_reminder(self, user_id: int, reminder_id: int) -> bool:
        """Internal method to delete a reminder. Returns True if deleted, False if not found."""
        async with aiosqlite.connect(config.REMINDERS_DB_FILE) as db:
            async with db.execute("SELECT 1 FROM reminders WHERE id = ? AND user_id = ?", (reminder_id, user_id)) as cursor:
                if not await cursor.fetchone(): return False
            await db.execute("DELETE FROM reminders WHERE id = ?", (reminder_id,))
            await db.commit()
            return True

    @reminders_group.command(name="list", description="Lists your upcoming reminders.")
    async def reminders_list(self, interaction: discord.Interaction):
        # ...
        await interaction.response.defer(ephemeral=True)
        reminders = await self.get_user_reminders(interaction.user.id)
        
        if not reminders: await interaction.followup.send("You have no upcoming reminders.", ephemeral=True); return
        embed = ui.base_embed(title=f"{ui.icon('alarm')} Your Reminders", colour_name='warning',
                              footer="Delete one with /reminders delete <id>")
        description = ""
        for rem in reminders:
            due_ts = int(datetime.datetime.fromisoformat(rem['due_at']).timestamp())
            repeat_text = f" (repeats every {rem['repeat_interval'] // 60} mins)" if rem['is_repeating'] else ""
            description += f"**ID:** `{rem['id']}` - <t:{due_ts}:f> (<t:{due_ts}:R>){repeat_text}\n› *{rem['reminder_content'][:100]}...*\n\n"
        embed.description = description[:4096]
        await interaction.followup.send(embed=embed, ephemeral=True)
        
    @reminders_group.command(name="delete", description="Deletes an upcoming reminder.")
    @app_commands.describe(reminder_id="The ID of the reminder to delete (from /reminders list).")
    async def reminders_delete(self, interaction: discord.Interaction, reminder_id: int):
        # ...
        await interaction.response.defer(ephemeral=True)
        success = await self.delete_user_reminder(interaction.user.id, reminder_id)
        
        if success:
            await interaction.followup.send(f"✅ Reminder with ID `{reminder_id}` has been deleted.", ephemeral=True)
        else:
            await interaction.followup.send("❌ Reminder not found or you don't own it.", ephemeral=True)

    reminders_admin_group = app_commands.Group(name="reminders_admin", description="Admin commands for configuring reminders.", default_permissions=discord.Permissions(administrator=True))
    @reminders_admin_group.command(name="set_role", description="[Admin] Set a role that is allowed to use the /remind command.")
    @app_commands.describe(role="The role to allow. Select None to clear.")
    async def set_reminder_role(self, interaction: discord.Interaction, role: Optional[discord.Role]):
        # ...
        if not interaction.guild: await interaction.response.send_message("This can only be used in a server.", ephemeral=True); return
        async with aiosqlite.connect(config.REMINDERS_DB_FILE) as db:
            await db.execute("INSERT OR REPLACE INTO guild_configs (guild_id, reminder_role_id) VALUES (?, ?)", (interaction.guild.id, role.id if role else None)); await db.commit()
        if role: await interaction.response.send_message(f"✅ The {role.mention} role can now use `/remind`.", ephemeral=True)
        else: await interaction.response.send_message(f"✅ The reminder role has been cleared.", ephemeral=True)

    @reminders_admin_group.command(name="set_channel", description="[Admin] Set a channel where anyone can use the /remind command.")
    @app_commands.describe(channel="The channel to whitelist. Select None to clear.")
    async def set_reminder_channel(self, interaction: discord.Interaction, channel: Optional[discord.TextChannel]):
        # ...
        if not interaction.guild: await interaction.response.send_message("This can only be used in a server.", ephemeral=True); return
        async with aiosqlite.connect(config.REMINDERS_DB_FILE) as db:
            await db.execute("INSERT OR REPLACE INTO guild_configs (guild_id, reminder_channel_id) VALUES (?, ?)", (interaction.guild.id, channel.id if channel else None)); await db.commit()
        if channel: await interaction.response.send_message(f"✅ Anyone can now use `/remind` in {channel.mention}.", ephemeral=True)
        else: await interaction.response.send_message(f"✅ The whitelisted reminder channel has been cleared.", ephemeral=True)

async def setup(bot: RadioBot):
    await bot.add_cog(Reminders(bot))