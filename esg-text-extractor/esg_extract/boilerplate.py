"""樣板內容：頁首頁尾、頁碼、頁面類型（目錄、GRI/SASB/TCFD 對照表、確信聲明）、區塊類型。"""

from __future__ import annotations

import re
from collections import defaultdict
from statistics import median
from typing import Any

from .models import Block, PageResult
from .normalize import visible_len

_RE_PAGE_NUMBER = re.compile(
    r"^\s*(?:[-–—]?\s*\d{1,3}\s*[-–—]?|第\s*\d{1,3}\s*頁|P\.?\s*\d{1,3}|\d{1,3}\s*/\s*\d{1,3}|"
    r"[0-9]{1,3}\s*[|｜]\s*.{0,20}|.{0,20}\s*[|｜]\s*[0-9]{1,3})\s*$")
_RE_DIGITS = re.compile(r"\d+")
_RE_SPACE = re.compile(r"\s+")

# GRI 揭露項目代碼（GRI 2: 2-1…2-30、GRI 3: 3-1…3-3、主題準則 201–207、301–308、401–418）
_RE_GRI_CODE = re.compile(r"(?<![\d.\-])(?:GRI\s*)?(?:2|3|20[1-7]|30[1-8]|40\d|41[0-8])\s*-\s*\d{1,2}(?![\d\-])")
_RE_SASB_CODE = re.compile(r"\b[A-Z]{2}-[A-Z]{2,4}-\d{3}[a-z]\.\d{1,2}\b")
_RE_TOC_LINE = re.compile(r"\S.{1,40}?[\s.…·•]{1,}\d{1,3}\s*$", re.M)

_KW_TOC = ("目錄", "目 錄", "CONTENTS", "Contents", "Table of Contents")
_KW_GRI = ("GRI 內容索引", "GRI內容索引", "GRI 準則對照表", "GRI準則對照表", "GRI 對照表", "GRI對照表",
           "GRI Content Index", "GRI 索引", "GRI索引", "GRI 準則索引", "GRI準則索引")
_KW_SASB = ("SASB 對照", "SASB對照", "SASB 索引", "SASB索引", "SASB Index", "SASB 準則對照", "永續會計準則")
_KW_TCFD = ("TCFD 對照", "TCFD對照", "TCFD 索引", "TCFD索引", "TCFD Index", "氣候相關財務揭露對照",
            "氣候相關財務揭露索引")
_KW_ASSURANCE = ("確信報告", "確信聲明", "查證聲明", "保證聲明", "獨立有限確信", "獨立確信", "有限確信",
                 "Assurance Statement", "Independent Assurance", "AA1000", "ISAE 3000", "ISAE3000",
                 "確信準則公報", "會計師確信", "保證報告書", "查證意見")


def _margin_zone(b: Block, pr: PageResult, my: float, mx: float) -> bool:
    x0, y0, x1, y1 = b.bbox
    w, h = pr.width, pr.height
    cy = (y0 + y1) / 2
    cx = (x0 + x1) / 2
    return cy < my * h or cy > (1 - my) * h or cx < mx * w or cx > (1 - mx) * w


def _key(text: str) -> str:
    return _RE_SPACE.sub("", _RE_DIGITS.sub("#", text)).lower()


def mark_headers_footers(pages: list[PageResult], cfg: dict[str, Any]) -> None:
    """把重複出現在頁面邊界的文字標成 header_footer，單獨的頁碼標成 page_number。"""
    b = cfg["build"]
    my, mx, min_pages = b["header_footer_margin_y"], b["header_footer_margin_x"], b["header_footer_min_pages"]
    occurrences: dict[str, set[int]] = defaultdict(set)
    for pr in pages:
        for blk in pr.blocks:
            if blk.bbox and _margin_zone(blk, pr, my, mx):
                k = _key(blk.text or blk.raw_text())
                if k:
                    occurrences[k].add(pr.page_no)
    threshold = max(min_pages, 2)
    for pr in pages:
        for blk in pr.blocks:
            if not blk.bbox or not _margin_zone(blk, pr, my, mx):
                continue
            text = (blk.text or blk.raw_text()).strip()
            if _RE_PAGE_NUMBER.match(text) and visible_len(text) <= 24:
                blk.type = "page_number"
            elif len(occurrences.get(_key(text), ())) >= threshold:
                blk.type = "header_footer"


def classify_page(pr: PageResult, n_pages: int) -> str:
    text = "\n".join(blk.text or blk.raw_text() for blk in pr.blocks
                     if blk.type not in ("header_footer", "page_number"))
    head = text[:300]
    pos = pr.page_no / max(n_pages, 1)
    gri_codes = len(_RE_GRI_CODE.findall(text))
    if any(k in head for k in _KW_GRI) and gri_codes >= 3:
        return "gri_index"
    if gri_codes >= 10:
        return "gri_index"
    sasb_codes = len(_RE_SASB_CODE.findall(text))
    if sasb_codes >= 3 or (any(k in head for k in _KW_SASB) and pos > 0.5):
        return "sasb_index"
    if any(k in head for k in _KW_TCFD) and pos > 0.5:
        return "tcfd_index"
    assurance_hits = sum(1 for k in _KW_ASSURANCE if k in text)
    if assurance_hits >= 2 and pos > 0.6:
        return "assurance"
    if pr.page_no <= 8 and any(k in head for k in _KW_TOC):
        return "toc"
    if pr.page_no <= 8 and len(_RE_TOC_LINE.findall(text)) >= 8:
        return "toc"
    return "body"


def classify_pages(pages: list[PageResult]) -> list[str]:
    n = max((p.page_no for p in pages), default=0)
    types = [classify_page(p, n) for p in pages]
    # 夾在同類型頁中間的頁（例如對照表的續頁）跟著前後頁
    for i in range(1, len(types) - 1):
        if types[i] == "body" and types[i - 1] == types[i + 1] != "body" and types[i - 1] != "toc":
            types[i] = types[i - 1]
    # 對照表/確信聲明常在最後幾頁連續出現：最後一頁若前一頁是對照表且本頁數字密集，也歸入
    return types


def _numeric_ratio(text: str) -> float:
    chars = [c for c in text if not c.isspace()]
    if not chars:
        return 0.0
    return sum(1 for c in chars if c.isdigit() or c in ".,%‰-–/()（）") / len(chars)


def assign_block_types(pr: PageResult, cfg: dict[str, Any]) -> None:
    """區塊類型的啟發式判斷：標題、表格、清單。Claude 給的類型直接沿用。"""
    sizes = [ln.size for blk in pr.blocks for ln in blk.lines if ln.size]
    med_size = median(sizes) if sizes else None
    th = cfg["build"]["table_numeric_ratio"]
    for blk in pr.blocks:
        if blk.type in ("header_footer", "page_number", "figure_text") or blk.source == "claude":
            continue
        text = blk.text or blk.raw_text()
        n = visible_len(text)
        if n == 0:
            continue
        line_lens = [visible_len(ln.text) for ln in blk.lines]
        if (n > 10 and _numeric_ratio(text) > th) or (len(blk.lines) >= 4 and median(line_lens) <= 6
                                                     and _numeric_ratio(text) > 0.15):
            blk.type = "table"
            continue
        if (len(blk.lines) <= 2 and n <= 40 and med_size and blk.lines[0].size
                and blk.lines[0].size >= 1.25 * med_size and not text.endswith(("。", "；", "，"))):
            blk.type = "heading"
            continue
        if text.lstrip().startswith(("•", "●", "■", "◆", "▪", "‧", "・", "-", "✓", "□", "◎", "○")):
            blk.type = "list"
            continue
        blk.type = "paragraph"
