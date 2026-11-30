"""產生測試用 PDF（模擬永續報告書常見狀況）。

用法：python tests/make_fixtures.py tests/fixtures
"""

from __future__ import annotations

import sys
from pathlib import Path

import pymupdf

FONT_CANDIDATES = [
    "/usr/share/fonts/truetype/wqy/wqy-zenhei.ttc",
    "/usr/share/fonts/opentype/noto/NotoSansCJK-Regular.ttc",
    "C:/Windows/Fonts/msjh.ttc",
    "/System/Library/Fonts/PingFang.ttc",
]

A4 = (595, 842)

LEFT_1 = "左欄第一段：本公司致力於永續發展，推動溫室氣體減量，二〇二三年範疇一排放量較基準年減少百分之十二。"
LEFT_2 = "左欄第二段：董事會轄下設立永續發展委員會，每季督導環境、社會及公司治理議題的執行成果。"
RIGHT_1 = "右欄第一段：員工訓練總時數達十二萬小時，女性主管比例提升至百分之二十八點五。"
RIGHT_2 = "右欄第二段：供應商永續評鑑涵蓋率達百分之九十五，高風險供應商全數完成實地稽核。"
KANGXI = "全寬段落：本公司重視⼈才培育與⾦融⽀持，並持續推動員工職涯發展與永續金融商品，讓永續理念落實於日常營運之中。"  # 含康熙部首「⼈⾦⽀」
SCANNED = "掃描頁內容：本頁為影像，需要光學字元辨識才能取得文字。"


def font_path() -> str:
    for p in FONT_CANDIDATES:
        if Path(p).exists():
            return p
    raise RuntimeError("找不到中文字型，無法產生測試 PDF")


def _page(doc, size=A4):
    page = doc.new_page(width=size[0], height=size[1])
    page.insert_font(fontname="cjk", fontfile=font_path())
    return page


def _box(page, rect, text, size=10.5, **kw):
    rc = page.insert_textbox(pymupdf.Rect(*rect), text, fontname="cjk", fontsize=size, lineheight=1.5, **kw)
    assert rc >= 0, f"文字放不下：{text[:10]}"


def _header_footer(page, n, size=A4):
    _box(page, (40, 20, 300, 40), "範例公司 2023 永續報告書", size=8)
    _box(page, (size[0] / 2 - 20, size[1] - 35, size[0] / 2 + 20, size[1] - 15), str(n), size=8)


def make_report(path: Path) -> None:
    doc = pymupdf.open()
    # 第 1 頁：目錄
    p = _page(doc)
    _header_footer(p, 1)
    _box(p, (60, 70, 535, 125), "目錄", size=20)
    _box(p, (60, 140, 535, 500), "\n".join(f"第{i}章 章節名稱 ........ {i * 5}" for i in range(1, 11)), size=11)
    # 第 2、3 頁：雙欄內文（含全寬標題、康熙部首、假粗體）
    for n in (2, 3):
        p = _page(doc)
        _header_footer(p, n)
        _box(p, (60, 65, 535, 110), f"第{n}章 永續治理", size=18)
        _box(p, (60, 120, 290, 300), LEFT_1)
        _box(p, (60, 320, 290, 500), LEFT_2)
        _box(p, (305, 120, 535, 300), RIGHT_1)
        _box(p, (305, 320, 535, 500), RIGHT_2)
        _box(p, (60, 515, 535, 580), KANGXI)
        # 假粗體：同一段文字以 0.25pt 位移再畫一次
        _box(p, (60, 600, 535, 640), "假粗體測試句子：這一行文字被設計軟體重複繪製兩次以模擬粗體效果。", size=12)
        _box(p, (60.25, 600.25, 535.25, 640.25), "假粗體測試句子：這一行文字被設計軟體重複繪製兩次以模擬粗體效果。", size=12)
    # 第 4 頁：GRI 對照表
    p = _page(doc)
    _header_footer(p, 4)
    _box(p, (60, 65, 535, 105), "GRI 內容索引", size=16)
    rows = "\n".join(f"GRI 2-{i}  揭露項目說明  {10 + i}" for i in range(1, 25))
    _box(p, (60, 110, 535, 800), rows, size=9)
    doc.save(path)


def make_scanned(path: Path) -> None:
    src = pymupdf.open()
    p = _page(src)
    _box(p, (60, 100, 535, 300), SCANNED, size=14)
    pix = p.get_pixmap(dpi=200)
    doc = pymupdf.open()
    page = doc.new_page(width=A4[0], height=A4[1])
    page.insert_image(page.rect, pixmap=pix)
    doc.save(path)


def make_spread(path: Path) -> None:
    size = (A4[0] * 2, A4[1])
    doc = pymupdf.open()
    p = _page(doc, size)
    _box(p, (60, 100, 535, 300), "跨頁左半：" + LEFT_1)
    _box(p, (655, 100, 1130, 300), "跨頁右半：" + RIGHT_1)
    doc.save(path)


def make_ocr_layer(path: Path) -> None:
    """掃描影像＋隱形的亂碼 OCR 文字層（模擬舊掃描檔）。"""
    src = pymupdf.open()
    p = _page(src)
    _box(p, (60, 100, 535, 300), SCANNED, size=14)
    pix = p.get_pixmap(dpi=200)
    doc = pymupdf.open()
    page = doc.new_page(width=A4[0], height=A4[1])
    page.insert_image(page.rect, pixmap=pix)
    page.insert_text((60, 120), "ÄÅÆÇÈÉÊËÌÍÎÏÐÑÒÓÔÕÖ ÄÅÆÇÈÉ", fontsize=12, render_mode=3)
    doc.save(path)


def make_all(out: Path) -> dict[str, Path]:
    out.mkdir(parents=True, exist_ok=True)
    files = {
        "report": out / "2330_2023_範例公司永續報告書.pdf",
        "scanned": out / "1101_2022_掃描版.pdf",
        "spread": out / "2023_2022_跨頁版.pdf",
        "ocr_layer": out / "9999_2021_舊掃描檔.pdf",
    }
    make_report(files["report"])
    make_scanned(files["scanned"])
    make_spread(files["spread"])
    make_ocr_layer(files["ocr_layer"])
    return files


if __name__ == "__main__":
    target = Path(sys.argv[1] if len(sys.argv) > 1 else "tests/fixtures")
    for k, v in make_all(target).items():
        print(k, v)
