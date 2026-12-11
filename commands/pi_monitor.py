"""Raspberry Pi temperature checks for a self-hosted WayPoint bot."""
import asyncio
import logging
import sqlite3
from datetime import date, datetime, time
from time import monotonic

import discord
from discord import app_commands
from discord.ext import commands, tasks

from config import ADMIN_ROLE, OWNER_DISCORD_ID
from utils import read_cpu_temp_c

log = logging.getLogger(__name__)

SOFT_THROTTLE_TEMP_C = 60.0
WARN_TEMP_C = 70.0
CRITICAL_TEMP_C = 80.0
RECOVERY_TEMP_C = 55.0
CRITICAL_HYSTERESIS_C = 5.0
ALERT_COOLDOWN_SECONDS = 1800.0
LEVEL_RANK = {"soft_throttle": 1, "warning": 2, "critical": 3}
ALERT_MESSAGES = {
    "critical": "🔥 **CRITICAL Pi Temp Alert:** CPU is at **{t:.1f}°C** (hard thermal throttling ≥ 80°C)!",
    "warning": "⚠️ **Pi Temp Warning:** CPU reached **{t:.1f}°C** (≥ 70°C).",
    "soft_throttle": "🌡️ **Pi Soft-Throttle Notice:** CPU reached **{t:.1f}°C** "
                     "(Pi 3B+ soft throttling starts at 60°C).",
}


def _level(t: float) -> str | None:
    if t >= CRITICAL_TEMP_C:
        return "critical"
    if t >= WARN_TEMP_C:
        return "warning"
    if t >= SOFT_THROTTLE_TEMP_C:
        return "soft_throttle"
    return None


def _status(t: float, critical_label: str) -> str:
    if t >= CRITICAL_TEMP_C:
        return critical_label
    return "⚠️ Warm" if t >= WARN_TEMP_C else "✅ Normal"


class PiMonitor(commands.Cog):
    def __init__(self, bot, db):
        self.bot = bot
        self.db = db
        self._last_alert_level: str | None = None
        self._last_alert_time: float = 0.0
        self._last_daily_date: date | None = None

    async def cog_load(self):
        self.check_pi_temp.start()

    async def cog_unload(self):
        task = self.check_pi_temp.get_task()
        if task is not None:
            self.check_pi_temp.cancel()
            await asyncio.gather(task, return_exceptions=True)

    async def _notify_owners(self, message):
        # A configured installation owner takes precedence over Discord guild ownership.
        owner_ids = dict.fromkeys(OWNER_DISCORD_ID or guild.owner_id for guild in self.bot.guilds)
        for owner_id in owner_ids:
            if owner_id is None:
                continue
            try:
                user = self.bot.get_user(owner_id) or await self.bot.fetch_user(owner_id)
                await user.send(message)
            except discord.HTTPException as exc:  # Includes Forbidden when DMs are closed.
                log.warning("Could not DM Pi temperature notification to owner %s: %s", owner_id, exc)

    async def _evaluate_temp(self, temp_c: float, now_dt: datetime | None = None):
        now = monotonic()
        now_dt = now_dt or datetime.now()
        level = _level(temp_c)
        messages = []
        if self._last_alert_level == "critical" and temp_c < CRITICAL_TEMP_C - CRITICAL_HYSTERESIS_C:
            self._last_alert_level = level
            self._last_alert_time = now
            messages.append(f"✅ **Pi Cooling Down:** CPU dropped from critical to **{temp_c:.1f}°C**.")

        if temp_c < RECOVERY_TEMP_C:
            self._last_alert_level = None
        elif level is not None and (
            self._last_alert_level is None
            or LEVEL_RANK[level] > LEVEL_RANK[self._last_alert_level]
            or now - self._last_alert_time >= ALERT_COOLDOWN_SECONDS
        ):
            self._last_alert_level = level
            self._last_alert_time = now
            messages.append(ALERT_MESSAGES[level].format(t=temp_c))

        today = now_dt.date()
        if now_dt.time() >= time(8, 30) and self._last_daily_date != today:
            self._last_daily_date = today
            messages.append(f"🌡️ **Daily Pi Health Report:** CPU temp is **{temp_c:.1f}°C** "
                            f"({_status(temp_c, '🔥 Hot')}).")

        for message in messages:
            await self._notify_owners(message)

    @tasks.loop(minutes=5)
    async def check_pi_temp(self):
        try:
            enabled = await self.db.is_pi_monitor_enabled()
        except sqlite3.OperationalError as exc:
            log.warning("Skipping Pi temperature check: could not read monitor setting: %s", exc)
            return
        if enabled:
            temp_c = read_cpu_temp_c()
            if temp_c is not None:
                await self._evaluate_temp(temp_c)

    @check_pi_temp.before_loop
    async def before_check_pi_temp(self):
        await self.bot.wait_until_ready()

    @app_commands.command(name="pi-temp", description="Check the host CPU temperature and monitor setting")
    @app_commands.guild_only()
    @app_commands.checks.has_role(ADMIN_ROLE)
    async def pi_temp(self, interaction: discord.Interaction):
        temp_c = read_cpu_temp_c()
        if temp_c is None:
            message = "ℹ️ CPU thermal sensor not available on this host (not running on Raspberry Pi Linux)."
        else:
            switch = "🔔 On" if await self.db.is_pi_monitor_enabled() else "🔕 Off"
            message = (f"🌡️ Raspberry Pi CPU Temperature: **{temp_c:.1f}°C** ({_status(temp_c, '🔥 Critical')})\n"
                       f"Background alerts: **{switch}**")
        await interaction.response.send_message(message, ephemeral=True)

    @app_commands.command(name="pi-monitor", description="Turn Pi temperature alerts and the daily report on or off")
    @app_commands.guild_only()
    @app_commands.checks.has_role(ADMIN_ROLE)
    async def pi_monitor(self, interaction: discord.Interaction, enabled: bool):
        await self.db.set_pi_monitor_enabled(enabled)
        if enabled:
            message = "🔔 Pi temperature alerts and the daily report are now **on** for this bot."
        else:
            self._last_alert_level = None
            self._last_alert_time = 0.0
            message = ("🔕 Pi temperature alerts and the daily report are now **off** for this bot in every server. "
                       "`/pi-temp` still works for manual checks.")
        await interaction.response.send_message(message, ephemeral=True)
