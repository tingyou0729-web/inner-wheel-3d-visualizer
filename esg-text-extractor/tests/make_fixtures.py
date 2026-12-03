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


# ---------------------------------------------------------------- 照片裡的文字（獎盃）測試頁

TROPHY_TEXTS = ("卓越永續獎", "傑出企業")
PHOTO_BODY = "本公司持續推動永續治理，並於年度內完成溫室氣體盤查與第三方查證。我們將持續強化供應鏈管理與人才培育，落實淨零轉型目標。"


def _realistic_photo(w, h, text, seed):
    """有紋理、物件與金屬反光的合成照片，下方獎盃底座上有文字。"""
    import io as _io
    import numpy as np
    from PIL import Image, ImageDraw, ImageFilter, ImageFont

    r = np.random.default_rng(seed)
    yy, xx = np.mgrid[0:h, 0:w]
    img = np.zeros((h, w, 3), np.float32)
    for k in range(6):
        f = 6 + 30 * r.random()
        ph = r.random(3) * 6
        img += (40 / (k + 1)) * np.stack([np.sin(xx / f + ph[0]) * np.cos(yy / (f * 1.3) + ph[1]),
                                         np.sin((xx + yy) / (f * 0.7) + ph[2]), np.cos(xx / (f * 1.7))], -1)
    img += np.array([110, 95, 80]) + r.normal(0, 12, img.shape)
    pil = Image.fromarray(np.clip(img, 0, 255).astype(np.uint8)).filter(ImageFilter.GaussianBlur(1.2))
    d = ImageDraw.Draw(pil)
    for _ in range(25):
        x, y, s = r.integers(0, w), r.integers(0, h), r.integers(10, 60)
        d.ellipse([x, y, x + s, y + s], fill=tuple(int(v) for v in r.integers(30, 230, 3)))
    shade = (np.sin(xx / 9.0) * 40 + 180)[..., None] * np.array([1.0, 0.82, 0.3])
    mask = Image.new("L", (w, h), 0)
    md = ImageDraw.Draw(mask)
    md.ellipse([w * 0.3, h * 0.15, w * 0.7, h * 0.55], fill=255)
    md.rectangle([w * 0.42, h * 0.55, w * 0.58, h * 0.75], fill=255)
    m = np.asarray(mask, np.float32)[..., None] / 255
    arr = np.asarray(pil, np.float32) * (1 - m) + np.clip(shade + r.normal(0, 10, shade.shape), 0, 255) * m
    pil = Image.fromarray(arr.astype(np.uint8))
    d = ImageDraw.Draw(pil)
    d.rectangle([w * 0.25, h * 0.75, w * 0.75, h * 0.9], fill=(55, 38, 22))
    d.text((w * 0.28, h * 0.78), text, fill=(235, 215, 140), font=ImageFont.truetype(font_path(), int(h * 0.06)))
    buf = _io.BytesIO()
    pil.save(buf, "JPEG", quality=80)
    return buf.getvalue()


def make_photo_scan(path: Path) -> None:
    """整頁掃描影像：內文、綠色橫幅標題、短段落、兩張獎盃照片、圖說。"""
    import io as _io
    from PIL import Image, ImageDraw, ImageFont

    W, H = 1654, 2339                                    # A4 @ 200 dpi
    img = Image.new("RGB", (W, H), "white")
    d = ImageDraw.Draw(img)
    f = ImageFont.truetype(font_path(), 34)
    y, line = 150, ""
    for ch in PHOTO_BODY * 2:
        line += ch
        if d.textlength(line, font=f) > 700:
            d.text((150, y), line, fill="black", font=f)
            y, line = y + 52, ""
    d.text((150, y), line, fill="black", font=f)
    banner = Image.new("RGB", (900, 90), (30, 110, 90))
    ImageDraw.Draw(banner).text((20, 18), "永續治理專欄", fill="white", font=ImageFont.truetype(font_path(), 45))
    img.paste(banner, (150, 650))
    d.text((950, 160), "短段落：", fill="black", font=f)
    d.text((950, 212), "本年度榮獲兩項獎項。", fill="black", font=f)
    img.paste(Image.open(_io.BytesIO(_realistic_photo(700, 600, "卓越永續獎 2023", 1))), (150, 900))
    img.paste(Image.open(_io.BytesIO(_realistic_photo(600, 600, "第十屆傑出企業", 2))), (900, 900))
    d.text((150, 1560), "圖：本公司榮獲多項獎項肯定，持續精進永續績效。", fill="black",
           font=ImageFont.truetype(font_path(), 30))
    buf = _io.BytesIO()
    img.save(buf, "JPEG", quality=85)
    doc = pymupdf.open()
    page = doc.new_page(width=A4[0], height=A4[1])
    page.insert_image(page.rect, stream=buf.getvalue())
    doc.save(path)


def make_photo_digital(path: Path) -> None:
    """數位排版的獎項頁：照片是獨立嵌入的圖片，文字層只有一行圖說（會被判為圖片頁而 OCR）。"""
    doc = pymupdf.open()
    page = _page(doc)
    for i, (rect, t) in enumerate([((40, 80, 300, 400), "卓越永續獎 2023"), ((310, 80, 560, 400), "第十屆傑出企業"),
                                   ((40, 420, 560, 780), "永續金獎")]):
        page.insert_image(pymupdf.Rect(*rect), stream=_realistic_photo(800, 900, t, i + 5))
    _box(page, (40, 790, 560, 830), "圖：本公司榮獲多項獎項", size=11)
    doc.save(path)


def make_photo_fixtures(out: Path) -> dict[str, Path]:
    out.mkdir(parents=True, exist_ok=True)
    files = {"photo_scan": out / "8888_2023_獎項掃描頁.pdf", "photo_digital": out / "7777_2023_獎項數位頁.pdf"}
    make_photo_scan(files["photo_scan"])
    make_photo_digital(files["photo_digital"])
    return files


# ---------------------------------------------------------------- 字型對照表壞掉的 PDF（會抽出落單的代理字元）

def make_surrogate_pdf(path: Path) -> None:
    """把「本」字的 ToUnicode 對照改成落單的代理字元 U+D835，重現 UnicodeEncodeError: surrogates not allowed。"""
    src = pymupdf.open()
    p = _page(src)
    _box(p, (50, 50, 545, 300), "本公司致力於永續發展與溫室氣體減量。" * 6, size=12)
    doc = pymupdf.open("pdf", src.tobytes())
    gid = next(g for span in doc[0].get_texttrace() for (uc, g, *_r) in span["chars"] if chr(uc) == "本")
    for xref in range(1, doc.xref_length()):
        try:
            st = doc.xref_stream(xref)
        except Exception:
            continue
        if st and b"begincmap" in st:
            s = st.decode("latin-1").replace("endcmap", f"1 beginbfchar\n<{gid:04X}> <D835>\nendbfchar\nendcmap")
            doc.update_stream(xref, s.encode("latin-1"))
    doc.save(path)
