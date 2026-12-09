"""Small raster charts for private Discord attachments."""
from io import BytesIO

from PIL import Image, ImageDraw, ImageFont


def create_rp_chart(points, title):
    """Render observed RP samples as a PNG; overlapping sessions are not summed."""
    if len(points) < 2:
        raise ValueError("At least two RP observations are needed to draw a chart.")

    width, height = 1200, 620
    left, top, right, bottom = 100, 100, 1140, 510
    image = Image.new("RGB", (width, height), "#101827")
    draw = ImageDraw.Draw(image)
    font = ImageFont.load_default(size=20)
    small = ImageFont.load_default(size=15)
    draw.text((left, 35), title[:80], fill="#f3f4f6", font=font)

    epochs = [point[0].timestamp() for point in points]
    values = [int(point[1]) for point in points]
    min_time, max_time = min(epochs), max(epochs)
    min_rp, max_rp = min(values), max(values)
    rp_span = max(100, max_rp - min_rp)
    low, high = max(0, min_rp - rp_span * 0.1), max_rp + rp_span * 0.1
    if high == low:
        high = low + 100

    def xy(epoch, rp):
        x = left if max_time == min_time else left + (epoch - min_time) / (max_time - min_time) * (right - left)
        y = bottom - (rp - low) / (high - low) * (bottom - top)
        return round(x), round(y)

    for tick in range(5):
        rp = low + (high - low) * tick / 4
        y = round(bottom - (rp - low) / (high - low) * (bottom - top))
        draw.line((left, y, right, y), fill="#334155", width=1)
        draw.text((10, y - 8), f"{rp:,.0f}", fill="#cbd5e1", font=small)

    for tick in range(5):
        x = round(left + tick * (right - left) / 4)
        draw.line((x, top, x, bottom), fill="#263346", width=1)
        epoch = min_time + (max_time - min_time) * tick / 4
        label = points[0][0].fromtimestamp(epoch, points[0][0].tzinfo).strftime("%m/%d")
        draw.text((x - 25, bottom + 16), label, fill="#cbd5e1", font=small)

    coords = [xy(epoch, rp) for epoch, rp in zip(epochs, values)]
    draw.line(coords, fill="#38bdf8", width=5, joint="curve")
    for x, y in coords:
        draw.ellipse((x - 6, y - 6, x + 6, y + 6), fill="#fbbf24", outline="#101827", width=2)

    draw.text((left, height - 28), "Observed RP at recorded session boundaries; gaps are not interpolated.",
              fill="#94a3b8", font=small)
    output = BytesIO()
    image.save(output, format="PNG")
    output.seek(0)
    return output
