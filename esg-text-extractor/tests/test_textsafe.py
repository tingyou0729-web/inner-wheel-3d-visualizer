"""編碼問題的回歸測試：PDF 抽出的代理字元、使用者用 Excel／記事本存的 Big5、UTF-16、BOM 檔案。"""

import csv

import pytest

from esg_extract import pipeline
from esg_extract.config import load_config
from esg_extract.metadata import read_metadata_csv
from esg_extract.pdf_text import _line_from_raw
from esg_extract.store import Workspace
from esg_extract.textsafe import decode_bytes, safe_obj, safe_text


def test_safe_text_repairs_surrogates():
    assert safe_text("罕用字\ud840\udc0b") == "罕用字𠀋"              # 成對 → 組回 CJK 擴充 B 的字
    assert safe_text("永續\ud835報告") == "永續\ufffd報告"            # 落單 → 替代符號
    assert safe_text("a\x00b\x07c\n") == "abc\n"                     # 控制字元移除，換行保留
    assert safe_text("正常文字") == "正常文字"
    obj = safe_obj({"k\ud800": ["x\udfff", ("y",)], "n": 1})
    assert obj == {"k\ufffd": ["x\ufffd", ("y",)], "n": 1}
    for s in obj:
        s.encode("utf-8")


def test_pdf_line_with_surrogates_is_clean():
    raw = {"bbox": (0, 0, 50, 10), "dir": (1, 0), "spans": [{"size": 10, "chars": [
        {"c": c, "bbox": (i * 5, 0, i * 5 + 5, 10)} for i, c in enumerate("永續\ud835報告\ud840\udc0b")]}]}
    ln = _line_from_raw(raw)
    assert ln.text == "永續\ufffd報告𠀋"
    ln.text.encode("utf-8")


def test_store_accepts_surrogates(tmp_path):
    ws = Workspace(tmp_path / "w")
    ws.put_pages("d1", "text_layer", "v", [(1, {"metrics": {}, "width": 1, "height": 1,
                                                 "blocks": [{"text": "壞\ud835字"}]})])
    assert ws.get_page("d1", 1, "text_layer")["blocks"][0]["text"] == "壞\ufffd字"
    ws.upsert_doc("d1", path="C:/報告\udcff.pdf", filename="x\ud800.pdf", info={"title": "標題\ud835"})
    ws.log_error("d1", "p\ud800", "scan", "訊息\ud835")
    ws.set_kv("k", {"v": "\ud835"})
    assert ws.get_doc("d1")["filename"] == "x\ufffd.pdf"


def test_scan_continues_when_one_document_fails_to_store(tmp_path, fixture_pdfs, cfg, monkeypatch):
    ws = Workspace(tmp_path / "w")
    real = ws.put_pages
    target = fixture_pdfs["spread"].name

    def flaky(doc_id, stage, version, items):
        row = ws.conn().execute("SELECT 1 FROM docs WHERE doc_id=?", (doc_id,)).fetchone()
        if stage == "text_layer" and not row and flaky.calls == 0 and target:
            flaky.calls += 1
            raise UnicodeEncodeError("utf-8", "x", 0, 1, "surrogates not allowed")
        return real(doc_id, stage, version, items)
    flaky.calls = 0
    monkeypatch.setattr(ws, "put_pages", flaky)
    s = pipeline.scan(fixture_pdfs["report"].parent, ws, cfg)
    assert s["docs_ok"] == 3                                  # 一份失敗，其他三份照常完成
    assert any(e["stage"] == "scan-store" for e in ws.errors())
    monkeypatch.setattr(ws, "put_pages", real)
    s = pipeline.scan(fixture_pdfs["report"].parent, ws, cfg)  # 重跑會補上失敗的那份
    assert s["docs_ok"] == 4


@pytest.mark.parametrize("encoding", ["utf-8-sig", "utf-8", "cp950", "utf-16"])
def test_metadata_csv_any_encoding(tmp_path, encoding):
    p = tmp_path / "metadata.csv"
    rows = [["doc_id", "filename", "stock_code", "company", "report_year"],
            ["abc", "2023_2022_燁輝.pdf", "2023", "燁輝企業", "2022"]]
    delim = "\t" if encoding == "utf-16" else ","                # Excel「Unicode 文字」是 UTF-16＋Tab
    with open(p, "w", encoding=encoding, newline="") as f:
        csv.writer(f, delimiter=delim).writerows(rows)
    meta = read_metadata_csv(p)
    assert meta["abc"]["company"] == "燁輝企業" and meta["abc"]["stock_code"] == "2023"


@pytest.mark.parametrize("encoding", ["utf-8", "utf-8-sig", "cp950"])
def test_config_any_encoding(tmp_path, encoding):
    p = tmp_path / "config.toml"
    p.write_text('# 設定檔（記事本存檔）\n[claude]\nmodel = "claude-haiku-5-5"\n', encoding=encoding)
    assert load_config(p)["claude"]["model"] == "claude-haiku-5-5"


def test_config_syntax_error_is_readable(tmp_path):
    p = tmp_path / "config.toml"
    p.write_text("[claude\nmodel = 1\n", encoding="utf-8")
    with pytest.raises(ValueError, match="設定檔格式錯誤"):
        load_config(p)


def test_decode_bytes_detection():
    assert decode_bytes("繁體".encode("cp950"))[0] == "繁體"
    assert decode_bytes("繁體".encode("utf-16"))[0] == "繁體"
    assert decode_bytes(b"\xef\xbb\xbf" + "繁體".encode("utf-8")) == ("繁體", "utf-8-sig")


def test_pdf_with_broken_tounicode_end_to_end(tmp_path, cfg):
    """真實重現：字型對照表把「本」對到落單的代理字元。修正前 scan 會整批中斷。"""
    from make_fixtures import make_surrogate_pdf
    import pymupdf

    pdf_dir = tmp_path / "pdfs"
    pdf_dir.mkdir()
    pdf = pdf_dir / "5555_2023_壞字型.pdf"
    make_surrogate_pdf(pdf)
    raw = pymupdf.open(pdf)[0].get_text("rawdict")
    chars = [c["c"] for b in raw["blocks"] if b["type"] == 0 for ln in b["lines"] for sp in ln["spans"] for c in sp["chars"]]
    assert "\ud835" in chars                                   # 確認真的抽出了代理字元
    ws = Workspace(tmp_path / "w")
    s = pipeline.scan(pdf_dir, ws, cfg)
    assert s["docs_ok"] == 1 and not ws.errors()
    tl = ws.get_page(next(iter(ws.docs()))["doc_id"], 1, "text_layer")
    assert tl["metrics"]["n_bad"] == 6                          # 6 個「本」被算成亂碼字元
    assert "garbled_bad_chars" in tl["metrics"]["needs_ocr_reasons"]   # 亂碼比例超過門檻 → 改走 OCR
    pipeline.ocr_local(ws, cfg)
    pipeline.build(ws, cfg)
    clean = (ws.output / "reports" / "5555_2023" / "clean.txt").read_text("utf-8")
    assert "本公司致力於永續發展" in clean                        # OCR 讀回正確的「本」
