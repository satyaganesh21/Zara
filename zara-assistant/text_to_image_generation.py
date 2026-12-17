import os
import re
import uuid
import textwrap
from PIL import Image, ImageDraw, ImageFont

OUTPUT_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), "generated_code", "text_images")
os.makedirs(OUTPUT_DIR, exist_ok=True)


def _pick_font(size: int):
    candidates = [
        r"C:\\Windows\\Fonts\\arialbd.ttf",
        r"C:\\Windows\\Fonts\\arial.ttf",
        "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf",
        "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf",
        "/System/Library/Fonts/Supplemental/Arial Bold.ttf",
        "/System/Library/Fonts/Arial.ttf",
    ]
    for path in candidates:
        if os.path.exists(path):
            try:
                return ImageFont.truetype(path, size)
            except Exception:
                continue
    return ImageFont.load_default()


def generate_text_image(prompt: str, width: int = 1200, height: int = 800) -> str:
    raw_text = (prompt or "Zara creative concept").strip()
    raw_text = re.sub(r"\s+", " ", raw_text)
    raw_text = raw_text[:180]
    if not raw_text:
        raw_text = "Zara creative concept"

    title_text = "Zara Vision"
    safe_name = re.sub(r"[^a-zA-Z0-9]+", "-", raw_text.lower()).strip("-") or "creative-concept"
    file_name = f"{safe_name[:30]}-{uuid.uuid4().hex[:8]}.png"
    output_path = os.path.join(OUTPUT_DIR, file_name)

    image = Image.new("RGB", (width, height), (20, 14, 10))
    draw = ImageDraw.Draw(image)

    for y in range(height):
        ratio = y / max(1, height - 1)
        r = int(26 + ratio * 35)
        g = int(18 + ratio * 28)
        b = int(28 + ratio * 48)
        draw.line([(0, y), (width, y)], fill=(r, g, b))

    soft_glow = Image.new("RGBA", (width, height), (0, 0, 0, 0))
    glow_draw = ImageDraw.Draw(soft_glow)
    glow_draw.ellipse((140, 90, 1040, 700), fill=(82, 112, 255, 110))
    glow_draw.ellipse((290, 160, 910, 620), fill=(255, 172, 92, 90))
    image = Image.alpha_composite(image.convert("RGBA"), soft_glow).convert("RGB")
    draw = ImageDraw.Draw(image)

    accent_font = _pick_font(34)
    body_font = _pick_font(52)
    small_font = _pick_font(24)

    title_box = draw.textbbox((0, 0), title_text, font=accent_font)
    draw.text(((width - (title_box[2] - title_box[0])) / 2, 70), title_text, font=accent_font, fill=(255, 208, 129))

    max_line_width = 22
    wrapped = textwrap.wrap(raw_text, width=max_line_width)
    if not wrapped:
        wrapped = [raw_text]

    text_y = 260
    for line in wrapped:
        line_box = draw.textbbox((0, 0), line, font=body_font)
        draw.text(((width - (line_box[2] - line_box[0])) / 2, text_y), line, font=body_font, fill=(255, 255, 255), stroke_width=2, stroke_fill=(20, 20, 20))
        text_y += (line_box[3] - line_box[1]) + 18

    tag_text = "Generated locally by Zara"
    tag_box = draw.textbbox((0, 0), tag_text, font=small_font)
    draw.text((80, height - 90), tag_text, font=small_font, fill=(188, 221, 255))

    accent_line_y = height - 115
    draw.rounded_rectangle((80, accent_line_y, width - 80, accent_line_y + 3), radius=2, fill=(255, 190, 90))

    image.save(output_path, format="PNG")
    return output_path


def generate_image_result(prompt: str):
    file_path = generate_text_image(prompt)
    return {
        "path": file_path,
        "filename": os.path.basename(file_path),
        "url": f"/generated_images/{os.path.basename(file_path)}",
    }
