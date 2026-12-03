"""Claude 轉錄引擎（訂閱模式）：用你自己的 Claude Pro／Max 帳號登入，透過 Claude Agent SDK
（內建 Claude Code）轉錄可疑頁，扣的是訂閱用量，不用 API 金鑰。

- 每頁一次獨立呼叫（不累積對話），關閉所有工具、以自訂系統提示取代 Claude Code 預設提示，節省用量。
- 用量和你平常使用 Claude／Claude Code 共用，有 5 小時與每週上限。撞到上限時：
  預設停下並顯示重置時間；加上 --wait 則等到重置後自動接續。
- 為避免改用 API 金鑰計費，執行前會把 ANTHROPIC_API_KEY／ANTHROPIC_AUTH_TOKEN 從環境變數移除。
- 只供使用者本人以自己的帳號使用。
"""

from __future__ import annotations

import asyncio
import base64
import json
import math
import os
import random
import shutil
import subprocess
import tempfile
import time
from collections import Counter
from datetime import datetime
from importlib import resources
from pathlib import Path
from typing import Any, Callable

from ..models import Block, Line, PageResult
from ..normalize import is_cjk, simplified_ratio
from ..store import Workspace
from ..traditional import applies_to, count_changes, to_traditional

STAGE_TL, STAGE_OCR, STAGE_CLAUDE = "text_layer", "rapidocr", "claude"
RETRYABLE = {"error", "parse_error", "partial", "truncated"}
MAX_RETRIES = 2
BLOCK_TYPES = ["heading", "paragraph", "list", "table", "figure_text", "header_footer", "other"]
API_KEY_VARS = ("ANTHROPIC_API_KEY", "ANTHROPIC_AUTH_TOKEN")

TRANSCRIBE_SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {
        "blocks": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {
                    "type": {"type": "string", "enum": BLOCK_TYPES},
                    "text": {"type": "string"},
                },
                "required": ["type", "text"],
                "additionalProperties": False,
            },
        }
    },
    "required": ["blocks"],
    "additionalProperties": False,
}

Progress = Callable[[int, int, str], None]
CallFn = Callable[[str, bytes, str, dict], dict]


def _noop(done: int, total: int, msg: str) -> None:  # pragma: no cover
    pass


class UsageLimitReached(Exception):
    """訂閱用量已達上限（5 小時或每週），或即將改用付費的額外用量。"""

    def __init__(self, resets_at: float | None = None, limit_type: str | None = None, overage: bool = False):
        self.resets_at, self.limit_type, self.overage = resets_at, limit_type, overage
        when = datetime.fromtimestamp(resets_at).strftime("%m/%d %H:%M") if resets_at else "未知"
        kind = "額外用量（會另外計費）" if overage else (limit_type or "用量")
        super().__init__(f"Claude 訂閱{kind}已達上限，重置時間：{when}")


class NotLoggedIn(RuntimeError):
    pass


# ====================================================================== 影像與估算

def load_prompt(version: str) -> str:
    return resources.files("esg_extract.prompts").joinpath(f"{version}.txt").read_text("utf-8")


def visual_tokens(w_px: int, h_px: int) -> int:
    return math.ceil(w_px / 28) * math.ceil(h_px / 28)


def fit_dims(w_pt: float, h_pt: float, max_tokens: int = 4784, max_long: int = 2576) -> tuple[int, int]:
    """在不超過 visual token 與長邊上限下，盡量大的像素尺寸（保持比例）。"""
    s = max_long / max(w_pt, h_pt)
    while s > 0.05:
        w, h = max(1, int(w_pt * s)), max(1, int(h_pt * s))
        if visual_tokens(w, h) <= max_tokens:
            return w, h
        s *= 0.98
    return max(1, int(w_pt * s)), max(1, int(h_pt * s))


def tiles_for(width: float, height: float, cfg: dict[str, Any]) -> list[tuple[str, tuple[float, float, float, float]]]:
    """回傳 [(tile_id, clip)]。跨頁且設定 split_spreads 時切成左右兩半。"""
    if cfg["claude"].get("split_spreads", True) and height > 0 and width / height > cfg["scan"]["spread_aspect_ratio"]:
        return [("L", (0, 0, width / 2, height)), ("R", (width / 2, 0, width, height))]
    return [("a", (0, 0, width, height))]


def estimate_tokens(n_pages: int, cfg: dict[str, Any], width: float = 595.0, height: float = 842.0) -> dict[str, Any]:
    """估計送出這些頁面大約會用掉多少 tokens（訂閱用量以此類推，官方未公布換算）。"""
    c = cfg["claude"]
    w, h = fit_dims(width, height, c["max_visual_tokens"], c["max_long_edge"])
    tin = visual_tokens(w, h) + int(c["est_prompt_tokens"])
    tout = int(c["est_output_tokens"])
    return {"pages": n_pages, "input_tokens_per_page": tin, "output_tokens_per_page": tout,
            "total_tokens": n_pages * (tin + tout)}


# ====================================================================== 登入與環境

def strip_api_keys() -> list[str]:
    """移除 API 金鑰環境變數，確保 Claude Code 使用訂閱登入而不是 API 計費。"""
    removed = [k for k in API_KEY_VARS if os.environ.pop(k, None) is not None]
    return removed


def cli_path(cfg: dict[str, Any]) -> str | None:
    """Claude Code 執行檔：config 指定 > claude-agent-sdk 內建 > PATH 上的 claude。"""
    custom = (cfg["claude"].get("cli_path") or "").strip()
    if custom:
        return custom
    try:
        import claude_agent_sdk
        name = "claude.exe" if os.name == "nt" else "claude"
        bundled = Path(claude_agent_sdk.__file__).parent / "_bundled" / name
        if bundled.is_file():
            return str(bundled)
    except ImportError:
        pass
    return shutil.which("claude")


def auth_status(cfg: dict[str, Any]) -> dict[str, Any]:
    """查詢登入狀態（不消耗用量）。只回傳登入與方式，不回傳帳號資訊。"""
    exe = cli_path(cfg)
    if not exe:
        return {"loggedIn": False, "error": "找不到 Claude Code 執行檔（請安裝 claude-agent-sdk）"}
    env = {k: v for k, v in os.environ.items() if k not in API_KEY_VARS}
    try:
        out = subprocess.run([exe, "auth", "status"], capture_output=True, timeout=60, env=env,
                             encoding="utf-8", errors="replace")
        data = json.loads(out.stdout or "{}")
    except (OSError, subprocess.SubprocessError, json.JSONDecodeError) as e:
        return {"loggedIn": False, "error": f"{type(e).__name__}: {e}"}
    method = data.get("authMethod")
    return {"loggedIn": bool(data.get("loggedIn")), "authMethod": method,
            "subscription": method in ("claude.ai", "oauth_token", "claudeai"),
            "apiProvider": data.get("apiProvider")}


def login(cfg: dict[str, Any]) -> int:
    """互動式登入（會開瀏覽器）。使用 Claude 訂閱，不是 Console API。"""
    exe = cli_path(cfg)
    if not exe:
        raise NotLoggedIn("找不到 Claude Code 執行檔，請先 pip install claude-agent-sdk")
    env = {k: v for k, v in os.environ.items() if k not in API_KEY_VARS}
    return subprocess.call([exe, "auth", "login", "--claudeai"], env=env)


# ====================================================================== 單次呼叫

def build_options(model: str, cfg: dict[str, Any], cwd: str | None = None):
    from claude_agent_sdk import ClaudeAgentOptions

    c = cfg["claude"]
    kwargs: dict[str, Any] = dict(
        system_prompt=load_prompt(c["prompt_version"]),   # 取代 Claude Code 預設提示，省用量
        model=model,
        tools=[],                                          # 關閉所有內建工具
        max_turns=int(c.get("max_turns", 3)),              # 結構化輸出驗證失敗時可重試
        permission_mode="dontAsk",
        setting_sources=[],                                # 不讀使用者／專案設定與 CLAUDE.md
        output_format={"type": "json_schema", "schema": TRANSCRIBE_SCHEMA},
        cwd=cwd,
    )
    if c.get("effort"):
        kwargs["effort"] = c["effort"]
    exe = (c.get("cli_path") or "").strip()
    if exe:
        kwargs["cli_path"] = exe
    return ClaudeAgentOptions(**kwargs)


def _image_message(jpeg: bytes, hint: str):
    async def gen():
        yield {
            "type": "user",
            "message": {
                "role": "user",
                "content": [
                    {"type": "image", "source": {"type": "base64", "media_type": "image/jpeg",
                                                 "data": base64.standard_b64encode(jpeg).decode("ascii")}},
                    {"type": "text", "text": f"請轉錄這張圖片中的所有文字。{hint}".strip()},
                ],
            },
            "parent_tool_use_id": None,
        }
    return gen()


def interpret_messages(messages: list[Any], cfg: dict[str, Any]) -> dict[str, Any]:
    """把 SDK 回傳的訊息轉成 tile 結果；用量達上限時丟出 UsageLimitReached。"""
    from claude_agent_sdk import AssistantMessage, RateLimitEvent, ResultMessage

    result = None
    limit = None
    overage = None
    served = None
    for m in messages:
        if isinstance(m, RateLimitEvent):
            info = m.rate_limit_info
            if info.rate_limit_type == "overage" or (
                    info.status == "rejected" and info.overage_status in ("allowed", "allowed_warning")):
                overage = info
            elif info.status == "rejected":
                limit = info
        elif isinstance(m, AssistantMessage):
            served = m.model or served
            if m.error == "rate_limit" and limit is None:
                limit = "rate_limit"
            elif m.error in ("authentication_failed", "billing_error"):
                raise NotLoggedIn(f"Claude 登入或帳戶問題：{m.error}")
        elif isinstance(m, ResultMessage):
            result = m
    if overage is not None and cfg["claude"].get("stop_on_overage", True):
        raise UsageLimitReached(getattr(overage, "overage_resets_at", None) or getattr(overage, "resets_at", None),
                                "overage", overage=True)
    failed = result is None or result.is_error
    if failed and (limit is not None or (result is not None and result.api_error_status == 429)):
        info = limit if not isinstance(limit, str) else None
        raise UsageLimitReached(getattr(info, "resets_at", None), getattr(info, "rate_limit_type", None))
    if result is None:
        return {"status": "error", "detail": "沒有收到結果"}
    usage_raw = result.usage or {}
    usage = {k: int(usage_raw.get(k, 0) or 0) for k in
             ("input_tokens", "output_tokens", "cache_creation_input_tokens", "cache_read_input_tokens")}
    if result.model_usage:
        served = next(iter(result.model_usage.keys()), served)
    out: dict[str, Any] = {"usage": usage, "served_model": served, "stop_reason": result.stop_reason,
                           "api_equivalent_usd": result.total_cost_usd}
    if result.stop_reason == "refusal":
        out.update(status="refused")
        return out
    if result.is_error:
        if result.subtype == "error_max_structured_output_retries":
            out.update(status="parse_error")
        elif result.stop_reason == "max_tokens":
            out.update(status="truncated")
        else:
            out.update(status="error", detail="; ".join(result.errors or [])[:500] or result.subtype)
        return out
    data = result.structured_output
    if data is None and result.result:
        try:
            data = json.loads(result.result)
        except json.JSONDecodeError:
            data = None
    if not isinstance(data, dict):
        out.update(status="parse_error", raw=(result.result or "")[:2000])
        return out
    blocks = [{"type": b.get("type") if b.get("type") in BLOCK_TYPES else "other", "text": str(b.get("text", ""))}
              for b in data.get("blocks", []) if isinstance(b, dict)]
    out.update(status="ok", blocks=blocks)
    return out


async def _call_async(model: str, jpeg: bytes, hint: str, cfg: dict[str, Any]) -> dict[str, Any]:
    from claude_agent_sdk import CLINotFoundError, ProcessError, query

    messages: list[Any] = []
    with tempfile.TemporaryDirectory(prefix="esg_claude_") as cwd:   # 空資料夾，避免讀到任何專案檔案
        try:
            async for m in query(prompt=_image_message(jpeg, hint), options=build_options(model, cfg, cwd)):
                messages.append(m)
        except CLINotFoundError as e:
            raise NotLoggedIn(f"找不到 Claude Code 執行檔：{e}") from e
        except ProcessError as e:
            # 錯誤結果會先回傳 ResultMessage 再丟例外；有結果就照結果判斷
            if not messages:
                text = f"{e} {getattr(e, 'stderr', '') or ''}".lower()
                if "login" in text or "auth" in text or "401" in text:
                    raise NotLoggedIn("尚未登入 Claude，請執行：python -m esg_extract claude-login") from e
                raise
    return interpret_messages(messages, cfg)


def call_subscription(model: str, jpeg: bytes, hint: str, cfg: dict[str, Any]) -> dict[str, Any]:
    return asyncio.run(_call_async(model, jpeg, hint, cfg))


# ====================================================================== 交叉比對

_META_PREFIXES = ("以下是", "這是", "此頁", "圖片中的文字", "Here is", "Here's", "The image", "This page")


def _content_chars(text: str) -> list[str]:
    return [c for c in text if is_cjk(c) or (c.isascii() and c.isalnum())]


def bag_similarity(a: str, b: str) -> float:
    """與順序無關的字元重疊率：兩邊共同字元數 / 較長一方的字元數。"""
    ca, cb = Counter(_content_chars(a)), Counter(_content_chars(b))
    la, lb = sum(ca.values()), sum(cb.values())
    if max(la, lb) == 0:
        return 1.0
    return sum((ca & cb).values()) / max(la, lb)


def cross_check(claude_text: str, rapid_text: str | None, cfg: dict[str, Any]) -> tuple[dict[str, Any], list[str]]:
    c = cfg["claude"]
    flags: list[str] = []
    check: dict[str, Any] = {}
    if claude_text.lstrip().startswith(_META_PREFIXES):
        flags.append("review_meta_text")
    sr = simplified_ratio(claude_text)
    check["claude_simplified_ratio"] = round(sr, 4)
    if sr > cfg["ocr"]["suspicious_simplified_ratio"]:
        flags.append("review_simplified")
    if rapid_text is not None:
        la, lb = len(_content_chars(claude_text)), len(_content_chars(rapid_text))
        sim = bag_similarity(claude_text, rapid_text)
        check["similarity"] = round(sim, 4)
        check["len_ratio"] = round(la / lb, 3) if lb else None
        if lb >= 20 or la >= 20:
            if sim < c["review_min_similarity"]:
                flags.append("review_low_similarity")
            if lb and la / lb > c["review_max_len_ratio"]:
                flags.append("review_claude_longer")
            if lb and la / lb < c["review_min_len_ratio"]:
                flags.append("review_claude_shorter")
    return check, flags


# ====================================================================== 主類別

class SubscriptionTranscriber:
    def __init__(self, ws: Workspace, cfg: dict[str, Any], call_fn: CallFn | None = None,
                 sleep_fn: Callable[[float], None] = time.sleep, now_fn: Callable[[], float] = time.time):
        self.ws, self.cfg = ws, cfg
        self.call_fn = call_fn or call_subscription
        self.sleep_fn, self.now_fn = sleep_fn, now_fn

    # ---------------------------------------------------------------- 待處理頁
    def pending_pages(self, *, include_all_ocr: bool = False) -> list[tuple[Any, int, dict]]:
        """可疑頁（或 include_all_ocr 時所有 OCR 頁）中，還沒有成功 Claude 結果的頁。"""
        from ..pipeline import page_states

        docs = {d["doc_id"]: d for d in self.ws.docs("scanned")}
        out = []
        for (doc_id, pno), s in sorted(page_states(self.ws).items()):
            if doc_id not in docs or not s.get("ocr_done") or not s.get("needs_ocr"):
                continue
            if not (include_all_ocr or s.get("suspicious")):
                continue
            cs = s.get("claude_status")
            if cs and (cs not in RETRYABLE or s.get("claude_attempts", 0) > MAX_RETRIES):
                continue
            out.append((docs[doc_id], pno, {"page_no": pno, "width": s.get("width") or 595.0,
                                            "height": s.get("height") or 842.0}))
        return out

    # ---------------------------------------------------------------- 渲染
    def _render_tiles(self, doc, page_no: int) -> list[tuple[str, tuple, bytes]]:
        import pymupdf
        from ..pdf_text import render_jpeg

        page = doc[page_no - 1]
        out = []
        c = self.cfg["claude"]
        for tile, clip in tiles_for(page.rect.width, page.rect.height, self.cfg):
            rect = pymupdf.Rect(*clip) + (page.rect.x0, page.rect.y0, page.rect.x0, page.rect.y0)
            w, h = fit_dims(rect.width, rect.height, c["max_visual_tokens"], c["max_long_edge"])
            jpeg = render_jpeg(page, width_px=w, height_px=h, clip=rect, quality=int(c["jpeg_quality"]))
            out.append((tile, clip, jpeg))
        return out

    @staticmethod
    def custom_id(doc_id: str, page_no: int, tile: str) -> str:
        return f"{doc_id}-p{page_no:04d}-{tile}"

    # ---------------------------------------------------------------- 用量紀錄
    def _record_usage(self, source: str, ref: str, model: str, res: dict[str, Any]) -> None:
        u = res.get("usage") or {}
        with self.ws.connect() as c:
            c.execute("INSERT INTO usage_log(ts, day, source, ref, model, input_tokens, output_tokens, "
                      "api_equivalent_usd) "
                      "VALUES(?,?,?,?,?,?,?,?)",
                      (self.now_fn(), datetime.fromtimestamp(self.now_fn()).strftime("%Y-%m-%d"), source, ref,
                       res.get("served_model") or model,
                       u.get("input_tokens", 0) + u.get("cache_creation_input_tokens", 0)
                       + u.get("cache_read_input_tokens", 0), u.get("output_tokens", 0),
                       float(res.get("api_equivalent_usd") or 0.0)))

    def _note_limit(self, e: UsageLimitReached) -> None:
        self.ws.set_kv("claude_last_limit", {"at": self.now_fn(), "resets_at": e.resets_at,
                                             "type": e.limit_type, "overage": e.overage})

    # ---------------------------------------------------------------- 處理
    def _call_with_limits(self, model: str, jpeg: bytes, hint: str, wait: bool, state: dict,
                          progress: Progress, done: int, total: int) -> dict[str, Any]:
        c = self.cfg["claude"]
        while True:
            try:
                return self.call_fn(model, jpeg, hint, self.cfg)
            except UsageLimitReached as e:
                self._note_limit(e)
                if not wait or e.overage:
                    raise
                now = self.now_fn()
                delay = (e.resets_at - now + 60) if e.resets_at and e.resets_at > now else c["limit_wait_minutes"] * 60
                if state["waited"] + delay > c["max_wait_hours"] * 3600:
                    raise
                state["waited"] += delay
                state["waits"] += 1
                until = datetime.fromtimestamp(now + delay).strftime("%m/%d %H:%M")
                progress(done, total, f"用量已滿，等待到 {until} 後自動接續")
                self.sleep_fn(delay)

    def run(self, *, model: str | None = None, max_pages: int | None = None, wait: bool | None = None,
            include_all_ocr: bool = False, progress: Progress = _noop) -> dict[str, Any]:
        from ..pdf_text import open_pdf

        model = model or self.cfg["claude"]["model"]
        wait = self.cfg["claude"].get("wait_on_limit", False) if wait is None else wait
        removed = strip_api_keys()
        pend = self.pending_pages(include_all_ocr=include_all_ocr)
        if max_pages is not None:
            pend = pend[:max_pages]
        summary: dict[str, Any] = {"model": model, "pending_pages": len(pend), "processed_pages": 0,
                                   "results": Counter(), "tokens": 0, "stopped": None,
                                   "removed_env": removed}
        state = {"waited": 0.0, "waits": 0}
        by_doc: dict[str, list[tuple[Any, int]]] = {}
        for d, pno, _ in pend:
            by_doc.setdefault(d["doc_id"], []).append((d, pno))
        done = 0
        progress(0, len(pend), f"待處理 {len(pend)} 頁（模型 {model}）")
        try:
            for doc_id, lst in by_doc.items():
                path = lst[0][0]["path"]
                try:
                    doc = open_pdf(path)
                except Exception as e:
                    self.ws.log_error(doc_id, path, "claude-run", f"{type(e).__name__}: {e}")
                    continue
                try:
                    for d, pno in lst:
                        prev = self.ws.get_page(doc_id, pno, STAGE_CLAUDE) or {}
                        done_tiles = {t for t, r in prev.get("tiles", {}).items()
                                      if prev.get("model") == model and r.get("status") == "ok"}
                        for tile, _clip, jpeg in self._render_tiles(doc, pno):
                            if tile in done_tiles:          # 跨頁的另一半已完成，不重送
                                continue
                            hint = {"L": "（跨頁的左半頁）", "R": "（跨頁的右半頁）"}.get(tile, "")
                            res = self._call_with_limits(model, jpeg, hint, wait, state, progress, done, len(pend))
                            self.store_tile(doc_id, pno, tile, res, model)
                            if res.get("usage"):
                                self._record_usage("subscription", self.custom_id(doc_id, pno, tile), model, res)
                                summary["tokens"] += sum(res["usage"].values())
                            summary["results"][res.get("status", "error")] += 1
                        done += 1
                        summary["processed_pages"] = done
                        progress(done, len(pend), f"{d['filename']} p.{pno}")
                finally:
                    doc.close()
        except UsageLimitReached as e:
            summary["stopped"] = str(e)
            summary["resets_at"] = (datetime.fromtimestamp(e.resets_at).strftime("%Y-%m-%d %H:%M")
                                    if e.resets_at else None)
        summary["results"] = dict(summary["results"])
        summary["waited_hours"] = round(state["waited"] / 3600, 2)
        summary["remaining_pages"] = len(self.pending_pages(include_all_ocr=include_all_ocr))
        return summary

    def status(self) -> dict[str, Any]:
        from ..pipeline import page_states

        counts: Counter = Counter()
        for s in page_states(self.ws).values():
            if s.get("claude_status"):
                counts[s["claude_status"]] += 1
        today = datetime.now().strftime("%Y-%m-%d")
        row = self.ws.conn().execute(
            "SELECT COUNT(*) n, COALESCE(SUM(input_tokens+output_tokens),0) t FROM usage_log WHERE day=? "
            "AND source IN ('subscription','pilot')", (today,)).fetchone()
        last = self.ws.get_kv("claude_last_limit")
        if last and last.get("resets_at"):
            last["resets_at_text"] = datetime.fromtimestamp(last["resets_at"]).strftime("%Y-%m-%d %H:%M")
        return {"pending_pages": len(self.pending_pages()), "claude_pages": dict(counts),
                "calls_today": row["n"], "tokens_today": row["t"], "last_limit": last}

    # ---------------------------------------------------------------- 儲存與合併
    def store_tile(self, doc_id: str, page_no: int, tile: str, res: dict[str, Any], model: str) -> None:
        tl = self.ws.get_page(doc_id, page_no, STAGE_TL)
        if tl is None:
            return
        prev = self.ws.get_page(doc_id, page_no, STAGE_CLAUDE) or {}
        expected = [t for t, _ in tiles_for(tl["width"], tl["height"], self.cfg)]
        tiles = dict(prev.get("tiles", {})) if prev.get("model") == model else {}
        tiles[tile] = dict(res)
        rec: dict[str, Any] = {"model": model, "prompt_version": self.cfg["claude"]["prompt_version"],
                               "tiles": tiles, "attempts": prev.get("attempts", 0) + (1 if res.get("status") != "ok" else 0)}
        statuses = [tiles.get(t, {}).get("status") for t in expected]
        if all(s == "ok" for s in statuses):
            rec["status"] = "ok"
            rec["result"] = self._merge_tiles(tl, tiles, expected, model).to_dict()
            rapid = self.ws.get_page(doc_id, page_no, STAGE_OCR)
            rapid_text = None
            if rapid:
                rapid_text = "".join(ln["text"] for b in rapid["blocks"] for ln in b["lines"])
            claude_text = "".join(b["text"] for t in expected for b in tiles[t].get("blocks", []))
            if applies_to(self.cfg, "claude"):           # 簡繁修正後再比對，只標記真的無法修正的簡體字
                fixed_text = to_traditional(claude_text)
                rec["trad_fixes"] = count_changes(claude_text, fixed_text)
                claude_text = fixed_text
            rec["check"], rec["flags"] = cross_check(claude_text, rapid_text, self.cfg)
            served = {tiles[t].get("served_model") for t in expected} - {None}
            rec["served_models"] = sorted(served)
            if model.startswith("claude-") and served - {model}:   # 指定完整模型 ID 卻由別的模型回答
                rec["flags"].append("served_by_" + "_".join(sorted(served - {model})))
        elif any(st is None for st in statuses):
            rec["status"] = "partial"                       # 另一半頁的結果還沒回來
        else:
            rec["status"] = next(st for st in statuses if st != "ok")
        self.ws.put_pages(doc_id, STAGE_CLAUDE, f"{model}|{rec['prompt_version']}", [(page_no, rec)])

    @staticmethod
    def _merge_tiles(tl: dict, tiles: dict, expected: list[str], model: str) -> PageResult:
        w, h = tl["width"], tl["height"]
        blocks: list[Block] = []
        for t in expected:
            x0, x1 = {"L": (0, w / 2), "R": (w / 2, w)}.get(t, (0, w))
            for b in tiles[t].get("blocks", []):
                text = b["text"].strip()
                if text:
                    blocks.append(Block(lines=[Line(text=text, bbox=(x0, 0, x1, h))], source="claude", type=b["type"]))
        served = sorted({tiles[t].get("served_model") for t in expected} - {None})
        return PageResult(page_no=tl["page_no"], width=w, height=h, source="claude", blocks=blocks,
                          engine={"engine": "claude-subscription", "model": model, "served_models": served})


# ====================================================================== pilot

def run_pilot(ws: Workspace, cfg: dict[str, Any], *, n: int = 30, models: list[str] | None = None,
              seed: int = 42, call_fn: CallFn | None = None, progress: Progress = _noop) -> dict[str, Any]:
    """抽樣可疑頁，讓多個模型轉錄並與 RapidOCR 對照，輸出 pilot/report.html 與 summary.csv。
    會用掉訂閱用量（每頁每個模型一次）。"""
    import csv
    import html

    from ..pdf_text import open_pdf, page_png

    tr = SubscriptionTranscriber(ws, cfg, call_fn)
    strip_api_keys()
    models = models or list(cfg["claude"]["pilot_models"])
    pend = tr.pending_pages()
    if len(pend) < n:   # 可疑頁不夠時，從所有 OCR 頁補
        seen = {(p[0]["doc_id"], p[1]) for p in pend}
        pend += [x for x in tr.pending_pages(include_all_ocr=True) if (x[0]["doc_id"], x[1]) not in seen]
    random.Random(seed).shuffle(pend)
    sample = pend[:n]
    out_dir = ws.pilot_dir
    out_dir.mkdir(parents=True, exist_ok=True)
    rows, sections = [], []
    tokens = {m: 0 for m in models}
    stopped = None
    for i, (d, pno, _tl) in enumerate(sample, 1):
        doc = open_pdf(d["path"])
        try:
            tiles = tr._render_tiles(doc, pno)
            png = page_png(doc[pno - 1], dpi=100)
        finally:
            doc.close()
        rapid = ws.get_page(d["doc_id"], pno, STAGE_OCR) or {}
        rapid_text = "\n".join(" ".join(ln["text"] for ln in b["lines"]) for b in rapid.get("blocks", []))
        cols = [("RapidOCR（本機）", rapid_text, "")]
        for m in models:
            texts, used, status = [], 0, []
            for tile, _clip, jpeg in tiles:
                try:
                    res = tr.call_fn(m, jpeg, "", cfg)
                except UsageLimitReached as e:
                    tr._note_limit(e)
                    stopped = str(e)
                    res = {"status": "usage_limit"}
                except NotLoggedIn:
                    raise
                except Exception as e:
                    res = {"status": "error", "detail": f"{type(e).__name__}: {e}"}
                status.append(res.get("status"))
                if res.get("usage"):
                    used += sum(res["usage"].values())
                    tr._record_usage("pilot", tr.custom_id(d["doc_id"], pno, tile), m, res)
                texts += [f"[{b['type']}] {b['text']}" for b in res.get("blocks", [])]
                if stopped:
                    break
            text = "\n".join(texts)
            sim = bag_similarity(text, rapid_text) if rapid_text and text else None
            tokens[m] += used
            cols.append((m, text, f"狀態 {','.join(map(str, status))}｜與 RapidOCR 相似度 "
                                  f"{'' if sim is None else f'{sim:.2f}'}｜tokens {used:,}"))
            rows.append({"doc_id": d["doc_id"], "filename": d["filename"], "page": pno, "model": m,
                         "status": ",".join(map(str, status)),
                         "similarity_to_rapidocr": "" if sim is None else round(sim, 4),
                         "chars": len(_content_chars(text)), "tokens": used,
                         "rapidocr_reasons": "|".join(rapid.get("metrics", {}).get("suspicious_reasons", []))})
            if stopped:
                break
        img = base64.standard_b64encode(png).decode("ascii")
        col_html = "".join(f"<div class='col'><h4>{html.escape(t)}</h4><div class='meta'>{html.escape(meta)}</div>"
                           f"<pre>{html.escape(body)}</pre></div>" for t, body, meta in cols)
        sections.append(f"<section><h3>{html.escape(d['filename'])} 第 {pno} 頁</h3><div class='row'>"
                        f"<div class='col img'><img src='data:image/png;base64,{img}'></div>{col_html}</div></section>")
        progress(i, len(sample), f"{d['filename']} p.{pno}")
        if stopped:
            break
    with open(out_dir / "summary.csv", "w", encoding="utf-8-sig", errors="replace", newline="") as f:
        w = csv.DictWriter(f, fieldnames=list(rows[0].keys()) if rows else ["doc_id"])
        w.writeheader()
        w.writerows(rows)
    head = "".join(f"<li>{html.escape(m)}：共 {tokens[m]:,} tokens</li>" for m in models)
    note = f"<p><b>{html.escape(stopped)}</b>，試點提前結束。</p>" if stopped else ""
    doc_html = f"""<!doctype html><html lang="zh-Hant"><head><meta charset="utf-8">
<title>OCR 試點比較</title><style>
body{{font-family:"Noto Sans TC","Microsoft JhengHei",sans-serif;margin:16px;background:#fafafa;color:#222}}
section{{background:#fff;border:1px solid #ddd;border-radius:8px;padding:12px;margin:16px 0}}
.row{{display:flex;gap:12px;overflow-x:auto}} .col{{flex:1 1 0;min-width:280px}}
.img img{{max-width:100%;border:1px solid #ccc}} pre{{white-space:pre-wrap;font-size:13px;background:#f5f5f5;padding:8px;border-radius:6px}}
.meta{{font-size:12px;color:#666}}
</style></head><body><h1>OCR 試點比較（{len(sections)} 頁）</h1>
<p>請逐頁對照左側原圖，判斷哪個模型的轉錄最忠實。相似度低不一定代表錯誤（也可能是 RapidOCR 漏字）。
tokens 越少，同樣的訂閱用量可以處理越多頁。</p>{note}
<ul>{head}</ul>{''.join(sections)}</body></html>"""
    (out_dir / "report.html").write_text(doc_html, encoding="utf-8", errors="replace")
    return {"pages": len(sections), "tokens": tokens, "stopped": stopped,
            "report": str(out_dir / "report.html"), "summary_csv": str(out_dir / "summary.csv")}
