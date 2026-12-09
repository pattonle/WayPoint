"""Small raster charts for Discord attachments."""
import math
from io import BytesIO

from PIL import Image, ImageDraw, ImageFont

from config import RANK_THRESHOLDS

DEFAULT_NOTE = "Observed RP at recorded session boundaries; gaps are not interpolated."
# Tier floors in ascending RP order; Predator is a moving cap, so it has no fixed band.
RANK_TIERS = [(0, "Rookie"), *sorted(RANK_THRESHOLDS)]
TIER_COLOURS = {
    "Rookie": (148, 163, 184),
    "Bronze": (205, 127, 50),
    "Silver": (203, 213, 225),
    "Gold": (250, 204, 21),
    "Platinum": (45, 212, 191),
    "Diamond": (96, 165, 250),
    "Master": (192, 132, 252),
}
BADGE_SIZE = 48
MAX_BADGE_PIXELS = 1024 * 1024


def _load_badge(data):
    """Decode a downloaded badge PNG, skipping anything unusable."""
    if not isinstance(data, bytes):
        return None
    try:
        badge = Image.open(BytesIO(data))
        if badge.width * badge.height > MAX_BADGE_PIXELS:
            return None
        badge = badge.convert("RGBA")
    except (OSError, ValueError, Image.DecompressionBombError):
        return None
    badge.thumbnail((BADGE_SIZE, BADGE_SIZE))
    return badge


def _rp_range(values):
    min_rp, max_rp = min(values), max(values)
    rp_span = max(100, max_rp - min_rp)
    low, high = max(0, min_rp - rp_span * 0.1), max_rp + rp_span * 0.1
    # Bring the next rank's threshold into view when the player is close to it.
    next_floor = min((floor for floor, _ in RANK_TIERS if floor > max_rp), default=None)
    if next_floor is not None and next_floor - max_rp <= max(250, rp_span * 0.5):
        high = max(high, next_floor + (next_floor - low) * 0.06)
    return low, high


def create_rp_chart(points, title, badges=None, note=DEFAULT_NOTE, highlight_latest=False):
    """Render observed RP samples over shaded rank tiers as a PNG; overlapping sessions are not summed."""
    if len(points) < 2:
        raise ValueError("At least two RP observations are needed to draw a chart.")

    width, height = 1200, 620
    left, top, right, bottom = 100, 100, 1090, 510
    font = ImageFont.load_default(size=20)
    small = ImageFont.load_default(size=15)

    epochs = [point[0].timestamp() for point in points]
    values = [int(point[1]) for point in points]
    min_time, max_time = min(epochs), max(epochs)
    low, high = _rp_range(values)

    def y_of(rp):
        return round(bottom - (rp - low) / (high - low) * (bottom - top))

    def xy(epoch, rp):
        x = left if max_time == min_time else left + (epoch - min_time) / (max_time - min_time) * (right - left)
        return round(x), y_of(rp)

    image = Image.new("RGBA", (width, height), "#101827")
    overlay = Image.new("RGBA", image.size, (0, 0, 0, 0))
    shade = ImageDraw.Draw(overlay)
    bands = []
    for index, (floor, name) in enumerate(RANK_TIERS):
        ceiling = RANK_TIERS[index + 1][0] if index + 1 < len(RANK_TIERS) else math.inf
        band_low, band_high = max(floor, low), min(ceiling, high)
        if band_low >= band_high:
            continue
        colour = TIER_COLOURS[name]
        y_top, y_bottom = y_of(band_high), y_of(band_low)
        shade.rectangle((left, y_top, right, y_bottom), fill=(*colour, 30))
        if floor > low:
            shade.line((left, y_bottom, right, y_bottom), fill=(*colour, 170), width=2)
        bands.append((floor, name, y_top, y_bottom))
    image = Image.alpha_composite(image, overlay)
    draw = ImageDraw.Draw(image)
    draw.text((left, 35), title[:80], fill="#f3f4f6", font=font)

    for tick in range(5):
        rp = low + (high - low) * tick / 4
        y = y_of(rp)
        draw.line((left, y, right, y), fill="#334155", width=1)
        draw.text((10, y - 8), f"{rp:,.0f}", fill="#cbd5e1", font=small)

    for tick in range(5):
        x = round(left + tick * (right - left) / 4)
        draw.line((x, top, x, bottom), fill="#263346", width=1)
        epoch = min_time + (max_time - min_time) * tick / 4
        label = points[0][0].fromtimestamp(epoch, points[0][0].tzinfo).strftime("%m/%d")
        draw.text((x - 25, bottom + 16), label, fill="#cbd5e1", font=small)

    loaded = {name: _load_badge((badges or {}).get(name)) for _, name in RANK_TIERS}
    placed = []
    for floor, name, y_top, y_bottom in sorted(bands, key=lambda band: band[3] - band[2], reverse=True):
        if floor > low:
            # The latest point always sits on the right edge, so label thresholds on the left.
            draw.text((left + 8, y_bottom - 20), f"{name} {floor:,}", fill=TIER_COLOURS[name], font=small)
        centre = min(max((y_top + y_bottom) / 2, top + BADGE_SIZE / 2), bottom - BADGE_SIZE / 2)
        # Skip slivers whose badge would sit beside a neighbouring band, and avoid overlapping badges.
        if not y_top <= centre <= y_bottom or any(abs(centre - other) < BADGE_SIZE + 6 for other in placed):
            continue
        placed.append(centre)
        badge = loaded[name]
        if badge is None:
            draw.text((right + 12, centre - 8), name, fill=TIER_COLOURS[name], font=small)
        else:
            image.alpha_composite(badge, (right + (width - right - badge.width) // 2, round(centre - badge.height / 2)))

    coords = [xy(epoch, rp) for epoch, rp in zip(epochs, values)]
    draw.line(coords, fill="#38bdf8", width=5, joint="curve")
    for x, y in coords:
        draw.ellipse((x - 6, y - 6, x + 6, y + 6), fill="#fbbf24", outline="#101827", width=2)
    if highlight_latest:
        x, y = coords[-1]
        draw.ellipse((x - 10, y - 10, x + 10, y + 10), outline="#f9fafb", width=3)
        label = f"Now {values[-1]:,}"
        label_x = min(max(left, x - draw.textlength(label, font=small) / 2), right - draw.textlength(label, font=small))
        draw.text((label_x, max(top - 24, y - 34)), label, fill="#f9fafb", font=small)

    draw.text((left, height - 28), note, fill="#94a3b8", font=small)
    output = BytesIO()
    image.convert("RGB").save(output, format="PNG")
    output.seek(0)
    return output
