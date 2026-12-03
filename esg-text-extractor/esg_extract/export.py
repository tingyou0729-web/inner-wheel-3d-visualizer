"""輸出：每份報告的 pages.jsonl / full.txt / clean.txt，以及整個語料的 CSV、品質報告、Claude 用量、manifest。

CSV 一律用 utf-8-sig（Excel 開啟不亂碼），而且以「段落」為一列，避免超過 Excel 每格 32,767 字上限。
股票代號以文字存，避免前導 0 消失。
"""

from __future__ import annotations

import csv
import json
import platform
import re
import sys
import time
from importlib import metadata as importlib_metadata
from pathlib import Path
from typing import Any

from .metadata import read_metadata_csv
from .models import PageResult
from .normalize import visible_len
from .store import Workspace

PARAGRAPH_COLUMNS = ["report_id", "doc_id", "stock_code", "company", "report_year", "page", "half",
                     "block_idx", "block_type", "section_type", "method", "in_clean", "n_chars", "text"]
REPORT_COLUMNS = ["report_id", "doc_id", "filename", "stock_code", "company", "report_year", "industry",
                  "language", "metadata_confirmed", "n_pages", "n_pages_text_layer", "n_pages_rapidocr",
                  "n_pages_claude", "n_pages_ocr_pending", "share_ocr_pages", "n_pages_needs_review",
                  "n_chars_full", "n_chars_clean", "n_paragraphs_clean", "trad_fixes", "section_pages", "path"]
QC_COLUMNS = ["report_id", "doc_id", "filename", "page", "method", "section_type", "needs_ocr_reasons",
              "n_chars_text_layer", "bad_ratio", "weird_ratio", "image_coverage", "ocr_mean_conf",
              "ocr_suspicious_reasons", "claude_status", "similarity", "len_ratio", "trad_fixes",
              "photo_text_lines", "flags",
              "needs_review"]

_REVIEW_FLAG_PREFIXES = ("suspicious_not_verified", "claude_", "review_", "ocr_pending")
_SAFE = re.compile(r"[^0-9A-Za-z_\-一-鿿]+")

TRACKED_PACKAGES = ["pymupdf", "rapidocr", "onnxruntime", "claude-agent-sdk", "numpy", "streamlit",
                    "ckip-transformers", "torch", "rapidfuzz"]


def package_versions() -> dict[str, str]:
    out = {}
    for name in TRACKED_PACKAGES:
        try:
            out[name] = importlib_metadata.version(name)
        except importlib_metadata.PackageNotFoundError:
            pass
    return out


def _claude_cli_version() -> str | None:
    try:
        from claude_agent_sdk._cli_version import __cli_version__
        return __cli_version__
    except ImportError:
        return None


def needs_review(flags: list[str]) -> bool:
    return any(f.startswith(_REVIEW_FLAG_PREFIXES) for f in flags)


class Exporter:
    def __init__(self, ws: Workspace, cfg: dict[str, Any]):
        self.ws, self.cfg = ws, cfg
        self.out = ws.output
        (self.out / "reports").mkdir(parents=True, exist_ok=True)
        self.meta = read_metadata_csv(ws.root / "metadata.csv")
        self.used_ids: set[str] = set()
        self.started = time.time()
        self.n_docs = 0
        self._para_f = open(self.out / "corpus_paragraphs.csv", "w", encoding="utf-8-sig", errors="replace", newline="")
        self._rep_f = open(self.out / "corpus_reports.csv", "w", encoding="utf-8-sig", errors="replace", newline="")
        self._qc_f = open(self.out / "qc_pages.csv", "w", encoding="utf-8-sig", errors="replace", newline="")
        self.para = csv.DictWriter(self._para_f, PARAGRAPH_COLUMNS)
        self.rep = csv.DictWriter(self._rep_f, REPORT_COLUMNS)
        self.qc = csv.DictWriter(self._qc_f, QC_COLUMNS)
        for w in (self.para, self.rep, self.qc):
            w.writeheader()
        b = cfg["build"]
        self.ex_sections = set(b["clean_exclude_sections"])
        self.ex_blocks = set(b["clean_exclude_block_types"])

    # ------------------------------------------------------------------
    def _metadata(self, d) -> dict[str, str]:
        guess = json.loads(d["guess"] or "{}")
        m = {"stock_code": guess.get("stock_code", ""), "company": guess.get("company", ""),
             "report_year": guess.get("report_year", ""), "language": guess.get("language", ""),
             "industry": "", "confirmed": ""}
        c = self.meta.get(d["doc_id"]) or self.meta.get(d["filename"])
        if c:
            m.update({k: c.get(k, "") for k in ("stock_code", "company", "report_year", "industry",
                                                  "language", "confirmed") if c.get(k, "") != ""})
            m["confirmed"] = c.get("confirmed", "") or "csv"
        return m

    def _report_id(self, d, m: dict[str, str]) -> str:
        if m["stock_code"] and m["report_year"]:
            rid = f"{m['stock_code']}_{m['report_year']}"
            if m.get("language") == "en":
                rid += "_en"
        else:
            rid = "doc_" + d["doc_id"][:10]
        rid = _SAFE.sub("_", rid)
        if rid in self.used_ids:
            rid = f"{rid}_{d['doc_id'][:6]}"
        self.used_ids.add(rid)
        return rid

    def in_clean(self, page: PageResult, block_type: str) -> bool:
        return (page.metrics.get("section_type", "body") not in self.ex_sections
                and block_type not in self.ex_blocks and "ocr_pending" not in page.flags)

    # ------------------------------------------------------------------
    def add_document(self, d, pages: list[PageResult]) -> str:
        from .layout import block_half

        m = self._metadata(d)
        rid = self._report_id(d, m)
        rdir = self.out / "reports" / rid
        rdir.mkdir(parents=True, exist_ok=True)
        counts = {"text_layer": 0, "rapidocr": 0, "claude": 0}
        n_pending = n_review = n_full = n_clean = n_par_clean = 0
        sections: dict[str, int] = {}
        spread_ratio = self.cfg["scan"]["spread_aspect_ratio"]
        with open(rdir / "pages.jsonl", "w", encoding="utf-8", errors="replace") as fj, \
                open(rdir / "full.txt", "w", encoding="utf-8", errors="replace") as ff, \
                open(rdir / "clean.txt", "w", encoding="utf-8", errors="replace") as fc:
            for p in pages:
                sec = p.metrics.get("section_type", "body")
                sections[sec] = sections.get(sec, 0) + 1
                method = p.source
                if "ocr_pending" in p.flags:
                    n_pending += 1
                    method = "ocr_pending"
                else:
                    counts[p.source] = counts.get(p.source, 0) + 1
                review = needs_review(p.flags)
                n_review += int(review)
                rec = p.to_dict()
                rec.update({"report_id": rid, "doc_id": d["doc_id"], "method": method,
                            "section_type": sec, "needs_review": review})
                for b in rec["blocks"]:
                    b.pop("lines", None)       # 精簡：行資訊留在 state.sqlite
                fj.write(json.dumps(rec, ensure_ascii=False) + "\n")
                ff.write(f"[p.{p.page_no}]\n")
                clean_lines = []
                for i, blk in enumerate(p.blocks):
                    ff.write(blk.text + "\n")
                    n_full += visible_len(blk.text)
                    keep = self.in_clean(p, blk.type)
                    if keep:
                        clean_lines.append(blk.text)
                        n_clean += visible_len(blk.text)
                        n_par_clean += 1
                    self.para.writerow({
                        "report_id": rid, "doc_id": d["doc_id"], "stock_code": m["stock_code"],
                        "company": m["company"], "report_year": m["report_year"], "page": p.page_no,
                        "half": block_half(blk, p.width, p.height, spread_ratio) if blk.bbox else "",
                        "block_idx": i, "block_type": blk.type, "section_type": sec, "method": method,
                        "in_clean": int(keep), "n_chars": visible_len(blk.text), "text": blk.text})
                if clean_lines:
                    fc.write("\n".join(clean_lines) + "\n")
                ff.write("\n")
                mt = p.metrics
                self.qc.writerow({
                    "report_id": rid, "doc_id": d["doc_id"], "filename": d["filename"], "page": p.page_no,
                    "method": method, "section_type": sec,
                    "needs_ocr_reasons": "|".join(mt.get("needs_ocr_reasons", [])),
                    "n_chars_text_layer": mt.get("n_chars", ""), "bad_ratio": mt.get("bad_ratio", ""),
                    "weird_ratio": mt.get("weird_ratio", ""), "image_coverage": mt.get("image_coverage", ""),
                    "ocr_mean_conf": mt.get("ocr_mean_conf", ""),
                    "ocr_suspicious_reasons": "|".join(mt.get("ocr_suspicious_reasons", []) or []),
                    "claude_status": mt.get("claude_status", "") or "",
                    "similarity": mt.get("similarity", ""), "len_ratio": mt.get("len_ratio", ""),
                    "trad_fixes": mt.get("trad_fixes", 0),
                    "photo_text_lines": mt.get("ocr_photo_text_lines", 0) or 0,
                    "flags": "|".join(p.flags), "needs_review": int(review)})
        n = len(pages)
        ocr_pages = counts.get("rapidocr", 0) + counts.get("claude", 0)
        self.rep.writerow({
            "report_id": rid, "doc_id": d["doc_id"], "filename": d["filename"],
            "stock_code": m["stock_code"], "company": m["company"], "report_year": m["report_year"],
            "industry": m.get("industry", ""), "language": m.get("language", ""),
            "metadata_confirmed": m.get("confirmed", ""), "n_pages": n,
            "n_pages_text_layer": counts.get("text_layer", 0), "n_pages_rapidocr": counts.get("rapidocr", 0),
            "n_pages_claude": counts.get("claude", 0), "n_pages_ocr_pending": n_pending,
            "share_ocr_pages": round(ocr_pages / n, 4) if n else 0, "n_pages_needs_review": n_review,
            "n_chars_full": n_full, "n_chars_clean": n_clean, "n_paragraphs_clean": n_par_clean,
            "trad_fixes": sum(int(p.metrics.get("trad_fixes", 0) or 0) for p in pages),
            "section_pages": json.dumps(sections, ensure_ascii=False), "path": d["path"]})
        self.n_docs += 1
        return rid

    # ------------------------------------------------------------------
    def finish(self, tool_version: str) -> dict[str, Any]:
        for f in (self._para_f, self._rep_f, self._qc_f):
            f.close()
        with open(self.out / "errors.csv", "w", encoding="utf-8-sig", errors="replace", newline="") as f:
            w = csv.writer(f)
            w.writerow(["time", "doc_id", "path", "stage", "page", "message"])
            for e in self.ws.errors():
                w.writerow([time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(e["ts"])), e["doc_id"],
                            e["path"], e["stage"], e["page_no"], e["message"]])
        with open(self.out / "claude_usage.csv", "w", encoding="utf-8-sig", errors="replace", newline="") as f:
            w = csv.writer(f)
            w.writerow(["time", "source", "ref", "model", "input_tokens", "output_tokens",
                        "api_equivalent_usd_not_billed"])
            for r in self.ws.conn().execute("SELECT * FROM usage_log ORDER BY ts"):
                w.writerow([time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(r["ts"])), r["source"], r["ref"],
                            r["model"], r["input_tokens"], r["output_tokens"], round(r["api_equivalent_usd"] or 0, 6)])
        if self.cfg["build"].get("write_parquet"):
            self._write_parquet()
        manifest = {
            "tool": "esg-text-extractor", "tool_version": tool_version,
            "built_at": time.strftime("%Y-%m-%dT%H:%M:%S"), "build_seconds": round(time.time() - self.started, 1),
            "python": sys.version.split()[0], "platform": platform.platform(),
            "packages": package_versions(), "claude_code_cli": _claude_cli_version(), "n_reports": self.n_docs,
            "config": self.cfg,
        }
        with open(self.out / "manifest.json", "w", encoding="utf-8", errors="replace") as f:
            json.dump(manifest, f, ensure_ascii=False, indent=2)
        return {"reports": self.n_docs, "output": str(self.out)}

    def _write_parquet(self) -> None:
        import pandas as pd
        for name in ("corpus_paragraphs", "corpus_reports", "qc_pages"):
            df = pd.read_csv(self.out / f"{name}.csv", dtype=str, keep_default_na=False, encoding="utf-8-sig")
            df.to_parquet(self.out / f"{name}.parquet", index=False)
