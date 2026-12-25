#!/usr/bin/env python3
"""将 SillyTavern Character Card V2 JSON 嵌入高清官方立绘 PNG 的 `chara` tEXt 块，并做往返校验。"""

from __future__ import annotations

import base64
import json
import os
import sys
from pathlib import Path
from PIL import Image, ImageDraw, ImageFilter
from PIL.PngImagePlugin import PngInfo

ROOT = Path(os.environ.get("GFL_WORK_DIR") or Path(__file__).resolve().parents[1])
PORTRAIT_DIR = ROOT / "output" / "_portraits_raw"
CHAR_OUT = ROOT / "output" / "characters"

CARDS = [
    ("AR小队", "M4A1", (36, 48, 42), (98, 138, 110)),
    ("AR小队", "AR15", (42, 34, 46), (168, 92, 128)),
    ("AR小队", "M4 SOPMOD II", (48, 32, 34), (190, 74, 72)),
    ("AR小队", "M16A1", (46, 39, 30), (168, 122, 62)),
    ("AR小队", "RO635", (30, 38, 48), (94, 146, 178)),
    ("404小队", "UMP45", (36, 38, 46), (146, 136, 112)),
    ("404小队", "UMP9", (44, 38, 34), (194, 152, 92)),
    ("404小队", "HK416", (28, 34, 48), (112, 148, 204)),
    ("404小队", "G11", (34, 38, 40), (124, 152, 142)),
]

CANVAS_W, CANVAS_H = 800, 1200


def make_tactical_bg(w: int, h: int, base_rgb, accent_rgb) -> Image.Image:
    """生成简约深色战术渐变背景（避免透明立绘在浅色/黑色前端显示突兀）。"""
    bg = Image.new("RGBA", (w, h), base_rgb + (255,))
    draw = ImageDraw.Draw(bg)
    # 垂直渐变
    for y in range(h):
        t = y / max(1, h - 1)
        r = int(base_rgb[0] * (1 - t * 0.45) + accent_rgb[0] * (t * 0.18))
        g = int(base_rgb[1] * (1 - t * 0.45) + accent_rgb[1] * (t * 0.18))
        b = int(base_rgb[2] * (1 - t * 0.45) + accent_rgb[2] * (t * 0.18))
        draw.line([(0, y), (w, y)], fill=(r, g, b, 255))
    # 柔和中心光晕
    glow = Image.new("RGBA", (w, h), (0, 0, 0, 0))
    gd = ImageDraw.Draw(glow)
    gd.ellipse([w * 0.12, h * 0.10, w * 0.88, h * 0.68], fill=accent_rgb + (68,))
    glow = glow.filter(ImageFilter.GaussianBlur(radius=90))
    bg = Image.alpha_composite(bg, glow)
    # 细战术网格线
    grid = Image.new("RGBA", (w, h), (0, 0, 0, 0))
    gr = ImageDraw.Draw(grid)
    for x in range(0, w, 80):
        gr.line([(x, 0), (x, h)], fill=(255, 255, 255, 10))
    for y in range(0, h, 80):
        gr.line([(0, y), (w, y)], fill=(255, 255, 255, 10))
    return Image.alpha_composite(bg, grid)


def frame_portrait(src_path: Path, base_rgb, accent_rgb) -> Image.Image:
    im = Image.open(src_path).convert("RGBA")
    # 裁掉完全透明的外边缘，突出立绘主体
    bbox = im.getbbox()
    if bbox:
        im = im.crop(bbox)
    # 按等比例缩放到画布内（顶部留 36px，底部贴齐/留 16px，左右最大宽度 96%）
    max_w = int(CANVAS_W * 0.96)
    max_h = int(CANVAS_H * 0.94)
    scale = min(max_w / im.width, max_h / im.height)
    new_w = max(1, int(round(im.width * scale)))
    new_h = max(1, int(round(im.height * scale)))
    im_resized = im.resize((new_w, new_h), Image.Resampling.LANCZOS)

    canvas = make_tactical_bg(CANVAS_W, CANVAS_H, base_rgb, accent_rgb)
    pos_x = (CANVAS_W - new_w) // 2
    pos_y = CANVAS_H - new_h - 16
    if pos_y < 36:
        pos_y = 36
    canvas.alpha_composite(im_resized, (pos_x, pos_y))
    return canvas.convert("RGB")


def main() -> int:
    reuse_png = "--reuse-existing-png" in sys.argv
    ok = 0
    for squad, name, base_rgb, accent_rgb in CARDS:
        json_path = CHAR_OUT / squad / f"{name}.json"
        portrait_path = PORTRAIT_DIR / f"{name}.png"
        out_png = CHAR_OUT / squad / f"{name}.png"

        if not json_path.exists():
            print(f"[MISSING JSON] {json_path}", file=sys.stderr)
            return 1
        if reuse_png:
            if not out_png.exists():
                print(f"[MISSING EXISTING PNG] {out_png}", file=sys.stderr)
                return 1
        elif not portrait_path.exists():
            print(f"[MISSING PORTRAIT] {portrait_path}", file=sys.stderr)
            return 1

        raw_json = json_path.read_text(encoding="utf-8")
        card_obj = json.loads(raw_json)
        assert card_obj.get("spec") == "chara_card_v2", f"{name}: bad spec"
        assert card_obj.get("spec_version") == "2.0", f"{name}: bad spec_version"
        assert isinstance(card_obj.get("data"), dict), f"{name}: missing data"
        assert card_obj["data"].get("name"), f"{name}: missing data.name"

        b64 = base64.b64encode(
            json.dumps(card_obj, ensure_ascii=False).encode("utf-8")
        ).decode("ascii")

        if reuse_png:
            with Image.open(out_png) as existing:
                cover = existing.convert("RGB").copy()
        else:
            cover = frame_portrait(portrait_path, base_rgb, accent_rgb)
        meta = PngInfo()
        meta.add_text("chara", b64)
        cover.save(out_png, format="PNG", pnginfo=meta, optimize=True)

        # 往返校验
        with Image.open(out_png) as check:
            decoded_b64 = check.info.get("chara")
            assert decoded_b64, f"{name}: missing chara tEXt chunk after save"
            decoded = json.loads(base64.b64decode(decoded_b64).decode("utf-8"))
            assert decoded == card_obj, f"{name}: round-trip mismatch"
            print(
                f"[PASS] {squad}/{name}.png: {check.size} RGB "
                f"({out_png.stat().st_size:,} B), chara_b64={len(decoded_b64):,} chars, "
                f"mes_example={decoded['data'].get('mes_example', '').count('<START>')} blocks"
            )
        ok += 1

    print(f"\nPACK COMPLETE: {ok}/{len(CARDS)} PNG cards packed & round-trip verified.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
