"""Regenerate acode.png / acode.ico (needs Pillow, installed with CustomTkinter's extras or pip)."""
from pathlib import Path

from PIL import Image, ImageDraw

HERE = Path(__file__).resolve().parent


def build() -> None:
    image = Image.new("RGBA", (256, 256), (0, 0, 0, 0))
    draw = ImageDraw.Draw(image)
    draw.rounded_rectangle((8, 8, 248, 248), radius=56, fill="#2563eb")
    draw.line([(72, 190), (128, 62), (184, 190)], fill="white", width=24, joint="curve")
    draw.line([(96, 146), (160, 146)], fill="white", width=20)
    image.save(HERE / "acode.png")
    image.save(HERE / "acode.ico", sizes=[(16, 16), (32, 32), (48, 48), (64, 64), (256, 256)])


if __name__ == "__main__":
    build()
