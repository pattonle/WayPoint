"""
Admin commands for the WayPoint Discord bot.
"""
import sqlite3
import discord
from discord import app_commands
from datetime import datetime
from datetime import date
from config import ADMIN_ROLE, STEAM_API_KEY, TIMEZONE_ET
from commands.pi_monitor import PiMonitor
from commands.ui import OwnedView
from embeds import create_server_status_embed
import progress
import tasks


# Module-level variables (will be set by setup)
bot = None
db = None
api = None


async def setup(bot_instance, db_instance, api_instance):
    """Register all admin commands with the bot."""
    global bot, db, api
    bot = bot_instance
    db = db_instance
    api = api_instance

    bot.tree.add_command(apex_status)
    bot.tree.add_command(sessions_channel)
    bot.tree.add_command(season)
    bot.tree.add_command(doctor)
    bot.tree.add_command(backup_database)
    bot.tree.add_command(backup_check)
    await bot.add_cog(PiMonitor(bot, db))

    print("✅ Admin commands registered")


@app_commands.command(name="apex_status", description="Registers server status channel and updates the status message")
@app_commands.guild_only()
@app_commands.checks.has_role(ADMIN_ROLE)
async def apex_status(interaction: discord.Interaction):
    """Register a channel for server status updates and post the initial status message."""
    try:
        await interaction.response.defer(ephemeral=True)
    except (discord.errors.NotFound, discord.errors.HTTPException):
        return

    apex_server_status_channel = interaction.channel.id
    server = await db.get_server(interaction.guild.id)
    apex_server_message_id = server[2] if server and server[1] == apex_server_status_channel else None

    channel = bot.get_channel(apex_server_status_channel)
    if not channel:
        await interaction.followup.send("❌ Could not find the specified channel.", ephemeral=True)
        return

    await api.fetch_all_data()
    now_et = datetime.now(TIMEZONE_ET)
    formatted_time = now_et.strftime("%m/%d/%Y %I:%M %p").lstrip("0")
    server_embed = create_server_status_embed(formatted_time, api)

    try:
        if apex_server_message_id:
            try:
                message = await channel.fetch_message(apex_server_message_id)
                await message.edit(embed=server_embed)
            except discord.NotFound:
                message = await channel.send(embed=server_embed)
        else:
            message = await channel.send(embed=server_embed)
    except discord.HTTPException as e:
        await interaction.followup.send(f"❌ Could not post the status in this channel: {e}", ephemeral=True)
        return

    await db.save_server_config(
        discord_server_id=interaction.guild.id,
        apex_server_channel_id=apex_server_status_channel,
        apex_server_message_id=message.id
    )

    try:
        await interaction.followup.send(
            f"✅ Server status channel ID {apex_server_status_channel} saved and message updated!",
            ephemeral=True
        )
    except discord.errors.NotFound:
        pass


@app_commands.command(name="sessions_channel", description="Set the current channel to receive completed RP session summaries")
@app_commands.guild_only()
@app_commands.checks.has_role(ADMIN_ROLE)
async def sessions_channel(interaction: discord.Interaction):
    """Set the current channel as the server's RP session summary feed."""
    await interaction.response.defer(ephemeral=True)
    await db.save_server_config(
        discord_server_id=interaction.guild.id,
        sessions_channel_id=interaction.channel.id
    )
    await interaction.followup.send(
        f"✅ Session summaries will now be posted in {interaction.channel.mention}!",
        ephemeral=True
    )


@app_commands.command(name="season", description="Override the /progress season start date, or omit it to use automatic dates")
@app_commands.describe(
    start_date="ISO date such as 2026-03-15; leave empty to go back to automatic season dates",
    label="Name shown on charts for a manual start date",
)
@app_commands.guild_only()
@app_commands.checks.has_role(ADMIN_ROLE)
async def season(interaction: discord.Interaction, start_date: str = None, label: str = "Current season"):
    if start_date is None:
        cleared = await db.clear_season(interaction.guild.id)
        window = await progress.current_season_window(db, api, interaction.guild.id)
        if window is None:
            description = ("Season dates are unavailable right now, so `/progress` shows the last 90 days "
                           "until they can be fetched.")
        else:
            ends = f" until {discord.utils.format_dt(window.end, 'D')}" if window.end else ""
            description = (f"`/progress` charts **{window.label}** from "
                           f"{discord.utils.format_dt(window.start, 'D')}{ends}.")
        embed = discord.Embed(
            title="📅 Using automatic season dates" if cleared else "📅 Already using automatic season dates",
            description=description,
            colour=discord.Colour.green() if window else discord.Colour.orange(),
        )
        await interaction.response.send_message(embed=embed, ephemeral=True)
        await progress.refresh_changed_progress_panels(bot, db, api, interaction.guild.id)
        return
    try:
        parsed = date.fromisoformat(start_date)
    except ValueError:
        await interaction.response.send_message("Use an ISO date such as `2026-03-15`.", ephemeral=True)
        return
    if parsed > datetime.now(TIMEZONE_ET).date():
        await interaction.response.send_message("The season start date cannot be in the future.", ephemeral=True)
        return
    clean_label = label.strip()
    if not clean_label:
        await interaction.response.send_message("The season label cannot be empty.", ephemeral=True)
        return
    await db.save_season(interaction.guild.id, parsed.isoformat(), clean_label)
    embed = discord.Embed(
        title="📅 Season updated",
        description=(f"`/progress` now charts **{clean_label}** from **{parsed.strftime('%b %d, %Y')}**. "
                     "Automatic dates take over again when the next split or season starts, "
                     "or run `/season` without a date to switch back now."),
        colour=discord.Colour.green(),
    )
    await interaction.response.send_message(embed=embed, ephemeral=True)
    await progress.refresh_changed_progress_panels(bot, db, api, interaction.guild.id)


HEALTHY_STATUSES = {"OK", "Configured", "Running", "Can send embeds"}


async def build_doctor_embed(interaction: discord.Interaction, note=None):
    try:
        integrity = await db.integrity_check()
        db_status = "OK" if integrity == "ok" else f"Needs attention: {integrity}"
    except (OSError, sqlite3.Error):
        db_status = "Could not read the database; check the local file and disk"
    results = [("Database", db_status)]
    last_success = getattr(api, "last_fetch_success", None)
    data_age = (datetime.now() - last_success).total_seconds() if last_success is not None else None
    fresh = data_age is not None and 0 <= data_age < 15 * 60
    results.append(("Apex API data", "OK" if fresh else "Stale or unavailable; check the Apex API key and network"))
    results.append(("Season dates", "OK" if getattr(api, "current_season", None) else
                    "Unavailable; /progress uses a manual /season date or the last 90 days"))
    results.append(("Steam API", "Configured" if STEAM_API_KEY else "Not configured; Steam auto-tracking is unavailable"))
    for loop in tasks.CORE_LOOPS:
        results.append((loop.coro.__name__.replace("_", " ").title(), "Running" if loop.is_running() else "Not running"))
    permissions = getattr(interaction, "app_permissions", None)
    if permissions is not None:
        results.append(("Current channel", "Can send embeds" if permissions.send_messages and permissions.embed_links
                        else "Needs Send Messages and Embed Links permissions"))
    feed_checks = []
    try:
        for server_row in await db.get_all_servers():
            for label, channel_id in (
                ("Status feed", server_row[1] if len(server_row) > 1 else None),
                ("Session feed", server_row[3] if len(server_row) > 3 else None),
            ):
                if not channel_id:
                    continue
                channel = bot.get_channel(channel_id)
                if channel is None:
                    status = "Channel not cached; check bot guild access"
                else:
                    channel_permissions = channel.permissions_for(bot.user)
                    status = "Can send embeds" if channel_permissions.send_messages and channel_permissions.embed_links else (
                        "Needs Send Messages and Embed Links permissions"
                    )
                feed_checks.append((f"{label} · server {server_row[0]}", status))
    except (OSError, sqlite3.Error):
        feed_checks.append(("Configured feeds", "Could not read the server configuration"))
    results.extend(feed_checks[:5])
    if len(feed_checks) > 5:
        results.append(("Configured feeds", f"{len(feed_checks) - 5} additional feeds not shown"))
    try:
        backup_path, backup_result = db.verify_latest_backup()
        backup_status = "No backup yet" if backup_path is None else (
            "OK" if backup_result == "ok" else f"Needs attention: {backup_result}"
        )
    except OSError:
        backup_status = "Could not access the local backup directory"
    results.append(("Latest local backup", backup_status))

    healthy = all(status in HEALTHY_STATUSES or status.endswith("not shown") for _, status in results)
    embed = discord.Embed(
        title="🩺 WayPoint health check",
        description=note,
        colour=discord.Colour.green() if healthy else discord.Colour.orange(),
        timestamp=datetime.now(TIMEZONE_ET),
    )
    for name, status in results:
        icon = "✅" if status in HEALTHY_STATUSES else ("ℹ️" if status.endswith("not shown") else "⚠️")
        embed.add_field(name=name, value=f"{icon} {status}", inline=False)
    return embed


async def create_backup_note():
    try:
        backup = await db.create_backup()
    except (OSError, sqlite3.Error):
        return False, "❌ Could not create the local backup. Check that the database and backup directory are writable."
    return True, f"💾 Local backup created as `{backup.name}` in the bot's `backups` folder. It is not uploaded to Discord."


def backup_check_note():
    """Return (ok or None when no backup exists, message) for the newest local backup."""
    try:
        path, result = db.verify_latest_backup()
    except OSError:
        return False, "❌ Could not access the local backup directory."
    if path is None:
        return None, "No local backup exists yet."
    if result == "ok":
        return True, f"✅ `{path.name}` passed SQLite quick_check."
    return False, f"❌ `{path.name}` failed SQLite quick_check: {result}"


def _result_colour(ok):
    return discord.Colour.greyple() if ok is None else (discord.Colour.green() if ok else discord.Colour.red())


class DoctorView(OwnedView):
    """Admin shortcuts shown under /doctor."""

    async def _refresh(self, interaction: discord.Interaction, note=None):
        embed = await build_doctor_embed(interaction, note)
        await interaction.edit_original_response(embed=embed, view=self)

    @discord.ui.button(label="Re-run checks", emoji="🔄", style=discord.ButtonStyle.secondary)
    async def rerun(self, interaction: discord.Interaction, button: discord.ui.Button):
        await interaction.response.defer()
        await self._refresh(interaction)

    @discord.ui.button(label="Back up now", emoji="💾", style=discord.ButtonStyle.primary)
    async def backup(self, interaction: discord.Interaction, button: discord.ui.Button):
        await interaction.response.defer()
        _, note = await create_backup_note()
        await self._refresh(interaction, note)

    @discord.ui.button(label="Verify latest backup", emoji="🧪", style=discord.ButtonStyle.secondary)
    async def verify(self, interaction: discord.Interaction, button: discord.ui.Button):
        await interaction.response.defer()
        _, note = backup_check_note()
        await self._refresh(interaction, note)


@app_commands.command(name="doctor", description="Check database, API cache, and bot permissions")
@app_commands.guild_only()
@app_commands.checks.has_role(ADMIN_ROLE)
async def doctor(interaction: discord.Interaction):
    await interaction.response.defer(ephemeral=True)
    embed = await build_doctor_embed(interaction)
    view = DoctorView(interaction.user.id)
    await interaction.followup.send(embed=embed, view=view, ephemeral=True)
    view.interaction = interaction


@app_commands.command(name="backup_database", description="Create a private local SQLite backup on the bot host")
@app_commands.guild_only()
@app_commands.checks.has_role(ADMIN_ROLE)
async def backup_database(interaction: discord.Interaction):
    await interaction.response.defer(ephemeral=True)
    ok, note = await create_backup_note()
    embed = discord.Embed(title="Local backup", description=note, colour=_result_colour(ok))
    await interaction.followup.send(embed=embed, ephemeral=True)


@app_commands.command(name="backup_check", description="Verify the newest local SQLite backup")
@app_commands.guild_only()
@app_commands.checks.has_role(ADMIN_ROLE)
async def backup_check(interaction: discord.Interaction):
    ok, note = backup_check_note()
    embed = discord.Embed(title="Backup check", description=note, colour=_result_colour(ok))
    await interaction.response.send_message(embed=embed, ephemeral=True)
