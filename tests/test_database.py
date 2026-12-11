import os
import tempfile
import unittest
import sqlite3
from datetime import datetime, timedelta

import config
from database import Database


class TestDatabase(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self._tmpdir = tempfile.TemporaryDirectory()
        self.db_path = os.path.join(self._tmpdir.name, "test.db")
        self.db = Database(db_path=self.db_path)
        await self.db.init()

    async def asyncTearDown(self):
        self._tmpdir.cleanup()

    async def test_server_config_crud(self):
        await self.db.save_server_config(111, apex_server_channel_id=222, sessions_channel_id=333)
        row = await self.db.get_server(111)
        self.assertEqual(row, (111, 222, None, 333))

        await self.db.save_server_config(111, apex_server_message_id=444)
        row = await self.db.get_server(111)
        self.assertEqual(row, (111, 222, 444, 333))

    async def test_user_and_steam_crud(self):
        await self.db.save_user(1001, 111, "uid_1", "PC", 9000)
        self.assertTrue(await self.db.update_user_steam_id(1001, "76561198000000000"))
        self.assertFalse(await self.db.update_user_steam_id(9999, "76561198000000000"))

        server_users = await self.db.get_server_users(111)
        self.assertEqual(len(server_users), 1)
        self.assertEqual(server_users[0][8], "76561198000000000")

        self.assertTrue(await self.db.delete_user(1001))
        self.assertIsNone(await self.db.get_user(1001))

    async def test_session_history_and_totals(self):
        await self.db.save_user(1001, 111, "uid_1", "PC", 9000)
        t0 = datetime(2026, 1, 1, 10, 0, 0, tzinfo=config.TIMEZONE_ET)
        await self.db.record_session(1001, 111, 9000, 9240, t0, t0 + timedelta(hours=1), source="steam")
        await self.db.record_session(1001, 111, 9240, 9190, t0 + timedelta(hours=2), t0 + timedelta(hours=3), source="manual")

        sessions = await self.db.get_user_sessions(1001, limit=5)
        totals = await self.db.get_user_session_totals(1001)
        self.assertEqual(len(sessions), 2)
        self.assertEqual(sessions[0][5], "manual")
        self.assertEqual(totals, (2, 190, 240, -50))

    async def test_rank_goal_crud_and_user_removal(self):
        await self.db.save_user(1001, 111, "uid_1", "PC", 9000)
        goal = ("Diamond", 12000, 9000, "2026-02-01T23:59:59-05:00", "2026-01-01T10:00:00-05:00")
        await self.db.save_rank_goal(1001, *goal)
        self.assertEqual(await self.db.get_rank_goal(1001), goal)
        replacement = ("Master", 16000, 12000, "2026-03-01T23:59:59-05:00", "2026-02-01T10:00:00-05:00")
        await self.db.save_rank_goal(1001, *replacement)
        self.assertEqual(await self.db.get_rank_goal(1001), replacement)
        self.assertTrue(await self.db.delete_rank_goal(1001))
        self.assertIsNone(await self.db.get_rank_goal(1001))
        await self.db.save_rank_goal(1001, *goal)
        self.assertTrue(await self.db.delete_user(1001))
        self.assertIsNone(await self.db.get_rank_goal(1001))

    async def test_all_user_sessions_are_chronological_and_isolated(self):
        await self.db.save_user(1001, 111, "uid_1", "PC", 9000)
        start = datetime(2026, 1, 1, 10, tzinfo=config.TIMEZONE_ET)
        await self.db.record_session(1001, 111, 9100, 9200, start + timedelta(days=1), start + timedelta(days=1, hours=1))
        await self.db.record_session(1001, 111, 9000, 9100, start, start + timedelta(hours=1))
        await self.db.record_session(1002, 111, 5000, 5100, start, start + timedelta(hours=1))
        sessions = await self.db.get_all_user_sessions(1001)
        self.assertEqual([row[0] for row in sessions], [9000, 9100])
        self.assertEqual(len(sessions), 2)

    async def test_migrated_rows_keep_the_same_layout_as_new_users(self):
        # Older installations had the timestamp before the later platform/RP columns.
        legacy = Database(os.path.join(self._tmpdir.name, "legacy.db"))
        with sqlite3.connect(legacy.db_path) as conn:
            conn.executescript("""
                CREATE TABLE users (discord_id INTEGER PRIMARY KEY, discord_server_id INTEGER,
                                    apex_uid TEXT, time_registered TIMESTAMP);
                INSERT INTO users VALUES (1, 2, 'uid', '2025-01-01');
                CREATE TABLE servers (discord_server_id INTEGER PRIMARY KEY,
                                      apex_server_channel_id INTEGER, apex_server_message_id INTEGER);
                CREATE TABLE seasons (discord_server_id INTEGER PRIMARY KEY, start_date TEXT NOT NULL,
                                      label TEXT NOT NULL);
                INSERT INTO seasons VALUES (2, '2025-01-01', 'Old season');
                CREATE TABLE progress_panels (discord_id INTEGER PRIMARY KEY, discord_server_id INTEGER NOT NULL,
                                              channel_id INTEGER NOT NULL, message_id INTEGER NOT NULL,
                                              window_key TEXT);
                INSERT INTO progress_panels VALUES (1, 2, 3, 4, 'split');
            """)
        await legacy.init()
        await legacy.init()
        self.assertEqual(await legacy.get_season(2), ("2025-01-01", "Old season", None))
        await legacy.save_user(1, 2, "uid", "PC")
        await legacy.update_user_stats_message(1, 3, 4)
        expected = (1, 2, "uid", "PC", None, "2025-01-01", 3, 4, None, None, None, 0, 0)
        self.assertEqual(await legacy.get_user(1), expected)
        self.assertEqual(await legacy.get_all_users(), [expected])
        self.assertEqual(await legacy.get_server_users(2), [expected])
        await legacy.save_server_config(2, sessions_channel_id=5)
        self.assertEqual(await legacy.get_all_servers(), [(2, None, None, 5)])
        self.assertEqual(await legacy.get_progress_panel(1), (2, 3, 4, "split", None))


if __name__ == "__main__":
    unittest.main()
