import os

import pytest
from claude_agent_sdk import AssistantMessage, RateLimitEvent, RateLimitInfo, ResultMessage

from conftest import OK_BLOCKS, FakeCall
from esg_extract import pipeline
from esg_extract.ocr.claude_sub import (
    NotLoggedIn, SubscriptionTranscriber, UsageLimitReached, bag_similarity, build_options, cross_check,
    estimate_tokens, fit_dims, interpret_messages, strip_api_keys, visual_tokens,
)
from esg_extract.store import Workspace


# ---------------------------------------------------------------- 純函式

def test_fit_dims_respects_token_and_edge_limits():
    w, h = fit_dims(595, 842)
    assert visual_tokens(w, h) <= 4784 and max(w, h) <= 2576 and w > 1500
    assert visual_tokens(*fit_dims(1190, 842)) <= 4784


def test_estimate_tokens(cfg):
    e = estimate_tokens(100, cfg)
    assert e["pages"] == 100 and 6000 < e["input_tokens_per_page"] + e["output_tokens_per_page"] < 8000
    cfg["claude"]["max_visual_tokens"] = 2500             # 縮小圖片可省用量
    assert estimate_tokens(100, cfg)["total_tokens"] < e["total_tokens"]


def test_cross_check_flags(cfg):
    same = "本公司致力於永續發展與溫室氣體減量"
    check, flags = cross_check(same, same, cfg)
    assert check["similarity"] == 1.0 and flags == []
    _, flags = cross_check("以下是轉錄內容：" + same * 3, same, cfg)
    assert "review_meta_text" in flags and "review_claude_longer" in flags
    _, flags = cross_check("这是简体中文的报告书内容" * 3, "這是繁體中文的報告書內容" * 3, cfg)
    assert "review_simplified" in flags
    assert bag_similarity("甲乙丙", "丙乙甲") == 1.0


def test_strip_api_keys(monkeypatch):
    monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-test")
    monkeypatch.setenv("ANTHROPIC_AUTH_TOKEN", "tok")
    assert sorted(strip_api_keys()) == ["ANTHROPIC_API_KEY", "ANTHROPIC_AUTH_TOKEN"]
    assert "ANTHROPIC_API_KEY" not in os.environ


def test_build_options_are_tool_less_and_structured(cfg):
    o = build_options("claude-sonnet-5-5", cfg)
    assert o.tools == [] and o.setting_sources == [] and o.model == "claude-sonnet-5-5"
    assert isinstance(o.system_prompt, str) and "逐字" in o.system_prompt
    assert o.output_format["type"] == "json_schema" and o.effort == "low"
    assert o.permission_mode == "dontAsk"


# ---------------------------------------------------------------- 解讀 SDK 訊息

def _result(**kw):
    base = dict(subtype="success", duration_ms=1, duration_api_ms=1, is_error=False, num_turns=1, session_id="s",
                usage={"input_tokens": 5000, "output_tokens": 900}, total_cost_usd=0.02,
                model_usage={"claude-sonnet-5-5": {}}, structured_output={"blocks": OK_BLOCKS})
    base.update(kw)
    return ResultMessage(**base)


def _limit(status="rejected", kind="five_hour", overage=None, resets=1_900_000_000):
    return RateLimitEvent(rate_limit_info=RateLimitInfo(status=status, resets_at=resets, rate_limit_type=kind,
                                                        overage_status=overage), uuid="u", session_id="s")


def test_interpret_success(cfg):
    r = interpret_messages([_result()], cfg)
    assert r["status"] == "ok" and r["blocks"][1]["type"] == "paragraph"
    assert r["served_model"] == "claude-sonnet-5-5" and r["usage"]["input_tokens"] == 5000


def test_interpret_failures(cfg):
    assert interpret_messages([_result(stop_reason="refusal", structured_output=None)], cfg)["status"] == "refused"
    assert interpret_messages([_result(is_error=True, subtype="error_max_structured_output_retries",
                                       structured_output=None)], cfg)["status"] == "parse_error"
    assert interpret_messages([_result(structured_output=None, result="不是 JSON")], cfg)["status"] == "parse_error"
    assert interpret_messages([], cfg)["status"] == "error"


def test_interpret_usage_limit(cfg):
    with pytest.raises(UsageLimitReached) as e:
        interpret_messages([_limit(), _result(is_error=True, api_error_status=429, structured_output=None)], cfg)
    assert e.value.resets_at == 1_900_000_000 and e.value.limit_type == "five_hour"
    with pytest.raises(UsageLimitReached):
        interpret_messages([AssistantMessage(content=[], model="m", error="rate_limit"),
                            _result(is_error=True, structured_output=None)], cfg)
    # 只是「快到上限」的警告：照常完成
    assert interpret_messages([_limit(status="allowed_warning"), _result()], cfg)["status"] == "ok"


def test_interpret_overage_stops(cfg):
    with pytest.raises(UsageLimitReached) as e:
        interpret_messages([_limit(status="rejected", overage="allowed"), _result()], cfg)
    assert e.value.overage


def test_interpret_auth_error(cfg):
    with pytest.raises(NotLoggedIn):
        interpret_messages([AssistantMessage(content=[], model="m", error="authentication_failed")], cfg)


# ---------------------------------------------------------------- 端到端（假呼叫）

@pytest.fixture()
def ws_ocr(tmp_path, fixture_pdfs, cfg):
    cfg["ocr"]["suspicious_mean_conf"] = 1.01         # 讓所有 OCR 頁都變成「可疑頁」
    ws = Workspace(tmp_path / "work")
    pipeline.scan(fixture_pdfs["report"].parent, ws, cfg)
    pipeline.ocr_local(ws, cfg)
    return ws, cfg


def test_run_stores_results_and_builds(ws_ocr, fake_call, monkeypatch):
    ws, cfg = ws_ocr
    monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-should-be-removed")
    tr = SubscriptionTranscriber(ws, cfg, call_fn=fake_call)
    assert len(tr.pending_pages()) == 2                # 掃描頁 + 舊掃描檔
    res = tr.run()
    assert res["results"] == {"ok": 2} and res["remaining_pages"] == 0 and res["stopped"] is None
    assert res["removed_env"] == ["ANTHROPIC_API_KEY"] and "ANTHROPIC_API_KEY" not in os.environ
    assert tr.status()["calls_today"] == 2
    pipeline.build(ws, cfg)
    qc = (ws.output / "qc_pages.csv").read_text("utf-8-sig")
    assert qc.count(",claude,") == 2
    clean = (ws.output / "reports" / "1101_2022" / "clean.txt").read_text("utf-8")
    assert "掃描頁內容" in clean and "範例公司 2023 永續報告書" not in clean   # Claude 標的頁首被排除
    assert "claude-sonnet-5-5" in (ws.output / "claude_usage.csv").read_text("utf-8-sig")


def test_usage_limit_stops_without_wait(ws_ocr):
    ws, cfg = ws_ocr
    call = FakeCall([None, UsageLimitReached(1_900_000_000, "five_hour")])
    call.script[0] = {"status": "ok", "blocks": OK_BLOCKS, "usage": {"input_tokens": 1, "output_tokens": 1}}
    tr = SubscriptionTranscriber(ws, cfg, call_fn=call)
    res = tr.run()
    assert res["processed_pages"] == 1 and "上限" in res["stopped"] and res["remaining_pages"] == 1
    assert tr.status()["last_limit"]["type"] == "five_hour"
    # 重置後再跑：只處理剩下的那一頁
    res2 = SubscriptionTranscriber(ws, cfg, call_fn=FakeCall()).run()
    assert res2["pending_pages"] == 1 and res2["results"] == {"ok": 1}


def test_usage_limit_waits_then_resumes(ws_ocr):
    ws, cfg = ws_ocr
    now = 1_800_000_000.0
    sleeps = []
    call = FakeCall([UsageLimitReached(now + 3600, "five_hour")])
    tr = SubscriptionTranscriber(ws, cfg, call_fn=call, sleep_fn=sleeps.append, now_fn=lambda: now)
    res = tr.run(wait=True)
    assert sleeps == [3660] and res["results"] == {"ok": 2} and res["stopped"] is None
    assert res["waited_hours"] == pytest.approx(1.02, abs=0.01)


def test_wait_gives_up_after_max_hours_and_on_overage(ws_ocr):
    ws, cfg = ws_ocr
    now = 1_800_000_000.0
    cfg["claude"]["max_wait_hours"] = 1
    tr = SubscriptionTranscriber(ws, cfg, call_fn=FakeCall([UsageLimitReached(now + 7 * 86400, "seven_day")]),
                                 sleep_fn=lambda s: None, now_fn=lambda: now)
    assert tr.run(wait=True)["stopped"]                 # 每週上限要等太久 → 停止
    sleeps = []
    tr = SubscriptionTranscriber(ws, cfg, call_fn=FakeCall([UsageLimitReached(None, "overage", overage=True)]),
                                 sleep_fn=sleeps.append, now_fn=lambda: now)
    assert tr.run(wait=True)["stopped"] and sleeps == []   # 額外用量（會計費）→ 不等待直接停


def test_refused_page_falls_back_to_rapidocr(ws_ocr):
    ws, cfg = ws_ocr
    tr = SubscriptionTranscriber(ws, cfg, call_fn=FakeCall([{"status": "refused"}, {"status": "refused"}]))
    assert tr.run()["results"] == {"refused": 2}
    assert tr.pending_pages() == []                    # 拒答不重試
    pipeline.build(ws, cfg)
    qc = (ws.output / "qc_pages.csv").read_text("utf-8-sig")
    assert qc.count(",rapidocr,") == 2 and "claude_refused" in qc


def test_errors_are_retried(ws_ocr):
    ws, cfg = ws_ocr
    tr = SubscriptionTranscriber(ws, cfg, call_fn=FakeCall([{"status": "error", "detail": "boom"}]))
    assert tr.run()["results"] == {"error": 1, "ok": 1}
    assert len(tr.pending_pages()) == 1                # 失敗的頁會重新列入待處理
