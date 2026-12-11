"""
Database operations using aiosqlite for the WayPoint Discord bot.
"""
import os
import sqlite3
from datetime import datetime, timezone
from pathlib import Path

import aiosqlite
from config import DB_PATH

# Command and task consumers expect this order even after ALTER TABLE migrations.
USER_COLUMNS = ("discord_id, discord_server_id, apex_uid, platform, current_RP, "
                "time_registered, stats_message_id, stats_channel_id, steam_id, "
                "session_start_RP, session_start_time, is_in_game, steam_paused")

PREFERENCE_DEFAULTS = {
    "public_sessions": True,
    "session_dms": True,
    "leaderboard_opt_in": True,
    "share_history": True,
    "map_reminders": True,
}


class Database:
    """Handles all database operations for the bot."""

    def __init__(self, db_path=None):
        """Initialize the Database instance."""
        self.db_path = db_path or DB_PATH

    async def init(self):
        """Initialize the database, create tables, and run migrations."""
        async with aiosqlite.connect(self.db_path) as db:
            await db.execute('''
                CREATE TABLE IF NOT EXISTS servers (
                    discord_server_id INTEGER PRIMARY KEY,
                    apex_server_channel_id INTEGER,
                    apex_server_message_id INTEGER,
                    sessions_channel_id INTEGER
                )
            ''')
            await db.execute('''
                CREATE TABLE IF NOT EXISTS bot_settings (
                    key TEXT PRIMARY KEY,
                    value TEXT NOT NULL
                )
            ''')

            await db.execute('''
                CREATE TABLE IF NOT EXISTS users (
                    discord_id INTEGER PRIMARY KEY,
                    discord_server_id INTEGER,
                    apex_uid TEXT,
                    platform TEXT,
                    current_RP INTEGER,
                    time_registered TIMESTAMP,
                    stats_message_id INTEGER,
                    stats_channel_id INTEGER,
                    steam_id TEXT,
                    session_start_RP INTEGER,
                    session_start_time TIMESTAMP,
                    is_in_game INTEGER DEFAULT 0,
                    steam_paused INTEGER DEFAULT 0
                )
            ''')

            await db.execute('''
                CREATE TABLE IF NOT EXISTS sessions (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    discord_id INTEGER NOT NULL,
                    discord_server_id INTEGER,
                    start_rp INTEGER NOT NULL,
                    end_rp INTEGER NOT NULL,
                    rp_change INTEGER NOT NULL,
                    started_at TIMESTAMP NOT NULL,
                    ended_at TIMESTAMP NOT NULL,
                    source TEXT NOT NULL
                )
            ''')

            await db.execute('''
                CREATE TABLE IF NOT EXISTS player_preferences (
                    discord_id INTEGER PRIMARY KEY,
                    public_sessions INTEGER NOT NULL DEFAULT 1,
                    session_dms INTEGER NOT NULL DEFAULT 1,
                    leaderboard_opt_in INTEGER NOT NULL DEFAULT 1,
                    share_history INTEGER NOT NULL DEFAULT 1,
                    map_reminders INTEGER NOT NULL DEFAULT 1
                )
            ''')
            await db.execute('''
                CREATE TABLE IF NOT EXISTS seasons (
                    discord_server_id INTEGER PRIMARY KEY,
                    start_date TEXT NOT NULL,
                    label TEXT NOT NULL,
                    updated_at TEXT
                )
            ''')
            await db.execute('''
                CREATE TABLE IF NOT EXISTS progress_panels (
                    discord_id INTEGER PRIMARY KEY,
                    discord_server_id INTEGER NOT NULL,
                    channel_id INTEGER NOT NULL,
                    message_id INTEGER NOT NULL,
                    window_key TEXT,
                    rank_key TEXT
                )
            ''')
            await db.execute('''
                CREATE TABLE IF NOT EXISTS map_reminders (
                    discord_id INTEGER PRIMARY KEY,
                    discord_server_id INTEGER NOT NULL,
                    channel_id INTEGER NOT NULL,
                    map_name TEXT NOT NULL,
                    enabled INTEGER NOT NULL DEFAULT 1
                )
            ''')
            await db.execute('''
                CREATE TABLE IF NOT EXISTS map_state (
                    id INTEGER PRIMARY KEY CHECK (id = 1),
                    ranked_map TEXT
                )
            ''')
            await db.execute('''
                CREATE TABLE IF NOT EXISTS rank_goals (
                    discord_id INTEGER PRIMARY KEY,
                    rank TEXT NOT NULL,
                    target_rp INTEGER NOT NULL,
                    start_rp INTEGER NOT NULL,
                    deadline TEXT NOT NULL,
                    created_at TEXT NOT NULL
                )
            ''')
            await db.commit()

            # Migrations for existing databases
            async with db.execute("PRAGMA table_info(users)") as cursor:
                user_cols = [row[1] for row in await cursor.fetchall()]

            user_migrations = []
            if 'platform' not in user_cols:
                user_migrations.append("ALTER TABLE users ADD COLUMN platform TEXT")
            if 'current_RP' not in user_cols:
                user_migrations.append("ALTER TABLE users ADD COLUMN current_RP INTEGER")
            if 'stats_message_id' not in user_cols:
                user_migrations.append("ALTER TABLE users ADD COLUMN stats_message_id INTEGER")
            if 'stats_channel_id' not in user_cols:
                user_migrations.append("ALTER TABLE users ADD COLUMN stats_channel_id INTEGER")
            if 'steam_id' not in user_cols:
                user_migrations.append("ALTER TABLE users ADD COLUMN steam_id TEXT")
            if 'session_start_RP' not in user_cols:
                user_migrations.append("ALTER TABLE users ADD COLUMN session_start_RP INTEGER")
            if 'session_start_time' not in user_cols:
                user_migrations.append("ALTER TABLE users ADD COLUMN session_start_time TIMESTAMP")
            if 'is_in_game' not in user_cols:
                user_migrations.append("ALTER TABLE users ADD COLUMN is_in_game INTEGER DEFAULT 0")
            if 'steam_paused' not in user_cols:
                user_migrations.append("ALTER TABLE users ADD COLUMN steam_paused INTEGER DEFAULT 0")

            async with db.execute("PRAGMA table_info(servers)") as cursor:
                server_cols = [row[1] for row in await cursor.fetchall()]

            server_migrations = []
            if 'sessions_channel_id' not in server_cols:
                server_migrations.append("ALTER TABLE servers ADD COLUMN sessions_channel_id INTEGER")

            async with db.execute("PRAGMA table_info(seasons)") as cursor:
                season_cols = [row[1] for row in await cursor.fetchall()]

            season_migrations = []
            if 'updated_at' not in season_cols:
                season_migrations.append("ALTER TABLE seasons ADD COLUMN updated_at TEXT")

            async with db.execute("PRAGMA table_info(progress_panels)") as cursor:
                panel_cols = [row[1] for row in await cursor.fetchall()]

            panel_migrations = []
            if 'rank_key' not in panel_cols:
                panel_migrations.append("ALTER TABLE progress_panels ADD COLUMN rank_key TEXT")

            for migration in user_migrations + server_migrations + season_migrations + panel_migrations:
                await db.execute(migration)
                print(f"⚙️ Migrated: {migration}")

            await db.commit()
            print("✅ Database initialized and ready!")

    async def is_pi_monitor_enabled(self) -> bool:
        async with aiosqlite.connect(self.db_path) as db:
            async with db.execute("SELECT value FROM bot_settings WHERE key = 'pi_monitor_enabled'") as cursor:
                row = await cursor.fetchone()
        return row is None or row[0] == "1"

    async def set_pi_monitor_enabled(self, enabled: bool) -> None:
        async with aiosqlite.connect(self.db_path) as db:
            await db.execute(
                "INSERT INTO bot_settings (key, value) VALUES ('pi_monitor_enabled', ?) "
                "ON CONFLICT(key) DO UPDATE SET value = excluded.value", ("1" if enabled else "0",),
            )
            await db.commit()

    async def set_steam_paused(self, discord_id, paused):
        async with aiosqlite.connect(self.db_path) as db:
            await db.execute("UPDATE users SET steam_paused = ? WHERE discord_id = ?", (int(paused), discord_id))
            await db.commit()

    async def get_user(self, discord_id):
        """Get a user row by their Discord ID, or None if not found."""
        async with aiosqlite.connect(self.db_path) as db:
            async with db.execute(f"SELECT {USER_COLUMNS} FROM users WHERE discord_id = ?", (discord_id,)) as cursor:
                return await cursor.fetchone()

    async def get_preferences(self, discord_id):
        async with aiosqlite.connect(self.db_path) as db:
            async with db.execute(
                "SELECT public_sessions, session_dms, leaderboard_opt_in, share_history, map_reminders "
                "FROM player_preferences WHERE discord_id = ?", (discord_id,)
            ) as cursor:
                row = await cursor.fetchone()
        if row is None:
            return PREFERENCE_DEFAULTS.copy()
        return dict(zip(PREFERENCE_DEFAULTS, map(bool, row)))

    async def update_preferences(self, discord_id, **preferences):
        invalid = preferences.keys() - PREFERENCE_DEFAULTS.keys()
        if invalid:
            raise ValueError(f"Unknown preference: {sorted(invalid)[0]}")
        if not preferences:
            return await self.get_preferences(discord_id)
        values = {key: int(value) for key, value in preferences.items()}
        columns = ", ".join(values)
        placeholders = ", ".join("?" for _ in values)
        assignments = ", ".join(f"{key} = excluded.{key}" for key in values)
        async with aiosqlite.connect(self.db_path) as db:
            await db.execute(
                f"INSERT INTO player_preferences (discord_id, {columns}) "
                f"VALUES (?, {placeholders}) ON CONFLICT(discord_id) DO UPDATE SET {assignments}",
                (discord_id, *values.values()),
            )
            await db.commit()
        if preferences.get("map_reminders") is False:
            await self.delete_map_reminder(discord_id)
        return await self.get_preferences(discord_id)

    async def save_season(self, discord_server_id, start_date, label):
        updated_at = datetime.now(timezone.utc).isoformat()
        async with aiosqlite.connect(self.db_path) as db:
            await db.execute(
                "INSERT INTO seasons (discord_server_id, start_date, label, updated_at) VALUES (?, ?, ?, ?) "
                "ON CONFLICT(discord_server_id) DO UPDATE SET start_date=excluded.start_date, "
                "label=excluded.label, updated_at=excluded.updated_at",
                (discord_server_id, start_date, label, updated_at),
            )
            await db.commit()

    async def get_season(self, discord_server_id):
        """Return (start_date, label, updated_at) for a server's /season override, or None."""
        async with aiosqlite.connect(self.db_path) as db:
            async with db.execute(
                "SELECT start_date, label, updated_at FROM seasons WHERE discord_server_id = ?",
                (discord_server_id,),
            ) as cursor:
                return await cursor.fetchone()

    async def clear_season(self, discord_server_id):
        async with aiosqlite.connect(self.db_path) as db:
            cursor = await db.execute("DELETE FROM seasons WHERE discord_server_id = ?", (discord_server_id,))
            await db.commit()
            return cursor.rowcount > 0

    async def save_progress_panel(self, discord_id, discord_server_id, channel_id, message_id, window_key,
                                  rank_key=None):
        async with aiosqlite.connect(self.db_path) as db:
            await db.execute(
                "INSERT INTO progress_panels (discord_id, discord_server_id, channel_id, message_id, window_key, rank_key) "
                "VALUES (?, ?, ?, ?, ?, ?) ON CONFLICT(discord_id) DO UPDATE SET "
                "discord_server_id=excluded.discord_server_id, channel_id=excluded.channel_id, "
                "message_id=excluded.message_id, window_key=excluded.window_key, rank_key=excluded.rank_key",
                (discord_id, discord_server_id, channel_id, message_id, window_key, rank_key),
            )
            await db.commit()

    async def get_progress_panel(self, discord_id):
        """Return (discord_server_id, channel_id, message_id, window_key, rank_key) for a player's live panel, or None."""
        async with aiosqlite.connect(self.db_path) as db:
            async with db.execute(
                "SELECT discord_server_id, channel_id, message_id, window_key, rank_key "
                "FROM progress_panels WHERE discord_id = ?",
                (discord_id,),
            ) as cursor:
                return await cursor.fetchone()

    async def get_progress_panels(self, discord_server_id=None):
        query = ("SELECT discord_id, discord_server_id, channel_id, message_id, window_key, rank_key "
                 "FROM progress_panels")
        params = ()
        if discord_server_id is not None:
            query += " WHERE discord_server_id = ?"
            params = (discord_server_id,)
        async with aiosqlite.connect(self.db_path) as db:
            async with db.execute(query, params) as cursor:
                return await cursor.fetchall()

    async def set_progress_panel_state(self, discord_id, message_id, window_key, rank_key):
        """Record what a live panel currently shows, if it is still that message."""
        async with aiosqlite.connect(self.db_path) as db:
            await db.execute(
                "UPDATE progress_panels SET window_key = ?, rank_key = ? WHERE discord_id = ? AND message_id = ?",
                (window_key, rank_key, discord_id, message_id),
            )
            await db.commit()

    async def delete_progress_panel(self, discord_id, message_id=None):
        """Forget a player's live chart; with message_id, only if it is still that message."""
        query, params = "DELETE FROM progress_panels WHERE discord_id = ?", [discord_id]
        if message_id is not None:
            query += " AND message_id = ?"
            params.append(message_id)
        async with aiosqlite.connect(self.db_path) as db:
            cursor = await db.execute(query, params)
            await db.commit()
            return cursor.rowcount > 0

    async def get_user_sessions_since(self, discord_id, start_time, end_time=None):
        query = """
            SELECT start_rp, end_rp, rp_change, started_at, ended_at, source
            FROM sessions WHERE discord_id = ? AND julianday(ended_at) >= julianday(?)
        """
        params = [discord_id, start_time]
        if end_time is not None:
            query += " AND julianday(ended_at) < julianday(?)"
            params.append(end_time)
        query += " ORDER BY ended_at ASC, id ASC"
        async with aiosqlite.connect(self.db_path) as db:
            async with db.execute(query, params) as cursor:
                return await cursor.fetchall()

    async def get_active_sessions(self, discord_id):
        async with aiosqlite.connect(self.db_path) as db:
            async with db.execute(
                "SELECT time_registered, current_RP, session_start_time, session_start_RP, is_in_game, steam_paused "
                "FROM users WHERE discord_id = ?", (discord_id,)
            ) as cursor:
                return await cursor.fetchone()

    async def cancel_active_sessions(self, discord_id):
        async with aiosqlite.connect(self.db_path) as db:
            async with db.execute(
                "SELECT time_registered, is_in_game FROM users WHERE discord_id = ?", (discord_id,)
            ) as cursor:
                row = await cursor.fetchone()
            if row is None:
                return False, False
            manual_active, steam_active = bool(row[0]), bool(row[1])
            await db.execute(
                """UPDATE users SET time_registered = NULL, session_start_RP = NULL,
                          session_start_time = NULL, is_in_game = 0,
                          steam_paused = CASE WHEN is_in_game = 1 THEN 1 ELSE steam_paused END
                   WHERE discord_id = ?""", (discord_id,)
            )
            await db.commit()
        return manual_active, steam_active

    async def save_map_reminder(self, discord_id, discord_server_id, channel_id, map_name):
        async with aiosqlite.connect(self.db_path) as db:
            await db.execute(
                "INSERT INTO map_reminders (discord_id, discord_server_id, channel_id, map_name, enabled) "
                "VALUES (?, ?, ?, ?, 1) ON CONFLICT(discord_id) DO UPDATE SET "
                "discord_server_id=excluded.discord_server_id, channel_id=excluded.channel_id, "
                "map_name=excluded.map_name, enabled=1",
                (discord_id, discord_server_id, channel_id, map_name),
            )
            await db.commit()

    async def get_map_reminder(self, discord_id):
        async with aiosqlite.connect(self.db_path) as db:
            async with db.execute(
                "SELECT discord_server_id, channel_id, map_name FROM map_reminders "
                "WHERE discord_id = ? AND enabled = 1", (discord_id,)
            ) as cursor:
                return await cursor.fetchone()

    async def get_map_reminders(self):
        async with aiosqlite.connect(self.db_path) as db:
            async with db.execute(
                "SELECT discord_id, discord_server_id, channel_id, map_name "
                "FROM map_reminders WHERE enabled = 1"
            ) as cursor:
                return await cursor.fetchall()

    async def delete_map_reminder(self, discord_id):
        async with aiosqlite.connect(self.db_path) as db:
            cursor = await db.execute("DELETE FROM map_reminders WHERE discord_id = ?", (discord_id,))
            await db.commit()
            return cursor.rowcount > 0

    async def get_ranked_map_state(self):
        async with aiosqlite.connect(self.db_path) as db:
            async with db.execute("SELECT ranked_map FROM map_state WHERE id = 1") as cursor:
                row = await cursor.fetchone()
                return row[0] if row else None

    async def set_ranked_map_state(self, ranked_map):
        async with aiosqlite.connect(self.db_path) as db:
            await db.execute(
                "INSERT INTO map_state (id, ranked_map) VALUES (1, ?) "
                "ON CONFLICT(id) DO UPDATE SET ranked_map=excluded.ranked_map",
                (ranked_map,),
            )
            await db.commit()

    async def integrity_check(self):
        async with aiosqlite.connect(self.db_path) as db:
            async with db.execute("PRAGMA quick_check") as cursor:
                row = await cursor.fetchone()
                return row[0] if row else "No result"

    def _backup_directory(self):
        if self.db_path == ":memory:":
            raise ValueError("In-memory databases cannot be backed up.")
        return Path(self.db_path).resolve().parent / "backups"

    async def create_backup(self):
        directory = self._backup_directory()
        directory.mkdir(mode=0o700, parents=True, exist_ok=True)
        name = f"waypoint-{datetime.now().strftime('%Y%m%d-%H%M%S-%f')}.sqlite3"
        target = directory / name
        temporary = target.with_suffix(".tmp")
        try:
            os.chmod(directory, 0o700)
            async with aiosqlite.connect(self.db_path) as source:
                destination = sqlite3.connect(temporary)
                try:
                    await source.backup(destination)
                finally:
                    destination.close()
            os.chmod(temporary, 0o600)
            os.replace(temporary, target)
        except Exception:
            temporary.unlink(missing_ok=True)
            raise
        return target

    def verify_latest_backup(self):
        directory = self._backup_directory()
        backups = sorted(directory.glob("waypoint-*.sqlite3")) if directory.exists() else []
        if not backups:
            return None, "No local backup exists."
        latest = backups[-1]
        try:
            source = sqlite3.connect(f"{latest.as_uri()}?mode=ro", uri=True)
        except sqlite3.DatabaseError as error:
            return latest, f"Unreadable SQLite database: {error}"
        restored = sqlite3.connect(":memory:")
        try:
            try:
                source.backup(restored)
                result = restored.execute("PRAGMA quick_check").fetchone()
                tables = {
                    row[0] for row in restored.execute(
                        "SELECT name FROM sqlite_master WHERE type = 'table'"
                    )
                }
            except sqlite3.DatabaseError as error:
                return latest, f"Restore test failed: {error}"
        finally:
            source.close()
            restored.close()
        if result is None or result[0] != "ok":
            return latest, f"Restore test failed: {result[0] if result else 'no integrity result'}"
        required_tables = {"users", "servers", "sessions"}
        missing_tables = required_tables - tables
        if missing_tables:
            return latest, f"Restore test failed: missing tables {', '.join(sorted(missing_tables))}"
        return latest, result[0] if result else "No result"

    async def save_user(self, discord_id, discord_server_id, apex_uid, platform, current_RP=0):
        """Save or update a user's registration in the database."""
        async with aiosqlite.connect(self.db_path) as db:
            await db.execute('''
                INSERT INTO users (discord_id, discord_server_id, apex_uid, platform, current_RP)
                VALUES (?, ?, ?, ?, ?)
                ON CONFLICT(discord_id) DO UPDATE SET
                    discord_server_id=excluded.discord_server_id,
                    apex_uid=excluded.apex_uid,
                    platform=excluded.platform
            ''', (discord_id, discord_server_id, apex_uid, platform, current_RP))
            await db.commit()

    async def delete_user(self, discord_id):
        """Remove a user from the database. Returns True if a row was deleted."""
        async with aiosqlite.connect(self.db_path) as db:
            cursor = await db.execute("DELETE FROM users WHERE discord_id = ?", (discord_id,))
            await db.execute("DELETE FROM player_preferences WHERE discord_id = ?", (discord_id,))
            await db.execute("DELETE FROM map_reminders WHERE discord_id = ?", (discord_id,))
            await db.execute("DELETE FROM rank_goals WHERE discord_id = ?", (discord_id,))
            await db.commit()
            return cursor.rowcount > 0

    async def update_user_steam_id(self, discord_id, steam_id):
        """Update a user's Steam ID. Returns True if a row was updated."""
        async with aiosqlite.connect(self.db_path) as db:
            cursor = await db.execute(
                "UPDATE users SET steam_id = ? WHERE discord_id = ?",
                (steam_id, discord_id)
            )
            await db.commit()
            return cursor.rowcount > 0

    async def set_session_start(self, discord_id, start_RP, start_time):
        """Mark the user as in-game and record session start RP/time."""
        started_iso = start_time.isoformat() if hasattr(start_time, "isoformat") else start_time
        async with aiosqlite.connect(self.db_path) as db:
            await db.execute(
                "UPDATE users SET session_start_RP = ?, session_start_time = ?, is_in_game = 1, steam_paused = 0 WHERE discord_id = ?",
                (start_RP, started_iso, discord_id)
            )
            await db.commit()

    async def set_session_end(self, discord_id, final_RP):
        """Mark the user as not in-game, update current RP, and clear Steam session fields."""
        async with aiosqlite.connect(self.db_path) as db:
            await db.execute(
                """UPDATE users SET current_RP = CASE WHEN time_registered IS NULL THEN ? ELSE current_RP END,
                          session_start_RP = NULL, session_start_time = NULL, is_in_game = 0 WHERE discord_id = ?""",
                (final_RP, discord_id)
            )
            await db.commit()

    async def get_all_users(self):
        """Get all users from the database."""
        async with aiosqlite.connect(self.db_path) as db:
            async with db.execute(f"SELECT {USER_COLUMNS} FROM users") as cursor:
                return await cursor.fetchall()

    async def get_server_users(self, discord_server_id):
        """Get all users registered in a specific Discord server."""
        async with aiosqlite.connect(self.db_path) as db:
            async with db.execute(
                f"SELECT {USER_COLUMNS} FROM users WHERE discord_server_id = ?",
                (discord_server_id,)
            ) as cursor:
                return await cursor.fetchall()

    async def update_user_tracking(self, discord_id, current_RP, time_registered=None):
        """Update user tracking information (RP and manual tracking start timestamp)."""
        ts = time_registered.isoformat() if hasattr(time_registered, "isoformat") else time_registered
        async with aiosqlite.connect(self.db_path) as db:
            await db.execute(
                "UPDATE users SET current_RP = ?, time_registered = ? WHERE discord_id = ?",
                (current_RP, ts, discord_id)
            )
            await db.commit()

    async def update_user_stats_message(self, discord_id, stats_message_id, stats_channel_id):
        """Update user's auto-updating stats message and channel IDs."""
        async with aiosqlite.connect(self.db_path) as db:
            await db.execute(
                "UPDATE users SET stats_message_id = ?, stats_channel_id = ? WHERE discord_id = ?",
                (stats_message_id, stats_channel_id, discord_id)
            )
            await db.commit()

    async def record_session(self, discord_id, discord_server_id, start_rp, end_rp, started_at, ended_at, source="manual"):
        """Persist a completed RP session for historical progress tracking."""
        started_iso = started_at.isoformat() if hasattr(started_at, "isoformat") else str(started_at)
        ended_iso = ended_at.isoformat() if hasattr(ended_at, "isoformat") else str(ended_at)
        rp_change = int(end_rp) - int(start_rp)
        async with aiosqlite.connect(self.db_path) as db:
            await db.execute('''
                INSERT INTO sessions (discord_id, discord_server_id, start_rp, end_rp, rp_change, started_at, ended_at, source)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?)
            ''', (discord_id, discord_server_id, int(start_rp), int(end_rp), rp_change, started_iso, ended_iso, source))
            await db.commit()

    async def get_user_sessions(self, discord_id, limit=8):
        """Return the most recent completed sessions for a user."""
        async with aiosqlite.connect(self.db_path) as db:
            async with db.execute('''
                SELECT start_rp, end_rp, rp_change, started_at, ended_at, source
                FROM sessions
                WHERE discord_id = ?
                ORDER BY id DESC
                LIMIT ?
            ''', (discord_id, limit)) as cursor:
                return await cursor.fetchall()

    async def get_all_user_sessions(self, discord_id):
        """Return all completed sessions for a user in chronological order."""
        async with aiosqlite.connect(self.db_path) as db:
            async with db.execute('''
                SELECT start_rp, end_rp, rp_change, started_at, ended_at, source
                FROM sessions
                WHERE discord_id = ?
                ORDER BY ended_at ASC, id ASC
            ''', (discord_id,)) as cursor:
                return await cursor.fetchall()

    async def get_user_session_totals(self, discord_id):
        """Return (session_count, total_rp_change, best_rp_change, worst_rp_change) for a user."""
        async with aiosqlite.connect(self.db_path) as db:
            async with db.execute('''
                SELECT COUNT(*), COALESCE(SUM(rp_change), 0), COALESCE(MAX(rp_change), 0), COALESCE(MIN(rp_change), 0)
                FROM sessions
                WHERE discord_id = ?
            ''', (discord_id,)) as cursor:
                return await cursor.fetchone()

    async def save_rank_goal(self, discord_id, rank, target_rp, start_rp, deadline, created_at):
        """Create or replace a player's rank goal."""
        async with aiosqlite.connect(self.db_path) as db:
            await db.execute(
                "INSERT INTO rank_goals (discord_id, rank, target_rp, start_rp, deadline, created_at) "
                "VALUES (?, ?, ?, ?, ?, ?) ON CONFLICT(discord_id) DO UPDATE SET "
                "rank=excluded.rank, target_rp=excluded.target_rp, start_rp=excluded.start_rp, "
                "deadline=excluded.deadline, created_at=excluded.created_at",
                (discord_id, rank, target_rp, start_rp, deadline, created_at),
            )
            await db.commit()

    async def get_rank_goal(self, discord_id):
        """Return (rank, target_rp, start_rp, deadline, created_at) or None."""
        async with aiosqlite.connect(self.db_path) as db:
            async with db.execute(
                "SELECT rank, target_rp, start_rp, deadline, created_at FROM rank_goals WHERE discord_id = ?",
                (discord_id,),
            ) as cursor:
                return await cursor.fetchone()

    async def delete_rank_goal(self, discord_id):
        """Delete a player's rank goal, returning whether one existed."""
        async with aiosqlite.connect(self.db_path) as db:
            cursor = await db.execute("DELETE FROM rank_goals WHERE discord_id = ?", (discord_id,))
            await db.commit()
            return cursor.rowcount > 0

    async def get_server(self, discord_server_id):
        """Get server configuration by Discord server ID."""
        async with aiosqlite.connect(self.db_path) as db:
            async with db.execute(
                "SELECT * FROM servers WHERE discord_server_id = ?",
                (discord_server_id,)
            ) as cursor:
                return await cursor.fetchone()

    async def save_server_config(
        self,
        discord_server_id,
        apex_server_channel_id=None,
        apex_server_message_id=None,
        sessions_channel_id=None,
    ):
        """Insert or update server config. Only overwrites columns when a non-None value is provided."""
        async with aiosqlite.connect(self.db_path) as db:
            async with db.execute(
                'SELECT * FROM servers WHERE discord_server_id = ?',
                (discord_server_id,)
            ) as cursor:
                row = await cursor.fetchone()

            if row is None:
                await db.execute('''
                    INSERT INTO servers (discord_server_id, apex_server_channel_id, apex_server_message_id, sessions_channel_id)
                    VALUES (?, ?, ?, ?)
                ''', (discord_server_id, apex_server_channel_id, apex_server_message_id, sessions_channel_id))
            else:
                if apex_server_channel_id is not None:
                    await db.execute(
                        'UPDATE servers SET apex_server_channel_id = ? WHERE discord_server_id = ?',
                        (apex_server_channel_id, discord_server_id)
                    )
                if apex_server_message_id is not None:
                    await db.execute(
                        'UPDATE servers SET apex_server_message_id = ? WHERE discord_server_id = ?',
                        (apex_server_message_id, discord_server_id)
                    )
                if sessions_channel_id is not None:
                    await db.execute(
                        'UPDATE servers SET sessions_channel_id = ? WHERE discord_server_id = ?',
                        (sessions_channel_id, discord_server_id)
                    )

            await db.commit()
            print(f"✅ Server {discord_server_id} configuration saved/updated!")

    async def get_all_servers(self):
        """Get all servers from the database."""
        async with aiosqlite.connect(self.db_path) as db:
            async with db.execute("SELECT * FROM servers") as cursor:
                return await cursor.fetchall()
