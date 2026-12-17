"""Generate the Beta3 el AI assistant icon from the approved robot cutout.

Usage: python scripts/make-icon.py <robot-cutout.png> [yellow-logo.png]
Crops the robot head (recognizable at 16/32px tray size) as a
transparent cutout (largest alpha component only, decorations removed,
no square/yellow background), writes assets/bta3-el-ai-icon.ico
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
    sx, sy = src.width / 762, src.height / 800
    crop = src.crop((int(85 * sx), 0, int(695 * sx), int(610 * sy)))
    # Keep only the largest connected alpha component (the robot itself);
    # circuit decorations / arcs are separate components and get removed.
    try:
        import numpy as np
        from scipy import ndimage
        arr = np.array(crop)
        lab, n = ndimage.label(arr[:, :, 3] > 30)
        sizes = ndimage.sum(arr[:, :, 3] > 30, lab, range(1, n + 1))
        mask = ndimage.binary_erosion(lab == (int(np.argmax(sizes)) + 1),
                                      iterations=1)
        arr[:, :, 3] = np.where(mask, arr[:, :, 3], 0).astype("uint8")
        crop = Image.fromarray(arr)
    except ImportError:
        pass
    crop = crop.crop(crop.getchannel("A").getbbox())
    size = 1024
    canvas = Image.new("RGBA", (size, size), (0, 0, 0, 0))
    scale = (size * 0.96) / max(crop.size)
    crop_r = crop.resize((int(crop.width * scale), int(crop.height * scale)),
                         Image.LANCZOS)
    canvas.alpha_composite(crop_r, ((size - crop_r.width) // 2,
                                    (size - crop_r.height) // 2))
    out = canvas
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
