from pathlib import Path

import pytest

from esg_extract import pipeline
from esg_extract.models import PageResult
from esg_extract.store import Workspace
from esg_extract.traditional import count_changes, to_traditional

ROOT = Path(__file__).resolve().parents[1]


@pytest.mark.parametrize("src, expected", [
    ("这里的发展与环境保护", "這裡的發展與環境保護"),
    ("本公司致力於永續发展，推動溫室氣体減量", "本公司致力於永續發展，推動溫室氣體減量"),
    ("员工训练总时数", "員工訓練總時數"),
    ("头发与发展", "頭髮與發展"),               # 一字多義靠詞組判斷
    ("台湾", "台灣"),                          # 「台」保留台灣慣用寫法
    ("这里面", "這裡面"),                        # 轉出的字套用台灣用字（裏 → 裡）
])
def test_simplified_forms_are_fixed(src, expected):
    assert to_traditional(src) == expected


def test_correct_traditional_is_untouched():
    trad = ("干擾、若干、干預、皇后、公里、面積、系統、制度、只有、準備、範圍、衝突、其餘、穀物、雲端、以後、"
            "這裡、台灣、空氣污染防制法、董事會、發布、分布、公布、氣候變遷、溫室氣體、供應鏈、利害關係人")
    assert to_traditional(trad) == trad


def test_readme_has_no_false_positives():
    # README 是一大段正確的繁體文字；除了刻意舉例簡體字形的那一行，轉換後不應有任何改變
    lines = [ln for ln in (ROOT / "README.md").read_text("utf-8").splitlines() if "簡體字形" not in ln]
    text = "\n".join(lines)
    assert count_changes(text, to_traditional(text)) == 0


def test_idempotent():
    s = "这里的发展与以后会继续"
    once = to_traditional(s)
    assert to_traditional(once) == once


def _simplified_ocr_page(ws, cfg, fixture_pdfs):
    """把掃描頁已存的 OCR 結果改成簡體字形，模擬 RapidOCR 的簡體輸出。"""
    pipeline.scan(fixture_pdfs["report"].parent, ws, cfg)
    pipeline.ocr_local(ws, cfg)
    doc = next(d for d in ws.docs() if d["filename"].startswith("1101_2022"))
    data = ws.get_page(doc["doc_id"], 1, "rapidocr")
    for b in data["blocks"]:
        for ln in b["lines"]:
            ln["text"] = ln["text"].replace("這", "这").replace("頁", "页").replace("識", "识").replace("為", "为")
    data["metrics"].update({"suspicious": True, "suspicious_reasons": ["simplified_chars"], "trad_fixes": 0})
    ws.put_pages(doc["doc_id"], "rapidocr", ws.page_versions(doc["doc_id"], "rapidocr")[1], [(1, data)])
    return doc


def test_recheck_fixes_stored_ocr_and_unflags(tmp_path, fixture_pdfs, cfg):
    ws = Workspace(tmp_path / "work")
    doc = _simplified_ocr_page(ws, cfg, fixture_pdfs)
    r = pipeline.recheck_ocr(ws, cfg)
    assert r["chars_fixed"] >= 3 and r["suspicious_after"] < r["suspicious_before"] + 1
    pr = PageResult.from_dict(ws.get_page(doc["doc_id"], 1, "rapidocr"))
    assert "页" not in pr.text() and "頁" in pr.text()
    assert not pr.metrics["suspicious"] and pr.metrics["trad_fixes"] >= 3


def test_build_converts_and_reports(tmp_path, fixture_pdfs, cfg):
    ws = Workspace(tmp_path / "work")
    _simplified_ocr_page(ws, cfg, fixture_pdfs)
    pipeline.build(ws, cfg)                            # 不先 recheck，build 時也會修正
    clean = (ws.output / "reports" / "1101_2022" / "clean.txt").read_text("utf-8")
    assert "本頁為影像" in clean and "页" not in clean
    qc = (ws.output / "qc_pages.csv").read_text("utf-8-sig").splitlines()
    header = qc[0].split(",")
    row = next(line.split(",") for line in qc[1:] if line.startswith("1101_2022"))
    assert int(row[header.index("trad_fixes")]) >= 3


def test_conversion_can_be_disabled(tmp_path, fixture_pdfs, cfg):
    cfg["traditional"]["enabled"] = False
    ws = Workspace(tmp_path / "work")
    _simplified_ocr_page(ws, cfg, fixture_pdfs)
    pipeline.build(ws, cfg)
    clean = (ws.output / "reports" / "1101_2022" / "clean.txt").read_text("utf-8")
    assert "页" in clean
