"""報告書中繼資料：股票代號、公司、報告年度。

注意：台股代號與西元年會撞號（例如 2002 中鋼、2023 燁輝、2030 彰源），
所以檔名只能當「猜測」，最後以使用者確認過的 metadata.csv 為準。
"""

from __future__ import annotations

import csv
import re
from collections import Counter
from pathlib import Path
from typing import Any

METADATA_COLUMNS = ["doc_id", "filename", "stock_code", "company", "report_year", "industry",
                    "language", "confirmed", "guess_source", "guess_note"]

_RE_PERIOD_AD = re.compile(
    r"(20\d{2})\s*年\s*0?1\s*月\s*0?1\s*日\s*(?:起)?\s*[至到~～\-－–—]\s*(?:(20\d{2})\s*年\s*)?12\s*月\s*31\s*日")
_RE_PERIOD_ROC = re.compile(
    r"(?:民國\s*)?(1[0-2]\d)\s*年\s*0?1\s*月\s*0?1\s*日\s*(?:起)?\s*[至到~～\-－–—]\s*(?:(1[0-2]\d)\s*年\s*)?12\s*月\s*31\s*日")
_RE_PERIOD_EN = re.compile(r"January\s+1,?\s+(20\d{2})\s+(?:to|through|-|–)\s+December\s+31,?\s+(20\d{2})", re.I)
_RE_TITLE_YEAR = re.compile(r"(20\d{2})\s*(?:年度?)?\s*(?:永續|企業社會責任|CSR|ESG|Sustainability)")
_RE_STOCK_CODE = re.compile(r"(?:股票代(?:號|碼)|證券代(?:號|碼)|Stock\s*Code|TWSE\s*[:：]?)\s*[:：]?\s*(\d{4})", re.I)
_RE_COMPANY = re.compile(r"([一-鿿（）()]{2,20}?股份有限公司)")
_RE_CJK_RUN = re.compile(r"[一-鿿]{2,}")


def roc_to_ad(roc: int) -> int:
    return roc + 1911


def guess_from_filename(filename: str, patterns: list[str]) -> dict[str, Any]:
    stem = Path(filename).stem
    out: dict[str, Any] = {"stock_code": "", "report_year": "", "company": "", "note": ""}
    for pat in patterns:
        m = re.search(pat, stem)
        if m:
            g = m.groupdict()
            if g.get("code"):
                out["stock_code"] = g["code"]
            if g.get("year"):
                out["report_year"] = g["year"]
            elif g.get("roc_year"):
                out["report_year"] = str(roc_to_ad(int(g["roc_year"])))
            if g.get("company"):
                out["company"] = g["company"]
            break
    else:
        nums = re.findall(r"(?<!\d)(\d{3,4})(?!\d)", stem)
        years = [n for n in nums if len(n) == 4 and 2000 <= int(n) <= 2035]
        codes = [n for n in nums if len(n) == 4 and n not in years and 1000 <= int(n) <= 9999]
        if codes:
            out["stock_code"] = codes[0]
        if years:
            out["report_year"] = years[-1]
        else:
            roc = re.search(r"(?<!\d)(1[0-3]\d)\s*年", stem)      # 民國年，例如「112年度」
            if roc:
                out["report_year"] = str(roc_to_ad(int(roc.group(1))))
        if len(years) >= 2 and not codes:
            out["note"] = "代號與年份可能撞號，請確認"
    runs = _RE_CJK_RUN.findall(stem)
    if runs and not out["company"]:
        cand = [r for r in runs if not re.search(r"永續|報告|企業社會責任|年度|中文|英文", r)]
        if cand:
            out["company"] = max(cand, key=len)
    return out


def guess_from_content(first_pages_text: str) -> dict[str, Any]:
    t = first_pages_text
    out: dict[str, Any] = {"stock_code": "", "report_year": "", "company": "", "language": ""}
    m = _RE_PERIOD_AD.search(t)
    if m:
        out["report_year"] = m.group(2) or m.group(1)
    else:
        m = _RE_PERIOD_ROC.search(t)
        if m:
            out["report_year"] = str(roc_to_ad(int(m.group(2) or m.group(1))))
        else:
            m = _RE_PERIOD_EN.search(t)
            if m:
                out["report_year"] = m.group(2)
            else:
                m = _RE_TITLE_YEAR.search(t)
                if m:
                    out["report_year"] = m.group(1)
    m = _RE_STOCK_CODE.search(t)
    if m:
        out["stock_code"] = m.group(1)
    companies = Counter(_RE_COMPANY.findall(t))
    if companies:
        out["company"] = companies.most_common(1)[0][0]
    n_cjk = sum(1 for c in t if "一" <= c <= "鿿")
    n_latin = sum(1 for c in t if c.isascii() and c.isalpha())
    if n_cjk or n_latin:
        out["language"] = "zh" if n_cjk >= 0.3 * n_latin else "en"
    return out


def combine_guesses(fn: dict[str, Any], ct: dict[str, Any]) -> dict[str, Any]:
    notes = [fn.get("note", "")] if fn.get("note") else []
    code = ct.get("stock_code") or fn.get("stock_code", "")
    if fn.get("stock_code") and ct.get("stock_code") and fn["stock_code"] != ct["stock_code"]:
        notes.append(f"檔名代號 {fn['stock_code']} 與內文 {ct['stock_code']} 不同")
    year = ct.get("report_year") or fn.get("report_year", "")
    if fn.get("report_year") and ct.get("report_year") and fn["report_year"] != ct["report_year"]:
        notes.append(f"檔名年份 {fn['report_year']} 與內文報告期間 {ct['report_year']} 不同（以內文為準）")
    company = ct.get("company") or fn.get("company", "")
    src = []
    if ct.get("report_year") or ct.get("stock_code") or ct.get("company"):
        src.append("content")
    if fn.get("report_year") or fn.get("stock_code"):
        src.append("filename")
    return {"stock_code": code, "report_year": year, "company": company,
            "language": ct.get("language", ""), "guess_source": "+".join(src), "guess_note": "；".join(notes)}


def read_metadata_csv(path: Path) -> dict[str, dict[str, str]]:
    """以 doc_id 為鍵（沒有 doc_id 時用 filename）。"""
    if not path.exists():
        return {}
    import io

    from .textsafe import read_text_any

    out: dict[str, dict[str, str]] = {}
    text = read_text_any(path)                     # Excel 另存 CSV 可能是 Big5 或 UTF-16（Tab 分隔）
    delimiter = "\t" if text.split("\n", 1)[0].count("\t") > text.split("\n", 1)[0].count(",") else ","
    with io.StringIO(text, newline="") as f:
        for row in csv.DictReader(f, delimiter=delimiter):
            row = {k: (v or "").strip() for k, v in row.items() if k}
            key = row.get("doc_id") or row.get("filename")
            if key:
                out[key] = row
    return out


def write_metadata_csv(path: Path, rows: list[dict[str, Any]]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(path, "w", encoding="utf-8-sig", errors="replace", newline="") as f:
        w = csv.DictWriter(f, fieldnames=METADATA_COLUMNS, extrasaction="ignore")
        w.writeheader()
        for r in rows:
            w.writerow({k: r.get(k, "") for k in METADATA_COLUMNS})
