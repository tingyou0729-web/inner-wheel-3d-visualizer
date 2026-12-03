"""品質判斷：文字層能不能用？RapidOCR 結果可不可疑？"""

from __future__ import annotations

from statistics import median
from typing import Any

from .models import PageResult
from .normalize import is_bad_char, is_cjk, is_weird_char, simplified_ratio


def text_stats(text: str) -> dict[str, Any]:
    chars = [c for c in text if not c.isspace()]
    n = len(chars)
    n_cjk = sum(1 for c in chars if is_cjk(c))
    n_bad = sum(1 for c in chars if is_bad_char(c))
    n_weird = sum(1 for c in chars if is_weird_char(c))
    n_kangxi = sum(1 for c in chars if 0x2E80 <= ord(c) <= 0x2FDF)
    n_ascii_punct = sum(1 for c in chars if c.isascii() and not c.isalnum())
    n_latin = sum(1 for c in chars if c.isascii() and c.isalpha())
    n_digit = sum(1 for c in chars if c.isdigit())
    return {
        "n_chars": n, "n_cjk": n_cjk, "n_latin": n_latin, "n_digit": n_digit,
        "n_bad": n_bad, "n_weird": n_weird, "n_kangxi": n_kangxi,
        "bad_ratio": round(n_bad / n, 4) if n else 0.0,
        "weird_ratio": round(n_weird / n, 4) if n else 0.0,
        "cjk_ratio": round(n_cjk / n, 4) if n else 0.0,
        "ascii_punct_ratio": round(n_ascii_punct / n, 4) if n else 0.0,
    }


def assess_text_layer(pr: PageResult, cfg: dict[str, Any], ink: float | None) -> tuple[bool, list[str]]:
    """回傳 (需要 OCR?, 原因)。pr.metrics 需已含 text_stats 與影像覆蓋率。"""
    m = pr.metrics
    s = cfg["scan"]
    reasons: list[str] = []
    n = m.get("n_chars", 0)
    if n < s["min_chars"]:
        # 幾乎沒有文字層：有圖片（掃描頁、圖片頁）或有墨跡（文字被轉成外框）→ OCR
        if m.get("image_coverage", 0) > 0.3 or (ink is not None and ink >= s["ink_ratio_threshold"]):
            reasons.append("no_text_layer")
    if n and m.get("bad_ratio", 0) > s["max_bad_ratio"]:
        reasons.append("garbled_bad_chars")
    if n >= 10 and m.get("weird_ratio", 0) > s["max_weird_ratio"]:
        reasons.append("garbled_weird_chars")
    # 字型對照錯誤時常變成一串 ASCII 標點（例如 !"#$%&）
    if n >= 30 and m.get("cjk_ratio", 0) < 0.05 and m.get("ascii_punct_ratio", 0) > 0.35:
        reasons.append("garbled_ascii")
    if m.get("image_coverage", 0) >= s["image_page_coverage"] and s["min_chars"] <= n < s["image_page_max_chars"]:
        reasons.append("image_page")
    if s.get("redo_existing_ocr_layer", True) and m.get("invisible_ratio", 0) > 0.5 \
            and m.get("image_coverage", 0) > 0.5:
        reasons.append("existing_ocr_layer")
    reasons = list(dict.fromkeys(reasons))
    return bool(reasons), reasons


def ocr_metrics(pr: PageResult, scale_px_per_pt: float) -> dict[str, Any]:
    all_lines = [ln for b in pr.blocks for ln in b.lines]
    lines = [ln for ln in all_lines if not ln.in_photo]      # 照片裡的文字不影響「是否可疑」的判斷
    confs = [ln.conf for ln in lines if ln.conf is not None]
    heights_px = [(ln.bbox[3] - ln.bbox[1]) * scale_px_per_pt for ln in lines if not ln.vertical]
    text = "".join(ln.text for ln in lines)
    st = text_stats(text)
    return {
        "ocr_lines": len(lines),
        "ocr_chars": st["n_chars"],
        "ocr_mean_conf": round(sum(confs) / len(confs), 4) if confs else None,
        "ocr_low_conf_lines": sum(1 for c in confs if c < 0.8),
        "ocr_median_line_px": round(median(heights_px), 1) if heights_px else None,
        "ocr_vertical_lines": sum(1 for ln in lines if ln.vertical),
        "ocr_simplified_ratio": round(simplified_ratio(text), 4),
        "photo_text_lines": len(all_lines) - len(lines),
    }


def assess_ocr(metrics: dict[str, Any], cfg: dict[str, Any], ink: float | None = None) -> tuple[bool, list[str]]:
    """RapidOCR 結果是否可疑（可疑 → 送 Claude）。"""
    o = cfg["ocr"]
    reasons: list[str] = []
    n_lines = metrics.get("ocr_lines", 0)
    mean_conf = metrics.get("ocr_mean_conf")
    if n_lines == 0:
        if ink is not None and ink >= cfg["scan"]["ink_ratio_threshold"]:
            reasons.append("ocr_empty_but_ink")
        return bool(reasons), reasons
    if mean_conf is not None and mean_conf < o["suspicious_mean_conf"]:
        reasons.append("low_mean_conf")
    if metrics.get("ocr_low_conf_lines", 0) / n_lines > o["suspicious_low_conf_share"]:
        reasons.append("many_low_conf_lines")
    if metrics.get("ocr_simplified_ratio", 0) > o["suspicious_simplified_ratio"]:
        reasons.append("simplified_chars")
    if metrics.get("ocr_chars", 0) < o["suspicious_min_chars"] and ink is not None and ink > 0.08:
        reasons.append("few_chars_much_ink")
    med = metrics.get("ocr_median_line_px")
    if med is not None and med < o["suspicious_small_text_px"]:
        reasons.append("small_text")
    if metrics.get("ocr_vertical_lines", 0) / n_lines > o["suspicious_vertical_share"]:
        reasons.append("vertical_text")
    return bool(reasons), reasons
