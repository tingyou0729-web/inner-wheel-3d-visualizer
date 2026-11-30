from esg_extract.layout import group_lines_into_blocks, order_blocks
from esg_extract.models import Block, Line


def blk(name, x0, y0, x1, y1):
    return Block(lines=[Line(text=name, bbox=(x0, y0, x1, y1), size=10)], source="text_layer")


def names(blocks):
    return [b.lines[0].text for b in blocks]


def test_two_columns_with_title_and_full_width_footer():
    blocks = [blk("R2", 305, 320, 535, 500), blk("title", 60, 60, 200, 90), blk("L1", 60, 120, 290, 300),
              blk("full", 60, 520, 535, 560), blk("R1", 305, 120, 535, 300), blk("L2", 60, 320, 290, 500)]
    assert names(order_blocks(blocks, 595, 842)) == ["title", "L1", "L2", "R1", "R2", "full"]


def test_left_column_continues_below_right_column():
    # 右欄較短；左欄在右欄結束後還有一段（不可在右欄之前被讀到以外的位置）
    blocks = [blk("L1", 60, 120, 290, 380), blk("R1", 305, 120, 535, 390), blk("L2", 60, 400, 290, 700)]
    assert names(order_blocks(blocks, 595, 842)) == ["L1", "L2", "R1"]


def test_three_columns():
    blocks = [blk("C", 400, 100, 535, 700), blk("A", 60, 100, 190, 700), blk("B", 230, 100, 360, 700)]
    assert names(order_blocks(blocks, 595, 842)) == ["A", "B", "C"]


def test_spread_left_page_first():
    blocks = [blk("right-top", 660, 100, 1100, 200), blk("left-bottom", 60, 600, 500, 700),
              blk("left-top", 60, 100, 500, 200)]
    assert names(order_blocks(blocks, 1190, 842)) == ["left-top", "left-bottom", "right-top"]


def test_group_ocr_lines_into_paragraphs():
    lines = [Line("第一行", (60, 100, 280, 112)), Line("第二行", (60, 115, 270, 127)),
             Line("另一欄", (310, 100, 530, 112)), Line("很遠的段落", (60, 300, 280, 312))]
    groups = group_lines_into_blocks(lines, "rapidocr")
    texts = sorted(b.raw_text() for b in groups)
    assert texts == sorted(["第一行\n第二行", "另一欄", "很遠的段落"])
