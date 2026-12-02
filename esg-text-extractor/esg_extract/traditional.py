"""修正 OCR 輸出的簡體字形（保守的簡轉繁）。

背景：RapidOCR 的 PP-OCRv6 是簡繁共用模型，看到繁體字常輸出簡體字形（發展 → 发展）。
直接用 OpenCC 整段轉換會把正確的繁體字改錯（干擾 → 幹擾、台灣 → 臺灣），所以這裡只做兩件事：

1. 「只會出現在簡體」的字（OpenCC 字典中沒有保留原字的選項，例如 发、这、员、与）→ 轉成繁體。
2. 有歧義的字（干、后、里、台、面、系…）只有在它所在的詞組確定是簡體詞時才轉，
   也就是詞組裡至少有一個第 1 類的字（这里 → 這裡、头发 → 頭髮）；否則保持原樣（干擾、防制法、台灣 不動）。

轉換後再套用台灣用字（裏 → 裡、着 → 著），但只套在「被轉換出來的字」，原文中的字不動
（例如原文的「污染」不會被改成「汙染」）。「台」一律保留（台灣慣用）。

只用在 OCR 與 Claude 的輸出；PDF 文字層是原始文字，不會被轉換。
字典取自 OpenCC（opencc-python-reimplemented，Apache 2.0）。
"""

from __future__ import annotations

from functools import lru_cache
from pathlib import Path

KEEP_AS_IS = frozenset("台")


def _load(path: Path) -> dict[str, list[str]]:
    out: dict[str, list[str]] = {}
    for line in path.read_text("utf-8").splitlines():
        if "\t" in line:
            k, v = line.split("\t", 1)
            vals = v.split()
            if k and vals:
                out[k] = vals
    return out


@lru_cache(maxsize=1)
def _dicts() -> tuple[dict[str, str], dict[str, str], dict[str, str], frozenset[str], int]:
    import opencc  # opencc-python-reimplemented

    d = Path(opencc.__file__).parent / "dictionary"
    chars = _load(d / "STCharacters.txt")
    simp_only = {k: v[0] for k, v in chars.items() if len(k) == 1 and k not in v}
    phrases = {k: v[0] for k, v in _load(d / "STPhrases.txt").items()
               if len(k) >= 2 and len(v[0]) == len(k) and v[0] != k}
    tw = {k: v[0] for k, v in _load(d / "TWVariants.txt").items() if len(k) == 1 and len(v[0]) == 1}
    first = frozenset(k[0] for k in phrases)
    maxlen = max((len(k) for k in phrases), default=2)
    return simp_only, phrases, tw, first, maxlen


def simplified_only_chars() -> frozenset[str]:
    """只會出現在簡體中文的字（依 OpenCC 字典）。"""
    return frozenset(_dicts()[0])


def to_traditional(text: str) -> str:
    """保守地把簡體字形改成繁體；已經是繁體的文字保持不變。可重複套用。"""
    if not text:
        return text
    simp_only, phrases, tw, first, maxlen = _dicts()
    out: list[str] = []
    i, n = 0, len(text)
    while i < n:
        c = text[i]
        if c in first:
            matched = False
            for length in range(min(maxlen, n - i), 1, -1):
                key = text[i:i + length]
                tgt = phrases.get(key)
                # 詞組中至少要有一個「只會出現在簡體」的字，才確定這是簡體詞（避免把「防制法」改成「防製法」）
                if tgt is not None and any(ch in simp_only for ch in key):
                    for o, t in zip(key, tgt):
                        if o == t or o in KEEP_AS_IS:
                            out.append(o)
                        else:
                            out.append(tw.get(t, t))
                    i += length
                    matched = True
                    break
            if matched:
                continue
        t = simp_only.get(c)
        out.append(tw.get(t, t) if t is not None else c)
        i += 1
    return "".join(out)


def count_changes(before: str, after: str) -> int:
    return sum(1 for a, b in zip(before, after) if a != b)


def applies_to(cfg: dict, source: str) -> bool:
    t = cfg.get("traditional", {})
    return bool(t.get("enabled", True)) and source in t.get("apply_to", [])


def fix_lines(lines, cfg: dict, source: str) -> int:
    """就地把 Line 物件的文字改成繁體，回傳修正的字數。"""
    if not applies_to(cfg, source):
        return 0
    fixed = 0
    for ln in lines:
        new = to_traditional(ln.text)
        if new != ln.text:
            fixed += count_changes(ln.text, new)
            ln.text = new
    return fixed
