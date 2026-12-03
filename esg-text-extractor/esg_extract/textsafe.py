"""文字編碼安全：處理 PDF、使用者檔案、外部程式帶進來的「不合法」文字。

常見來源與處理：
1. PDF 字型對照表錯誤時，PyMuPDF 可能抽出「代理字元」（surrogate，U+D800–DFFF）。
   - 成對的代理字元其實是罕用字（例如 CJK 擴充 B 的 𠀋），會組回正確的字。
   - 落單的代理字元無法編碼成 UTF-8（會讓存檔失敗），換成 U+FFFD，之後會被算進亂碼比例。
2. NUL 等控制字元會讓 CSV 讀取失敗，直接移除。
3. 使用者用 Excel 或記事本存的 CSV／TOML／TXT 可能是 Big5（cp950）或 UTF-16，讀檔時自動辨識。
"""

from __future__ import annotations

import re
from pathlib import Path
from typing import Any

_RE_SURROGATE = re.compile("[\ud800-\udfff]")
_RE_CONTROL = re.compile("[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]")


def safe_text(s: str) -> str:
    """回傳一定可以編碼成 UTF-8 的字串。"""
    if not s:
        return s
    if _RE_SURROGATE.search(s):
        s = s.encode("utf-16-le", "surrogatepass").decode("utf-16-le", "replace")
    if _RE_CONTROL.search(s):
        s = _RE_CONTROL.sub("", s)
    return s


def safe_obj(o: Any) -> Any:
    """遞迴處理 dict／list／tuple 裡的所有字串（含 dict 的鍵）。"""
    if isinstance(o, str):
        return safe_text(o)
    if isinstance(o, dict):
        return {safe_obj(k): safe_obj(v) for k, v in o.items()}
    if isinstance(o, (list, tuple)):
        return type(o)(safe_obj(v) for v in o)
    return o


ENCODINGS = ("utf-8-sig", "utf-16", "cp950", "big5hkscs")


def decode_bytes(data: bytes) -> tuple[str, str]:
    """依序嘗試 UTF-8（含 BOM）、UTF-16（需有 BOM）、Big5；回傳 (文字, 使用的編碼)。"""
    if data.startswith((b"\xff\xfe", b"\xfe\xff")):
        return data.decode("utf-16"), "utf-16"
    for enc in ("utf-8-sig", "cp950", "big5hkscs"):
        try:
            return data.decode(enc), enc
        except UnicodeDecodeError:
            continue
    return data.decode("utf-8", "replace"), "utf-8(replace)"


def read_text_any(path: str | Path) -> str:
    """讀取使用者提供的文字檔，不論是 UTF-8、UTF-8 BOM、UTF-16 或 Big5。"""
    return decode_bytes(Path(path).read_bytes())[0]
