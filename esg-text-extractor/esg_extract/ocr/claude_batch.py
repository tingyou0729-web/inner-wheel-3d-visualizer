"""Claude 轉錄引擎：Message Batches API（半價）、預算控管、結果收回、與 RapidOCR 交叉比對。

流程：
  submit  → 把「可疑頁」渲染成圖片，切成數個 batch 送出（不超過預算）
  collect → 下載已完成的 batch 結果，存回 state.sqlite，記帳
同步模式（--sync）與 pilot 則直接呼叫 Messages API（一般價）。

API 金鑰只從環境變數 ANTHROPIC_API_KEY（或 .env）讀取，不會寫進任何輸出檔。
"""

from __future__ import annotations

import base64
import json
import math
import random
import time
from collections import Counter
from datetime import date, datetime
from importlib import resources
from pathlib import Path
from typing import Any, Callable

from ..models import Block, Line, PageResult
from ..normalize import is_cjk, simplified_ratio
from ..store import Workspace

STAGE_TL, STAGE_OCR, STAGE_CLAUDE = "text_layer", "rapidocr", "claude"
RETRYABLE = {"error", "expired", "canceled", "truncated", "parse_error", "partial"}
MAX_RETRIES = 2
BLOCK_TYPES = ["heading", "paragraph", "list", "table", "figure_text", "header_footer", "other"]
FALLBACK_BETA = "server-side-fallback-2026-07-01"
FALLBACK_MODELS = {"claude-sonnet-5-5", "claude-opus-5-5", "claude-opus-5", "claude-fable-5-2", "claude-fable-5-1"}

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


def _noop(done: int, total: int, msg: str) -> None:  # pragma: no cover
    pass


# ====================================================================== 計價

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


def prices(model: str, cfg: dict[str, Any], batch: bool) -> tuple[float, float]:
    p = cfg["prices"].get(model)
    if not p:
        raise KeyError(f"config 的 [prices] 沒有模型 {model} 的價格，請補上")
    f = cfg["prices"].get("batch_discount", 0.5) if batch else 1.0
    return p["input"] * f / 1e6, p["output"] * f / 1e6


def est_request_tokens(width: float, height: float, cfg: dict[str, Any]) -> tuple[int, int]:
    c = cfg["claude"]
    w, h = fit_dims(width, height, c["max_visual_tokens"], c["max_long_edge"])
    return visual_tokens(w, h) + int(c["est_prompt_tokens"]), int(c["est_output_tokens"])


def estimate_cost(n_pages: int, model: str, cfg: dict[str, Any], *, batch: bool = True,
                  width: float = 595.0, height: float = 842.0) -> dict[str, Any]:
    pin, pout = prices(model, cfg, batch)
    tin, tout = est_request_tokens(width, height, cfg)
    per_page = tin * pin + tout * pout
    return {"pages": n_pages, "usd": round(n_pages * per_page, 2), "usd_per_1000_pages": round(1000 * per_page, 2),
            "batch": batch, "input_tokens_per_page": tin, "output_tokens_per_page": tout}


def usage_cost(model: str, usage: dict[str, int], cfg: dict[str, Any], batch: bool) -> float:
    pin, pout = prices(model, cfg, batch)
    return (usage.get("input_tokens", 0) * pin + usage.get("cache_creation_input_tokens", 0) * pin * 1.25
            + usage.get("cache_read_input_tokens", 0) * pin * 0.1 + usage.get("output_tokens", 0) * pout)


def period_key(when: date | None = None, start_day: int = 1) -> str:
    """預算週期：以 start_day（例如 Max 帳單日）為起點的月份標籤。"""
    d = when or date.today()
    y, m = d.year, d.month
    if d.day < start_day:
        m -= 1
        if m == 0:
            y, m = y - 1, 12
    return f"{y:04d}-{m:02d}" + (f"(+{start_day})" if start_day != 1 else "")


# ====================================================================== 請求

def thinking_params(model: str) -> dict[str, Any]:
    """轉錄不需要推理：盡量關閉思考以省錢。各模型可用的設定不同。"""
    if model.startswith("claude-sonnet-5-5"):
        return {"thinking": {"type": "between_tools"}}          # Sonnet 5.5 不接受 disabled
    if model.startswith(("claude-haiku-5-5", "claude-sonnet-5", "claude-opus-4", "claude-haiku-4")):
        return {"thinking": {"type": "disabled"}}
    return {}                                                   # Opus 5.5 / Fable：無法關閉，靠 effort=low


def build_params(model: str, jpeg: bytes, cfg: dict[str, Any], hint: str = "") -> dict[str, Any]:
    c = cfg["claude"]
    params: dict[str, Any] = {
        "model": model,
        "max_tokens": int(c["max_tokens"]),
        "system": load_prompt(c["prompt_version"]),
        "messages": [{
            "role": "user",
            "content": [
                {"type": "image", "source": {"type": "base64", "media_type": "image/jpeg",
                                             "data": base64.standard_b64encode(jpeg).decode("ascii")}},
                {"type": "text", "text": f"請轉錄這張圖片中的所有文字。{hint}".strip()},
            ],
        }],
        "output_config": {"effort": c.get("effort", "low"),
                          "format": {"type": "json_schema", "schema": TRANSCRIBE_SCHEMA}},
    }
    params.update(thinking_params(model))
    return params


def parse_message(msg: Any) -> dict[str, Any]:
    """把 Messages API 回應轉成 tile 結果。"""
    usage = getattr(msg, "usage", None)
    u = {k: int(getattr(usage, k, 0) or 0) for k in
         ("input_tokens", "output_tokens", "cache_creation_input_tokens", "cache_read_input_tokens")} if usage else {}
    stop = getattr(msg, "stop_reason", None)
    out: dict[str, Any] = {"usage": u, "stop_reason": stop, "served_model": getattr(msg, "model", None)}
    if stop == "refusal":
        details = getattr(msg, "stop_details", None)
        out.update(status="refused", detail=str(getattr(details, "category", "") or ""))
        return out
    text = "".join(getattr(b, "text", "") for b in (getattr(msg, "content", None) or [])
                   if getattr(b, "type", "") == "text")
    if stop == "max_tokens":
        out.update(status="truncated", raw=text[-2000:])
        return out
    try:
        data = json.loads(text)
        blocks = [{"type": b.get("type", "other") if b.get("type") in BLOCK_TYPES else "other",
                   "text": str(b.get("text", ""))} for b in data.get("blocks", [])]
        out.update(status="ok", blocks=blocks)
    except (json.JSONDecodeError, AttributeError, TypeError):
        out.update(status="parse_error", raw=text[:2000])
    return out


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

class ClaudeTranscriber:
    def __init__(self, ws: Workspace, cfg: dict[str, Any], client: Any = None):
        self.ws, self.cfg = ws, cfg
        self._client = client

    @property
    def client(self):
        if self._client is None:
            import anthropic
            _load_dotenv(self.ws.root)
            self._client = anthropic.Anthropic(max_retries=5)
        return self._client

    # ---------------------------------------------------------------- 預算
    def period(self) -> str:
        return period_key(start_day=int(self.cfg["claude"].get("budget_period_start_day", 1)))

    def spent(self, period: str | None = None) -> float:
        p = period or self.period()
        r = self.ws.conn().execute("SELECT COALESCE(SUM(cost_usd),0) s FROM spend WHERE period=?", (p,)).fetchone()
        return float(r["s"])

    def reserved(self, period: str | None = None) -> float:
        p = period or self.period()
        r = self.ws.conn().execute("SELECT COALESCE(SUM(est_cost),0) s FROM batches WHERE period=? AND collected=0",
                                   (p,)).fetchone()
        return float(r["s"])

    def remaining_budget(self, cap: float | None = None) -> float:
        budget = float(self.cfg["claude"]["monthly_budget_usd"])
        left = budget - self.spent() - self.reserved()
        return max(0.0, min(left, cap) if cap is not None else left)

    def _record_spend(self, source: str, ref: str, model: str, usage: dict[str, int], cost: float) -> None:
        with self.ws.connect() as c:
            c.execute("INSERT INTO spend(ts, period, source, ref, model, input_tokens, output_tokens, cost_usd) "
                      "VALUES(?,?,?,?,?,?,?,?)",
                      (time.time(), self.period(), source, ref, model,
                       usage.get("input_tokens", 0) + usage.get("cache_creation_input_tokens", 0)
                       + usage.get("cache_read_input_tokens", 0), usage.get("output_tokens", 0), cost))

    # ---------------------------------------------------------------- 待處理頁
    def _open_items(self) -> set[tuple[str, int]]:
        rows = self.ws.conn().execute(
            "SELECT bi.doc_id, bi.page_no FROM batch_items bi JOIN batches b ON b.batch_id=bi.batch_id "
            "WHERE b.collected=0").fetchall()
        return {(r["doc_id"], r["page_no"]) for r in rows}

    def pending_pages(self, *, include_all_ocr: bool = False) -> list[tuple[Any, int, dict]]:
        """可疑頁（或 include_all_ocr 時所有 OCR 頁）中，還沒有成功 Claude 結果、也不在進行中的 batch。"""
        from ..pipeline import page_states

        open_items = self._open_items()
        docs = {d["doc_id"]: d for d in self.ws.docs("scanned")}
        out = []
        for (doc_id, pno), s in sorted(page_states(self.ws).items()):
            if doc_id not in docs or not s.get("ocr_done") or not s.get("needs_ocr"):
                continue
            if not (include_all_ocr or s.get("suspicious")):
                continue
            if (doc_id, pno) in open_items:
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

    @staticmethod
    def parse_custom_id(cid: str) -> tuple[str, int, str]:
        doc_id, p, tile = cid.rsplit("-", 2)
        return doc_id, int(p[1:]), tile

    # ---------------------------------------------------------------- 送出（Batch）
    def submit(self, *, budget: float | None = None, model: str | None = None, max_pages: int | None = None,
               dry_run: bool = False, sync: bool = False, include_all_ocr: bool = False,
               progress: Progress = _noop) -> dict[str, Any]:
        from ..pdf_text import open_pdf

        model = model or self.cfg["claude"]["model"]
        pend = self.pending_pages(include_all_ocr=include_all_ocr)
        if max_pages is not None:
            pend = pend[:max_pages]
        left = self.remaining_budget(budget)
        batch_mode = not sync
        selected, est_total = [], 0.0
        for d, pno, tl in pend:
            n_tiles = len(tiles_for(tl["width"], tl["height"], self.cfg))
            w, h = (tl["width"] / 2, tl["height"]) if n_tiles == 2 else (tl["width"], tl["height"])
            est = estimate_cost(n_tiles, model, self.cfg, batch=batch_mode, width=w, height=h)["usd"]
            est = max(est, 1e-6)
            if est_total + est > left:
                break
            selected.append((d, pno, est))
            est_total += est
        summary = {"model": model, "pending_pages": len(pend), "selected_pages": len(selected),
                   "estimated_usd": round(est_total, 2), "budget_left_usd": round(left, 2),
                   "period": self.period(), "mode": "sync" if sync else "batch", "batches": []}
        if dry_run or not selected:
            if not selected and pend:
                summary["note"] = "預算不足：本期剩餘預算不夠送出任何一頁"
            return summary
        if sync:
            return self._run_sync(selected, model, summary, progress)
        # 依 PDF 分組渲染；依位元組與數量切批
        c = self.cfg["claude"]
        max_bytes, max_n = int(c["max_batch_bytes"]), int(c["max_requests_per_batch"])
        reqs: list[dict] = []
        items: list[tuple[str, str, int, str]] = []
        cur_bytes, cur_est, done = 0, 0.0, 0
        by_doc: dict[str, list[tuple[Any, int, float]]] = {}
        for d, pno, est in selected:
            by_doc.setdefault(d["doc_id"], []).append((d, pno, est))

        def flush():
            nonlocal reqs, items, cur_bytes, cur_est
            if not reqs:
                return
            batch = self.client.messages.batches.create(requests=reqs)
            with self.ws.connect() as conn:
                conn.execute("INSERT INTO batches(batch_id, created_at, model, n_requests, est_cost, status, period, "
                             "collected) VALUES(?,?,?,?,?,?,?,0)",
                             (batch.id, time.time(), model, len(reqs), cur_est,
                              getattr(batch, "processing_status", "in_progress"), self.period()))
                conn.executemany("INSERT OR REPLACE INTO batch_items(custom_id, batch_id, doc_id, page_no, tile, "
                                 "status, updated_at) VALUES(?,?,?,?,?,?,?)",
                                 [(cid, batch.id, did, p, t, "submitted", time.time()) for cid, did, p, t in items])
            summary["batches"].append({"batch_id": batch.id, "requests": len(reqs), "est_usd": round(cur_est, 2)})
            reqs, items, cur_bytes, cur_est = [], [], 0, 0.0

        for doc_id, lst in by_doc.items():
            path = lst[0][0]["path"]
            try:
                doc = open_pdf(path)
            except Exception as e:
                self.ws.log_error(doc_id, path, "claude-submit", f"{type(e).__name__}: {e}")
                continue
            try:
                for d, pno, est in lst:
                    tiles = self._render_tiles(doc, pno)
                    for tile, _clip, jpeg in tiles:
                        hint = {"L": "（跨頁的左半頁）", "R": "（跨頁的右半頁）"}.get(tile, "")
                        params = build_params(model, jpeg, self.cfg, hint)
                        size = len(params["messages"][0]["content"][0]["source"]["data"]) + 8000
                        if reqs and (cur_bytes + size > max_bytes or len(reqs) >= max_n):
                            flush()
                        cid = self.custom_id(doc_id, pno, tile)
                        reqs.append({"custom_id": cid, "params": params})
                        items.append((cid, doc_id, pno, tile))
                        cur_bytes += size
                        cur_est += est / len(tiles)
                    done += 1
                    progress(done, len(selected), f"{d['filename']} p.{pno}")
            finally:
                doc.close()
        flush()
        return summary

    # ---------------------------------------------------------------- 同步（一般價）
    def call_sync(self, model: str, jpeg: bytes, hint: str = "") -> dict[str, Any]:
        params = build_params(model, jpeg, self.cfg, hint)
        use_fb = self.cfg["claude"].get("use_server_fallbacks_sync", True) and model in FALLBACK_MODELS
        if use_fb:
            msg = self.client.beta.messages.create(**params, betas=[FALLBACK_BETA], fallbacks="default")
        else:
            msg = self.client.messages.create(**params)
        res = parse_message(msg)
        res["requested_model"] = model
        return res

    def _run_sync(self, selected, model: str, summary: dict, progress: Progress) -> dict[str, Any]:
        from ..pdf_text import open_pdf

        spent = 0.0
        for i, (d, pno, _est) in enumerate(selected, 1):
            try:
                doc = open_pdf(d["path"])
                try:
                    tiles = self._render_tiles(doc, pno)
                finally:
                    doc.close()
                for tile, _clip, jpeg in tiles:
                    hint = {"L": "（跨頁的左半頁）", "R": "（跨頁的右半頁）"}.get(tile, "")
                    res = self.call_sync(model, jpeg, hint)
                    served = res.get("served_model") or model
                    cost = usage_cost(served if served in self.cfg["prices"] else model, res.get("usage", {}),
                                      self.cfg, batch=False)
                    spent += cost
                    self._record_spend("sync", self.custom_id(d["doc_id"], pno, tile), served, res.get("usage", {}), cost)
                    self.store_tile(d["doc_id"], pno, tile, res, model)
            except Exception as e:
                self.ws.log_error(d["doc_id"], d["path"], "claude-sync", f"{type(e).__name__}: {e}", pno)
            progress(i, len(selected), f"{d['filename']} p.{pno}")
        summary["spent_usd"] = round(spent, 4)
        return summary

    # ---------------------------------------------------------------- 收回
    def status(self) -> list[dict[str, Any]]:
        rows = self.ws.conn().execute("SELECT * FROM batches ORDER BY created_at").fetchall()
        return [dict(r) for r in rows]

    def collect(self, *, wait: bool = False, poll_seconds: int = 60, progress: Progress = _noop) -> dict[str, Any]:
        open_batches = [r for r in self.status() if not r["collected"]]
        summary = {"checked": len(open_batches), "collected": 0, "still_running": 0, "results": Counter(),
                   "spent_usd": 0.0}
        while True:
            running = 0
            for b in open_batches:
                if b.get("_done"):
                    continue
                info = self.client.messages.batches.retrieve(b["batch_id"])
                st = getattr(info, "processing_status", "")
                with self.ws.connect() as c:
                    c.execute("UPDATE batches SET status=? WHERE batch_id=?", (st, b["batch_id"]))
                if st != "ended":
                    running += 1
                    continue
                n = 0
                for item in self.client.messages.batches.results(b["batch_id"]):
                    n += 1
                    status, cost = self._handle_batch_result(item, b["model"])
                    summary["results"][status] += 1
                    summary["spent_usd"] += cost
                    progress(n, b["n_requests"], f"batch {b['batch_id'][:12]}…")
                with self.ws.connect() as c:
                    c.execute("UPDATE batches SET collected=1 WHERE batch_id=?", (b["batch_id"],))
                b["_done"] = True
                summary["collected"] += 1
            summary["still_running"] = running
            if not wait or running == 0:
                break
            time.sleep(poll_seconds)
        summary["results"] = dict(summary["results"])
        summary["spent_usd"] = round(summary["spent_usd"], 4)
        return summary

    def _handle_batch_result(self, item: Any, model: str) -> tuple[str, float]:
        cid = item.custom_id
        doc_id, pno, tile = self.parse_custom_id(cid)
        rtype = getattr(item.result, "type", "")
        cost = 0.0
        if rtype == "succeeded":
            res = parse_message(item.result.message)
            cost = usage_cost(model, res.get("usage", {}), self.cfg, batch=True)
            self._record_spend("batch", cid, model, res.get("usage", {}), cost)
        elif rtype == "errored":
            err = getattr(item.result, "error", None)
            res = {"status": "error", "detail": str(getattr(getattr(err, "error", err), "message", err))[:500]}
        else:  # expired / canceled
            res = {"status": rtype or "error"}
        self.store_tile(doc_id, pno, tile, res, model)
        with self.ws.connect() as c:
            c.execute("UPDATE batch_items SET status=?, updated_at=? WHERE custom_id=?", (res["status"], time.time(), cid))
        return res["status"], cost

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
            rec["check"], rec["flags"] = cross_check(claude_text, rapid_text, self.cfg)
            served = {tiles[t].get("served_model") for t in expected} - {None, model}
            if served:
                rec["flags"].append("served_by_" + "_".join(sorted(served)))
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
                if not text:
                    continue
                btype = b["type"] if b["type"] != "header_footer" else "header_footer"
                blocks.append(Block(lines=[Line(text=text, bbox=(x0, 0, x1, h))], source="claude", type=btype))
        return PageResult(page_no=tl["page_no"], width=w, height=h, source="claude", blocks=blocks,
                          engine={"engine": "claude", "model": model})


# ====================================================================== pilot

def run_pilot(ws: Workspace, cfg: dict[str, Any], *, n: int = 30, models: list[str] | None = None,
              seed: int = 42, client: Any = None, progress: Progress = _noop) -> dict[str, Any]:
    """抽樣可疑頁，讓多個模型同步轉錄並與 RapidOCR 對照，輸出 pilot/report.html 與 summary.csv。"""
    import csv
    import html

    from ..pdf_text import open_pdf, page_png

    tr = ClaudeTranscriber(ws, cfg, client)
    models = models or list(cfg["claude"]["pilot_models"])
    pend = tr.pending_pages()
    if len(pend) < n:   # 可疑頁不夠時，從所有 OCR 頁補
        seen = {(p[0]["doc_id"], p[1]) for p in pend}
        extra = [x for x in tr.pending_pages(include_all_ocr=True) if (x[0]["doc_id"], x[1]) not in seen]
        pend += extra
    random.Random(seed).shuffle(pend)
    sample = pend[:n]
    out_dir = ws.pilot_dir
    out_dir.mkdir(parents=True, exist_ok=True)
    rows, sections = [], []
    total_cost = {m: 0.0 for m in models}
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
            texts, cost, status = [], 0.0, []
            for tile, _clip, jpeg in tiles:
                try:
                    res = tr.call_sync(m, jpeg)
                except Exception as e:
                    res = {"status": "error", "detail": f"{type(e).__name__}: {e}"}
                status.append(res.get("status"))
                served = res.get("served_model") or m
                c = usage_cost(served if served in cfg["prices"] else m, res.get("usage", {}), cfg, batch=False) \
                    if res.get("usage") else 0.0
                cost += c
                if res.get("usage"):
                    tr._record_spend("pilot", tr.custom_id(d["doc_id"], pno, tile), served, res["usage"], c)
                texts += [f"[{b['type']}] {b['text']}" for b in res.get("blocks", [])]
            text = "\n".join(texts)
            sim = bag_similarity(text, rapid_text) if rapid_text else None
            total_cost[m] += cost
            cols.append((m, text, f"狀態 {','.join(map(str, status))}｜與 RapidOCR 相似度 "
                                  f"{'' if sim is None else f'{sim:.2f}'}｜費用 US${cost:.4f}"))
            rows.append({"doc_id": d["doc_id"], "filename": d["filename"], "page": pno, "model": m,
                         "status": ",".join(map(str, status)), "similarity_to_rapidocr": "" if sim is None else round(sim, 4),
                         "chars": len(_content_chars(text)), "cost_usd": round(cost, 5),
                         "rapidocr_reasons": "|".join(rapid.get("metrics", {}).get("suspicious_reasons", []))})
        img = base64.standard_b64encode(png).decode("ascii")
        col_html = "".join(f"<div class='col'><h4>{html.escape(t)}</h4><div class='meta'>{html.escape(meta)}</div>"
                           f"<pre>{html.escape(body)}</pre></div>" for t, body, meta in cols)
        sections.append(f"<section><h3>{html.escape(d['filename'])} 第 {pno} 頁</h3><div class='row'>"
                        f"<div class='col img'><img src='data:image/png;base64,{img}'></div>{col_html}</div></section>")
        progress(i, len(sample), f"{d['filename']} p.{pno}")
    with open(out_dir / "summary.csv", "w", encoding="utf-8-sig", newline="") as f:
        w = csv.DictWriter(f, fieldnames=list(rows[0].keys()) if rows else ["doc_id"])
        w.writeheader()
        w.writerows(rows)
    per_page = {m: (total_cost[m] / len(sample) if sample else 0) for m in models}
    pending_all = len(tr.pending_pages())
    head = "".join(f"<li>{html.escape(m)}：抽樣 {len(sample)} 頁共 US${total_cost[m]:.3f}（一般價）；"
                   f"全部 {pending_all} 頁可疑頁用 Batch 約 US${per_page[m] * pending_all * cfg['prices']['batch_discount']:.2f}</li>"
                   for m in models)
    doc_html = f"""<!doctype html><html lang="zh-Hant"><head><meta charset="utf-8">
<title>OCR 試點比較</title><style>
body{{font-family:"Noto Sans TC","Microsoft JhengHei",sans-serif;margin:16px;background:#fafafa;color:#222}}
section{{background:#fff;border:1px solid #ddd;border-radius:8px;padding:12px;margin:16px 0}}
.row{{display:flex;gap:12px;overflow-x:auto}} .col{{flex:1 1 0;min-width:280px}}
.img img{{max-width:100%;border:1px solid #ccc}} pre{{white-space:pre-wrap;font-size:13px;background:#f5f5f5;padding:8px;border-radius:6px}}
.meta{{font-size:12px;color:#666}}
</style></head><body><h1>OCR 試點比較（{len(sample)} 頁）</h1>
<p>請逐頁對照左側原圖，判斷哪個模型的轉錄最忠實。相似度低不一定代表錯誤（也可能是 RapidOCR 漏字）。</p>
<ul>{head}</ul>{''.join(sections)}</body></html>"""
    (out_dir / "report.html").write_text(doc_html, encoding="utf-8")
    return {"pages": len(sample), "cost_usd": {m: round(v, 4) for m, v in total_cost.items()},
            "report": str(out_dir / "report.html"), "summary_csv": str(out_dir / "summary.csv")}


def _load_dotenv(root: Path) -> None:
    """若工作資料夾或目前目錄有 .env，讀入 ANTHROPIC_API_KEY（不覆寫既有環境變數）。"""
    import os
    for p in (root / ".env", Path(".env")):
        if p.exists():
            for line in p.read_text(encoding="utf-8").splitlines():
                line = line.strip()
                if not line or line.startswith("#") or "=" not in line:
                    continue
                k, v = line.split("=", 1)
                os.environ.setdefault(k.strip(), v.strip().strip('"').strip("'"))
