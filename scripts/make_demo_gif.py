"""Record docs/images/demo.gif by running the real CLI and drawing its output.

Usage: pip install pillow && python scripts/make_demo_gif.py
"""

from __future__ import annotations

import os
import re
import subprocess
import sys
from pathlib import Path

from PIL import Image, ImageColor, ImageDraw, ImageFont

OUT = Path(__file__).parent.parent / "docs" / "images" / "demo.gif"
FONTS = "/usr/share/fonts/truetype/dejavu/DejaVuSansMono.ttf"
SIZE, LINE, PAD, ROWS, WIDTH = 17, 24, 20, 23, 900
COLORS = {
    "0": "#d7dee8",
    "31": "#ff7b72",
    "32": "#56d364",
    "33": "#e3b341",
    "36": "#76c7f2",
    "90": "#8b949e",
}
BACKGROUND, BAR = "#0d1117", "#1c232d"


def _palette() -> Image.Image:
    """Exact text colors plus blends with the background, so anti-aliased text stays crisp."""
    base = ImageColor.getrgb(BACKGROUND)
    entries = [base, ImageColor.getrgb(BAR)]
    for color in COLORS.values():
        ink = ImageColor.getrgb(color)
        entries += [
            tuple(round(b + (i - b) * n / 8) for b, i in zip(base, ink, strict=True))
            for n in range(1, 9)
        ]
    image = Image.new("P", (1, 1))
    image.putpalette([c for e in entries for c in e])
    return image


PALETTE = _palette()
font = ImageFont.truetype(os.environ.get("DEMO_FONT", FONTS), SIZE)


def run(*args: str) -> list[str]:
    env = {**os.environ, "FORCE_COLOR": "1"}
    command = [sys.executable, "-m", "mcp_gateway", *args]
    return subprocess.run(command, env=env, capture_output=True, text=True).stdout.splitlines()


def frame(lines: list[str]) -> Image.Image:
    image = Image.new("RGB", (WIDTH, 40 + PAD + ROWS * LINE + PAD), BACKGROUND)
    draw = ImageDraw.Draw(image)
    draw.rectangle((0, 0, WIDTH, 40), fill=BAR)
    draw.text((PAD, 10), "mcp-gateway", font=font, fill=COLORS["90"])
    for row, line in enumerate(lines[-ROWS:]):
        x, color = float(PAD), COLORS["0"]
        for part in re.split(r"(\x1b\[\d+m)", line):
            code = re.fullmatch(r"\x1b\[(\d+)m", part)
            if code:
                color = COLORS[code[1]]
            else:
                draw.text((x, 40 + PAD + row * LINE), part, font=font, fill=color)
                x += font.getlength(part)
    return image.quantize(palette=PALETTE, dither=Image.Dither.NONE)


def main() -> None:
    frames: list[Image.Image] = []
    times: list[int] = []

    def show(lines: list[str], ms: int) -> None:
        frames.append(frame(lines))
        times.append(ms)

    command = "$ mcp-gateway demo"
    for end in range(2, len(command) + 1, 2):
        show([command[:end]], 60)
    screen = [command]
    show(screen, 500)
    for line in run("demo"):
        screen.append(line)
        heading = re.search(r"\x1b\[90m\d\.", line)
        show(screen, 1100 if heading else 600 if line.strip() else 100)
    show(screen, 4500)
    frames[0].save(
        OUT, save_all=True, append_images=frames[1:], duration=times, loop=0, optimize=True
    )
    print(f"{OUT}: {len(frames)} frames, {OUT.stat().st_size // 1024} KB")


if __name__ == "__main__":
    main()
