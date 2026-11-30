"""版面處理：把 OCR 行組成段落、用 XY-cut 排出閱讀順序（處理多欄與跨頁）。"""

from __future__ import annotations

from statistics import median

from .models import Block, BBox, Line, union_bbox


# ---------------------------------------------------------------- 行 → 段落

def group_lines_into_blocks(lines: list[Line], source: str) -> list[Block]:
    """把 OCR 偵測到的行組成段落區塊。

    同一段落的條件：水平範圍重疊、垂直間距小於約 1 倍行高、行高相近。
    """
    if not lines:
        return []
    heights = [ln.bbox[3] - ln.bbox[1] for ln in lines if not ln.vertical]
    med_h = median(heights) if heights else 10.0
    ordered = sorted(lines, key=lambda ln: (ln.bbox[1], ln.bbox[0]))
    blocks: list[list[Line]] = []
    for ln in ordered:
        h = ln.bbox[3] - ln.bbox[1]
        placed = False
        for group in reversed(blocks[-8:]):          # 只看最近的幾個區塊
            last = group[-1]
            if last.vertical != ln.vertical:
                continue
            gb = union_bbox([x.bbox for x in group])
            last_h = last.bbox[3] - last.bbox[1]
            gap = ln.bbox[1] - last.bbox[3]
            overlap = min(gb[2], ln.bbox[2]) - max(gb[0], ln.bbox[0])
            min_w = max(1e-6, min(gb[2] - gb[0], ln.bbox[2] - ln.bbox[0]))
            similar_h = 0.6 <= (h / max(last_h, 1e-6)) <= 1.6
            left_aligned = abs(ln.bbox[0] - gb[0]) <= max(2.5 * med_h, 0.15 * (gb[2] - gb[0]))
            if (not ln.vertical and similar_h and -0.5 * med_h <= gap <= 1.0 * max(med_h, last_h)
                    and overlap / min_w > 0.5 and left_aligned):
                group.append(ln)
                placed = True
                break
        if not placed:
            blocks.append([ln])
    return [Block(lines=g, source=source) for g in blocks]


# ---------------------------------------------------------------- 閱讀順序

def _intervals_gaps(intervals: list[tuple[float, float]], min_gap: float) -> list[tuple[float, float]]:
    """回傳投影區間之間 ≥ min_gap 的空隙。"""
    if not intervals:
        return []
    ivs = sorted(intervals)
    gaps = []
    cur_end = ivs[0][1]
    for s, e in ivs[1:]:
        if s - cur_end >= min_gap:
            gaps.append((cur_end, s))
        cur_end = max(cur_end, e)
    return gaps


def _split_by_gaps(blocks: list[Block], gaps: list[tuple[float, float]], axis: int) -> list[list[Block]]:
    cuts = [(a + b) / 2 for a, b in gaps]
    groups: list[list[Block]] = [[] for _ in range(len(cuts) + 1)]
    for b in blocks:
        center = (b.bbox[axis] + b.bbox[axis + 2]) / 2
        idx = sum(1 for c in cuts if center > c)
        groups[idx].append(b)
    return [g for g in groups if g]


def _x_gaps(blocks: list[Block], min_gap: float) -> list[tuple[float, float]]:
    return _intervals_gaps([(b.bbox[0], b.bbox[2]) for b in blocks], min_gap)


def _gaps_overlap(g1: list[tuple[float, float]], g2: list[tuple[float, float]], tol: float) -> bool:
    for a0, a1 in g1:
        for b0, b1 in g2:
            if min(a1, b1) - max(a0, b0) >= tol:
                return True
    return False


def _crosses(b: Block, gaps: list[tuple[float, float]], tol: float) -> bool:
    return any(b.bbox[0] < a0 - tol and b.bbox[2] > a1 + tol for a0, a1 in gaps)


def _xy_order(blocks: list[Block], min_gap_x: float, min_gap_y: float, depth: int = 0) -> list[Block]:
    if len(blocks) <= 1 or depth > 30:
        return sorted(blocks, key=lambda b: (b.bbox[1], b.bbox[0]))
    # 1) 優先找垂直欄間空隙（欄位）
    xg = _x_gaps(blocks, min_gap_x)
    if xg:
        out: list[Block] = []
        for g in _split_by_gaps(blocks, xg, axis=0):
            out.extend(_xy_order(g, min_gap_x, min_gap_y, depth + 1))
        return out
    # 2) 沒有欄間空隙：依水平空隙切成橫帶，再把「欄結構相同」的相鄰橫帶合併，避免左右欄交錯
    yg = _intervals_gaps([(b.bbox[1], b.bbox[3]) for b in blocks], min_gap_y)
    if not yg:
        return sorted(blocks, key=lambda b: (b.bbox[1], b.bbox[0]))
    bands = _split_by_gaps(blocks, yg, axis=1)
    merged: list[list[Block]] = []
    for band in bands:
        if merged:
            prev = merged[-1]
            g_prev, g_cur = _x_gaps(prev, min_gap_x), _x_gaps(band, min_gap_x)
            # (a) 兩個橫帶有相同的欄間空隙 → 同一個多欄區域
            if g_prev and g_cur and _gaps_overlap(g_prev, g_cur, min_gap_x / 2):
                prev.extend(band)
                continue
            # (b) 本橫帶沒有欄間空隙，但每個區塊都落在前一區域的某一欄內（沒有跨過欄間）→ 欄位的延續
            if g_prev and not g_cur and all(not _crosses(b, g_prev, min_gap_x / 2) for b in band):
                prev.extend(band)
                continue
        merged.append(list(band))
    out = []
    for g in merged:
        if len(g) == len(blocks):
            out.extend(sorted(g, key=lambda b: (b.bbox[1], b.bbox[0])))
        else:
            out.extend(_xy_order(g, min_gap_x, min_gap_y, depth + 1))
    return out


def is_spread(width: float, height: float, ratio: float = 1.2) -> bool:
    return height > 0 and width / height > ratio


def order_blocks(blocks: list[Block], width: float, height: float, *, spread_ratio: float = 1.2) -> list[Block]:
    """回傳依閱讀順序排列的區塊。跨頁時先排左半頁、再排右半頁。"""
    if not blocks:
        return []
    min_gap_x = max(6.0, 0.012 * width)
    heights = [ln.bbox[3] - ln.bbox[1] for b in blocks for ln in b.lines if not ln.vertical]
    min_gap_y = min(10.0, max(3.0, 0.4 * (median(heights) if heights else 10.0)))
    if is_spread(width, height, spread_ratio):
        mid = width / 2
        left = [b for b in blocks if (b.bbox[0] + b.bbox[2]) / 2 < mid]
        right = [b for b in blocks if (b.bbox[0] + b.bbox[2]) / 2 >= mid]
        return (_xy_order(left, min_gap_x, min_gap_y) + _xy_order(right, min_gap_x, min_gap_y))
    return _xy_order(blocks, min_gap_x, min_gap_y)


def block_half(b: Block, width: float, height: float, spread_ratio: float = 1.2) -> str:
    if not is_spread(width, height, spread_ratio):
        return ""
    return "L" if (b.bbox[0] + b.bbox[2]) / 2 < width / 2 else "R"


def bbox_area(b: BBox) -> float:
    return max(0.0, b[2] - b[0]) * max(0.0, b[3] - b[1])
