"""
User-facing commands for the WayPoint Discord bot.
"""
import asyncio
import csv
import discord
from discord import app_commands
from datetime import date, datetime, time, timedelta
from functools import partial
from io import BytesIO, StringIO
from math import ceil
from config import RANK_THRESHOLDS, TIMEZONE_ET
from analytics import observed_rp_points, summarize_observed_points
from commands.ui import OwnedView
from progress import (
    HIDDEN_HISTORY,
    ProgressPanelView,
    build_player_summary,
    build_progress,
    current_season_window,
    post_progress_panel,
    refresh_progress_panel,
    remove_progress_panel,
)
from embeds import (
    create_history_embed,
    create_leaderboard_embed,
    create_maps_embed,
    create_player_stats_embed,
    create_session_summary_embed,
)
from utils import (
    format_duration_short,
    format_rp_per_hour,
    format_time_difference,
    parse_timestamp,
)


PLATFORM_CHOICES = [
    app_commands.Choice(name="PC (Origin / Steam)", value="PC"),
    app_commands.Choice(name="Xbox (X1)", value="X1"),
    app_commands.Choice(name="PlayStation (PS4/PS5)", value="PS4"),
]

# Module-level variables (will be set by setup)
bot = None
db = None
api = None

session_group = app_commands.Group(name="session", description="Check or cancel RP tracking sessions")
map_reminder_group = app_commands.Group(name="mapreminder", description="Manage one-time ranked map reminders")
goal_group = app_commands.Group(name="goal", description="Set and check your personal ranked goal")
GOAL_RANK_CHOICES = [
    app_commands.Choice(name=rank, value=rank)
    for _, rank in reversed(RANK_THRESHOLDS)
] + [app_commands.Choice(name="Predator", value="Predator")]
LIVE_PANEL_DELETE_RETRY_NOTE = ("⚠️ I couldn't delete your live summary message yet. "
                                "I'll keep retrying every minute, or use its 🗑️ Remove button.")
LIVE_PANEL_HIDE_RETRY_NOTE = ("⚠️ I couldn't hide the RP history on your live summary yet. "
                              "I'll keep retrying every minute, or use its 🗑️ Remove button.")


async def setup(bot_instance, db_instance, api_instance):
    """Register all user commands with the bot."""
    global bot, db, api
    bot = bot_instance
    db = db_instance
    api = api_instance

    bot.tree.add_command(register_user)
    bot.tree.add_command(unregister_user)
    bot.tree.add_command(profile)
    bot.tree.add_command(stats)
    bot.tree.add_command(lookup)
    bot.tree.add_command(maps)
    bot.tree.add_command(leaderboard)
    bot.tree.add_command(history)
    bot.tree.add_command(track)
    bot.tree.add_command(setsteam)
    bot.tree.add_command(getsteam)
    bot.tree.add_command(preferences)
    bot.tree.add_command(progress)
    bot.tree.add_command(recap)
    bot.tree.add_command(export_history)
    bot.tree.add_command(session_group)
    bot.tree.add_command(map_reminder_group)
    bot.tree.add_command(goal_group)
    # Session and live summary buttons must keep working on messages sent before a restart.
    bot.add_view(SessionControlsView())
    bot.add_view(ProgressPanelView(bot, db))

    print("✅ User commands registered")


@app_commands.command(name="register", description="Register your Apex Legends account with the bot")
@app_commands.guild_only()
@app_commands.choices(platform=PLATFORM_CHOICES)
async def register_user(interaction: discord.Interaction, gamertag: str, platform: app_commands.Choice[str]):
    """Register a user with their Apex Legends gamertag and platform."""
    await interaction.response.defer(ephemeral=True)
    discord_id = interaction.user.id
    discord_server_id = interaction.guild.id
    plat = platform.value

    try:
        player_data = await api.fetch_player_stats_by_name(gamertag, plat)
        global_data = player_data.get('global', {})
        apex_uid = str(global_data.get('uid') or '').strip()
        current_rp = int(global_data.get('rank', {}).get('rankScore', 0) or 0)
        if not apex_uid:
            raise ValueError("UID not returned by Apex API.")

        await db.save_user(discord_id, discord_server_id, apex_uid, plat, current_rp)
    except Exception as e:
        await interaction.followup.send(f"❌ Failed to register: {e}", ephemeral=True)
        return

    embed = discord.Embed(
        title=f"✅ Registered {global_data.get('name', gamertag)}",
        description=(
            "**Next steps**\n"
            "• Tap **Session** to start tracking now, or use `/track`.\n"
            "• Link Steam with `/setsteam` so PC sessions are tracked automatically.\n"
            "• Tap **Preferences** to choose what is shared."
        ),
        colour=discord.Colour.green(),
    )
    embed.add_field(name="Apex UID", value=f"`{apex_uid}`", inline=True)
    embed.add_field(name="Platform", value=f"`{plat}`", inline=True)
    embed.add_field(name="Current RP", value=f"`{current_rp:,}`", inline=True)
    view = QuickActionsView(discord_id, actions=("session", "preferences"))
    await interaction.followup.send(embed=embed, view=view, ephemeral=True)
    view.interaction = interaction


class ConfirmUnregisterView(OwnedView):
    """Ask for confirmation before deleting a player's registration."""

    def __init__(self, owner_id):
        super().__init__(owner_id, timeout=120)

    @discord.ui.button(label="Remove my registration", emoji="🗑️", style=discord.ButtonStyle.danger)
    async def confirm(self, interaction: discord.Interaction, button: discord.ui.Button):
        self.stop()
        deleted = await db.delete_user(interaction.user.id)
        embed = discord.Embed(
            title="✅ Registration removed" if deleted else "Already removed",
            description="Your Apex link, Steam link, preferences, map reminder, and live summary were deleted." if deleted
            else "You are no longer registered.",
            colour=discord.Colour.green() if deleted else discord.Colour.greyple(),
        )
        await interaction.response.edit_message(embed=embed, view=None)
        if not await remove_progress_panel(bot, db, interaction.user.id):
            await interaction.followup.send(LIVE_PANEL_DELETE_RETRY_NOTE, ephemeral=True)

    @discord.ui.button(label="Keep it", style=discord.ButtonStyle.secondary)
    async def keep(self, interaction: discord.Interaction, button: discord.ui.Button):
        self.stop()
        embed = discord.Embed(title="Nothing changed", description="You are still registered.",
                              colour=discord.Colour.greyple())
        await interaction.response.edit_message(embed=embed, view=None)


@app_commands.command(name="unregister", description="Remove your registered Apex & Steam info from the bot")
async def unregister_user(interaction: discord.Interaction):
    """Ask the invoking user to confirm removal from the database."""
    if await db.get_user(interaction.user.id) is None:
        await interaction.response.send_message("❌ You are not currently registered.", ephemeral=True)
        return
    embed = discord.Embed(
        title="⚠️ Remove your registration?",
        description=(
            "This deletes your Apex link, Steam link, preferences, any pending map reminder, and your live summary. "
            "Previously recorded RP sessions stay in the bot's local database."
        ),
        colour=discord.Colour.orange(),
    )
    view = ConfirmUnregisterView(interaction.user.id)
    await interaction.response.send_message(embed=embed, view=view, ephemeral=True)
    view.interaction = interaction


@app_commands.command(name="profile", description="View your linked Apex & Steam registration info")
async def profile(interaction: discord.Interaction):
    """Display the user's saved registration details."""
    user = await db.get_user(interaction.user.id)
    if user is None:
        await interaction.response.send_message("❌ You are not registered. Use `/register` first.", ephemeral=True)
        return

    apex_uid = user[2]
    platform = user[3]
    current_rp = user[4]
    time_registered = user[5]
    steam_id = user[8] if len(user) > 8 else None
    is_in_game = bool(user[11]) if len(user) > 11 and user[11] is not None else False

    embed = discord.Embed(title=f"🪪 Profile — {interaction.user.display_name}", colour=discord.Colour.blurple())
    embed.add_field(name="Apex UID", value=f"`{apex_uid}`", inline=True)
    embed.add_field(name="Platform", value=f"`{platform}`", inline=True)
    embed.add_field(name="Last Recorded RP", value=f"`{current_rp if current_rp is not None else 'N/A'}`", inline=True)
    embed.add_field(name="Steam ID", value=f"`{steam_id or 'Not linked'}`", inline=True)
    embed.add_field(name="Manual /track", value="🟢 Active" if time_registered else "⚪ Inactive", inline=True)
    embed.add_field(name="Steam Auto-Track", value="🟢 In Apex" if is_in_game else "⚪ Idle", inline=True)
    view = QuickActionsView(interaction.user.id)
    await interaction.response.send_message(embed=embed, view=view, ephemeral=True)
    view.interaction = interaction


@app_commands.command(name="stats", description="Post your live player summary (or privately check a friend's)")
async def stats(interaction: discord.Interaction, player: discord.Member = None):
    """Post the caller's live rank and RP summary here, or show a friend's summary privately."""
    target_user = player or interaction.user
    checking_other = player is not None and player.id != interaction.user.id

    user = await db.get_user(target_user.id)
    if user is None:
        msg = (
            f"❌ {target_user.display_name} is not registered yet."
            if checking_other
            else "❌ You are not registered. Please use `/register` first."
        )
        await interaction.response.send_message(msg, ephemeral=True)
        return

    await interaction.response.defer(ephemeral=True, thinking=True)
    await api.fetch_all_data()
    guild_id = interaction.guild.id if interaction.guild else user[1]
    if checking_other:
        summary = await build_player_summary(db, api, target_user, guild_id)
        reply = {"embed": summary.embed, "ephemeral": True}
        if summary.chart:
            reply["file"] = summary.chart
        await interaction.followup.send(**reply)
        return

    note = await post_progress_panel(
        bot, db, api, interaction.user, guild_id, interaction.channel, ProgressPanelView(bot, db)
    )
    await interaction.followup.send(note, ephemeral=True)


@app_commands.command(name="lookup", description="Look up any Apex player's current ranked stats without registering")
@app_commands.choices(platform=PLATFORM_CHOICES)
async def lookup(interaction: discord.Interaction, gamertag: str, platform: app_commands.Choice[str]):
    """Look up any Apex player by gamertag and platform."""
    await interaction.response.defer()
    await api.fetch_all_data()
    now_et = datetime.now(TIMEZONE_ET)
    formatted_time = now_et.strftime("%m/%d/%Y %I:%M %p").lstrip("0")

    try:
        player_data = await api.fetch_player_stats_by_name(gamertag, platform.value)
        apex_uid = str(player_data.get('global', {}).get('uid', ''))
        embed = await create_player_stats_embed(
            platform.value, apex_uid, formatted_time, api, player_data=player_data
        )
        await interaction.followup.send(embed=embed)
    except Exception as e:
        await interaction.followup.send(f"❌ Could not find stats for `{gamertag}` ({platform.value}): {e}", ephemeral=True)


class MapReminderButtonView(discord.ui.View):
    """Public /maps button that sets a reminder for whoever taps it."""

    def __init__(self, map_name):
        # Interaction tokens expire after 15 minutes, so expire the buttons just before that.
        super().__init__(timeout=14 * 60)
        self.map_name = map_name
        self.interaction = None
        button = discord.ui.Button(
            label=f"Remind me: {map_name}"[:80], emoji="🔔", style=discord.ButtonStyle.primary
        )
        button.callback = self.remind
        self.add_item(button)

    async def remind(self, interaction: discord.Interaction):
        # thinking=True gives the reply its own private message instead of editing the public /maps post.
        await interaction.response.defer(ephemeral=True, thinking=True)
        await respond_with_map_reminder(interaction, self.map_name)

    async def on_timeout(self):
        for item in self.children:
            item.disabled = True
        if self.interaction is not None:
            try:
                await self.interaction.edit_original_response(view=self)
            except discord.HTTPException:
                pass


@app_commands.command(name="maps", description="Show current and upcoming Apex Legends map rotations")
async def maps(interaction: discord.Interaction):
    """Display current and next Ranked, Pubs, and LTM maps."""
    await interaction.response.defer()
    await api.fetch_all_data()
    now_et = datetime.now(TIMEZONE_ET)
    formatted_time = now_et.strftime("%m/%d/%Y %I:%M %p").lstrip("0")
    embed = create_maps_embed(api, formatted_time)
    next_ranked = _ranked_rotation_maps().get("next")
    if interaction.guild is None or not next_ranked:
        await interaction.followup.send(embed=embed)
        return
    view = MapReminderButtonView(next_ranked)
    await interaction.followup.send(embed=embed, view=view)
    view.interaction = interaction


@app_commands.command(name="leaderboard", description="Show the server's Apex Legends RP leaderboard")
@app_commands.guild_only()
async def leaderboard(interaction: discord.Interaction):
    """Fetch live RP for all registered users in this server and display a leaderboard."""
    await interaction.response.defer()
    users = await db.get_server_users(interaction.guild.id)
    visible_users = []
    for row in users:
        if (await db.get_preferences(row[0]))["leaderboard_opt_in"]:
            visible_users.append(row)
    users = visible_users

    if not users:
        now_et = datetime.now(TIMEZONE_ET)
        embed = create_leaderboard_embed(interaction.guild.name, [], now_et.strftime("%m/%d/%Y %I:%M %p").lstrip("0"))
        await interaction.followup.send(embed=embed)
        return

    async def _fetch_entry(user_row):
        discord_id = user_row[0]
        apex_uid = user_row[2]
        platform = user_row[3]
        member = interaction.guild.get_member(discord_id)
        display_name = member.display_name if member else f"User {discord_id}"
        try:
            data = await api.fetch_player_stats(apex_uid, platform)
            global_data = data.get('global', {})
            rank_data = global_data.get('rank', {})
            rp = int(rank_data.get('rankScore', 0) or 0)
            rank_label = f"{rank_data.get('rankName', 'Unranked')} {rank_data.get('rankDiv', '')}".strip()
            apex_name = global_data.get('name', 'Unknown')
        except Exception:
            rp = int(user_row[4] or 0)
            rank_label = "Cached"
            apex_name = str(apex_uid)

        return {
            "display_name": display_name,
            "apex_name": apex_name,
            "platform": platform,
            "rank_label": rank_label,
            "rp": rp,
        }

    entries = await asyncio.gather(*[_fetch_entry(u) for u in users])
    entries.sort(key=lambda e: e["rp"], reverse=True)

    now_et = datetime.now(TIMEZONE_ET)
    formatted_time = now_et.strftime("%m/%d/%Y %I:%M %p").lstrip("0")
    embed = create_leaderboard_embed(interaction.guild.name, entries, formatted_time)
    await interaction.followup.send(embed=embed)


@app_commands.command(name="history", description="View your (or a friend's) recent RP session history")
async def history(interaction: discord.Interaction, player: discord.Member = None):
    """Display recent completed RP sessions and lifetime net RP."""
    target = player or interaction.user
    user = await db.get_user(target.id)
    if user is None:
        await interaction.response.send_message(
            f"❌ {target.display_name} is not registered yet.",
            ephemeral=True
        )
        return

    if target.id != interaction.user.id and not (await db.get_preferences(target.id))["share_history"]:
        await interaction.response.send_message("❌ This player has chosen not to share their session history.", ephemeral=True)
        return

    sessions = await db.get_user_sessions(target.id, limit=8)
    totals = await db.get_user_session_totals(target.id)
    now_et = datetime.now(TIMEZONE_ET)
    formatted_time = now_et.strftime("%m/%d/%Y %I:%M %p").lstrip("0")
    embed = create_history_embed(target.display_name, sessions, totals, formatted_time)
    if not sessions:
        await interaction.response.send_message(embed=embed, ephemeral=True)
        return
    view = QuickActionsView(interaction.user.id, actions=("progress",), target=target)
    await interaction.response.send_message(embed=embed, view=view, ephemeral=True)
    view.interaction = interaction


@app_commands.command(name="export_history", description="Download your RP session history as a private CSV")
async def export_history(interaction: discord.Interaction):
    """Send only the caller's completed RP sessions as a private CSV attachment."""
    if await db.get_user(interaction.user.id) is None:
        await interaction.response.send_message("❌ Register first to export your RP history.", ephemeral=True)
        return
    sessions = await db.get_all_user_sessions(interaction.user.id)
    if not sessions:
        await interaction.response.send_message("No recorded RP sessions to export yet.", ephemeral=True)
        return

    output = StringIO(newline="")
    writer = csv.writer(output)
    writer.writerow(("started_at", "ended_at", "start_rp", "end_rp", "rp_change", "source"))
    writer.writerows((started_at, ended_at, start_rp, end_rp, rp_change, source)
                     for start_rp, end_rp, rp_change, started_at, ended_at, source in sessions)
    file = discord.File(BytesIO(output.getvalue().encode("utf-8-sig")), filename="waypoint-rp-history.csv")
    await interaction.response.send_message(
        "Your recorded RP session history is attached. This file is visible only to you.",
        file=file,
        ephemeral=True,
    )


@app_commands.command(name="track", description="Toggle tracking your Apex RP (start/stop)")
@app_commands.guild_only()
async def track(interaction: discord.Interaction):
    """Toggle manual RP tracking for the calling user."""
    await interaction.response.defer(ephemeral=True)
    await toggle_tracking(interaction)


async def toggle_tracking(interaction: discord.Interaction):
    """Start or stop manual tracking; the interaction must already be deferred."""
    discord_id = interaction.user.id
    user = await db.get_user(discord_id)

    if user is None:
        await interaction.followup.send(
            "❌ You are not registered. Please use `/register` first.",
            ephemeral=True,
        )
        return

    guild_id = interaction.guild.id if interaction.guild else None
    discord_server_id = user[1] if len(user) > 1 else guild_id
    apex_uid = user[2] if len(user) > 2 else None
    platform = user[3] if len(user) > 3 else None
    current_RP = user[4] if len(user) > 4 else None
    time_registered = user[5] if len(user) > 5 else None

    try:
        player_data = await api.fetch_player_stats(apex_uid, platform)
        rank_data = player_data["global"]["rank"]
        apex_rp = int(rank_data["rankScore"])
        rank_label = f"{rank_data.get('rankName', '')} {rank_data.get('rankDiv', '')}".strip() or None
    except Exception as e:
        await interaction.followup.send(f"❌ Failed to fetch RP from API: {e}", ephemeral=True)
        return

    if time_registered:
        try:
            start_time = parse_timestamp(time_registered, TIMEZONE_ET)
            if start_time is None:
                raise ValueError("Invalid timestamp")
        except ValueError:
            await db.update_user_tracking(discord_id, apex_rp, None)
            await interaction.followup.send(
                "❌ Tracking start time in DB was invalid and has been reset. Run `/track` again to start a new session.",
                ephemeral=True,
            )
            return

        end_time = datetime.now(TIMEZONE_ET)
        start_rp = current_RP if current_RP is not None else apex_rp
        rp_change = apex_rp - start_rp
        time_played = format_time_difference(start_time, end_time)
        duration_short = format_duration_short(start_time, end_time)
        avg_rp_per_hour = format_rp_per_hour(rp_change, start_time, end_time)

        await db.update_user_tracking(discord_id, apex_rp, None)
        await db.record_session(
            discord_id, discord_server_id, start_rp, apex_rp, start_time, end_time, source="manual"
        )

        summary_embed = create_session_summary_embed(
            player_name=interaction.user.display_name,
            start_rp=start_rp,
            end_rp=apex_rp,
            duration_str=duration_short,
            rp_per_hour_str=avg_rp_per_hour,
            rank_label=rank_label,
            source="manual",
        )

        # Post to server sessions feed if configured and RP changed
        preferences = await db.get_preferences(discord_id)
        if rp_change != 0 and discord_server_id and preferences["public_sessions"]:
            server = await db.get_server(discord_server_id)
            sessions_channel_id = server[3] if server and len(server) > 3 else None
            if sessions_channel_id:
                feed_channel = bot.get_channel(sessions_channel_id)
                if feed_channel:
                    try:
                        await feed_channel.send(embed=summary_embed)
                    except Exception as e:
                        print(f"❌ Failed to post manual session to channel {sessions_channel_id}: {e}")

        view = QuickActionsView(discord_id, actions=("progress", "session"))
        await interaction.followup.send(
            content=f"✅ Tracking ended ({time_played}).",
            embed=summary_embed,
            view=view,
            ephemeral=True,
        )
        view.interaction = interaction
        await refresh_progress_panel(bot, db, api, discord_id)
        return

    started_at = datetime.now(TIMEZONE_ET)
    await db.update_user_tracking(discord_id, apex_rp, started_at)
    embed = discord.Embed(
        title="▶️ Tracking started",
        description=(
            f"Starting RP: **{apex_rp:,}**\n"
            "Tap **Start / Stop** when you finish to save the session, or **Discard** to drop it."
        ),
        colour=discord.Colour.green(),
        timestamp=started_at,
    )
    await interaction.followup.send(embed=embed, view=SessionControlsView(), ephemeral=True)


@app_commands.command(name="getsteam", description="Show your saved Steam profile (ephemeral)")
async def getsteam(interaction: discord.Interaction):
    """Display the invoking user's saved Steam info."""
    user = await db.get_user(interaction.user.id)
    if user is None:
        await interaction.response.send_message("❌ You are not registered. Use `/register` first.", ephemeral=True)
        return

    steam_id = user[8] if len(user) > 8 else None
    if not steam_id:
        await interaction.response.send_message("❌ No Steam ID saved. Set one with `/setsteam`.", ephemeral=True)
        return

    await interaction.response.defer(ephemeral=True)
    player = await api.get_steam_player(steam_id)

    if player is None:
        await interaction.followup.send(
            f"⚠️ Steam ID `{steam_id}` saved, but the profile could not be fetched (it may be private).",
            ephemeral=True,
        )
        return

    persona = player.get('personaname', 'Unknown')
    avatar = player.get('avatarfull') or player.get('avatar')
    profile_url = f"https://steamcommunity.com/profiles/{player.get('steamid')}"

    embed = discord.Embed(
        title=f"Steam: {persona}",
        description=f"ID: `{player.get('steamid')}`\n[Profile]({profile_url})",
        color=discord.Colour.blue(),
    )
    if avatar:
        embed.set_thumbnail(url=avatar)

    await interaction.followup.send(embed=embed, ephemeral=True)


@app_commands.command(name="setsteam", description="Register your SteamID64 or vanity name for automatic Apex monitoring")
async def setsteam(interaction: discord.Interaction, steamid: str):
    """Save the invoking user's SteamID64 to the database for Apex play monitoring."""
    await interaction.response.defer(ephemeral=True)
    discord_id = interaction.user.id

    user = await db.get_user(discord_id)
    if user is None:
        await interaction.followup.send("❌ You are not registered. Use `/register` first.", ephemeral=True)
        return

    player = await api.get_steam_player(steamid)
    if player is None:
        await interaction.followup.send(
            "❌ Could not validate that Steam ID/vanity exists. Please provide a valid SteamID64 or vanity name.",
            ephemeral=True,
        )
        return

    resolved_steamid = player.get('steamid')
    persona = player.get('personaname')

    try:
        success = await db.update_user_steam_id(discord_id, resolved_steamid)
        if success:
            embed = discord.Embed(
                title="✅ Steam linked",
                description=(
                    f"Saved **{persona}** (`{resolved_steamid}`).\n"
                    "PC Apex sessions are now tracked automatically while your Steam game details are public."
                ),
                colour=discord.Colour.green(),
            )
            avatar = player.get('avatarfull') or player.get('avatar')
            if avatar:
                embed.set_thumbnail(url=avatar)
            await interaction.followup.send(embed=embed, ephemeral=True)
        else:
            await interaction.followup.send("❌ Failed to save Steam ID (user not found in database).", ephemeral=True)
    except Exception as e:
        await interaction.followup.send(f"❌ Failed to save Steam ID: {e}", ephemeral=True)


PREFERENCE_DETAILS = {
    "public_sessions": ("Public session posts", "Post your finished sessions in the server's session feed."),
    "session_dms": ("Session DMs", "DM you a summary when a Steam-tracked session ends."),
    "leaderboard_opt_in": ("Leaderboard", "Show you on `/leaderboard`."),
    "share_history": ("Share history", "Let other players view your `/history` and `/progress`, and show RP "
                                       "history on your live `/stats` summary."),
    "map_reminders": ("Map reminders", "Allow ranked map reminders. Turning this off clears a pending reminder."),
}


def create_preferences_embed(display_name, settings):
    embed = discord.Embed(
        title=f"⚙️ Preferences — {display_name}",
        description="Tap a button to turn a setting on or off. Changes save immediately.",
        colour=discord.Colour.blurple(),
    )
    for key, (label, detail) in PREFERENCE_DETAILS.items():
        embed.add_field(name=f"{label} — {'✅ On' if settings[key] else '❌ Off'}", value=detail, inline=False)
    return embed


class PreferenceToggle(discord.ui.Button):
    def __init__(self, key, enabled, row):
        super().__init__(
            label=PREFERENCE_DETAILS[key][0],
            emoji="✅" if enabled else "❌",
            style=discord.ButtonStyle.success if enabled else discord.ButtonStyle.secondary,
            row=row,
        )
        self.key = key

    async def callback(self, interaction: discord.Interaction):
        view = self.view
        current = await db.get_preferences(interaction.user.id)
        settings = await db.update_preferences(interaction.user.id, **{self.key: not current[self.key]})
        view.render(settings)
        await interaction.response.edit_message(
            embed=create_preferences_embed(interaction.user.display_name, settings), view=view
        )
        if self.key == "share_history":
            await sync_panel_privacy(interaction, settings)


class PreferencesView(OwnedView):
    def __init__(self, owner_id, settings):
        super().__init__(owner_id)
        self.render(settings)

    def render(self, settings):
        self.clear_items()
        for index, key in enumerate(PREFERENCE_DETAILS):
            self.add_item(PreferenceToggle(key, settings[key], row=index // 3))


async def show_preferences(interaction: discord.Interaction, settings):
    view = PreferencesView(interaction.user.id, settings)
    await interaction.response.send_message(
        embed=create_preferences_embed(interaction.user.display_name, settings), view=view, ephemeral=True
    )
    view.interaction = interaction


async def send_preferences(interaction: discord.Interaction):
    if await db.get_user(interaction.user.id) is None:
        await interaction.response.send_message("❌ Register first to manage tracking preferences.", ephemeral=True)
        return
    await show_preferences(interaction, await db.get_preferences(interaction.user.id))


@app_commands.command(name="preferences", description="Control how your RP activity and notifications are shared")
async def preferences(
    interaction: discord.Interaction,
    public_sessions: bool = None,
    session_dms: bool = None,
    leaderboard: bool = None,
    share_history: bool = None,
    map_reminders: bool = None,
):
    """Show toggle buttons for the caller's preferences, applying any options passed directly."""
    user = await db.get_user(interaction.user.id)
    if user is None:
        await interaction.response.send_message("❌ Register first to manage tracking preferences.", ephemeral=True)
        return
    requested = {
        "public_sessions": public_sessions,
        "session_dms": session_dms,
        "leaderboard_opt_in": leaderboard,
        "share_history": share_history,
        "map_reminders": map_reminders,
    }
    changes = {key: value for key, value in requested.items() if value is not None}
    settings = await db.update_preferences(interaction.user.id, **changes) if changes else await db.get_preferences(interaction.user.id)
    await show_preferences(interaction, settings)
    if share_history is not None:
        await sync_panel_privacy(interaction, settings)


async def sync_panel_privacy(interaction, settings):
    """Redraw the player's live summary so it shows or hides RP history right away."""
    await refresh_progress_panel(bot, db, api, interaction.user.id)
    panel = await db.get_progress_panel(interaction.user.id)
    if not settings["share_history"] and panel is not None and panel[3] != HIDDEN_HISTORY:
        await interaction.followup.send(LIVE_PANEL_HIDE_RETRY_NOTE, ephemeral=True)


PROGRESS_PERIODS = ("season", "30d", "7d")


async def progress_access_error(viewer_id, target):
    if await db.get_user(target.id) is None:
        return f"❌ {target.display_name} is not registered."
    if target.id != viewer_id and not (await db.get_preferences(target.id))["share_history"]:
        return "❌ This player has chosen not to share their progress."
    return None


class ProgressView(OwnedView):
    """Period switcher for /progress charts, plus posting your live summary."""

    def __init__(self, owner_id, target, guild_id, period, season_label):
        super().__init__(owner_id)
        self.target = target
        self.guild_id = guild_id
        self.period = period
        self.season_label = season_label
        self.render()

    def render(self):
        self.clear_items()
        labels = {"season": self.season_label or "Last 90 days", "30d": "30 days", "7d": "7 days"}
        for period in PROGRESS_PERIODS:
            selected = period == self.period
            button = discord.ui.Button(
                label=labels[period][:80],
                style=discord.ButtonStyle.primary if selected else discord.ButtonStyle.secondary,
                disabled=selected,
            )
            button.callback = partial(self.switch, period)
            self.add_item(button)
        if self.guild_id is not None and self.target.id == self.owner_id:
            button = discord.ui.Button(label="Post live summary here", emoji="📌",
                                       style=discord.ButtonStyle.success, row=1)
            button.callback = self.post_live_chart
            self.add_item(button)

    async def switch(self, period, interaction: discord.Interaction):
        error = await progress_access_error(interaction.user.id, self.target)
        if error:
            self.stop()
            await interaction.response.edit_message(content=error, embed=None, attachments=[], view=None)
            return
        embed, chart, window = await build_progress(db, api, self.target, self.guild_id, period)
        self.season_label = window.label if window else None
        self.period = period
        self.render()
        await interaction.response.edit_message(embed=embed, attachments=[chart] if chart else [], view=self)

    async def post_live_chart(self, interaction: discord.Interaction):
        # A deferred update keeps this panel as the original response, so on_timeout still disables its buttons.
        await interaction.response.defer()
        note = await post_progress_panel(
            bot, db, api, interaction.user, self.guild_id, interaction.channel, ProgressPanelView(bot, db)
        )
        await interaction.followup.send(note, ephemeral=True)


async def send_progress(interaction: discord.Interaction, target, period="season"):
    error = await progress_access_error(interaction.user.id, target)
    if error:
        await interaction.response.send_message(error, ephemeral=True)
        return
    guild_id = interaction.guild.id if interaction.guild else None
    embed, chart, window = await build_progress(db, api, target, guild_id, period)
    view = ProgressView(interaction.user.id, target, guild_id, period, window.label if window else None)
    reply = {"embed": embed, "view": view, "ephemeral": True}
    if chart:
        reply["file"] = chart
    await interaction.response.send_message(**reply)
    view.interaction = interaction


def _goal_deadline(raw_deadline, window, now):
    if raw_deadline:
        try:
            target_date = date.fromisoformat(raw_deadline)
        except ValueError:
            raise ValueError("Enter the deadline as YYYY-MM-DD.") from None
        deadline = datetime.combine(target_date, time(23, 59, 59), TIMEZONE_ET)
        if deadline < now:
            raise ValueError("The deadline must be today or a future date.")
        return deadline

    if window is None or window.end is None or window.end <= now:
        raise ValueError("Season end is unavailable. Provide a deadline as YYYY-MM-DD.")
    return window.end.astimezone(TIMEZONE_ET)


@goal_group.command(name="set", description="Set a rank goal and see the RP/day pace needed to reach it")
@app_commands.choices(rank=GOAL_RANK_CHOICES)
@app_commands.describe(deadline="Optional YYYY-MM-DD deadline; defaults to the current split end")
async def set_rank_goal(
    interaction: discord.Interaction,
    rank: app_commands.Choice[str],
    deadline: str = None,
):
    user = await db.get_user(interaction.user.id)
    if user is None:
        await interaction.response.send_message("❌ Register first to set a rank goal.", ephemeral=True)
        return

    rank_name = rank.value
    if rank_name == "Predator":
        target_rp = int(api.get_predcap_value(user[3]) or 0)
        if target_rp <= 0:
            await interaction.response.send_message(
                "❌ Predator RP threshold is unavailable for your platform right now. Try again later.",
                ephemeral=True,
            )
            return
    else:
        target_rp = next(threshold for threshold, name in RANK_THRESHOLDS if name == rank_name)

    try:
        player_data = await api.fetch_player_stats(user[2], user[3])
        rank_data = player_data["global"]["rank"]
        current_rp = int(rank_data["rankScore"])
    except (KeyError, TypeError, ValueError):
        await interaction.response.send_message(
            "❌ I couldn't get your current RP from the Apex API. Try again later.",
            ephemeral=True,
        )
        return

    if current_rp >= target_rp:
        await interaction.response.send_message(
            f"You're already at or above the {rank_name} goal ({target_rp:,} RP).",
            ephemeral=True,
        )
        return

    now = datetime.now(TIMEZONE_ET)
    guild_id = interaction.guild.id if interaction.guild else None
    window = await current_season_window(db, api, guild_id, now)
    try:
        goal_deadline = _goal_deadline(deadline, window, now)
    except ValueError as error:
        await interaction.response.send_message(f"❌ {error}", ephemeral=True)
        return

    await db.save_rank_goal(
        interaction.user.id, rank_name, target_rp, current_rp, goal_deadline.isoformat(), now.isoformat()
    )
    await interaction.response.send_message(
        f"🎯 Rank goal set: **{rank_name}** at **{target_rp:,} RP** by "
        f"{goal_deadline.strftime('%b %d, %Y')}.\nUse `/goal status` to check your live pace.",
        ephemeral=True,
    )


@goal_group.command(name="status", description="Check your rank goal and the RP/day pace needed")
async def rank_goal_status(interaction: discord.Interaction):
    user = await db.get_user(interaction.user.id)
    if user is None:
        await interaction.response.send_message("❌ Register first to check a rank goal.", ephemeral=True)
        return
    goal = await db.get_rank_goal(interaction.user.id)
    if goal is None:
        await interaction.response.send_message("You don't have a rank goal yet. Use `/goal set`.", ephemeral=True)
        return

    try:
        player_data = await api.fetch_player_stats(user[2], user[3])
        rank_data = player_data["global"]["rank"]
        current_rp = int(rank_data["rankScore"])
    except (KeyError, TypeError, ValueError):
        await interaction.response.send_message(
            "❌ I couldn't get your current RP from the Apex API. Try again later.",
            ephemeral=True,
        )
        return

    goal_rank, target_rp, start_rp, deadline_value, created_at_value = goal
    try:
        deadline = parse_timestamp(deadline_value, TIMEZONE_ET)
        created_at = parse_timestamp(created_at_value, TIMEZONE_ET)
    except ValueError:
        deadline = created_at = None
    if deadline is None or created_at is None:
        await interaction.response.send_message(
            "❌ Your saved goal has invalid dates. Set it again with `/goal set`.",
            ephemeral=True,
        )
        return

    now = datetime.now(TIMEZONE_ET)
    remaining_rp = max(0, target_rp - current_rp)
    embed = discord.Embed(title=f"🎯 Rank goal — {goal_rank}", colour=discord.Colour.gold())
    embed.add_field(name="Current RP", value=f"{current_rp:,} / {target_rp:,}", inline=True)
    embed.add_field(name="Remaining", value=f"{remaining_rp:,} RP", inline=True)
    embed.add_field(name="Deadline", value=discord.utils.format_dt(deadline, "D"), inline=True)

    if remaining_rp == 0:
        embed.description = "✅ Goal reached!"
    elif now >= deadline:
        embed.description = f"⏰ Deadline passed; **{remaining_rp:,} RP** remained."
    else:
        days_left = (deadline - now).total_seconds() / 86400
        embed.add_field(name="Needed pace", value=f"≈{ceil(remaining_rp / days_left):,} RP/day", inline=True)
        elapsed_days = (now - created_at).total_seconds() / 86400
        if elapsed_days > 0:
            current_pace = (current_rp - start_rp) / elapsed_days
            embed.add_field(name="Pace since goal set", value=f"{current_pace:+,.0f} RP/day", inline=True)
        else:
            embed.add_field(name="Pace since goal set", value="Not enough time elapsed", inline=True)
    await interaction.response.send_message(embed=embed, ephemeral=True)


@goal_group.command(name="clear", description="Remove your current rank goal")
async def clear_rank_goal(interaction: discord.Interaction):
    deleted = await db.delete_rank_goal(interaction.user.id)
    message = "✅ Rank goal cleared." if deleted else "You don't have a rank goal to clear."
    await interaction.response.send_message(message, ephemeral=True)


@app_commands.command(name="progress", description="Graph your observed RP progress this season")
@app_commands.guild_only()
async def progress(interaction: discord.Interaction, player: discord.Member = None):
    await send_progress(interaction, player or interaction.user)


async def build_recap_embed(member):
    """Return (embed, has_sessions) for the member's last seven days."""
    since = datetime.now(TIMEZONE_ET) - timedelta(days=7)
    sessions = await db.get_user_sessions_since(member.id, since.isoformat())
    summary = summarize_observed_points(observed_rp_points(sessions, since))
    embed = discord.Embed(title=f"🗓️ Weekly RP recap — {member.display_name}", colour=discord.Colour.blue())
    if summary is None:
        embed.colour = discord.Colour.greyple()
        embed.description = "No RP sessions were recorded in the last seven days."
        return embed, False
    embed.add_field(name="Observed change", value=f"{summary['change']:+,} RP", inline=True)
    embed.add_field(name="First → latest", value=f"{summary['first_rp']:,} → {summary['latest_rp']:,} RP", inline=True)
    embed.add_field(name="Observed peak", value=f"{summary['peak_rp']:,} RP", inline=True)
    embed.add_field(name="Recorded sessions", value=str(len(sessions)), inline=True)
    embed.set_footer(text="Based on completed tracked sessions only.")
    return embed, True


class RecapView(OwnedView):
    @discord.ui.button(label="Graph this week", emoji="📈", style=discord.ButtonStyle.primary)
    async def graph(self, interaction: discord.Interaction, button: discord.ui.Button):
        guild_id = interaction.guild.id if interaction.guild else None
        embed, chart, window = await build_progress(db, api, interaction.user, guild_id, "7d")
        self.stop()
        view = ProgressView(interaction.user.id, interaction.user, guild_id, "7d", window.label if window else None)
        view.interaction = interaction
        await interaction.response.edit_message(embed=embed, attachments=[chart] if chart else [], view=view)


@app_commands.command(name="recap", description="Summarize your observed RP activity over the last seven days")
async def recap(interaction: discord.Interaction):
    user = await db.get_user(interaction.user.id)
    if user is None:
        await interaction.response.send_message("❌ Register first to view an RP recap.", ephemeral=True)
        return
    embed, has_sessions = await build_recap_embed(interaction.user)
    if not has_sessions:
        await interaction.response.send_message(embed=embed, ephemeral=True)
        return
    view = RecapView(interaction.user.id)
    await interaction.response.send_message(embed=embed, view=view, ephemeral=True)
    view.interaction = interaction


def _started(value):
    try:
        parsed = parse_timestamp(value, TIMEZONE_ET)
    except ValueError:
        parsed = None
    return discord.utils.format_dt(parsed, "R") if parsed else "at an unknown time"


def _rp(value):
    return f"{value:,} RP" if isinstance(value, int) else "unknown RP"


async def build_session_embed(discord_id):
    state = await db.get_active_sessions(discord_id)
    if state is None:
        return None
    manual_start, manual_rp, steam_start, steam_rp, steam_active, steam_paused = state
    manual = f"🟢 Started {_started(manual_start)} at **{_rp(manual_rp)}**" if manual_start else "⚪ Not running"
    if steam_active:
        steam = f"🟢 Started {_started(steam_start)} at **{_rp(steam_rp)}**"
    elif steam_paused:
        steam = "⏸️ Paused until Apex closes"
    else:
        steam = "⚪ Not running"
    active = bool(manual_start or steam_active)
    embed = discord.Embed(
        title="🎮 Tracking status",
        colour=discord.Colour.green() if active else discord.Colour.greyple(),
    )
    embed.add_field(name="Manual /track", value=manual, inline=False)
    embed.add_field(name="Steam auto-track", value=steam, inline=False)
    embed.set_footer(text="Start / Stop saves a manual session · Discard drops active tracking without saving")
    return embed


def create_cancel_embed(manual, steam):
    if not manual and not steam:
        return discord.Embed(
            title="Nothing to cancel", description="No active tracking sessions to cancel.",
            colour=discord.Colour.greyple(),
        )
    cancelled = " and ".join(label for active, label in ((manual, "manual tracking"), (steam, "Steam tracking")) if active)
    description = f"Cancelled {cancelled}; no RP session was recorded."
    if steam:
        description += "\nSteam tracking resumes after you close Apex."
    return discord.Embed(title="🗑️ Tracking discarded", description=description, colour=discord.Colour.orange())


class ConfirmDiscardView(OwnedView):
    def __init__(self, owner_id):
        super().__init__(owner_id, timeout=120)

    @discord.ui.button(label="Discard tracking", emoji="🗑️", style=discord.ButtonStyle.danger)
    async def confirm(self, interaction: discord.Interaction, button: discord.ui.Button):
        self.stop()
        manual, steam = await db.cancel_active_sessions(interaction.user.id)
        await interaction.response.edit_message(embed=create_cancel_embed(manual, steam), view=None)

    @discord.ui.button(label="Keep tracking", style=discord.ButtonStyle.secondary)
    async def keep(self, interaction: discord.Interaction, button: discord.ui.Button):
        self.stop()
        embed = discord.Embed(title="Still tracking", description="Nothing was discarded.",
                              colour=discord.Colour.greyple())
        await interaction.response.edit_message(embed=embed, view=None)


class SessionControlsView(discord.ui.View):
    """Persistent session buttons; each press acts on the member who pressed it."""

    def __init__(self):
        super().__init__(timeout=None)

    @discord.ui.button(label="Start / Stop", emoji="⏯️", style=discord.ButtonStyle.primary,
                       custom_id="waypoint:session:toggle")
    async def toggle(self, interaction: discord.Interaction, button: discord.ui.Button):
        await interaction.response.defer(ephemeral=True, thinking=True)
        await toggle_tracking(interaction)

    @discord.ui.button(label="Discard", emoji="🗑️", style=discord.ButtonStyle.danger,
                       custom_id="waypoint:session:discard")
    async def discard(self, interaction: discord.Interaction, button: discord.ui.Button):
        state = await db.get_active_sessions(interaction.user.id)
        if state is None:
            await interaction.response.send_message("❌ Register first to use session tracking.", ephemeral=True)
            return
        if not (state[0] or state[4]):
            await interaction.response.send_message(embed=create_cancel_embed(False, False), ephemeral=True)
            return
        embed = discord.Embed(
            title="⚠️ Discard active tracking?",
            description="The current session will be dropped and no RP change will be recorded.",
            colour=discord.Colour.orange(),
        )
        view = ConfirmDiscardView(interaction.user.id)
        await interaction.response.send_message(embed=embed, view=view, ephemeral=True)
        view.interaction = interaction

    @discord.ui.button(label="Refresh", emoji="🔄", style=discord.ButtonStyle.secondary,
                       custom_id="waypoint:session:refresh")
    async def refresh(self, interaction: discord.Interaction, button: discord.ui.Button):
        embed = await build_session_embed(interaction.user.id)
        if embed is None:
            await interaction.response.send_message("❌ Register first to use session tracking.", ephemeral=True)
            return
        await interaction.response.edit_message(embed=embed, view=self)


async def send_session_status(interaction: discord.Interaction):
    embed = await build_session_embed(interaction.user.id)
    if embed is None:
        await interaction.response.send_message("❌ Register first to use session tracking.", ephemeral=True)
        return
    await interaction.response.send_message(embed=embed, view=SessionControlsView(), ephemeral=True)


@session_group.command(name="status", description="See your manual and Steam tracking status")
async def session_status(interaction: discord.Interaction):
    await send_session_status(interaction)


@session_group.command(name="cancel", description="Cancel your active RP tracking without recording a session")
async def session_cancel(interaction: discord.Interaction):
    manual, steam = await db.cancel_active_sessions(interaction.user.id)
    await interaction.response.send_message(embed=create_cancel_embed(manual, steam), ephemeral=True)


class QuickActionsView(OwnedView):
    """Shortcut buttons that open other private panels."""

    LABELS = {"progress": ("Progress", "📈"), "session": ("Session", "🎮"), "preferences": ("Preferences", "⚙️")}

    def __init__(self, owner_id, actions=("progress", "session", "preferences"), target=None):
        super().__init__(owner_id)
        self.target = target
        handlers = {"progress": self.open_progress, "session": self.open_session, "preferences": self.open_preferences}
        for action in actions:
            label, emoji = self.LABELS[action]
            button = discord.ui.Button(label=label, emoji=emoji, style=discord.ButtonStyle.secondary)
            button.callback = handlers[action]
            self.add_item(button)

    async def open_progress(self, interaction: discord.Interaction):
        await send_progress(interaction, self.target or interaction.user)

    async def open_session(self, interaction: discord.Interaction):
        await send_session_status(interaction)

    async def open_preferences(self, interaction: discord.Interaction):
        await send_preferences(interaction)


def _ranked_rotation_maps():
    """Return the known ranked maps keyed by rotation ("current"/"next")."""
    ranked = api.map_data.get("ranked", {}) if isinstance(api.map_data, dict) else {}
    if not isinstance(ranked, dict):
        return {}
    rotation = {}
    for key in ("current", "next"):
        entry = ranked.get(key)
        if isinstance(entry, dict) and entry.get("map"):
            rotation[key] = entry["map"]
    return rotation


async def set_map_reminder(interaction: discord.Interaction, map_name):
    """Validate and save a reminder; returns (embed, None) on success or (None, error text)."""
    if interaction.guild is None:
        return None, "❌ Map reminders can only be set inside a server."
    if await db.get_user(interaction.user.id) is None:
        return None, "❌ Register first to set a map reminder."
    if not (await db.get_preferences(interaction.user.id))["map_reminders"]:
        return None, "Map reminders are disabled in `/preferences`."
    await api.fetch_all_data()
    rotation = _ranked_rotation_maps()
    choices = list(dict.fromkeys(rotation.values()))
    matched = next((name for name in choices if name.casefold() == map_name.strip().casefold()), None)
    if matched is None:
        return None, f"❌ Choose one of the currently known ranked maps: {', '.join(choices) or 'rotation unavailable'}."
    if await db.get_ranked_map_state() is None and rotation.get("current"):
        await db.set_ranked_map_state(rotation["current"])
    await db.save_map_reminder(interaction.user.id, interaction.guild.id, interaction.channel.id, matched)
    embed = discord.Embed(
        title="🔔 Map reminder set",
        description=(
            f"I'll post one reminder in <#{interaction.channel.id}> when **{matched}** next becomes the ranked map.\n"
            "This replaces any earlier reminder."
        ),
        colour=discord.Colour.blue(),
    )
    return embed, None


class MapReminderView(OwnedView):
    @discord.ui.button(label="Cancel reminder", emoji="🔕", style=discord.ButtonStyle.danger)
    async def cancel(self, interaction: discord.Interaction, button: discord.ui.Button):
        self.stop()
        deleted = await db.delete_map_reminder(interaction.user.id)
        await interaction.response.edit_message(embed=create_map_cancel_embed(deleted), view=None)


def create_map_cancel_embed(deleted):
    if deleted:
        return discord.Embed(title="🔕 Map reminder cancelled", description="You won't get a ranked map reminder.",
                             colour=discord.Colour.greyple())
    return discord.Embed(title="No active reminder", description="You have no active map reminder.",
                         colour=discord.Colour.greyple())


async def respond_with_map_reminder(interaction: discord.Interaction, map_name):
    """Save a reminder and reply privately; the interaction must already be deferred."""
    embed, error = await set_map_reminder(interaction, map_name)
    if error:
        await interaction.followup.send(error, ephemeral=True)
        return
    view = MapReminderView(interaction.user.id)
    await interaction.followup.send(embed=embed, view=view, ephemeral=True)
    view.interaction = interaction


@map_reminder_group.command(name="set", description="Remind you when a ranked map next becomes active")
@app_commands.guild_only()
async def map_reminder_set(interaction: discord.Interaction, map_name: str):
    await interaction.response.defer(ephemeral=True)
    await respond_with_map_reminder(interaction, map_name)


@map_reminder_group.command(name="status", description="Show your active ranked map reminder")
async def map_reminder_status(interaction: discord.Interaction):
    reminder = await db.get_map_reminder(interaction.user.id)
    if reminder is None:
        embed = discord.Embed(
            title="No active reminder",
            description="You have no active map reminder. Tap 🔔 under `/maps` or use `/mapreminder set`.",
            colour=discord.Colour.greyple(),
        )
        await interaction.response.send_message(embed=embed, ephemeral=True)
        return
    embed = discord.Embed(
        title="🔔 Active map reminder",
        description=f"Reminder set for **{reminder[2]}** in <#{reminder[1]}>.",
        colour=discord.Colour.blue(),
    )
    view = MapReminderView(interaction.user.id)
    await interaction.response.send_message(embed=embed, view=view, ephemeral=True)
    view.interaction = interaction


@map_reminder_group.command(name="cancel", description="Cancel your ranked map reminder")
async def map_reminder_cancel(interaction: discord.Interaction):
    deleted = await db.delete_map_reminder(interaction.user.id)
    await interaction.response.send_message(embed=create_map_cancel_embed(deleted), ephemeral=True)
