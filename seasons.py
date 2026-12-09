"""Ranked season windows from automatic season dates or an admin /season override."""
from dataclasses import dataclass
from datetime import date, datetime, time, timezone

from utils import parse_timestamp


@dataclass(frozen=True)
class SeasonWindow:
    label: str
    start: datetime
    end: datetime | None = None

    @property
    def key(self):
        """Identity used to notice when live charts need redrawing for a new window."""
        return f"{self.start.isoformat()} {self.label}"


@dataclass(frozen=True)
class Season:
    number: int | None
    name: str
    start: datetime
    split: datetime | None
    end: datetime

    @property
    def title(self):
        base = f"Season {self.number}" if self.number else "Current season"
        return f"{base}: {self.name}" if self.name else base

    def ranked_window(self, now):
        """Return the ranked split containing now, or None when the dates do not cover now."""
        if not self.start <= now < self.end:
            return None
        if self.split is None:
            return SeasonWindow(self.title, self.start, self.end)
        if now < self.split:
            return SeasonWindow(f"{self.title} · Split 1", self.start, self.split)
        return SeasonWindow(f"{self.title} · Split 2", self.split, self.end)


def _timestamp(value):
    if isinstance(value, bool) or not isinstance(value, (int, float)) or value <= 0:
        return None
    return datetime.fromtimestamp(value, timezone.utc)


def parse_season(data):
    """Validate an api.jumpmaster.xyz /seasons/Current payload."""
    info, dates = data.get("info"), data.get("dates")
    if not isinstance(info, dict) or not isinstance(dates, dict):
        raise ValueError("Unexpected season data.")
    start, split, end = (_timestamp(dates.get(key)) for key in ("Start", "Split", "End"))
    if start is None or end is None or start >= end:
        raise ValueError("Season dates are missing or invalid.")
    if split is not None and not start < split < end:
        split = None
    number = info.get("ID")
    if isinstance(number, bool) or not isinstance(number, int):
        number = None
    return Season(number, str(info.get("Name") or "").strip()[:40], start, split, end)


def resolve_season_window(override, season, now, tz):
    """Use a /season override saved during the current window; otherwise use the detected split."""
    detected = season.ranked_window(now) if season else None
    if override:
        start_date, label, saved_at = override
        saved = parse_timestamp(saved_at, tz)
        # Overrides saved before the current split began (or before saved_at existed) are stale.
        if detected is None or (saved is not None and saved >= detected.start):
            return SeasonWindow(label, datetime.combine(date.fromisoformat(start_date), time.min, tz))
    return detected
