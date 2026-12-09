"""RP history helpers shared by charts and private recap commands."""
from utils import parse_timestamp


def observed_rp_points(sessions, since):
    """Return observed session boundaries in time order, without summing session deltas."""
    points = []
    for start_rp, end_rp, _, started_at, ended_at, _ in sessions:
        start = parse_timestamp(started_at, since.tzinfo)
        end = parse_timestamp(ended_at, since.tzinfo)
        if start is not None and end is not None:
            if start >= since:
                points.append((start, int(start_rp)))
            if end >= since:
                points.append((end, int(end_rp)))
    points.sort(key=lambda point: point[0])
    return points


def summarize_observed_points(points):
    if not points:
        return None
    return {
        "first_rp": points[0][1],
        "latest_rp": points[-1][1],
        "change": points[-1][1] - points[0][1],
        "tracked_since": points[0][0],
        "peak_rp": max(rp for _, rp in points),
    }


def summarize_play_time(sessions, since):
    """Count play sessions that started since `since`, merging overlaps so time and RP are not double counted."""
    intervals = []
    for start_rp, end_rp, _, started_at, ended_at, _ in sessions:
        start = parse_timestamp(started_at, since.tzinfo)
        end = parse_timestamp(ended_at, since.tzinfo)
        if start is not None and end is not None and start >= since and end >= start:
            intervals.append((start, end, int(start_rp), int(end_rp)))
    if not intervals:
        return None
    groups = []
    for start, end, start_rp, end_rp in sorted(intervals):
        if groups and start <= groups[-1][1]:
            group = groups[-1]
            if end >= group[1]:
                group[1], group[3] = end, end_rp
        else:
            groups.append([start, end, start_rp, end_rp])
    return {
        "sessions": len(groups),
        "seconds": sum((end - start).total_seconds() for start, end, _, _ in groups),
        "rp_change": sum(end_rp - start_rp for _, _, start_rp, end_rp in groups),
    }
