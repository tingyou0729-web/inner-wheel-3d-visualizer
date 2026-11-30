import csv

import pytest
from rapidfuzz.distance import Levenshtein

from esg_extract import pipeline
from esg_extract.metadata import write_metadata_csv
from esg_extract.segment import merge_terms, segment_corpus, term_index
from esg_extract.store import Workspace
from make_fixtures import LEFT_1, LEFT_2, RIGHT_1, RIGHT_2, SCANNED


@pytest.fixture()
def built(tmp_path, fixture_pdfs, cfg):
    ws = Workspace(tmp_path / "work")
    pipeline.scan(fixture_pdfs["report"].parent, ws, cfg)
    pipeline.ocr_local(ws, cfg)
    pipeline.build(ws, cfg)
    return ws, cfg


def read(ws, *parts):
    return ws.output.joinpath(*parts).read_text("utf-8")


def test_text_layer_report(built):
    ws, _ = built
    clean = read(ws, "reports", "2330_2023", "clean.txt")
    # 閱讀順序：左欄 → 右欄 → 全寬段落
    pos = [clean.index(s[:12]) for s in (LEFT_1, LEFT_2, RIGHT_1, RIGHT_2)]
    assert pos == sorted(pos)
    assert clean.index(RIGHT_2[:12]) < clean.index("全寬段落")
    assert "人才培育與金融支持" in clean                      # 康熙部首已正規化
    assert clean.count("假粗體測試句子：這一行") == 2          # 兩頁各一次（重疊字已去除）
    assert "假假" not in clean
    assert "範例公司 2023 永續報告書" not in clean            # 頁首
    assert "GRI 2-1" not in clean and "目錄" not in clean    # 對照表、目錄頁
    full = read(ws, "reports", "2330_2023", "full.txt")
    assert "GRI 2-1" in full and "[p.4]" in full


def test_scanned_page_ocr(built):
    ws, _ = built
    text = read(ws, "reports", "1101_2022", "clean.txt").strip()
    assert Levenshtein.distance(text, SCANNED) / len(SCANNED) < 0.05


def test_spread_and_existing_ocr_layer(built):
    ws, _ = built
    spread = read(ws, "reports", "2023_2022", "clean.txt")
    assert spread.index("跨頁左半") < spread.index("跨頁右半")
    old = read(ws, "reports", "9999_2021", "clean.txt")
    assert "掃描頁內容" in old and "ÄÅÆ" not in old


def test_csv_outputs(built):
    ws, _ = built
    raw = (ws.output / "corpus_paragraphs.csv").read_bytes()
    assert raw.startswith(b"\xef\xbb\xbf")                    # utf-8-sig（Excel 不亂碼）
    with open(ws.output / "corpus_reports.csv", encoding="utf-8-sig") as f:
        reports = {r["report_id"]: r for r in csv.DictReader(f)}
    assert set(reports) == {"2330_2023", "1101_2022", "2023_2022", "9999_2021"}
    assert reports["1101_2022"]["share_ocr_pages"] == "1.0"
    assert reports["2330_2023"]["n_pages_text_layer"] == "4"
    with open(ws.output / "qc_pages.csv", encoding="utf-8-sig") as f:
        qc = list(csv.DictReader(f))
    sections = {(r["report_id"], r["page"]): r["section_type"] for r in qc}
    assert sections[("2330_2023", "1")] == "toc" and sections[("2330_2023", "4")] == "gri_index"
    assert (ws.output / "manifest.json").exists()


def test_resume_skips_done_work(built, fixture_pdfs):
    ws, cfg = built
    calls = []
    pipeline.scan(fixture_pdfs["report"].parent, ws, cfg, progress=lambda d, t, m: calls.append((d, t)))
    assert calls[0] == (0, 0)                                  # 沒有需要重新掃描的檔案
    calls.clear()
    pipeline.ocr_local(ws, cfg, progress=lambda d, t, m: calls.append((d, t)))
    assert calls[0] == (0, 0)


def test_confirmed_metadata_overrides_guess(built):
    ws, cfg = built
    rows = [dict(r) for r in csv.DictReader(open(ws.root / "metadata_draft.csv", encoding="utf-8-sig"))]
    for r in rows:
        if r["filename"].startswith("2023_2022"):
            r.update(company="燁輝", industry="鋼鐵工業", confirmed="yes")
    write_metadata_csv(ws.root / "metadata.csv", rows)
    pipeline.build(ws, cfg)
    with open(ws.output / "corpus_reports.csv", encoding="utf-8-sig") as f:
        rep = {r["report_id"]: r for r in csv.DictReader(f)}
    assert rep["2023_2022"]["company"] == "燁輝" and rep["2023_2022"]["industry"] == "鋼鐵工業"


def test_merge_terms():
    idx = term_index({"溫室氣體", "範疇三", "ISO 14001"})
    assert merge_terms(["減少", "溫室", "氣體", "排放"], idx) == ["減少", "溫室氣體", "排放"]
    assert merge_terms(["範疇", "三"], idx) == ["範疇三"]
    assert merge_terms(["通過", "ISO", "14001"], idx) == ["通過", "ISO 14001"]


def test_segment_with_fake_segmenter(built):
    ws, cfg = built

    class CharSegmenter:                                       # 假的斷詞器：逐字切
        model, device = "fake", -1

        def __call__(self, texts):
            return [list(t) for t in texts], None

    info = segment_corpus(ws, cfg, segmenter=CharSegmenter())
    assert info["reports"] == 4
    seg = read(ws, "reports", "2330_2023", "segmented.txt")
    assert "溫室氣體" in seg.split() and "永續發展" in seg.split()
    assert (ws.output / "corpus_tokens.jsonl").exists()
