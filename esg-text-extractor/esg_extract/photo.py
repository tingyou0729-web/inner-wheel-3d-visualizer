"""偵測「照片裡的文字」（獎盃、獎牌、獎狀、招牌、產品包裝…），避免它們混進文字探勘語料。

判斷照片區有兩種來源：
1. 數位排版的 PDF：照片是頁面上獨立嵌入的圖片物件，直接用它的位置（排除幾乎蓋滿整頁的底圖或掃描影像）。
2. 掃描頁（整頁是一張圖）：用影像紋理判斷。
   - 文字與色塊的顏色都落在「背景色→文字色」這條線上（反鋸齒也是兩色混合）；
     照片是連續色調，顏色會往各方向散開。先找出這種「確定是照片」的小格當種子，
   - 再把相連的非空白區域整塊視為照片（包含單色的獎盃底座）。

保險機制：
- 一個照片區裡如果文字很多（預設超過 4 行或 60 字），代表那是被做成圖片的內文或資訊圖表，整區保留不過濾。
- 數位 PDF 中，如果文字是畫在照片「上面」的向量字（不是照片本身的像素），也保留。
"""

from __future__ import annotations

from collections import deque
from typing import Any

import numpy as np
import pymupdf

from .models import BBox, Line

TILE = 12          # 以 100 dpi 渲染時的小格大小（約 8.6pt）
RENDER_DPI = 100


# ---------------------------------------------------------------- 照片區來源 1：嵌入圖片

def image_regions(page: pymupdf.Page, min_frac: float, background_frac: float) -> tuple[list[BBox], bool]:
    """回傳 (照片區, 是否有幾乎蓋滿整頁的底圖)。"""
    area = page.rect.width * page.rect.height or 1.0
    regions: list[BBox] = []
    has_background = False
    try:
        infos = page.get_image_info()
    except Exception:
        return [], False
    for info in infos:
        r = pymupdf.Rect(info["bbox"]) & page.rect
        a = r.width * r.height
        if a >= background_frac * area:
            has_background = True
        elif a >= min_frac * area:
            regions.append((r.x0, r.y0, r.x1, r.y1))
    return regions, has_background


# ---------------------------------------------------------------- 照片區來源 2：影像紋理

def _tiles(rgb: np.ndarray) -> np.ndarray:
    h, w, _ = rgb.shape
    gh, gw = h // TILE, w // TILE
    return (rgb[:gh * TILE, :gw * TILE].astype(np.float32)
            .reshape(gh, TILE, gw, TILE, 3).transpose(0, 2, 1, 3, 4).reshape(gh, gw, -1, 3))


def photo_tiles(rgb: np.ndarray, off_dist: float = 28.0, off_frac: float = 0.30) -> np.ndarray:
    """「確定是照片」的小格：顏色明顯偏離兩色連線的像素比例高。"""
    t = _tiles(rgb)
    gh, gw = t.shape[:2]
    q = (t // 32).astype(np.int32)
    codes = q[..., 0] * 64 + q[..., 1] * 8 + q[..., 2]
    out = np.zeros((gh, gw), bool)
    for i in range(gh):
        for j in range(gw):
            px, c = t[i, j], codes[i, j]
            a = px[c == np.bincount(c).argmax()].mean(axis=0)
            d = np.linalg.norm(px - a, axis=1)
            if d.max() < 30:                      # 單色小格
                continue
            b = px[d.argmax()]
            ab = b - a
            l2 = float(ab @ ab) or 1.0
            s = np.clip(((px - a) @ ab) / l2, 0, 1)
            dist = np.linalg.norm(px - (a + s[:, None] * ab), axis=1)
            out[i, j] = (dist > off_dist).mean() > off_frac
    return out


def content_tiles(rgb: np.ndarray) -> np.ndarray:
    """不是空白紙的小格（含文字、色塊、照片）。"""
    q = (rgb // 16).reshape(-1, 3).astype(np.int32)
    mode = int(np.bincount(q[:, 0] * 256 + q[:, 1] * 16 + q[:, 2]).argmax())
    bg = np.array([mode // 256, (mode // 16) % 16, mode % 16], np.float32) * 16 + 8
    dist = np.linalg.norm(_tiles(rgb) - bg, axis=-1)
    return (dist > 40).mean(axis=-1) > 0.02


def _components(mask: np.ndarray) -> list[list[tuple[int, int]]]:
    gh, gw = mask.shape
    seen = np.zeros_like(mask)
    comps = []
    for i in range(gh):
        for j in range(gw):
            if not mask[i, j] or seen[i, j]:
                continue
            q, cells = deque([(i, j)]), []
            seen[i, j] = True
            while q:
                a, b = q.popleft()
                cells.append((a, b))
                for da in (-1, 0, 1):
                    for db in (-1, 0, 1):
                        x, y = a + da, b + db
                        if 0 <= x < gh and 0 <= y < gw and mask[x, y] and not seen[x, y]:
                            seen[x, y] = True
                            q.append((x, y))
            comps.append(cells)
    return comps


def texture_regions(page: pymupdf.Page, min_frac: float) -> list[BBox]:
    pix = page.get_pixmap(dpi=RENDER_DPI, colorspace=pymupdf.csRGB, alpha=False)
    rgb = np.frombuffer(pix.samples, dtype=np.uint8).reshape(pix.height, pix.width, 3)
    strong = photo_tiles(rgb)
    content = content_tiles(rgb) | strong
    pt = 72.0 / RENDER_DPI * TILE
    x0, y0 = page.rect.x0, page.rect.y0
    regions: list[BBox] = []
    for cells in _components(content):
        n_strong = sum(1 for a, b in cells if strong[a, b])
        if n_strong >= 6 and n_strong / len(cells) >= 0.03 and len(cells) >= min_frac * strong.size:
            ys = [c[0] for c in cells]
            xs = [c[1] for c in cells]
            regions.append((x0 + min(xs) * pt, y0 + min(ys) * pt, x0 + (max(xs) + 1) * pt, y0 + (max(ys) + 1) * pt))
    return regions


# ---------------------------------------------------------------- 判斷每一行

def _overlap(b: BBox, r: BBox) -> float:
    ix = max(0.0, min(b[2], r[2]) - max(b[0], r[0]))
    iy = max(0.0, min(b[3], r[3]) - max(b[1], r[1]))
    return ix * iy / max(1e-6, (b[2] - b[0]) * (b[3] - b[1]))


def _vector_glyph_boxes(page: pymupdf.Page, limit: int = 20000) -> list[BBox] | None:
    try:
        drawings = page.get_drawings()
    except Exception:
        return None
    if len(drawings) > limit:
        return None
    return [tuple(d["rect"]) for d in drawings if d.get("rect") is not None]


def _is_vector_text(line: Line, boxes: list[BBox] | None) -> bool:
    """這一行是不是畫在照片上面的向量字（數位排版、文字轉外框）。"""
    if not boxes:
        return False
    h = line.bbox[3] - line.bbox[1]
    n = 0
    for r in boxes:
        if (r[3] - r[1]) <= 1.6 * h and _overlap(r, line.bbox) > 0 and (r[2] - r[0]) * (r[3] - r[1]) > 0:
            n += 1
            if n >= 3:
                return True
    return False


def photo_regions(page: pymupdf.Page, cfg: dict[str, Any]) -> list[BBox]:
    p = cfg["photo_text"]
    regions, has_background = image_regions(page, p["min_region_frac"], p["background_frac"])
    if p.get("texture", True) and (has_background or not regions):
        regions += texture_regions(page, p["min_region_frac"])
    return regions


def mark_photo_lines(page: pymupdf.Page, lines: list[Line], cfg: dict[str, Any]) -> int:
    """把照片裡的文字行標成 in_photo=True，回傳行數。mode=keep 時不做任何事。"""
    p = cfg.get("photo_text", {})
    for ln in lines:                               # 先清掉舊標記（重新檢查時設定可能已改變）
        ln.in_photo = False
    if p.get("mode", "tag") == "keep" or not lines:
        return 0
    regions = photo_regions(page, cfg)
    if not regions:
        return 0
    boxes = None
    marked = 0
    for reg in regions:
        inside = [ln for ln in lines if _overlap(ln.bbox, reg) >= 0.6]
        if not inside:
            continue
        if len(inside) > p["max_lines"] or sum(len(ln.text) for ln in inside) > p["max_chars"]:
            continue                               # 文字很多：是做成圖片的內文或資訊圖表，保留
        if boxes is None:
            boxes = _vector_glyph_boxes(page) or []
        for ln in inside:
            if not ln.in_photo and not _is_vector_text(ln, boxes):
                ln.in_photo = True
                marked += 1
    return marked
