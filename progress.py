"""Live player summaries and RP progress charts shared by /stats, /progress, and background tasks."""
import asyncio
from collections import defaultdict
from dataclasses import dataclass
from datetime import datetime, timedelta

import discord

from analytics import observed_rp_points, summarize_observed_points, summarize_play_time
from charts import create_rp_chart
from config import TIMEZONE_ET
from embeds import get_next_rank_info, get_rank_color
from seasons import resolve_season_window
from utils import format_duration_short, format_rp_per_hour

PROGRESS_PERIOD_DAYS = {"30d": 30, "7d": 7}
CHART_FILENAME = "rp-progress.png"
PANEL_FOOTER = "Live summary · rank updates when your RP changes; the chart redraws after each tracked session"
LIVE_CHART_NOTE = "Observed RP at session boundaries plus your current RP; gaps are not interpolated."
HISTORY_HIDDEN_NOTE = "🔒 RP history is private (**Share history** is off in `/preferences`)."
# Panel window_key values that are not season windows: history hidden, or a pre-merge /stats message.
HIDDEN_HISTORY = "hidden"
LEGACY_PANEL = "legacy /stats"
DIVISIONS = {1: "I", 2: "II", 3: "III", 4: "IV"}
# Serializes posting, redrawing, and removing each player's live summary so none can be orphaned.
_panel_locks = defaultdict(asyncio.Lock)


@dataclass
class PlayerSummary:
    embed: discord.Embed
    chart: discord.File | None
    window_key: str | None
    rank_key: str | None


async def current_season_window(db, api, guild_id, now=None):
    override = await db.get_season(guild_id) if guild_id is not None else None
    return resolve_season_window(override, api.current_season, now or datetime.now(TIMEZONE_ET), TIMEZONE_ET)


def _window_key(window, sharing):
    if not sharing:
        return HIDDEN_HISTORY
    return window.key if window else None


def _cached_badges(api):
    badges = getattr(api, "rank_badges", None)
    return badges if isinstance(badges, dict) else {}


async def _progress_window(db, api, guild_id, period, now):
    """Return (since, chart title, season window or None, notes) for a progress period."""
    window = await current_season_window(db, api, guild_id, now)
    if period in PROGRESS_PERIOD_DAYS:
        days = PROGRESS_PERIOD_DAYS[period]
        return now - timedelta(days=days), f"RP progress — last {days} days", window, []
    if window:
        return window.start.astimezone(TIMEZONE_ET), f"{window.label} RP progress", window, []
    note = ("Season dates are unavailable right now, so this shows the last 90 days. "
            "An admin can set a start date with `/season`.")
    return now - timedelta(days=90), "RP progress — last 90 days", None, [note]


def _add_ends_field(embed, window):
    if window and window.end:
        ends = f"{discord.utils.format_dt(window.end, 'D')} ({discord.utils.format_dt(window.end, 'R')})"
        embed.add_field(name="Ends", value=ends, inline=True)


async def build_progress(db, api, target, guild_id, period):
    """Return (embed, chart file or None, season window or None) for a progress period."""
    now = datetime.now(TIMEZONE_ET)
    since, title, window, notes = await _progress_window(db, api, guild_id, period, now)
    sessions = await db.get_user_sessions_since(target.id, since.isoformat())
    points = observed_rp_points(sessions, since)
    summary = summarize_observed_points(points)
    embed = discord.Embed(title=f"📈 {target.display_name} — {title}", colour=discord.Colour.teal())
    chart = None
    if summary is None:
        embed.colour = discord.Colour.greyple()
        notes.insert(0, "No tracked RP sessions in this window yet. Use `/track` or link Steam with `/setsteam`.")
    else:
        embed.add_field(name="First observed", value=f"{summary['first_rp']:,} RP", inline=True)
        embed.add_field(name="Latest observed", value=f"{summary['latest_rp']:,} RP", inline=True)
        embed.add_field(name="Observed change", value=f"{summary['change']:+,} RP", inline=True)
        embed.add_field(name="Observed peak", value=f"{summary['peak_rp']:,} RP", inline=True)
        embed.add_field(name="Tracked since", value=summary["tracked_since"].strftime("%b %d, %Y"), inline=True)
        embed.set_footer(text="Points are recorded session boundaries; gaps are not interpolated.")
        if len(points) >= 2:
            # Called before responding to an interaction, so only use badges that are already downloaded.
            chart = discord.File(create_rp_chart(points, title, _cached_badges(api)), filename=CHART_FILENAME)
            embed.set_image(url=f"attachment://{CHART_FILENAME}")
    if period not in PROGRESS_PERIOD_DAYS:
        _add_ends_field(embed, window)
    if notes:
        embed.description = "\n".join(notes)
    return embed, chart, window


def player_rank(player_data):
    """Return the live rank from a /bridge payload, or None if it is missing."""
    rank = ((player_data or {}).get("global") or {}).get("rank")
    if not isinstance(rank, dict):
        return None
    try:
        score = int(rank.get("rankScore"))
    except (TypeError, ValueError):
        return None
    return {"name": rank.get("rankName") or "Unranked", "div": rank.get("rankDiv"),
            "score": score, "img": rank.get("rankImg")}


def _rank_key(rank):
    return None if rank is None else f"{rank['name']}|{rank['div']}|{rank['score']}"


async def fetch_player(api, user):
    """Fetch a registered player's /bridge payload, or None if the Apex API is unavailable."""
    try:
        return await api.fetch_player_stats(user[2], user[3])
    except ValueError as e:
        print(f"❌ Could not fetch the live rank for {user[0]}: {e}")
        return None


def _add_rank_fields(embed, api, rank, platform):
    label = f"{rank['name']} {DIVISIONS.get(rank['div'], rank['div'])}" if rank["div"] else rank["name"]
    embed.colour = get_rank_color(rank["name"])
    embed.add_field(name="🏆 Rank", value=label, inline=True)
    embed.add_field(name="🌟 Ranked points", value=f"{rank['score']:,} RP", inline=True)
    if "predator" not in rank["name"].lower():
        rp_left, next_rank = get_next_rank_info(rank["score"], api.get_predcap_value(platform))
        embed.add_field(name=f"🎯 RP to {next_rank}", value=f"{rp_left:,} RP", inline=True)
    if rank["img"]:
        embed.set_thumbnail(url=rank["img"])


async def _add_history(embed, db, member, since, title, window, rank, now, badges):
    """Add this split's progress fields; returns (chart file or None, notes)."""
    period = window.label if window else "the last 90 days"
    sessions = await db.get_user_sessions_since(member.id, since.isoformat())
    points = observed_rp_points(sessions, since)
    if not points:
        return None, [f"No tracked RP sessions in {period} yet. Use `/track` or link Steam with `/setsteam`."]
    if rank is not None:
        points.append((now, rank["score"]))
    summary = summarize_observed_points(points)
    embed.add_field(
        name=f"📈 {period}"[:256],
        value=f"{summary['first_rp']:,} → {summary['latest_rp']:,} RP ({summary['change']:+,})",
        inline=False,
    )
    embed.add_field(name="⛰️ Peak", value=f"{summary['peak_rp']:,} RP", inline=True)
    play = summarize_play_time(sessions, since)
    if play:
        played_until = since + timedelta(seconds=play["seconds"])
        count = f"{play['sessions']} session{'' if play['sessions'] == 1 else 's'}"
        embed.add_field(name="🎮 Played", value=f"{count} · {format_duration_short(since, played_until)}", inline=True)
        embed.add_field(name="⚡ Avg RP/hour", value=format_rp_per_hour(play["rp_change"], since, played_until),
                        inline=True)
    if len(points) < 2:
        return None, []
    options = {"note": LIVE_CHART_NOTE, "highlight_latest": True} if rank is not None else {}
    chart = discord.File(create_rp_chart(points, title, badges, **options), filename=CHART_FILENAME)
    embed.set_image(url=f"attachment://{CHART_FILENAME}")
    return chart, []


async def build_player_summary(db, api, member, guild_id, player_data=None):
    """Summarise a registered player's live rank and, if they share history, their RP progress this split."""
    user = await db.get_user(member.id)
    sharing = (await db.get_preferences(member.id))["share_history"]
    if player_data is None:
        player_data = await fetch_player(api, user)
    badges = await api.fetch_rank_badges()
    rank = player_rank(player_data)
    now = datetime.now(TIMEZONE_ET)
    since, title, window, season_notes = await _progress_window(db, api, guild_id, "season", now)
    embed = discord.Embed(title=f"🎮 {member.display_name} — player summary", colour=discord.Colour.greyple(),
                          timestamp=now)
    apex_name = ((player_data or {}).get("global") or {}).get("name")
    if apex_name:
        embed.set_author(name=f"{apex_name} · {user[3]}", icon_url=rank["img"] if rank else None)
    notes = []
    if rank is None:
        notes.append("Live rank is unavailable right now; it will show on the next update.")
    else:
        _add_rank_fields(embed, api, rank, user[3])
    chart = None
    if sharing:
        chart, history_notes = await _add_history(embed, db, member, since, title, window, rank, now, badges)
        notes += season_notes + history_notes
    else:
        notes.append(HISTORY_HIDDEN_NOTE)
    _add_ends_field(embed, window)
    if notes:
        embed.description = "\n".join(notes)
    return PlayerSummary(embed, chart, _window_key(window, sharing), _rank_key(rank))


async def _build_panel(db, api, member, guild_id, player_data=None):
    summary = await build_player_summary(db, api, member, guild_id, player_data)
    summary.embed.set_footer(text=PANEL_FOOTER)
    return summary


def _panel_message(bot, panel):
    guild_id, channel_id, message_id = panel[:3]
    # Partial objects avoid depending on the channel cache, which can miss channels after restarts.
    return bot.get_partial_messageable(channel_id, guild_id=guild_id).get_partial_message(message_id)


async def _delete_panel_message(bot, panel):
    """Delete a live summary message. Returns False if it may still be visible and a retry could remove it."""
    try:
        await _panel_message(bot, panel).delete()
    except discord.NotFound:
        pass
    except discord.Forbidden as e:
        # Bots can always delete their own messages in channels they can see, so access to this one was lost.
        print(f"⚠️ No access to live summary message {panel[2]} anymore; it is no longer tracked: {e}")
    except discord.HTTPException as e:
        print(f"❌ Could not delete live summary message {panel[2]}: {e}")
        return False
    return True


async def _panel_member(bot, guild_id, discord_id):
    guild = bot.get_guild(guild_id)
    member = guild.get_member(discord_id) if guild is not None else None
    if member is None:
        try:
            member = await bot.fetch_user(discord_id)
        except discord.HTTPException as e:
            print(f"❌ Could not look up {discord_id} for their live summary: {e}")
    return member


class ProgressPanelView(discord.ui.View):
    """Persistent Remove button on live summaries; only the panel's player can use it."""

    def __init__(self, bot, db):
        super().__init__(timeout=None)
        self.bot, self.db = bot, db

    @discord.ui.button(label="Remove", emoji="🗑️", style=discord.ButtonStyle.secondary,
                       custom_id="waypoint:progress:remove")
    async def remove(self, interaction: discord.Interaction, button: discord.ui.Button):
        panel = await self.db.get_progress_panel(interaction.user.id)
        if panel is None or panel[2] != interaction.message.id:
            await interaction.response.send_message("Only the player this live summary belongs to can remove it.",
                                                    ephemeral=True)
            return
        await interaction.response.defer(ephemeral=True, thinking=True)
        removed = await remove_progress_panel(self.bot, self.db, interaction.user.id)
        await interaction.followup.send(
            "🗑️ Your live summary was removed." if removed
            else "❌ I couldn't delete this message right now. Try again shortly.",
            ephemeral=True,
        )


async def _adopt_legacy_panel(bot, db, user):
    """Track a pre-merge /stats message as the player's live summary, or delete it if they already have one."""
    discord_id, guild_id, message_id, channel_id = user[0], user[1], user[6], user[7]
    if not message_id or not channel_id:
        return
    if guild_id is not None and await db.get_progress_panel(discord_id) is None:
        await db.save_progress_panel(discord_id, guild_id, channel_id, message_id, LEGACY_PANEL)
    else:
        # Old /stats messages only showed public rank info, so removing a duplicate is best effort.
        await _delete_panel_message(bot, (guild_id, channel_id, message_id))
    await db.update_user_stats_message(discord_id, None, None)


async def adopt_legacy_stats_panels(bot, db):
    """Fold auto-updating /stats messages from before the merge into live summaries."""
    for user in await db.get_all_users():
        if user[6] and user[7]:
            async with _panel_locks[user[0]]:
                current = await db.get_user(user[0])
                if current is not None:
                    await _adopt_legacy_panel(bot, db, current)


async def post_progress_panel(bot, db, api, member, guild_id, channel, view):
    """Post a player's live summary in channel, replacing their previous one. Returns a reply for the player."""
    if isinstance(channel, discord.Thread):
        return "❌ Live summaries can't be posted in threads because Discord archives them. Use a regular channel."
    async with _panel_locks[member.id]:
        user = await db.get_user(member.id)
        if user is None:
            return "❌ Register first to post a live summary."
        await _adopt_legacy_panel(bot, db, user)
        summary = await _build_panel(db, api, member, guild_id)
        try:
            message = await channel.send(embed=summary.embed, file=summary.chart, view=view)
        except discord.HTTPException:
            return "❌ I can't post here. I need Send Messages, Embed Links, and Attach Files in this channel."
        previous = await db.get_progress_panel(member.id)
        if previous is not None and not await _delete_panel_message(bot, previous):
            # Keep tracking the old panel so it can still be removed, and withdraw the new one.
            await _delete_panel_message(bot, (guild_id, channel.id, message.id))
            return "❌ I couldn't remove your previous live summary, so nothing was moved. Try again shortly."
        await db.save_progress_panel(member.id, guild_id, channel.id, message.id, summary.window_key,
                                     summary.rank_key)
    where = getattr(channel, "mention", None) or "this chat"
    note = (f"📌 Live summary posted in {where}. Your rank updates when your RP changes, and the chart "
            "redraws after each tracked session and when a new split starts.")
    if summary.window_key == HIDDEN_HISTORY:
        note += f"\n{HISTORY_HIDDEN_NOTE}"
    return note


async def _remove(bot, db, discord_id):
    panel = await db.get_progress_panel(discord_id)
    if panel is None:
        return True
    if not await _delete_panel_message(bot, panel):
        # Keep the row so the Remove button and the background loop can retry.
        return False
    await db.delete_progress_panel(discord_id, panel[2])
    return True


async def remove_progress_panel(bot, db, discord_id):
    """Delete a player's live summary. Returns False if its message could not be deleted yet."""
    async with _panel_locks[discord_id]:
        return await _remove(bot, db, discord_id)


async def refresh_progress_panel(bot, db, api, discord_id, player_data=None):
    """Redraw a player's live summary. Returns True if the message was updated."""
    async with _panel_locks[discord_id]:
        panel = await db.get_progress_panel(discord_id)
        if panel is None:
            return False
        if await db.get_user(discord_id) is None:
            await _remove(bot, db, discord_id)
            return False
        guild_id, _, message_id = panel[:3]
        member = await _panel_member(bot, guild_id, discord_id)
        if member is None:
            return False
        summary = await _build_panel(db, api, member, guild_id, player_data)
        try:
            # Re-sending the view also gives adopted pre-merge /stats messages their Remove button.
            await _panel_message(bot, panel).edit(
                embed=summary.embed,
                attachments=[summary.chart] if summary.chart else [],
                view=ProgressPanelView(bot, db),
            )
        except discord.NotFound:
            await db.delete_progress_panel(discord_id, message_id)
            return False
        except discord.Forbidden as e:
            # Lost access or permissions won't come back on their own, so withdraw the summary instead of retrying.
            print(f"❌ No permission to update live summary for {discord_id}: {e}")
            if await _delete_panel_message(bot, panel):
                await db.delete_progress_panel(discord_id, message_id)
            return False
        except discord.HTTPException as e:
            print(f"❌ Failed to update live summary for {discord_id}: {e}")
            return False
        await db.set_progress_panel_state(discord_id, message_id, summary.window_key, summary.rank_key)
        return True


async def refresh_changed_progress_panels(bot, db, api, guild_id=None, check_rank=False):
    """Redraw live summaries whose split or sharing choice changed, or (with check_rank) whose live rank changed.

    Also retries removing summaries of players who unregistered.
    """
    windows = {}
    for discord_id, panel_guild_id, _, _, window_key, rank_key in await db.get_progress_panels(guild_id):
        try:
            user = await db.get_user(discord_id)
            if user is None:
                await remove_progress_panel(bot, db, discord_id)
                continue
            if panel_guild_id not in windows:
                windows[panel_guild_id] = await current_season_window(db, api, panel_guild_id)
            sharing = (await db.get_preferences(discord_id))["share_history"]
            changed = _window_key(windows[panel_guild_id], sharing) != window_key
            player_data = None
            if check_rank:
                player_data = await fetch_player(api, user)
                live_key = _rank_key(player_rank(player_data))
                changed = changed or (live_key is not None and live_key != rank_key)
            if changed:
                await refresh_progress_panel(bot, db, api, discord_id, player_data)
        except Exception as e:
            print(f"❌ Failed to check the live summary for {discord_id}: {e}")
