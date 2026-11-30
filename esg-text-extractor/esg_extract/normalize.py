"""文字正規化：康熙部首、相容字、全半形、CJK 空白、行合併、簡體偵測。

設計原則：只修正「肉眼看不出差異、但會讓文字探勘把同一個詞算成不同詞」的問題，
不做任何會改變原文意思的轉換（例如不自動簡轉繁）。
"""

from __future__ import annotations

import re
import unicodedata
from functools import lru_cache
from importlib import resources

# CJK 部首補充區（U+2E80–2EFF）沒有 NFKC 對應，常見於台灣 PDF 字型錯誤對照。
# 只收錄在繁體文脈下有明確獨立字的部首。
RADICAL_SUPPLEMENT_MAP = {
    "⺟": "母", "⺠": "民", "⻄": "西", "⻆": "角", "⻑": "長",
    "⻘": "青", "⻝": "食", "⻣": "骨", "⻤": "鬼", "⻩": "黃",
    "⺩": "王", "⻊": "足", "⻁": "虎", "⻗": "雨", "⻡": "首",
    "⻱": "龜", "⻳": "龜", "⺒": "巳", "⺌": "小", "⺝": "月",
    "⺼": "月", "⺶": "羊", "⺬": "示", "⺪": "疋", "⺻": "聿",
}

# 中文標點維持全形；以下全形符號轉半形（英數與運算/單位符號）
_FULLWIDTH_KEEP = set("，。、；：？！（）「」『』【】《》〈〉〔〕｛｝［］…—～‧・")
_CJK_PUNCT = set("，。、；：？！「」『』【】《》〈〉（）〔〕…—～‧・")
_ASCII_TO_FULL = {",": "，", ";": "；", ":": "：", "?": "？", "!": "！"}

_SUPERSUB = str.maketrans("⁰¹²³⁴⁵⁶⁷⁸⁹₀₁₂₃₄₅₆₇₈₉", "01234567890123456789")
_CN_NUMERALS = "〇零一二三四五六七八九十"


def is_cjk(ch: str) -> bool:
    cp = ord(ch)
    return (0x4E00 <= cp <= 0x9FFF or 0x3400 <= cp <= 0x4DBF or 0x20000 <= cp <= 0x2EBEF
            or 0xF900 <= cp <= 0xFAFF or 0x2F800 <= cp <= 0x2FA1F or cp == 0x3007)


def is_cjk_or_punct(ch: str) -> bool:
    return is_cjk(ch) or ch in _CJK_PUNCT


def is_bad_char(ch: str) -> bool:
    """亂碼指標：私用區、替代字元、控制字元。"""
    cp = ord(ch)
    if cp == 0xFFFD:
        return True
    if 0xE000 <= cp <= 0xF8FF or 0xF0000 <= cp <= 0x10FFFF:
        return True
    cat = unicodedata.category(ch)
    return cat in ("Cc", "Cs", "Co") and ch not in "\n\t\r"


def is_weird_char(ch: str) -> bool:
    """在台灣永續報告書中不太會出現的文字系統（字型對照錯誤時常出現）。"""
    cp = ord(ch)
    if ch in "×÷αβγδεμπσΩΔ":
        return False
    return (0x00C0 <= cp <= 0x024F      # 拉丁擴充（ÄÆÇ…）
            or 0x0370 <= cp <= 0x03FF    # 希臘
            or 0x0400 <= cp <= 0x052F    # 西里爾
            or 0x0590 <= cp <= 0x06FF    # 希伯來、阿拉伯
            or 0x0E00 <= cp <= 0x0E7F    # 泰文
            or 0x1100 <= cp <= 0x11FF or 0xAC00 <= cp <= 0xD7AF)  # 韓文


@lru_cache(maxsize=1)
def simplified_chars() -> frozenset[str]:
    text = resources.files("esg_extract.data").joinpath("simplified_chars.txt").read_text("utf-8")
    chars = "".join(line for line in text.splitlines() if not line.startswith("#"))
    return frozenset(chars.strip())


def simplified_ratio(text: str) -> float:
    cjk = [c for c in text if is_cjk(c)]
    if not cjk:
        return 0.0
    simp = simplified_chars()
    return sum(1 for c in cjk if c in simp) / len(cjk)


def _map_char(ch: str) -> str:
    cp = ord(ch)
    if 0x2F00 <= cp <= 0x2FDF:                       # 康熙部首 → 統一表意字
        return unicodedata.normalize("NFKC", ch)
    if 0x2E80 <= cp <= 0x2EFF:                       # 部首補充
        return RADICAL_SUPPLEMENT_MAP.get(ch, ch)
    if 0xFF01 <= cp <= 0xFF5E:                       # 全形 ASCII
        return ch if ch in _FULLWIDTH_KEEP else chr(cp - 0xFEE0)
    if cp == 0x3000:                                 # 全形空白
        return " "
    if ch in "      ":
        return " "
    if ch in "​‌‍﻿­":       # 零寬字元、軟連字號
        return ""
    if is_bad_char(ch):
        return ""
    return ch


_RE_CJK_SPACE = re.compile(r"(?<=[　-〿㐀-䶿一-鿿豈-﫿！-～])[ \t]+"
                           r"(?=[　-〿㐀-䶿一-鿿豈-﫿！-～])")
_RE_MULTISPACE = re.compile(r"[ \t]{2,}")
_RE_CO2 = re.compile(r"(?<![A-Za-z])C0(?=[2₂])")
_RE_CN_ZERO = re.compile(rf"(?<=[{_CN_NUMERALS}])[○◯Ｏ](?=[{_CN_NUMERALS}○◯Ｏ])|(?<=[{_CN_NUMERALS}○◯Ｏ])[○◯Ｏ](?=[{_CN_NUMERALS}])")
_RE_ASCII_PUNCT_CJK = re.compile(r"(?<=[一-鿿㐀-䶿])\s*([,;:?!])\s*(?=[一-鿿㐀-䶿「『（])")


def normalize_text(text: str, *, opencc: bool = False) -> str:
    """把一段文字正規化。可重複套用（idempotent）。"""
    if not text:
        return ""
    text = unicodedata.normalize("NFC", text)        # 相容表意字（U+F900…）→ 正規字
    text = "".join(_map_char(c) for c in text)
    text = text.translate(_SUPERSUB)                  # CO₂ → CO2
    text = _RE_CO2.sub("CO", text)                    # OCR 常見 C02 → CO2
    for _ in range(2):                                # 二○二三 → 二〇二三（可能相鄰多個）
        text = _RE_CN_ZERO.sub("〇", text)
    text = _RE_ASCII_PUNCT_CJK.sub(lambda m: _ASCII_TO_FULL[m.group(1)], text)
    text = _RE_CJK_SPACE.sub("", text)                # 「永 續 報 告」→「永續報告」
    text = _RE_MULTISPACE.sub(" ", text)
    if opencc:
        text = _opencc_s2tw(text)
    return text.strip()


@lru_cache(maxsize=1)
def _opencc_converter():
    try:
        import opencc  # opencc-python-reimplemented
    except ImportError as e:  # pragma: no cover
        raise RuntimeError("opencc_convert=true 需要先安裝：pip install opencc-python-reimplemented") from e
    return opencc.OpenCC("s2tw")


def _opencc_s2tw(text: str) -> str:
    return _opencc_converter().convert(text)


_RE_LIST_START = re.compile(r"^(?:[•●■◆▪‧・✓◎►▶➤]|[①-⑳]|\(?[0-9]{1,2}[).、]|\(?[一二三四五六七八九十]{1,3}[)、）]|（[一二三四五六七八九十0-9]{1,3}）)")


def _is_latin_word_char(ch: str) -> bool:
    return ch.isascii() and ch.isalnum()


def join_lines(lines: list[str]) -> str:
    """把同一段落的多行合併：中文不補空白、英文補空白、處理英文連字號斷字。"""
    out = ""
    for raw in lines:
        line = raw.strip()
        if not line:
            continue
        if not out:
            out = line
            continue
        prev, nxt = out[-1], line[0]
        if _RE_LIST_START.match(line):                 # 條列項目另起一行
            out += "\n" + line
        elif prev == "-" and len(out) >= 2 and out[-2].isalpha() and out[-2].isascii() and nxt.islower():
            out = out[:-1] + line                     # sustain-\nability → sustainability
        elif is_cjk_or_punct(prev) or is_cjk_or_punct(nxt):
            out += line
        elif prev in "/-–(（" or nxt in ")）,.;:%":
            out += line
        else:
            out += " " + line
    return out


def visible_len(text: str) -> int:
    return sum(1 for c in text if not c.isspace())
