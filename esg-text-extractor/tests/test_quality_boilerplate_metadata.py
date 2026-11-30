from esg_extract.boilerplate import classify_page, mark_headers_footers
from esg_extract.metadata import combine_guesses, guess_from_content, guess_from_filename
from esg_extract.models import Block, Line, PageResult
from esg_extract.quality import assess_ocr, assess_text_layer, text_stats


def page_with(text, page_no=1, n_chars=None, **metrics):
    pr = PageResult(page_no=page_no, width=595, height=842, source="text_layer",
                    blocks=[Block(lines=[Line(text, (60, 300, 500, 320))], source="text_layer", text=text)])
    pr.metrics.update(text_stats(text))
    pr.metrics.update(metrics)
    return pr


# ---------------------------------------------------------------- quality

def test_good_text_layer_needs_no_ocr(cfg):
    pr = page_with("本公司致力於永續發展，推動溫室氣體減量與淨零排放。" * 3, image_coverage=0.1)
    assert assess_text_layer(pr, cfg, ink=None) == (False, [])


def test_scanned_page_needs_ocr(cfg):
    pr = page_with("", image_coverage=1.0)
    needs, reasons = assess_text_layer(pr, cfg, ink=0.004)
    assert needs and "no_text_layer" in reasons


def test_outlined_text_detected_by_ink(cfg):
    pr = page_with("", image_coverage=0.0)
    assert assess_text_layer(pr, cfg, ink=0.05)[0]
    assert not assess_text_layer(pr, cfg, ink=0.0005)[0]      # 空白頁


def test_garbled_text_layer(cfg):
    pr = page_with("永續" * 5)
    assert "garbled_bad_chars" in assess_text_layer(pr, cfg, ink=None)[1]
    pr = page_with("ÄÅÆÇÈÉÊËÌÍÎÏÐÑÒÓÔÕÖ" * 2)
    assert "garbled_weird_chars" in assess_text_layer(pr, cfg, ink=None)[1]
    pr = page_with('!"#$%&\'()*+,-./:;<=>?@[]^_{|}~' * 3)
    assert "garbled_ascii" in assess_text_layer(pr, cfg, ink=None)[1]


def test_ocr_suspicious_rules(cfg):
    ok = {"ocr_lines": 20, "ocr_chars": 500, "ocr_mean_conf": 0.98, "ocr_low_conf_lines": 0,
          "ocr_median_line_px": 40, "ocr_vertical_lines": 0, "ocr_simplified_ratio": 0.0}
    assert assess_ocr(ok, cfg) == (False, [])
    assert "low_mean_conf" in assess_ocr({**ok, "ocr_mean_conf": 0.8}, cfg)[1]
    assert "simplified_chars" in assess_ocr({**ok, "ocr_simplified_ratio": 0.1}, cfg)[1]
    assert "small_text" in assess_ocr({**ok, "ocr_median_line_px": 12}, cfg)[1]
    assert "vertical_text" in assess_ocr({**ok, "ocr_vertical_lines": 10}, cfg)[1]


# ---------------------------------------------------------------- boilerplate

def test_page_classification():
    gri = "GRI 內容索引\n" + "\n".join(f"GRI 2-{i} 組織詳細資訊 第{i}頁" for i in range(1, 15))
    assert classify_page(page_with(gri, page_no=90), 100) == "gri_index"
    gri_cont = "\n".join(f"305-{i} 溫室氣體 頁碼 {i}" for i in range(1, 8)) + "\n" + \
               "\n".join(f"403-{i} 職業安全 頁碼 {i}" for i in range(1, 8))
    assert classify_page(page_with(gri_cont, page_no=91), 100) == "gri_index"
    assurance = "獨立有限確信報告\n本會計師依確信準則公報第一號執行有限確信工作，ISAE 3000。"
    assert classify_page(page_with(assurance, page_no=97), 100) == "assurance"
    assert classify_page(page_with("目錄\n關於本報告書 3\n經營者的話 5", page_no=2), 100) == "toc"
    body = "本公司依循 GRI 305-1 揭露範疇一排放量，並參考 GRI 305-2 揭露範疇二。"
    assert classify_page(page_with(body, page_no=40), 100) == "body"


def test_headers_and_page_numbers_marked(cfg):
    pages = []
    for n in range(1, 6):
        pr = PageResult(page_no=n, width=595, height=842, source="text_layer", blocks=[
            Block(lines=[Line("範例公司 2023 永續報告書", (40, 20, 200, 30))], source="text_layer",
                  text="範例公司 2023 永續報告書"),
            Block(lines=[Line(f"內文第{n}頁", (60, 300, 500, 320))], source="text_layer", text=f"內文第{n}頁"),
            Block(lines=[Line(str(n + 10), (290, 815, 305, 825))], source="text_layer", text=str(n + 10)),
        ])
        pages.append(pr)
    mark_headers_footers(pages, cfg)
    assert [b.type for b in pages[2].blocks] == ["header_footer", "paragraph", "page_number"]


# ---------------------------------------------------------------- metadata

def test_filename_guesses(cfg):
    pats = cfg["metadata"]["filename_patterns"]
    assert guess_from_filename("2330_2023_台積電永續報告書.pdf", pats)["stock_code"] == "2330"
    g = guess_from_filename("2023_2022_燁輝.pdf", pats)          # 代號與年份撞號
    assert (g["stock_code"], g["report_year"]) == ("2023", "2022")
    g = guess_from_filename("1101_112_台泥.pdf", pats)
    assert g["report_year"] == "2023"
    g = guess_from_filename("台泥1101 112年度永續報告書.pdf", pats)
    assert (g["stock_code"], g["report_year"]) == ("1101", "2023")


def test_content_guesses():
    t = "本報告書揭露期間為2023年1月1日至2023年12月31日。台灣水泥股份有限公司（股票代號：1101）"
    g = guess_from_content(t)
    assert (g["report_year"], g["stock_code"], g["company"]) == ("2023", "1101", "台灣水泥股份有限公司")
    assert guess_from_content("報告期間：民國112年1月1日至112年12月31日")["report_year"] == "2023"
    assert guess_from_content("covering January 1, 2023 to December 31, 2023")["report_year"] == "2023"


def test_content_wins_over_filename_with_note():
    out = combine_guesses({"stock_code": "2330", "report_year": "2024"}, {"report_year": "2023"})
    assert out["report_year"] == "2023" and "不同" in out["guess_note"]
