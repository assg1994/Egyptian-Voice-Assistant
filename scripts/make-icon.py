"""Generate the Beta3 el AI assistant icon from the approved robot cutout.

Usage: python scripts/make-icon.py <robot-cutout.png> [yellow-logo.png]
Crops the robot head (recognizable at 16/32px tray size) onto the
original logo yellow, rounded corners, writes assets/bta3-el-ai-icon.ico
(16/24/32/48/64/128/256) + PNGs + assets/beta3-robot.png.
Original artwork/colors only; no recolor or redesign.
"""
import os
import sys

from PIL import Image, ImageDraw

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
ASSETS = os.path.join(ROOT, "assets")


def main() -> int:
    if len(sys.argv) < 2:
        print(__doc__)
        return 2
    src = Image.open(sys.argv[1]).convert("RGBA")
    yellow = (251, 211, 124)
    if len(sys.argv) > 2:
        logo = Image.open(sys.argv[2]).convert("RGB")
        yellow = logo.getpixel((60, 60))
    # Head crop in the 762x800 cutout coordinates, scaled to source size.
    sx, sy = src.width / 762, src.height / 800
    crop = src.crop((int(85 * sx), 0, int(695 * sx), int(610 * sy)))
    size = 1024
    bg = Image.new("RGBA", (size, size), yellow + (255,))
    mask = Image.new("L", (size, size), 0)
    ImageDraw.Draw(mask).rounded_rectangle(
        [0, 0, size - 1, size - 1], radius=int(size * 0.20), fill=255)
    canvas = Image.new("RGBA", (size, size), (0, 0, 0, 0))
    canvas.paste(bg, (0, 0), mask)
    target_w = int(size * 0.96)
    scale = target_w / crop.width
    crop_r = crop.resize((target_w, int(crop.height * scale)), Image.LANCZOS)
    canvas.alpha_composite(
        crop_r, ((size - crop_r.width) // 2,
                 size - crop_r.height - int(size * 0.02)))
    out = Image.new("RGBA", (size, size), (0, 0, 0, 0))
    out.paste(canvas, (0, 0), mask)
    os.makedirs(ASSETS, exist_ok=True)
    out.save(os.path.join(ASSETS, "bta3-el-ai-icon-1024.png"))
    sizes = [16, 24, 32, 48, 64, 128, 256]
    for s in sizes:
        out.resize((s, s), Image.LANCZOS).save(
            os.path.join(ASSETS, f"bta3-el-ai-icon-{s}.png"))
    out.resize((256, 256), Image.LANCZOS).save(
        os.path.join(ASSETS, "beta3-robot.png"))
    out.save(os.path.join(ASSETS, "bta3-el-ai-icon.ico"),
             sizes=[(s, s) for s in sizes])
    print("icon written to", ASSETS)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
