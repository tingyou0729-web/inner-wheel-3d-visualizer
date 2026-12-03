"""主流程：scan（文字層＋判斷）→ ocr-local（RapidOCR）→ build（組裝語料）。

- 以 PDF 內容的 SHA-1 當 doc_id：檔案改名或搬移也不會重做。
- 每頁結果存進 SQLite，中斷後重跑會自動跳過已完成的頁。
- 單一檔案出錯只記錄到 errors，不會讓整批停下來。
"""

from __future__ import annotations

import hashlib
import os
import traceback
from concurrent.futures import ProcessPoolExecutor, as_completed
from pathlib import Path
from typing import Any, Callable, Iterable

from . import __version__
from .metadata import combine_guesses, guess_from_content, guess_from_filename
from .models import PageResult
from .quality import assess_ocr, assess_text_layer, ocr_metrics, text_stats
from .store import Workspace
from .traditional import applies_to, count_changes, fix_lines, to_traditional


def apply_photo_text(page, pr: PageResult, cfg: dict[str, Any]) -> int:
    """標記照片裡的文字，並重新分段：照片文字獨立成 figure_text 區塊。"""
    from .layout import group_lines_into_blocks
    from .models import Block
    from .photo import mark_photo_lines

    lines = [ln for b in pr.blocks for ln in b.lines]
    n = mark_photo_lines(page, lines, cfg)
    normal = [ln for ln in lines if not ln.in_photo]
    photo = [ln for ln in lines if ln.in_photo]
    blocks = group_lines_into_blocks(normal, pr.source)
    # 狀態庫一律保留照片文字（標成 figure_text），drop 模式只在輸出時移除，之後改設定還能還原
    blocks += [Block(lines=[ln], source=pr.source, type="figure_text") for ln in photo]
    pr.blocks = blocks
    return n

STAGE_TL = "text_layer"
STAGE_OCR = "rapidocr"
STAGE_CLAUDE = "claude"
SCAN_VERSION = "tl-1"

Progress = Callable[[int, int, str], None]


def _noop(done: int, total: int, msg: str) -> None:  # pragma: no cover
    pass


def sha1_of(path: Path, chunk: int = 1 << 20) -> str:
    h = hashlib.sha1()
    with open(path, "rb") as f:
        while True:
            b = f.read(chunk)
            if not b:
                break
            h.update(b)
    return h.hexdigest()


def find_pdfs(folder: str | Path) -> list[Path]:
    folder = Path(folder)
    if folder.is_file():
        return [folder]
    return sorted(p for p in folder.rglob("*") if p.is_file() and p.suffix.lower() == ".pdf")


# ====================================================================== scan

def scan_document(path: str, cfg: dict[str, Any]) -> dict[str, Any]:
    """在 worker 行程中執行：抽一份 PDF 的文字層並判斷每頁是否需要 OCR。"""
    from .pdf_text import doc_info, extract_text_layer, ink_ratio, open_pdf

    p = Path(path)
    out: dict[str, Any] = {"path": str(p), "filename": p.name, "size": p.stat().st_size,
                           "mtime": p.stat().st_mtime}
    try:
        out["sha1"] = sha1_of(p)
        doc = open_pdf(p)
    except Exception as e:
        out["error"] = f"{type(e).__name__}: {e}"
        return out
    try:
        out["info"] = doc_info(doc)
        pages: list[tuple[int, dict]] = []
        first_text: list[str] = []
        for page in doc:
            try:
                pr = extract_text_layer(page, dedupe_iou=cfg["scan"]["dedupe_iou"])
                raw = "\n".join(b.raw_text() for b in pr.blocks)
                pr.metrics.update(text_stats(raw))
                ink = None
                if pr.metrics["n_chars"] < 200 or pr.metrics["image_coverage"] > 0.3:
                    ink = ink_ratio(page)
                    pr.metrics["ink_ratio"] = round(ink, 4)
                needs, reasons = assess_text_layer(pr, cfg, ink)
                pr.metrics["needs_ocr"] = needs
                pr.metrics["needs_ocr_reasons"] = reasons
                pr.engine = {"engine": "pymupdf", "scan_version": SCAN_VERSION}
                if page.number < 6:
                    first_text.append(raw)
                pages.append((pr.page_no, pr.to_dict()))
            except Exception as e:  # 單頁錯誤：記錄成需要 OCR
                pages.append((page.number + 1, PageResult(
                    page_no=page.number + 1, width=page.rect.width, height=page.rect.height,
                    source=STAGE_TL, metrics={"needs_ocr": True, "needs_ocr_reasons": ["text_layer_error"],
                                              "error": f"{type(e).__name__}: {e}"}).to_dict()))
        out["pages"] = pages
        out["first_text"] = "\n".join(first_text)[:20000]
    except Exception as e:
        out["error"] = f"{type(e).__name__}: {e}\n{traceback.format_exc(limit=3)}"
    finally:
        doc.close()
    return out


def _doc_id(sha1: str) -> str:
    return sha1[:16]


def _already_scanned(ws: Workspace, path: Path) -> bool:
    row = ws.conn().execute("SELECT * FROM docs WHERE path=? AND status='scanned' AND scan_version=?",
                            (str(path), SCAN_VERSION)).fetchone()
    if not row:
        return False
    import json
    info = json.loads(row["info"] or "{}")
    st = path.stat()
    return row["size"] == st.st_size and abs(info.get("mtime", 0) - st.st_mtime) < 1


def _store_scan(ws: Workspace, res: dict[str, Any], cfg: dict[str, Any]) -> str | None:
    if res.get("error") and not res.get("sha1"):
        ws.log_error(None, res["path"], "scan", res["error"])
        return None
    doc_id = _doc_id(res["sha1"])
    if res.get("error"):
        ws.upsert_doc(doc_id, path=res["path"], filename=res["filename"], sha1=res["sha1"],
                      size=res["size"], status="error", error=res["error"], scan_version=SCAN_VERSION,
                      info={"mtime": res["mtime"]})
        ws.log_error(doc_id, res["path"], "scan", res["error"])
        return doc_id
    fn = guess_from_filename(res["filename"], cfg["metadata"]["filename_patterns"])
    ct = guess_from_content(res.get("first_text", ""))
    guess = combine_guesses(fn, ct)
    info = dict(res.get("info", {}))
    info["mtime"] = res["mtime"]
    ws.put_pages(doc_id, STAGE_TL, SCAN_VERSION, res["pages"])
    ws.upsert_doc(doc_id, path=res["path"], filename=res["filename"], sha1=res["sha1"], size=res["size"],
                  n_pages=len(res["pages"]), status="scanned", error=None, scan_version=SCAN_VERSION,
                  info=info, guess=guess)
    return doc_id


def _run_pool(func: Callable, jobs: list[tuple], workers: int) -> Iterable[tuple[tuple, Any]]:
    if workers <= 1 or len(jobs) <= 1:
        for job in jobs:
            yield job, func(*job)
        return
    with ProcessPoolExecutor(max_workers=workers) as ex:
        futs = {ex.submit(func, *job): job for job in jobs}
        for fut in as_completed(futs):
            job = futs[fut]
            try:
                yield job, fut.result()
            except Exception as e:  # worker 崩潰
                yield job, {"path": job[0], "filename": Path(job[0]).name, "error": f"worker crash: {e}"}


def scan(pdf_dir: str | Path, ws: Workspace, cfg: dict[str, Any], *, workers: int = 1,
         progress: Progress = _noop) -> dict[str, Any]:
    pdfs = find_pdfs(pdf_dir)
    todo = [p for p in pdfs if not _already_scanned(ws, p)]
    skipped = len(pdfs) - len(todo)
    done = 0
    progress(0, len(todo), f"共 {len(pdfs)} 份 PDF，{skipped} 份已掃描過")
    for job, res in _run_pool(scan_document, [(str(p), cfg) for p in todo], workers):
        try:
            _store_scan(ws, res, cfg)
        except Exception as e:                      # 存檔失敗也只記錄這一份，繼續下一份
            ws.log_error(None, job[0], "scan-store", f"{type(e).__name__}: {e}\n{traceback.format_exc(limit=3)}")
        done += 1
        progress(done, len(todo), Path(job[0]).name)
    write_metadata_draft(ws)
    return scan_summary(ws, cfg)


def write_metadata_draft(ws: Workspace) -> Path:
    import json
    from .metadata import read_metadata_csv, write_metadata_csv

    confirmed = read_metadata_csv(ws.root / "metadata.csv")
    rows = []
    for d in ws.docs():
        g = json.loads(d["guess"] or "{}")
        row = {"doc_id": d["doc_id"], "filename": d["filename"], "stock_code": g.get("stock_code", ""),
               "company": g.get("company", ""), "report_year": g.get("report_year", ""),
               "language": g.get("language", ""), "industry": "", "confirmed": "",
               "guess_source": g.get("guess_source", ""), "guess_note": g.get("guess_note", "")}
        c = confirmed.get(d["doc_id"]) or confirmed.get(d["filename"])
        if c:
            row.update({k: v for k, v in c.items() if k in row and v})
        rows.append(row)
    path = ws.root / "metadata_draft.csv"
    write_metadata_csv(path, rows)
    return path


# ====================================================================== 統計

def page_states(ws: Workspace, doc_id: str | None = None) -> dict[tuple[str, int], dict[str, Any]]:
    """每頁目前的狀態（只讀輕量 meta，不解析整頁內容）。鍵為 (doc_id, page_no)。"""
    import json
    st: dict[tuple[str, int], dict[str, Any]] = {}
    for r in ws.page_meta_rows(doc_id=doc_id):
        s = st.setdefault((r["doc_id"], r["page_no"]), {})
        m = json.loads(r["meta"] or "{}")
        if r["stage"] == STAGE_TL:
            s["needs_ocr"] = m.get("needs_ocr", False)
            s["needs_ocr_reasons"] = m.get("reasons", [])
            s["width"], s["height"] = m.get("w"), m.get("h")
        elif r["stage"] == STAGE_OCR:
            s["ocr_done"] = True
            s["ocr_version"] = r["version"]
            s["suspicious"] = m.get("suspicious", False)
            s["suspicious_reasons"] = m.get("reasons", [])
        elif r["stage"] == STAGE_CLAUDE:
            s["claude_status"] = m.get("status")
            s["claude_attempts"] = m.get("attempts", 0)
    return st


def scan_summary(ws: Workspace, cfg: dict[str, Any]) -> dict[str, Any]:
    from .ocr.claude_sub import estimate_tokens

    docs = ws.docs()
    ok_ids = {d["doc_id"] for d in docs if d["status"] == "scanned"}
    n_pages = needs = ocr_done = suspicious = claude_done = 0
    reasons: dict[str, int] = {}
    for (doc_id, _p), s in page_states(ws).items():
        if doc_id not in ok_ids or "needs_ocr" not in s:
            continue
        n_pages += 1
        if not s.get("needs_ocr"):
            continue
        needs += 1
        for r in s.get("needs_ocr_reasons", []):
            reasons[r] = reasons.get(r, 0) + 1
        ocr_done += int(bool(s.get("ocr_done")))
        suspicious += int(bool(s.get("suspicious")))
        claude_done += int(s.get("suspicious", False) and s.get("claude_status") == "ok")
    pending_claude = max(suspicious - claude_done, 0)
    est_basis = pending_claude if ocr_done >= needs else max(needs - ocr_done, 0) + pending_claude
    return {
        "docs": len(docs),
        "docs_ok": sum(1 for d in docs if d["status"] == "scanned"),
        "docs_error": sum(1 for d in docs if d["status"] == "error"),
        "pages": n_pages,
        "pages_need_ocr": needs,
        "need_ocr_reasons": reasons,
        "pages_ocr_done": ocr_done,
        "pages_suspicious": suspicious,
        "pages_claude_done": claude_done,
        "pages_claude_pending": pending_claude,
        "estimate_basis_pages": est_basis,
        "estimate_note": ("已完成本機 OCR：以「可疑頁」估算" if ocr_done >= needs
                          else "本機 OCR 尚未完成：以「全部需 OCR 頁」當上限估算"),
        "claude_estimate": estimate_tokens(est_basis, cfg),
    }


# ====================================================================== ocr-local

_ENGINE = None


def _get_engine(cfg: dict[str, Any]):
    global _ENGINE
    if _ENGINE is None:
        from .ocr.rapid import RapidEngine
        _ENGINE = RapidEngine(cfg)
    return _ENGINE


def ocr_document(path: str, page_nos: list[int], cfg: dict[str, Any]) -> dict[str, Any]:
    """在 worker 行程中執行：對指定頁做 RapidOCR。"""
    from .pdf_text import ink_ratio, open_pdf, render_page

    out: dict[str, Any] = {"path": path, "pages": [], "errors": []}
    try:
        eng = _get_engine(cfg)
        out["version"] = eng.cache_tag()
        doc = open_pdf(path)
    except Exception as e:
        out["error"] = f"{type(e).__name__}: {e}"
        return out
    try:
        for pno in page_nos:
            try:
                page = doc[pno - 1]
                img, scale = render_page(page, dpi=cfg["ocr"]["dpi"])
                pr = eng.ocr(img, scale, pno, page.rect.width, page.rect.height)
                fixed = fix_lines([ln for b in pr.blocks for ln in b.lines], cfg, "rapidocr")
                apply_photo_text(page, pr, cfg)
                ink = ink_ratio(page)
                m = ocr_metrics(pr, scale)          # 簡繁修正後才判斷是否可疑（只剩真的無法修正的簡體字才算）
                susp, reasons = assess_ocr(m, cfg, ink)
                m.update({"ink_ratio": round(ink, 4), "suspicious": susp, "suspicious_reasons": reasons,
                          "trad_fixes": fixed})
                pr.metrics = m
                out["pages"].append((pno, pr.to_dict()))
            except Exception as e:
                out["errors"].append((pno, f"{type(e).__name__}: {e}"))
    finally:
        doc.close()
    return out


def ocr_local(ws: Workspace, cfg: dict[str, Any], *, workers: int | None = None, limit: int | None = None,
              progress: Progress = _noop) -> dict[str, Any]:
    workers = workers or int(cfg["ocr"].get("workers", 1))
    version = _get_engine(cfg).cache_tag() if workers <= 1 else None
    jobs: list[tuple[str, list[int], dict]] = []
    doc_of_path: dict[str, str] = {}
    total_pages = 0
    states = page_states(ws)
    by_doc: dict[str, list[int]] = {}
    for (doc_id, pno), s in sorted(states.items()):
        if s.get("needs_ocr") and (not s.get("ocr_done") or (version and s.get("ocr_version") != version)):
            by_doc.setdefault(doc_id, []).append(pno)
    for d in ws.docs("scanned"):
        need = by_doc.get(d["doc_id"], [])
        if limit is not None:
            need = need[:max(0, limit - total_pages)]
        if not need:
            continue
        # 大檔切成 25 頁一組，讓進度與續跑更細
        for i in range(0, len(need), 25):
            jobs.append((d["path"], need[i:i + 25], cfg))
        doc_of_path[d["path"]] = d["doc_id"]
        total_pages += len(need)
        if limit is not None and total_pages >= limit:
            break
    done = 0
    progress(0, total_pages, f"需要本機 OCR 的頁數：{total_pages}")
    if workers > 1:
        threads = max(1, (os.cpu_count() or 2) // workers)
        cfg = {**cfg, "ocr": {**cfg["ocr"], "threads": threads}}
        jobs = [(j[0], j[1], cfg) for j in jobs]
    for job, res in _run_pool(ocr_document, jobs, workers):
        doc_id = doc_of_path[job[0]]
        if res.get("error"):
            ws.log_error(doc_id, job[0], "ocr-local", res["error"])
        else:
            try:
                ws.put_pages(doc_id, STAGE_OCR, res["version"], res["pages"])
            except Exception as e:
                ws.log_error(doc_id, job[0], "ocr-store", f"{type(e).__name__}: {e}")
            for pno, msg in res.get("errors", []):
                ws.log_error(doc_id, job[0], "ocr-local", msg, pno)
        done += len(job[1])
        progress(done, total_pages, Path(job[0]).name)
    return scan_summary(ws, cfg)


def recheck_ocr(ws: Workspace, cfg: dict[str, Any], *, progress: Progress = _noop) -> dict[str, Any]:
    """不重新辨識，直接用目前設定重新整理已完成的本機 OCR 結果：
    套用簡繁修正、標記照片裡的文字，並重新判斷哪些頁可疑。"""
    scale = cfg["ocr"]["dpi"] / 72.0
    docs = ws.docs("scanned")
    summary = {"pages": 0, "chars_fixed": 0, "photo_lines": 0, "suspicious_before": 0, "suspicious_after": 0}
    from .pdf_text import open_pdf

    for i, d in enumerate(docs, 1):
        ocr = ws.get_pages(d["doc_id"], STAGE_OCR)
        if not ocr:
            progress(i, len(docs), d["filename"])
            continue
        try:
            pdf = open_pdf(d["path"])
        except Exception as e:                     # 找不到原始 PDF 時只做簡繁修正
            ws.log_error(d["doc_id"], d["path"], "ocr-recheck", f"{type(e).__name__}: {e}")
            pdf = None
        versions = ws.page_versions(d["doc_id"], STAGE_OCR)
        updated: dict[str, list[tuple[int, dict]]] = {}
        for pno, data in ocr.items():
            pr = PageResult.from_dict(data)
            old = pr.metrics or {}
            fixed = fix_lines([ln for b in pr.blocks for ln in b.lines], cfg, "rapidocr")
            if pdf is not None:
                summary["photo_lines"] += apply_photo_text(pdf[pno - 1], pr, cfg)
            ink = old.get("ink_ratio")
            m = ocr_metrics(pr, scale)
            susp, reasons = assess_ocr(m, cfg, ink)
            m.update({"ink_ratio": ink, "suspicious": susp, "suspicious_reasons": reasons,
                      "trad_fixes": int(old.get("trad_fixes", 0)) + fixed})
            pr.metrics = m
            summary["pages"] += 1
            summary["chars_fixed"] += fixed
            summary["suspicious_before"] += int(bool(old.get("suspicious")))
            summary["suspicious_after"] += int(susp)
            updated.setdefault(versions.get(pno, "recheck"), []).append((pno, pr.to_dict()))
        if pdf is not None:
            pdf.close()
        for version, items in updated.items():
            ws.put_pages(d["doc_id"], STAGE_OCR, version, items)
        progress(i, len(docs), d["filename"])
    return summary


# ====================================================================== build

def assemble_document(ws: Workspace, doc_row, cfg: dict[str, Any]) -> list[PageResult]:
    """為每頁選定最終來源，並做版面排序、正規化、樣板標記、頁面分類。"""
    from .boilerplate import assign_block_types, classify_pages, mark_headers_footers
    from .layout import order_blocks
    from .normalize import join_lines, normalize_text

    doc_id = doc_row["doc_id"]
    tl = ws.get_pages(doc_id, STAGE_TL)
    ocr = ws.get_pages(doc_id, STAGE_OCR)
    cl = ws.get_pages(doc_id, STAGE_CLAUDE)
    spread_ratio = cfg["scan"]["spread_aspect_ratio"]
    pages: list[PageResult] = []
    for pno in sorted(tl):
        t = PageResult.from_dict(tl[pno])
        needs = t.metrics.get("needs_ocr", False)
        chosen: PageResult
        flags: list[str] = []
        if not needs:
            chosen = t
        elif pno in cl and cl[pno].get("status") == "ok":
            chosen = PageResult.from_dict(cl[pno]["result"])
            flags += cl[pno].get("flags", [])
        elif pno in ocr:
            chosen = PageResult.from_dict(ocr[pno])
            if ocr[pno]["metrics"].get("suspicious"):
                flags.append("suspicious_not_verified")
            if pno in cl and cl[pno].get("status") not in (None, "ok"):
                flags.append(f"claude_{cl[pno].get('status')}")
        else:
            chosen = t
            flags.append("ocr_pending")
        chosen.metrics = {**t.metrics, **{f"ocr_{k}" if not k.startswith("ocr_") else k: v
                                          for k, v in (ocr.get(pno, {}).get("metrics", {}) or {}).items()}}
        if pno in cl:
            chosen.metrics["claude_status"] = cl[pno].get("status")
            chosen.metrics.update(cl[pno].get("check", {}))
        chosen.flags = list(dict.fromkeys(t.flags + flags))
        if chosen.source in ("text_layer", "rapidocr"):
            chosen.blocks = order_blocks(chosen.blocks, chosen.width, chosen.height, spread_ratio=spread_ratio)
        trad_fixes = 0
        for blk in chosen.blocks:
            if blk.source == "claude" and blk.type == "table":
                text = normalize_text(blk.raw_text())      # 表格保留換行
            elif blk.source == "claude":
                text = normalize_text(join_lines(blk.raw_text().split("\n")))
            else:
                text = normalize_text(join_lines([ln.text for ln in blk.lines]))
            if applies_to(cfg, blk.source):
                new = to_traditional(text)
                trad_fixes += count_changes(text, new)
                text = new
            blk.text = text
        if chosen.source == "rapidocr":                  # 加上 OCR 階段已修正的字數
            trad_fixes += int(chosen.metrics.get("ocr_trad_fixes", 0) or 0)
        chosen.metrics["trad_fixes"] = trad_fixes
        chosen.blocks = [b for b in chosen.blocks if b.text]
        if cfg["photo_text"].get("mode", "tag") == "drop":
            chosen.blocks = [b for b in chosen.blocks if not (b.lines and all(ln.in_photo for ln in b.lines))]
        pages.append(chosen)
    mark_headers_footers([p for p in pages if p.source != "claude"], cfg)
    for p in pages:
        assign_block_types(p, cfg)
    for p, sec in zip(pages, classify_pages(pages)):
        p.metrics["section_type"] = sec
    return pages


def build(ws: Workspace, cfg: dict[str, Any], *, progress: Progress = _noop) -> dict[str, Any]:
    from .export import Exporter

    docs = ws.docs("scanned")
    exporter = Exporter(ws, cfg)
    progress(0, len(docs), "組裝語料")
    for i, d in enumerate(docs, 1):
        try:
            pages = assemble_document(ws, d, cfg)
            exporter.add_document(d, pages)
        except Exception as e:
            ws.log_error(d["doc_id"], d["path"], "build", f"{type(e).__name__}: {e}\n{traceback.format_exc(limit=4)}")
        progress(i, len(docs), d["filename"])
    return exporter.finish(tool_version=__version__)
