import copy

import pymupdf
import pytest

from esg_extract import pipeline
from esg_extract.photo import photo_regions
from esg_extract.store import Workspace
from make_fixtures import make_photo_fixtures

TROPHY = ("卓越永續獎", "傑出企業", "永續金獎")


@pytest.fixture(scope="module")
def photo_ws(tmp_path_factory):
    from esg_extract.config import DEFAULTS
    cfg = copy.deepcopy(DEFAULTS)
    pdfs = make_photo_fixtures(tmp_path_factory.mktemp("photo_pdfs"))
    ws = Workspace(tmp_path_factory.mktemp("photo_work"))
    pipeline.scan(pdfs["photo_scan"].parent, ws, cfg)
    pipeline.ocr_local(ws, cfg)
    return ws, cfg


def _read(ws, rid, name):
    return (ws.output / "reports" / rid / name).read_text("utf-8")


def test_trophy_text_excluded_from_clean_but_kept_in_full(photo_ws):
    ws, cfg = photo_ws
    pipeline.build(ws, cfg)
    scan_clean = _read(ws, "8888_2023", "clean.txt")
    for t in TROPHY[:2]:
        assert t not in scan_clean
    for keep in ("永續治理專欄", "短段落", "本公司持續推動永續治理", "圖：本公司榮獲多項獎項"):
        assert keep in scan_clean
    assert "卓越永續獎" in _read(ws, "8888_2023", "full.txt")       # tag 模式：全文仍保留
    dig_clean = _read(ws, "7777_2023", "clean.txt")
    assert not any(t in dig_clean for t in TROPHY) and "圖：本公司榮獲多項獎項" in dig_clean
    qc = (ws.output / "qc_pages.csv").read_text("utf-8-sig").splitlines()
    col = qc[0].split(",").index("photo_text_lines")
    assert all(int(line.split(",")[col]) >= 2 for line in qc[1:])


def test_drop_and_keep_modes_via_recheck(photo_ws):
    ws, cfg = photo_ws
    drop = copy.deepcopy(cfg)
    drop["photo_text"]["mode"] = "drop"
    pipeline.recheck_ocr(ws, drop)
    pipeline.build(ws, drop)
    assert "卓越永續獎" not in _read(ws, "8888_2023", "full.txt")
    keep = copy.deepcopy(cfg)
    keep["photo_text"]["mode"] = "keep"
    r = pipeline.recheck_ocr(ws, keep)
    assert r["photo_lines"] == 0
    pipeline.build(ws, keep)
    assert "卓越永續獎" in _read(ws, "8888_2023", "clean.txt")
    pipeline.recheck_ocr(ws, cfg)                                      # 還原成預設（tag）


def test_no_photo_regions_on_text_only_pages(fixture_pdfs, cfg):
    for key in ("report", "scanned", "spread"):
        doc = pymupdf.open(fixture_pdfs[key])
        for page in doc:
            assert photo_regions(page, cfg) == [], (key, page.number)
