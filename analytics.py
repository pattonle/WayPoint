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
