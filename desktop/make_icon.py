"""Makes the app icon (assets/icon.png, from assets/kbk.jpg) and, on macOS, assets/icon.icns. Run once; the results are committed."""
import shutil, subprocess, sys
from pathlib import Path
from PIL import Image, ImageDraw

HERE = Path("kbk.jpg").resolve().parent
S = 1024


def draw(size=S):
    img = Image.new("RGBA", (size, size), (0, 0, 0, 0))
    d = ImageDraw.Draw(img)
    pad = size * 0.09
    d.rounded_rectangle([pad, pad, size - pad, size - pad], radius=size * 0.2, fill="#1c1e22")
    c, r = size / 2, size * 0.27
    w = size * 0.07                                   # a ring split into wins (blue) and losses (red)
    d.arc([c - r, c - r, c + r, c + r], start=-90, end=150, fill="#338ced", width=int(w))
    d.arc([c - r, c - r, c + r, c + r], start=162, end=258, fill="#eb6263", width=int(w))
    t = size * 0.13                                   # a play triangle in the middle
    d.polygon([(c - t * 0.7, c - t), (c - t * 0.7, c + t), (c + t * 1.05, c)], fill="#e8e8e8")
    return img


def main():
    out = HERE / "assets"
    out.mkdir(exist_ok=True)
    src = Image.open(out / "kbk.jpg").convert("RGBA")
    side = min(src.size)                              # crop the middle square, then scale it up to S
    left, top = (src.width - side) // 2, (src.height - side) // 2
    big = src.crop((left, top, left + side, top + side)).resize((S, S), Image.LANCZOS)
    big.save(out / "icon.png")
    big.save(out / "icon.ico", sizes=[(16, 16), (32, 32), (48, 48), (64, 64), (128, 128), (256, 256)])
    if sys.platform == "darwin" and shutil.which("iconutil"):
        iconset = out / "icon.iconset"
        iconset.mkdir(exist_ok=True)
        for px in (16, 32, 128, 256, 512):
            big.resize((px, px), Image.LANCZOS).save(iconset / f"icon_{px}x{px}.png")
            big.resize((px * 2, px * 2), Image.LANCZOS).save(iconset / f"icon_{px}x{px}@2x.png")
        subprocess.run(["iconutil", "-c", "icns", str(iconset), "-o", str(out / "icon.icns")], check=True)
        shutil.rmtree(iconset)


if __name__ == "__main__":
    main()
