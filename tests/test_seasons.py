import unittest
from datetime import datetime, timedelta, timezone

from config import TIMEZONE_ET
from seasons import SeasonWindow, parse_season, resolve_season_window

START, SPLIT, END = 1793728800, 1797357600, 1802196000
PAYLOAD = {"info": {"ID": 31, "Name": "Cipher", "Split": 1}, "dates": {"Start": START, "Split": SPLIT, "End": END}}


def utc(timestamp):
    return datetime.fromtimestamp(timestamp, timezone.utc)


class TestSeasons(unittest.TestCase):
    def setUp(self):
        self.season = parse_season(PAYLOAD)

    def test_current_split_is_picked_from_season_dates(self):
        self.assertEqual(self.season.ranked_window(utc(START) + timedelta(days=1)),
                         SeasonWindow("Season 31: Cipher · Split 1", utc(START), utc(SPLIT)))
        self.assertEqual(self.season.ranked_window(utc(SPLIT)),
                         SeasonWindow("Season 31: Cipher · Split 2", utc(SPLIT), utc(END)))
        self.assertIsNone(self.season.ranked_window(utc(START) - timedelta(seconds=1)))
        self.assertIsNone(self.season.ranked_window(utc(END)))
        unsplit = parse_season({"info": {"ID": True, "Name": ""}, "dates": {"Start": START, "Split": 1, "End": END}})
        self.assertEqual(unsplit.ranked_window(utc(SPLIT)), SeasonWindow("Current season", utc(START), utc(END)))

    def test_malformed_season_data_is_rejected(self):
        for data in ({}, {"info": {}, "dates": {"Start": END, "End": START}},
                     {"info": {}, "dates": {"Start": "soon", "End": END}}):
            with self.assertRaises(ValueError):
                parse_season(data)

    def test_manual_override_lasts_until_the_next_detected_split(self):
        now = utc(SPLIT) + timedelta(days=2)
        detected = self.season.ranked_window(now)
        saved_after_split = ("2027-01-01", "Custom", (utc(SPLIT) + timedelta(hours=1)).isoformat())
        window = resolve_season_window(saved_after_split, self.season, now, TIMEZONE_ET)
        self.assertEqual(window, SeasonWindow("Custom", datetime(2027, 1, 1, tzinfo=TIMEZONE_ET)))
        saved_before_split = ("2027-01-01", "Custom", (utc(SPLIT) - timedelta(hours=1)).isoformat())
        self.assertEqual(resolve_season_window(saved_before_split, self.season, now, TIMEZONE_ET), detected)
        legacy = ("2027-01-01", "Custom", None)
        self.assertEqual(resolve_season_window(legacy, self.season, now, TIMEZONE_ET), detected)
        self.assertEqual(resolve_season_window(legacy, None, now, TIMEZONE_ET).label, "Custom")
        self.assertIsNone(resolve_season_window(None, None, now, TIMEZONE_ET))
