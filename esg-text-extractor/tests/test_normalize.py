from esg_extract.normalize import join_lines, normalize_text, simplified_ratio


def test_kangxi_radicals_become_unified_ideographs():
    assert normalize_text("⼈才⾦融⽀持") == "人才金融支持"


def test_radical_supplement_and_compat_ideographs():
    assert normalize_text("⻑期⻘年") == "長期青年"
    assert normalize_text("豈") == "豈"          # CJK 相容表意字


def test_fullwidth_alnum_to_halfwidth_but_keep_cjk_punct():
    assert normalize_text("２０２３年ＣＯ２排放，減少１２％。") == "2023年CO2排放，減少12%。"


def test_remove_spaces_between_cjk_only():
    assert normalize_text("永 續 報 告 書") == "永續報告書"
    assert normalize_text("依 ISO 14001 認證") == "依 ISO 14001 認證"


def test_co2_variants():
    assert normalize_text("排放 12 公噸C02e") == "排放 12 公噸CO2e"
    assert normalize_text("CO₂排放") == "CO2排放"
    assert normalize_text("AC02 型號") == "AC02 型號"


def test_chinese_zero():
    assert normalize_text("二○二三年") == "二〇二三年"
    assert normalize_text("第○章") == "第○章"


def test_ascii_comma_between_cjk_and_numbers_untouched():
    assert normalize_text("環境,社會;治理") == "環境，社會；治理"
    assert normalize_text("共 12,345 公噸") == "共 12,345 公噸"


def test_bad_chars_removed():
    assert normalize_text("永續報告�書​") == "永續報告書"


def test_idempotent():
    s = "⼈才 培 育，ＥＳＧ　報告C02"
    once = normalize_text(s)
    assert normalize_text(once) == once


def test_join_lines_rules():
    assert join_lines(["本公司致力於永續", "發展與減碳"]) == "本公司致力於永續發展與減碳"
    assert join_lines(["We are committed to", "sustainable growth"]) == "We are committed to sustainable growth"
    assert join_lines(["sustain-", "ability report"]) == "sustainability report"
    assert join_lines(["使用 ISO", "14064-1 標準"]) == "使用 ISO 14064-1 標準"
    assert join_lines(["重點項目：", "• 減碳", "• 節水"]) == "重點項目：\n• 減碳\n• 節水"
    assert join_lines(["說明如下", "1. 第一點", "2. 第二點"]) == "說明如下\n1. 第一點\n2. 第二點"


def test_simplified_ratio():
    assert simplified_ratio("这是简体中文的报告") > 0.3
    assert simplified_ratio("這是繁體中文的報告書，台灣游泳干擾") == 0.0
