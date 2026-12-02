#!/usr/bin/env python3
"""Build Play Store graphics from raw screenshots + store/android/store_config.json.

    python compose_store_assets.py <project_dir>

Inputs:
  build/store/raw/*.png             raw phone screenshots (from screenshots_test.dart)
  build/store/raw/foldable/*.png    raw foldable screenshots
  store/android/store_config.json:
    {
      "app_name": "Tippora",
      "tagline": "Split smart, tip right.",
      "icon": "assets/icon/icon.png",          # square source, >= 512 px
      "colors": {"top": "#0FB9A0", "bottom": "#0A3F48",
                 "accent": "#FF7A59", "text": "#FFFFFF"},
      "phone_captions": {"01_result_light": "Split any bill\\nin seconds", ...}
    }

Outputs (store/android/):
  icon-512.png           512x512
  feature-graphic.png    1024x500
  phone/*.png            1080x1920, captioned
  foldable/*.png         RGB copies, checked against Play's foldable rules

Play rules checked: phone 2-8 shots, sides 320-3840 px, long side <= 2x short
side; foldable ratios 4:3 3:4 16:10 10:16 1:1 16:9 9:16, sides 960-3840 px,
<= 8 MB, 3-8 shots, 1:1 + 4:3 + 10:16 present.
"""
from __future__ import annotations

import json
import os
import shutil
import sys
from fractions import Fraction
from pathlib import Path

from PIL import Image, ImageDraw, ImageFilter, ImageFont

# Windows consoles default to cp1252; keep non-ASCII output (→, ×) from crashing.
for _stream in (sys.stdout, sys.stderr):
    if hasattr(_stream, "reconfigure"):
        _stream.reconfigure(encoding="utf-8", errors="replace")


FOLD_ALLOWED = {Fraction(a, b) for a, b in
                [(4, 3), (3, 4), (16, 10), (10, 16), (1, 1), (16, 9), (9, 16)]}
FOLD_REQUIRED = {"1:1 unfolded": Fraction(1, 1), "4:3 unfolded": Fraction(4, 3),
                 "10:16 folded": Fraction(10, 16)}


def die(msg: str) -> None:
    sys.exit(f"[compose] ERROR: {msg}")


def hex_rgb(h: str) -> tuple[int, int, int]:
    h = h.lstrip("#")
    return tuple(int(h[i:i + 2], 16) for i in (0, 2, 4))


def fonts_dir() -> Path:
    flutter = shutil.which("flutter")
    if not flutter:
        die("flutter not on PATH (needed for the bundled Roboto fonts)")
    return Path(flutter).resolve().parent / "cache/artifacts/material_fonts"


class Composer:
    def __init__(self, root: Path):
        self.root = root
        self.raw = root / "build/store/raw"
        self.out = root / "store/android"
        cfg_path = self.out / "store_config.json"
        if not cfg_path.exists():
            die(f"{cfg_path} not found")
        self.cfg = json.loads(cfg_path.read_text(encoding="utf-8"))
        c = self.cfg.get("colors", {})
        self.top = hex_rgb(c.get("top", "#2D6CDF"))
        self.bottom = hex_rgb(c.get("bottom", "#13294B"))
        self.accent = hex_rgb(c.get("accent", "#FFB547"))
        self.text = hex_rgb(c.get("text", "#FFFFFF"))
        self.fonts = fonts_dir()
        self.icon_src = root / self.cfg["icon"]
        if not self.icon_src.exists():
            die(f"icon {self.icon_src} not found")

    def font(self, weight: str, size: int):
        return ImageFont.truetype(str(self.fonts / f"roboto-{weight}.ttf"), size)

    def gradient(self, w, h, top=None, bottom=None):
        top, bottom = top or self.top, bottom or self.bottom
        g = Image.new("RGB", (1, h))
        for y in range(h):
            t = y / max(h - 1, 1)
            g.putpixel((0, y), tuple(round(a + (b - a) * t) for a, b in zip(top, bottom)))
        return g.resize((w, h)).convert("RGBA")

    @staticmethod
    def rounded(img, radius):
        mask = Image.new("L", img.size, 0)
        ImageDraw.Draw(mask).rounded_rectangle((0, 0, *img.size), radius, fill=255)
        out = img.convert("RGBA")
        out.putalpha(mask)
        return out

    @staticmethod
    def shadow(size, radius, blur=40, offset=(0, 24), alpha=110):
        w, h = size
        pad = blur * 3
        s = Image.new("RGBA", (w + pad * 2, h + pad * 2), (0, 0, 0, 0))
        ImageDraw.Draw(s).rounded_rectangle((pad, pad, pad + w, pad + h), radius,
                                            fill=(0, 0, 0, alpha))
        return s.filter(ImageFilter.GaussianBlur(blur)), (pad - offset[0], pad - offset[1])

    def fit_font(self, draw, lines, weight, start, max_w):
        size = start
        while size > 40:
            f = self.font(weight, size)
            if all(draw.textlength(l, font=f) <= max_w for l in lines):
                return f, size
            size -= 4
        return self.font(weight, size), size

    # --- outputs ---------------------------------------------------------
    def icon(self):
        src = Image.open(self.icon_src)
        if src.width != src.height:
            die(f"icon {self.icon_src} must be square (is {src.size})")
        if src.width < 512:
            die(f"icon {self.icon_src} is {src.width}px; need at least 512")
        src.convert("RGBA").resize((512, 512), Image.LANCZOS).save(
            self.out / "icon-512.png", optimize=True)

    def feature_graphic(self):
        W, H = 1024, 500
        top = tuple(round(v * 0.85) for v in self.top)
        canvas = self.gradient(W, H, top=top)
        deco = Image.new("RGBA", (W, H), (0, 0, 0, 0))
        dd = ImageDraw.Draw(deco)
        dd.ellipse((640, -160, 1140, 340), fill=(255, 255, 255, 22))
        dd.ellipse((-120, 330, 260, 710), fill=(255, 255, 255, 16))
        canvas.alpha_composite(deco)

        ic = Image.open(self.icon_src).convert("RGBA").resize((150, 150), Image.LANCZOS)
        sh, (ox, oy) = self.shadow(ic.size, 36, blur=24, offset=(0, 14), alpha=120)
        canvas.alpha_composite(sh, (80 - ox, 175 - oy))
        canvas.alpha_composite(self.rounded(ic, 36), (80, 175))

        d = ImageDraw.Draw(canvas)
        name_font, size = self.fit_font(d, [self.cfg["app_name"]], "black", 104, W - 268 - 50)
        d.text((268, 250 - size - 10), self.cfg["app_name"], font=name_font, fill=self.text)
        tagline = self.cfg.get("tagline", "")
        if tagline:
            tag_font, _ = self.fit_font(d, [tagline], "medium", 40, W - 272 - 50)
            d.text((272, 288), tagline, font=tag_font, fill=self.text + (230,))
        d.rounded_rectangle((272, 352, 362, 362), 5, fill=self.accent)
        canvas.convert("RGB").save(self.out / "feature-graphic.png", optimize=True)

    def phone(self):
        captions = self.cfg.get("phone_captions", {})
        raws = sorted(self.raw.glob("*.png"))
        if not 2 <= len(raws) <= 8:
            die(f"need 2-8 raw phone screenshots in {self.raw}, found {len(raws)}")
        dest = self.out / "phone"
        shutil.rmtree(dest, ignore_errors=True)
        dest.mkdir(parents=True)
        for raw in raws:
            caption = captions.get(raw.stem)
            target = dest / raw.name
            if caption:
                self._captioned(raw, caption, target)
            else:
                im = Image.open(raw).convert("RGB")
                w, h = im.size
                if max(w, h) > 2 * min(w, h):  # Play: long side <= 2x short side
                    im = im.crop((0, 0, w, 2 * w)) if h > w else im.crop((0, 0, 2 * h, h))
                im.save(target, optimize=True)
            w, h = Image.open(target).size
            if not (320 <= min(w, h) and max(w, h) <= 3840 and max(w, h) <= 2 * min(w, h)):
                die(f"{target.name}: {w}x{h} breaks Play's phone screenshot rules")

    def _captioned(self, raw, caption, dest):
        W, H = 1080, 1920
        canvas = self.gradient(W, H)
        d = ImageDraw.Draw(canvas)
        lines = caption.split("\n")
        title, size = self.fit_font(d, lines, "black", 92, W - 120)
        y = 120
        for line in lines:
            tw = d.textlength(line, font=title)
            d.text(((W - tw) / 2, y), line, font=title, fill=self.text)
            y += round(size * 1.17)
        d.rounded_rectangle(((W - 120) / 2, y + 26, (W + 120) / 2, y + 40), 7, fill=self.accent)

        shot = Image.open(raw).convert("RGB")
        sw = 800
        shot = shot.resize((sw, round(shot.height * sw / shot.width)), Image.LANCZOS)
        top = y + 100
        shot = shot.crop((0, 0, sw, min(shot.height, H - top + 60)))
        sh, (ox, oy) = self.shadow(shot.size, 56)
        x = (W - sw) // 2
        canvas.alpha_composite(sh, (x - ox, top - oy))
        canvas.alpha_composite(self.rounded(shot, 56), (x, top))
        canvas.convert("RGB").save(dest, optimize=True)

    def foldable(self):
        src = sorted((self.raw / "foldable").glob("*.png"))
        if not src:
            print("[compose] no foldable screenshots (optional on Play, but recommended)")
            return
        dest = self.out / "foldable"
        shutil.rmtree(dest, ignore_errors=True)
        dest.mkdir(parents=True)
        ratios = []
        for raw in src:
            im = Image.open(raw).convert("RGB")
            w, h = im.size
            if Fraction(w, h) not in FOLD_ALLOWED:
                die(f"{raw.name}: {w}x{h} isn't an allowed foldable ratio")
            if not all(960 <= s <= 3840 for s in (w, h)):
                die(f"{raw.name}: each side must be 960-3840 px (got {w}x{h})")
            out = dest / raw.name
            im.save(out, optimize=True)
            if out.stat().st_size > 8 * 1024 * 1024:
                die(f"{raw.name}: over 8 MB")
            ratios.append(Fraction(w, h))
        if not 3 <= len(ratios) <= 8:
            die(f"need 3-8 foldable screenshots, found {len(ratios)}")
        missing = [n for n, r in FOLD_REQUIRED.items() if r not in ratios]
        if missing:
            die("missing required foldable screenshots: " + ", ".join(missing))


def main():
    if len(sys.argv) != 2:
        sys.exit(__doc__)
    root = Path(sys.argv[1]).resolve()
    c = Composer(root)
    c.out.mkdir(parents=True, exist_ok=True)
    c.icon()
    c.feature_graphic()
    c.phone()
    c.foldable()
    for p in sorted(c.out.rglob("*.png")):
        with Image.open(p) as im:
            print(f"{p.relative_to(root)}  {im.size[0]}x{im.size[1]}  {os.path.getsize(p)//1024} KB")


if __name__ == "__main__":
    main()
