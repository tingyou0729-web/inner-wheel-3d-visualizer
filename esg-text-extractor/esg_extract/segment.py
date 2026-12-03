"""CKIP 斷詞（中研院 ckip-transformers）＋ ESG 專有名詞合併。

ckip-transformers 沒有自訂詞典功能，所以斷詞後再依 esg_terms.txt 做「最長匹配合併」：
例如 ["範疇", "三"] → ["範疇三"]、["淨零", "排放"] → ["淨零排放"]。
使用者可以在工作資料夾放自己的 esg_terms.txt 覆蓋內建清單。
"""

from __future__ import annotations

import csv
import json
from importlib import resources
from pathlib import Path
from typing import Any, Callable, Iterable

from .store import Workspace

Progress = Callable[[int, int, str], None]


def _noop(done: int, total: int, msg: str) -> None:  # pragma: no cover
    pass


def load_terms(ws_root: Path | None = None) -> set[str]:
    custom = ws_root / "esg_terms.txt" if ws_root else None
    if custom and custom.exists():
        from .textsafe import read_text_any
        text = read_text_any(custom)
    else:
        text = resources.files("esg_extract.data").joinpath("esg_terms.txt").read_text("utf-8")
    return {ln.strip() for ln in text.splitlines() if ln.strip() and not ln.startswith("#")}


def term_index(terms: Iterable[str]) -> dict[str, str]:
    """詞典索引：比對時忽略空白（ISO 14001 與 ISO14001 視為同一詞），輸出保留詞典寫法。"""
    return {t.replace(" ", ""): t for t in terms}


def merge_terms(tokens: list[str], terms: set[str] | dict[str, str], max_span: int = 6) -> list[str]:
    """把連續 token 拼起來剛好等於詞典詞的，合併成一個 token（最長優先）。"""
    index = terms if isinstance(terms, dict) else term_index(terms)
    out: list[str] = []
    i, n = 0, len(tokens)
    while i < n:
        merged = False
        for j in range(min(n, i + max_span), i + 1, -1):
            cand = "".join(tokens[i:j]).replace(" ", "")
            if cand in index:
                out.append(index[cand])
                i = j
                merged = True
                break
        if not merged:
            out.append(tokens[i])
            i += 1
    return out


class CkipSegmenter:
    def __init__(self, cfg: dict[str, Any], model: str | None = None, device: int | None = None):
        try:
            import torch
            from ckip_transformers.nlp import CkipPosTagger, CkipWordSegmenter
        except ImportError as e:
            raise RuntimeError("需要先安裝 CKIP：pip install -e .[ckip]（會安裝 ckip-transformers 與 torch）") from e
        s = cfg["segment"]
        if device is None:
            device = 0 if torch.cuda.is_available() else -1
        if model is None:
            model = s["model_gpu"] if device >= 0 else s["model_cpu"]
        self.model, self.device = model, device
        self.batch_size, self.max_length = int(s["batch_size"]), int(s["max_length"])
        self.ws = CkipWordSegmenter(model=model, device=device)
        self.pos = CkipPosTagger(model=model, device=device) if s.get("pos") else None

    def __call__(self, texts: list[str]) -> tuple[list[list[str]], list[list[str]] | None]:
        toks = self.ws(texts, use_delim=True, batch_size=self.batch_size, max_length=self.max_length,
                       show_progress=False)
        pos = self.pos(toks, use_delim=True, batch_size=self.batch_size, max_length=self.max_length,
                       show_progress=False) if self.pos else None
        return toks, pos


def _iter_clean_paragraphs(csv_path: Path) -> Iterable[dict[str, str]]:
    with open(csv_path, encoding="utf-8-sig", newline="") as f:
        for row in csv.DictReader(f):
            if row.get("in_clean") == "1" and row.get("text"):
                yield row


def segment_corpus(ws: Workspace, cfg: dict[str, Any], *, segmenter: Any = None, model: str | None = None,
                   device: int | None = None, progress: Progress = _noop) -> dict[str, Any]:
    """對 build 產生的 clean 段落斷詞，輸出每份報告的 segmented.txt 與整體 corpus_tokens.jsonl。"""
    out = ws.output
    para_csv = out / "corpus_paragraphs.csv"
    if not para_csv.exists():
        raise FileNotFoundError("找不到 corpus_paragraphs.csv，請先執行 build")
    seg = segmenter or CkipSegmenter(cfg, model=model, device=device)
    terms = term_index(load_terms(ws.root))
    by_report: dict[str, list[dict[str, str]]] = {}
    for row in _iter_clean_paragraphs(para_csv):
        by_report.setdefault(row["report_id"], []).append(row)
    total = len(by_report)
    progress(0, total, f"斷詞：{total} 份報告")
    n_tokens = 0
    with open(out / "corpus_tokens.jsonl", "w", encoding="utf-8", errors="replace") as fj:
        for i, (rid, rows) in enumerate(sorted(by_report.items()), 1):
            texts = [r["text"] for r in rows]
            toks, pos = seg(texts)
            rdir = out / "reports" / rid
            rdir.mkdir(parents=True, exist_ok=True)
            with open(rdir / "segmented.txt", "w", encoding="utf-8", errors="replace") as fs:
                for k, (r, t) in enumerate(zip(rows, toks)):
                    merged = merge_terms([x for x in t if x.strip()], terms)
                    n_tokens += len(merged)
                    fs.write(" ".join(merged) + "\n")
                    rec = {"report_id": rid, "page": int(r["page"]), "block_idx": int(r["block_idx"]),
                           "block_type": r["block_type"], "tokens": merged}
                    if pos is not None:
                        rec["pos_raw"] = list(zip(t, pos[k]))
                    fj.write(json.dumps(rec, ensure_ascii=False) + "\n")
            progress(i, total, rid)
    info = {"reports": total, "tokens": n_tokens, "model": getattr(seg, "model", "custom"),
            "device": getattr(seg, "device", None), "terms": len(terms)}
    (out / "segment_manifest.json").write_text(json.dumps(info, ensure_ascii=False, indent=2), encoding="utf-8", errors="replace")
    return info
