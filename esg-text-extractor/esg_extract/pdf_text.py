"""PDF 文字層抽取（PyMuPDF）、假粗體去重、頁面渲染。"""

from __future__ import annotations

import io
from pathlib import Path
from statistics import median
from typing import Any

import numpy as np
import pymupdf

from .models import Block, Line, PageResult, bbox_iou
from .textsafe import safe_obj, safe_text

TEXT_FLAGS = (pymupdf.TEXT_PRESERVE_LIGATURES | pymupdf.TEXT_PRESERVE_WHITESPACE
              | pymupdf.TEXT_MEDIABOX_CLIP)


class EncryptedPDFError(RuntimeError):
    pass


def open_pdf(path: str | Path) -> pymupdf.Document:
    doc = pymupdf.open(str(path))
    if doc.needs_pass and not doc.authenticate(""):
        doc.close()
        raise EncryptedPDFError("PDF 需要開啟密碼，已略過")
    return doc


def _dedupe_chars(blocks_raw: list[dict], iou_th: float) -> tuple[list[dict], int]:
    """移除「同一個字、幾乎同一位置」重複繪製的字元（設計軟體的假粗體/陰影）。"""
    grid: dict[tuple[str, int, int], list[tuple]] = {}
    removed = 0
    cell = 3.0
    for blk in blocks_raw:
        for line in blk.get("lines", []):
            for span in line.get("spans", []):
                kept = []
                for ch in span.get("chars", []):
                    c = ch["c"]
                    if c.isspace():
                        kept.append(ch)
                        continue
                    bb = tuple(ch["bbox"])
                    cx, cy = (bb[0] + bb[2]) / 2, (bb[1] + bb[3]) / 2
                    gx, gy = int(cx // cell), int(cy // cell)
                    dup = False
                    for dx in (-1, 0, 1):
                        for dy in (-1, 0, 1):
                            for other in grid.get((c, gx + dx, gy + dy), ()):
                                if bbox_iou(bb, other) >= iou_th:
                                    dup = True
                                    break
                            if dup:
                                break
                        if dup:
                            break
                    if dup:
                        removed += 1
                        continue
                    grid.setdefault((c, gx, gy), []).append(bb)
                    kept.append(ch)
                span["chars"] = kept
    return blocks_raw, removed


def _line_from_raw(line: dict) -> Line | None:
    chars = [ch for span in line.get("spans", []) for ch in span.get("chars", [])]
    text = safe_text("".join(ch["c"] for ch in chars)).strip()   # 字型對照錯誤可能產生代理字元
    if not text:
        return None
    boxes = [ch["bbox"] for ch in chars if not ch["c"].isspace()] or [line["bbox"]]
    bbox = (min(b[0] for b in boxes), min(b[1] for b in boxes),
            max(b[2] for b in boxes), max(b[3] for b in boxes))
    sizes = [span["size"] for span in line.get("spans", []) for _ in span.get("chars", [])]
    dx, dy = line.get("dir", (1.0, 0.0))
    return Line(text=text, bbox=bbox, size=median(sizes) if sizes else None,
                vertical=abs(dy) > abs(dx) or line.get("wmode", 0) == 1)


def _image_coverage(page: pymupdf.Page) -> float:
    """圖片覆蓋頁面的比例（以 100x100 網格近似聯集）。"""
    rect = page.rect
    if rect.width <= 0 or rect.height <= 0:
        return 0.0
    grid = np.zeros((100, 100), dtype=bool)
    try:
        infos = page.get_image_info()
    except Exception:
        return 0.0
    for info in infos:
        x0, y0, x1, y1 = info["bbox"]
        gx0 = int(max(0, (x0 - rect.x0) / rect.width * 100))
        gx1 = int(min(100, np.ceil((x1 - rect.x0) / rect.width * 100)))
        gy0 = int(max(0, (y0 - rect.y0) / rect.height * 100))
        gy1 = int(min(100, np.ceil((y1 - rect.y0) / rect.height * 100)))
        if gx1 > gx0 and gy1 > gy0:
            grid[gy0:gy1, gx0:gx1] = True
    return float(grid.mean())


def _invisible_ratio(page: pymupdf.Page) -> float:
    """隱形文字（render mode 3 或透明）比例：掃描檔加掛的 OCR 文字層通常是隱形的。"""
    try:
        trace = page.get_texttrace()
    except Exception:
        return 0.0
    total = invisible = 0
    for span in trace:
        n = len(span.get("chars", ()))
        total += n
        if span.get("type") == 3 or span.get("opacity", 1) == 0:
            invisible += n
    return invisible / total if total else 0.0


def ink_ratio(page: pymupdf.Page, dpi: int = 36) -> float:
    """低解析度渲染後非白色像素比例，用來判斷「沒有文字層但頁面上有內容」。"""
    pix = page.get_pixmap(dpi=dpi, colorspace=pymupdf.csGRAY, alpha=False)
    arr = np.frombuffer(pix.samples, dtype=np.uint8)
    return float((arr < 200).mean()) if arr.size else 0.0


def extract_text_layer(page: pymupdf.Page, *, dedupe_iou: float = 0.6) -> PageResult:
    raw = page.get_text("rawdict", flags=TEXT_FLAGS)
    blocks_raw = [b for b in raw.get("blocks", []) if b.get("type", 0) == 0]
    blocks_raw, n_dup = _dedupe_chars(blocks_raw, dedupe_iou)
    blocks: list[Block] = []
    for blk in blocks_raw:
        lines = [ln for ln in (_line_from_raw(x) for x in blk.get("lines", [])) if ln]
        if lines:
            blocks.append(Block(lines=lines, source="text_layer"))
    rect = page.rect
    pr = PageResult(page_no=page.number + 1, width=rect.width, height=rect.height,
                    source="text_layer", blocks=blocks)
    pr.metrics.update({
        "dedup_chars": n_dup,
        "image_coverage": round(_image_coverage(page), 4),
        "invisible_ratio": round(_invisible_ratio(page), 4),
        "rotation": page.rotation,
    })
    return pr


def render_page(page: pymupdf.Page, *, dpi: int = 300, max_long_edge: int | None = None,
                clip: pymupdf.Rect | None = None) -> tuple[np.ndarray, float]:
    """渲染成 RGB numpy 陣列。回傳 (影像, 每 pt 的像素數)。"""
    zoom = dpi / 72.0
    area = clip or page.rect
    if max_long_edge:
        long_edge_pt = max(area.width, area.height)
        zoom = min(zoom, max_long_edge / long_edge_pt)
    pix = page.get_pixmap(matrix=pymupdf.Matrix(zoom, zoom), clip=clip, alpha=False,
                          colorspace=pymupdf.csRGB)
    img = np.frombuffer(pix.samples, dtype=np.uint8).reshape(pix.height, pix.width, pix.n)
    return img.copy(), zoom


def render_jpeg(page: pymupdf.Page, *, width_px: int, height_px: int,
                clip: pymupdf.Rect | None = None, quality: int = 85) -> bytes:
    """渲染成指定像素大小的 JPEG（給 Claude）。"""
    from PIL import Image

    area = clip or page.rect
    zoom_x, zoom_y = width_px / area.width, height_px / area.height
    zoom = min(zoom_x, zoom_y)
    pix = page.get_pixmap(matrix=pymupdf.Matrix(zoom, zoom), clip=clip, alpha=False,
                          colorspace=pymupdf.csRGB)
    img = Image.frombytes("RGB", (pix.width, pix.height), pix.samples)
    buf = io.BytesIO()
    img.save(buf, format="JPEG", quality=quality, optimize=True)
    return buf.getvalue()


def page_png(page: pymupdf.Page, dpi: int = 110) -> bytes:
    return page.get_pixmap(dpi=dpi, alpha=False).tobytes("png")


def doc_info(doc: pymupdf.Document) -> dict[str, Any]:
    meta = doc.metadata or {}
    return safe_obj({"n_pages": doc.page_count, "title": meta.get("title", ""), "author": meta.get("author", ""),
                     "creator": meta.get("creator", ""), "producer": meta.get("producer", ""),
                     "creation_date": meta.get("creationDate", "")})
