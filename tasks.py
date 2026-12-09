"""
Periodic tasks for the WayPoint Discord bot using discord.ext.tasks.
"""
import asyncio
import discord
from discord.ext import tasks
from datetime import datetime, time
from config import OWNER_DISCORD_ID, TIMEZONE_ET
from embeds import (
    create_player_stats_embed,
    create_server_status_embed,
    create_session_summary_embed,
)
from utils import (
    check_cpu_temp,
    format_duration_short,
    format_rp_per_hour,
    parse_timestamp,
)


# Global references (will be set by setup_tasks)
bot = None
db = None
api = None


async def _notify_owner(text):
    try:
        user = await bot.fetch_user(OWNER_DISCORD_ID)
        await user.send(text)
    except discord.HTTPException as e:
        print(f"❌ Could not deliver CPU temperature notification: {e}")


@tasks.loop(time=time(hour=9, minute=0, tzinfo=TIMEZONE_ET))
async def thermal_throttle_check():
    """Send daily Raspberry Pi CPU temperature check to the bot owner."""
    if not OWNER_DISCORD_ID:
        return
    cpu_temp = check_cpu_temp()
    if cpu_temp is not None:
        await _notify_owner(f"🤖 Daily CPU Temperature: {cpu_temp.temperature:.1f}°C")


@thermal_throttle_check.before_loop
async def before_thermal_throttle_check():
    await bot.wait_until_ready()


@thermal_throttle_check.error
async def thermal_throttle_check_error_handler(error):
    """Handle errors in the thermal throttle check task."""
    print(f"❌ Thermal throttle check task error: {error}")


@tasks.loop(minutes=10)
async def thermal_throttle_alert():
    """Alert the bot owner if Raspberry Pi CPU temperature is elevated."""
    if not OWNER_DISCORD_ID:
        return
    cpu_temp = check_cpu_temp()
    if cpu_temp is not None:
        if cpu_temp.temperature >= 80:
            await _notify_owner(f"🚩 URGENT Warning: CPU temperature is at {cpu_temp.temperature:.1f}°C.")
        elif cpu_temp.temperature > 70:
            await _notify_owner(f"⚠️ Critical Warning: CPU temperature is at {cpu_temp.temperature:.1f}°C.")
        elif cpu_temp.temperature >= 65:
            await _notify_owner(f"🚩 Pi is running hotter than usual. CPU temperature is at {cpu_temp.temperature:.1f}°C.")


@thermal_throttle_alert.before_loop
async def before_thermal_throttle_alert():
    await bot.wait_until_ready()


@thermal_throttle_alert.error
async def thermal_throttle_alert_error_handler(error):
    """Handle errors in the thermal throttle alert task."""
    print(f"❌ Thermal throttle alert task error: {error}")


@tasks.loop(minutes=1)
async def update_stats_periodically():
    """Update player stats embeds every minute."""
    try:
        await api.fetch_all_data()
        users = await db.get_all_users()

        for user in users:
            discord_id = user[0]
            apex_uid = user[2] if len(user) > 2 else None
            platform = user[3] if len(user) > 3 else None
            stats_message_id = user[6] if len(user) > 6 else None
            stats_channel_id = user[7] if len(user) > 7 else None

            if not stats_message_id or not stats_channel_id:
                continue

            channel = bot.get_channel(stats_channel_id)
            if channel is None:
                print(f"❌ Could not find channel ID {stats_channel_id} for user {discord_id}")
                continue

            try:
                message = await channel.fetch_message(stats_message_id)
            except discord.HTTPException as e:
                print(f"❌ Could not fetch stats message {stats_message_id} for user {discord_id}: {e}")
                continue

            now_et = datetime.now(TIMEZONE_ET)
            formatted_time = now_et.strftime("%m/%d/%Y %I:%M %p").lstrip("0")

            try:
                updated_embed = await create_player_stats_embed(platform, apex_uid, formatted_time, api)
            except Exception as e:
                print(f"❌ Failed to create stats embed for user {discord_id}: {e}")
                continue

            try:
                await message.edit(embed=updated_embed)
            except discord.Forbidden:
                print(f"❌ Bot lacks permissions to edit message ID {stats_message_id} in channel ID {stats_channel_id} for user {discord_id}")
            except discord.HTTPException as e:
                print(f"❌ Failed to edit stats message for user {discord_id}: {e}")

    except Exception as e:
        print(f"❌ Error in update_stats_periodically: {e}")


@update_stats_periodically.before_loop
async def before_update_stats():
    await bot.wait_until_ready()


@update_stats_periodically.error
async def stats_error_handler(error):
    print(f"❌ Stats update task error: {error}")


@tasks.loop(minutes=5)
async def update_server_stats_periodically():
    """Update server status embeds every 5 minutes."""
    try:
        await api.fetch_all_data()
        servers = await db.get_all_servers()

        for server in servers:
            discord_server_id = server[0]
            apex_server_channel_id = server[1] if len(server) > 1 else None
            apex_server_message_id = server[2] if len(server) > 2 else None

            if not apex_server_channel_id or not apex_server_message_id:
                continue

            channel = bot.get_channel(apex_server_channel_id)
            if channel is None:
                print(f"❌ Could not find channel ID {apex_server_channel_id} for server {discord_server_id}")
                continue

            try:
                message = await channel.fetch_message(apex_server_message_id)
            except discord.HTTPException as e:
                print(f"❌ Could not fetch status message {apex_server_message_id} for server {discord_server_id}: {e}")
                continue

            now_et = datetime.now(TIMEZONE_ET)
            formatted_time = now_et.strftime("%m/%d/%Y %I:%M %p").lstrip("0")
            updated_embed = create_server_status_embed(formatted_time, api)

            try:
                await message.edit(embed=updated_embed)
            except discord.Forbidden:
                print(f"❌ Bot lacks permissions to edit message ID {apex_server_message_id} in channel ID {apex_server_channel_id} for server {discord_server_id}")
            except discord.HTTPException as e:
                print(f"❌ Failed to edit server status message for server {discord_server_id}: {e}")

    except Exception as e:
        print(f"❌ Error in update_server_stats_periodically: {e}")


@update_server_stats_periodically.before_loop
async def before_update_server_stats():
    await bot.wait_until_ready()


@update_server_stats_periodically.error
async def server_stats_error_handler(error):
    print(f"❌ Server stats update task error: {error}")


@tasks.loop(seconds=60)
async def apex_play_monitor():
    """
    Monitor users' Steam status; when they start playing Apex (appid=1172470),
    record their RP. When they stop playing, record the session and notify.
    """
    try:
        users = await db.get_all_users()
        for user in users:
            discord_id = user[0]
            discord_server_id = user[1] if len(user) > 1 else None
            apex_uid = user[2] if len(user) > 2 else None
            platform = user[3] if len(user) > 3 else None
            current_RP = user[4] if len(user) > 4 else None
            steam_id = user[8] if len(user) > 8 else None
            session_start_RP = user[9] if len(user) > 9 else None
            session_start_time = user[10] if len(user) > 10 else None
            is_in_game = bool(user[11]) if len(user) > 11 and user[11] is not None else False
            steam_paused = bool(user[12]) if len(user) > 12 and user[12] is not None else False

            if not steam_id:
                continue

            try:
                gameid = await api.get_player_game(steam_id)
            except Exception as e:
                print(f"❌ Failed to get Steam game for {steam_id}: {e}")
                continue

            if steam_paused:
                if gameid is None or str(gameid) != "1172470":
                    await db.set_steam_paused(discord_id, False)
                continue

            if gameid is not None and str(gameid) == '1172470':
                if not is_in_game:
                    try:
                        player_data = await api.fetch_player_stats(apex_uid, platform)
                        rp = int(player_data['global']['rank']['rankScore'])
                    except Exception as e:
                        print(f"❌ Failed to fetch RP for {apex_uid}: {e}")
                        continue

                    now = datetime.now(TIMEZONE_ET)
                    await db.set_session_start(discord_id, rp, now)
                    print(f"▶️ Recorded session start for {discord_id}: {rp} RP at {now}")
            elif is_in_game:
                rank_label = None
                player_name = str(discord_id)
                try:
                    player_data = await api.fetch_player_stats(apex_uid, platform)
                    global_data = player_data.get('global', {})
                    rank_data = global_data.get('rank', {})
                    final_rp = int(rank_data['rankScore'])
                    player_name = global_data.get('name', player_name)
                    rank_label = f"{rank_data.get('rankName', '')} {rank_data.get('rankDiv', '')}".strip() or None
                except Exception as e:
                    print(f"❌ Failed to fetch final RP for {apex_uid}: {e}")
                    continue

                now = datetime.now(TIMEZONE_ET)
                start_rp = session_start_RP if session_start_RP is not None else (current_RP or 0)
                delta = final_rp - start_rp

                await db.set_session_end(discord_id, final_rp)

                if delta == 0:
                    print(f"ℹ️ No RP change for {discord_id}; skipping notification")
                    continue

                start_dt = parse_timestamp(session_start_time, TIMEZONE_ET) or now
                await db.record_session(
                    discord_id,
                    discord_server_id,
                    start_rp,
                    final_rp,
                    start_dt,
                    now,
                    source="steam",
                )

                duration_str = format_duration_short(start_dt, now)
                rp_hr_str = format_rp_per_hour(delta, start_dt, now)

                try:
                    user_obj = await bot.fetch_user(discord_id)
                    display_name = user_obj.display_name
                except Exception:
                    user_obj = None
                    display_name = player_name

                summary_embed = create_session_summary_embed(
                    player_name=display_name,
                    start_rp=start_rp,
                    end_rp=final_rp,
                    duration_str=duration_str,
                    rp_per_hour_str=rp_hr_str,
                    rank_label=rank_label,
                    source="steam",
                )

                preferences = await db.get_preferences(discord_id)
                # Post to the server feed only when the player has opted in.
                if preferences["public_sessions"] and discord_server_id:
                    server = await db.get_server(discord_server_id)
                    sessions_channel_id = server[3] if server and len(server) > 3 else None
                    if sessions_channel_id:
                        feed_channel = bot.get_channel(sessions_channel_id)
                        if feed_channel:
                            try:
                                await feed_channel.send(embed=summary_embed)
                            except Exception as e:
                                print(f"❌ Failed to post session to channel {sessions_channel_id}: {e}")

                # Send a session DM only when the player has opted in.
                if user_obj and preferences["session_dms"]:
                    try:
                        await user_obj.send(embed=summary_embed)
                        print(f"✉️ Sent session summary to {discord_id}: {delta} RP")
                    except Exception as e:
                        print(f"❌ Failed to send DM to {discord_id}: {e}")

    except Exception as e:
        print(f"❌ Error in apex_play_monitor: {e}")


@apex_play_monitor.before_loop
async def before_apex_play_monitor():
    await bot.wait_until_ready()


@apex_play_monitor.error
async def apex_play_monitor_error_handler(error):
    print(f"❌ Apex play monitor task error: {error}")


@tasks.loop(seconds=60)
async def map_reminder_monitor():
    """Deliver one-shot reminders when the ranked map changes to a saved target."""
    try:
        await api.fetch_all_data()
        ranked = api.map_data.get("ranked", {}) if isinstance(api.map_data, dict) else {}
        current = ranked.get("current", {}) if isinstance(ranked, dict) else {}
        current_map = current.get("map") if isinstance(current, dict) else None
        if not current_map:
            return
        previous_map = await db.get_ranked_map_state()
        if previous_map is None:
            await db.set_ranked_map_state(current_map)
            return
        if str(previous_map).casefold() == str(current_map).casefold():
            return

        delivery_failed = False
        for discord_id, _, channel_id, map_name in await db.get_map_reminders():
            if str(map_name).casefold() != str(current_map).casefold():
                continue
            if not (await db.get_preferences(discord_id))["map_reminders"]:
                await db.delete_map_reminder(discord_id)
                continue
            channel = bot.get_channel(channel_id)
            if channel is None:
                delivery_failed = True
                continue
            try:
                await channel.send(
                    f"🔔 <@{discord_id}> — **{current_map}** is now the ranked map.",
                    allowed_mentions=discord.AllowedMentions(users=[discord.Object(id=discord_id)]),
                )
            except discord.HTTPException as e:
                print(f"❌ Could not deliver map reminder to {discord_id}: {e}")
                delivery_failed = True
                continue
            await db.delete_map_reminder(discord_id)
        if not delivery_failed:
            await db.set_ranked_map_state(current_map)
    except Exception as e:
        print(f"❌ Error in map_reminder_monitor: {e}")


@map_reminder_monitor.before_loop
async def before_map_reminder_monitor():
    await bot.wait_until_ready()


@map_reminder_monitor.error
async def map_reminder_monitor_error_handler(error):
    print(f"❌ Map reminder task error: {error}")


CORE_LOOPS = (update_stats_periodically, update_server_stats_periodically, apex_play_monitor, map_reminder_monitor)
OWNER_LOOPS = (thermal_throttle_alert, thermal_throttle_check)


def setup_tasks(bot_instance, db_instance, api_instance):
    """Initialize and start all periodic tasks."""
    global bot, db, api
    bot = bot_instance
    db = db_instance
    api = api_instance

    for loop in CORE_LOOPS + (OWNER_LOOPS if OWNER_DISCORD_ID else ()):
        if not loop.is_running():
            loop.start()
            print(f"✅ Started {loop.coro.__name__}")


async def stop_tasks():
    """Wait for active jobs to exit before their API and Discord clients close."""
    pending = []
    for loop in CORE_LOOPS + OWNER_LOOPS:
        task = loop.get_task()
        if task is not None and not task.done():
            loop.cancel()
            pending.append(task)
    await asyncio.gather(*pending, return_exceptions=True)
