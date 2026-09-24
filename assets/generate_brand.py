"""Generate the original Alpha RF brand images bundled with the integration.

Requires Pillow. Run from any directory with: python3 assets/generate_brand.py
"""

from pathlib import Path

from PIL import Image, ImageDraw, ImageFont


ROOT = Path(__file__).resolve().parents[1]
BRAND = ROOT / "custom_components" / "alpha_rf" / "brand"
TEAL = "#12475A"
CYAN = "#62D6D2"
WHITE = "#FFFFFF"
INK = "#173846"


def icon(size: int) -> Image.Image:
    scale = size / 256
    image = Image.new("RGBA", (size, size), (0, 0, 0, 0))
    draw = ImageDraw.Draw(image)

    def box(coords: tuple[int, int, int, int], radius: int, color: str) -> None:
        draw.rounded_rectangle(tuple(round(v * scale) for v in coords),
                               radius=round(radius * scale), fill=color)

    box((0, 0, 256, 256), 52, TEAL)
    # A roller blind: top cassette, fabric, lower rail, and pull cord.
    box((55, 61, 190, 77), 8, WHITE)
    box((63, 78, 182, 176), 5, WHITE)
    for y in (106, 133, 160):
        draw.line((round(76 * scale), round(y * scale),
                   round(169 * scale), round(y * scale)),
                  fill="#C2E9E8", width=max(1, round(4 * scale)))
    box((55, 174, 190, 184), 5, WHITE)
    draw.line((round(191 * scale), round(78 * scale),
               round(191 * scale), round(130 * scale)),
              fill=CYAN, width=max(1, round(4 * scale)))
    draw.ellipse(tuple(round(v * scale) for v in (186, 127, 196, 137)), fill=CYAN)
    # A small signal mark distinguishes this RF integration from a generic blind.
    for radius in (10, 19):
        bounds = tuple(round(v * scale) for v in
                       (191 - radius, 55 - radius, 191 + radius, 55 + radius))
        draw.arc(bounds, start=205, end=335, fill=CYAN,
                 width=max(1, round(4 * scale)))
    return image


def logo(size: tuple[int, int], dark: bool) -> Image.Image:
    width, height = size
    image = Image.new("RGBA", size, (0, 0, 0, 0))
    mark_size = round(height * 0.8)
    mark = icon(mark_size)
    image.alpha_composite(mark, (round(height * 0.1), round(height * 0.1)))
    draw = ImageDraw.Draw(image)
    font_paths = (
        "/System/Library/Fonts/Supplemental/Arial Bold.ttf",
        "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf",
        "C:/Windows/Fonts/arialbd.ttf",
    )
    font_path = next((path for path in font_paths if Path(path).exists()), None)
    if font_path is None:
        raise RuntimeError("Install Arial Bold or DejaVu Sans Bold to build brand images")
    font = ImageFont.truetype(font_path, round(height * 0.37))
    x = round(height * 1.06)
    bbox = draw.textbbox((0, 0), "Alpha RF", font=font)
    y = round((height - (bbox[3] - bbox[1])) / 2) - bbox[1]
    draw.text((x, y), "Alpha RF", font=font, fill=WHITE if dark else INK)
    return image


def main() -> None:
    BRAND.mkdir(parents=True, exist_ok=True)
    # Build large and downsample for clean edges at Home Assistant's sizes.
    for name, size in (("icon.png", 256), ("icon@2x.png", 512)):
        icon(size * 4).resize((size, size), Image.Resampling.LANCZOS).save(BRAND / name)
    for name, size, dark in (
        ("logo.png", (640, 160), False),
        ("logo@2x.png", (1280, 320), False),
        ("dark_logo.png", (640, 160), True),
        ("dark_logo@2x.png", (1280, 320), True),
    ):
        source = logo((size[0] * 4, size[1] * 4), dark)
        source.resize(size, Image.Resampling.LANCZOS).save(BRAND / name)


if __name__ == "__main__":
    main()
