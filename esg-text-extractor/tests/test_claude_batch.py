import re
from datetime import date
from types import SimpleNamespace

import pytest

from esg_extract import pipeline
from esg_extract.ocr.claude_batch import (
    ClaudeTranscriber, bag_similarity, cross_check, estimate_cost, fit_dims, parse_message,
    period_key, visual_tokens,
)
from esg_extract.store import Workspace


def test_fit_dims_respects_token_and_edge_limits():
    w, h = fit_dims(595, 842)
    assert visual_tokens(w, h) <= 4784 and max(w, h) <= 2576
    assert w > 1500                                  # A4 約 1620 x 2290
    w, h = fit_dims(1190, 842)
    assert visual_tokens(w, h) <= 4784


def test_estimate_cost_batch_is_half(cfg):
    b = estimate_cost(1000, "claude-sonnet-5-5", cfg, batch=True)
    s = estimate_cost(1000, "claude-sonnet-5-5", cfg, batch=False)
    assert b["usd"] == pytest.approx(s["usd"] / 2, rel=1e-3)
    assert 10 < b["usd"] < 25                         # 約 US$13–18／千頁
    assert estimate_cost(1000, "claude-haiku-5-5", cfg)["usd"] < 2


def test_period_key_with_billing_day():
    assert period_key(date(2026, 11, 30)) == "2026-11"
    assert period_key(date(2026, 11, 3), start_day=15) == "2026-10(+15)"
    assert period_key(date(2026, 1, 3), start_day=15) == "2025-12(+15)"


def _msg(text, stop="end_turn"):
    return SimpleNamespace(stop_reason=stop, model="claude-sonnet-5-5",
                           content=[SimpleNamespace(type="text", text=text)],
                           usage=SimpleNamespace(input_tokens=10, output_tokens=5, cache_creation_input_tokens=0,
                                                 cache_read_input_tokens=0))


def test_parse_message_variants():
    assert parse_message(_msg('{"blocks":[{"type":"paragraph","text":"永續"}]}'))["status"] == "ok"
    assert parse_message(_msg('{"blocks":[', stop="max_tokens"))["status"] == "truncated"
    assert parse_message(_msg("not json"))["status"] == "parse_error"
    r = parse_message(SimpleNamespace(stop_reason="refusal", stop_details=SimpleNamespace(category="cyber"),
                                      content=[], usage=None, model="m"))
    assert r["status"] == "refused"


def test_cross_check_flags(cfg):
    same = "本公司致力於永續發展與溫室氣體減量"
    check, flags = cross_check(same, same, cfg)
    assert check["similarity"] == 1.0 and flags == []
    _, flags = cross_check("以下是轉錄內容：" + same * 3, same, cfg)
    assert "review_meta_text" in flags and "review_claude_longer" in flags
    _, flags = cross_check("这是简体中文的报告书内容" * 3, "這是繁體中文的報告書內容" * 3, cfg)
    assert "review_simplified" in flags
    assert bag_similarity("甲乙丙", "丙乙甲") == 1.0


# ---------------------------------------------------------------- 端到端（假的 client）

@pytest.fixture()
def ws_ocr(tmp_path, fixture_pdfs, cfg):
    cfg["ocr"]["suspicious_mean_conf"] = 1.01         # 讓所有 OCR 頁都變成「可疑頁」
    ws = Workspace(tmp_path / "work")
    pipeline.scan(fixture_pdfs["report"].parent, ws, cfg)
    pipeline.ocr_local(ws, cfg)
    return ws, cfg


def test_batch_submit_collect_build(ws_ocr, fake_client):
    ws, cfg = ws_ocr
    tr = ClaudeTranscriber(ws, cfg, client=fake_client)
    pend = tr.pending_pages()
    assert len(pend) == 2                              # 掃描頁 + 舊掃描檔
    dry = tr.submit(dry_run=True)
    assert dry["selected_pages"] == 2 and dry["batches"] == []
    res = tr.submit()
    assert res["selected_pages"] == 2 and len(res["batches"]) == 1
    sent = fake_client.messages.batches.created[res["batches"][0]["batch_id"]]
    assert all(re.fullmatch(r"[0-9a-f]{16}-p\d{4}-[aLR]", r["custom_id"]) for r in sent)
    assert tr.reserved() > 0 and tr.pending_pages() == []    # 送出後不會重複送
    out = tr.collect()
    assert out["results"] == {"ok": 2} and out["spent_usd"] > 0
    assert tr.reserved() == 0 and tr.spent() == pytest.approx(out["spent_usd"])
    pipeline.build(ws, cfg)
    qc = (ws.output / "qc_pages.csv").read_text("utf-8-sig")
    assert qc.count(",claude,") == 2
    clean = (ws.output / "reports" / "1101_2022" / "clean.txt").read_text("utf-8")
    assert "掃描頁內容" in clean and "範例公司 2023 永續報告書" not in clean   # Claude 標的頁首被排除


def test_budget_limits_submission(ws_ocr, fake_client):
    ws, cfg = ws_ocr
    cfg["claude"]["monthly_budget_usd"] = 0.0001
    tr = ClaudeTranscriber(ws, cfg, client=fake_client)
    res = tr.submit()
    assert res["selected_pages"] == 0 and "預算不足" in res["note"]
    assert fake_client.messages.batches.created == {}


def test_errored_results_are_retried(ws_ocr):
    from conftest import FakeClient
    ws, cfg = ws_ocr
    tr = ClaudeTranscriber(ws, cfg, client=None)
    first = tr.pending_pages()[0]
    fail_id = ClaudeTranscriber.custom_id(first[0]["doc_id"], first[1], "a")
    client = FakeClient(fail_ids=[fail_id])
    tr = ClaudeTranscriber(ws, cfg, client=client)
    tr.submit()
    out = tr.collect()
    assert out["results"] == {"ok": 1, "error": 1}
    again = tr.pending_pages()
    assert [(d["doc_id"], p) for d, p, _ in again] == [(first[0]["doc_id"], first[1])]


def test_sync_mode(ws_ocr, fake_client):
    ws, cfg = ws_ocr
    tr = ClaudeTranscriber(ws, cfg, client=fake_client)
    res = tr.submit(sync=True, max_pages=1)
    assert res["mode"] == "sync" and res["spent_usd"] > 0
    assert len(fake_client.messages.calls) == 1
