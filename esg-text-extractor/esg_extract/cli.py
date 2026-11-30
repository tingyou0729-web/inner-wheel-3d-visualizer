"""命令列介面。

    python -m esg_extract scan <PDF資料夾>        # 免費：抽文字層、判斷哪些頁要 OCR、估算費用
    python -m esg_extract ocr-local                # 免費：本機 RapidOCR
    python -m esg_extract pilot --n 30             # 約 US$1：抽樣比較 Claude 模型與 RapidOCR
    python -m esg_extract claude-submit            # 送出可疑頁（Batch 半價，受每月預算限制）
    python -m esg_extract claude-collect           # 收回結果
    python -m esg_extract build                    # 組裝語料
    python -m esg_extract segment                  # CKIP 斷詞
    python -m esg_extract run <PDF資料夾>          # scan + ocr-local + build（不花錢）
    python -m esg_extract gui                      # 開啟瀏覽器介面
"""

from __future__ import annotations

import argparse
import json
import sys
import time
from pathlib import Path

from .config import load_config
from .store import Workspace


class _Bar:
    """簡單的終端機進度列（不依賴 tqdm 也能用）。"""

    def __init__(self, label: str):
        self.label = label
        self.t0 = time.time()
        self.last = 0.0

    def __call__(self, done: int, total: int, msg: str) -> None:
        now = time.time()
        if done not in (0, total) and now - self.last < 0.5:
            return
        self.last = now
        pct = f"{100 * done / total:5.1f}%" if total else "  -  "
        eta = ""
        if total and done:
            rem = (now - self.t0) / done * (total - done)
            eta = f" 剩餘約 {rem / 60:.1f} 分" if rem > 60 else f" 剩餘約 {rem:.0f} 秒"
        sys.stdout.write(f"\r[{self.label}] {pct} {done}/{total}{eta}  {msg[:50]:<50}")
        sys.stdout.flush()
        if total and done >= total:
            sys.stdout.write("\n")


def _print(obj) -> None:
    print(json.dumps(obj, ensure_ascii=False, indent=2, default=str))


def _print_summary(s: dict) -> None:
    print(f"\n報告書：{s['docs_ok']} 份可讀（錯誤 {s['docs_error']} 份），共 {s['pages']} 頁")
    print(f"需要 OCR 的頁：{s['pages_need_ocr']}（原因：{s['need_ocr_reasons']}）")
    print(f"本機 OCR 完成：{s['pages_ocr_done']}，可疑頁：{s['pages_suspicious']}，"
          f"Claude 完成：{s['pages_claude_done']}，待送 Claude：{s['pages_claude_pending']}")
    print(f"費用估算（{s['estimate_note']}，{s['estimate_basis_pages']} 頁，Batch 半價）：")
    for m, e in s["cost_estimates"].items():
        print(f"  {m:<20} 約 US${e['usd']:>9.2f}（每千頁 US${e['usd_per_1000_pages']:.2f}）")


def main(argv: list[str] | None = None) -> None:
    ap = argparse.ArgumentParser(prog="esg-extract", description="台灣永續報告書文字擷取工具")
    ap.add_argument("--work", default="esg_work", help="工作資料夾（狀態庫與輸出都放這裡），預設 ./esg_work")
    ap.add_argument("--config", default=None, help="設定檔路徑，預設讀取目前目錄的 config.toml（若存在）")
    sub = ap.add_subparsers(dest="cmd", required=True)

    p = sub.add_parser("scan", help="掃描 PDF：抽文字層並判斷每頁是否需要 OCR（免費）")
    p.add_argument("pdf_dir")
    p.add_argument("--workers", type=int, default=1)

    p = sub.add_parser("ocr-local", help="本機 RapidOCR（免費）")
    p.add_argument("--workers", type=int, default=None)
    p.add_argument("--limit", type=int, default=None, help="最多處理幾頁（測試用）")

    sub.add_parser("summary", help="顯示目前進度與費用估算")

    p = sub.add_parser("pilot", help="抽樣比較 Claude 模型與 RapidOCR（一般價，約 US$1）")
    p.add_argument("--n", type=int, default=30)
    p.add_argument("--models", default=None, help="逗號分隔，例如 claude-sonnet-5-5,claude-haiku-5-5")
    p.add_argument("--seed", type=int, default=42)

    p = sub.add_parser("claude-submit", help="把可疑頁送 Claude（預設 Batch 半價）")
    p.add_argument("--budget", type=float, default=None, help="這次最多花多少美元（仍受每月預算限制）")
    p.add_argument("--model", default=None)
    p.add_argument("--max-pages", type=int, default=None)
    p.add_argument("--dry-run", action="store_true", help="只估算不送出")
    p.add_argument("--sync", action="store_true", help="直接呼叫（一般價、立即完成），適合少量頁面")
    p.add_argument("--all-ocr-pages", action="store_true", help="不只可疑頁，所有 OCR 頁都送")

    sub.add_parser("claude-status", help="查看 batch 狀態與本期花費")

    p = sub.add_parser("claude-collect", help="收回已完成的 batch 結果")
    p.add_argument("--wait", action="store_true", help="等到所有 batch 完成為止")
    p.add_argument("--poll", type=int, default=60)

    p = sub.add_parser("build", help="組裝語料並輸出")

    p = sub.add_parser("segment", help="CKIP 斷詞（需先 build，且安裝 .[ckip]）")
    p.add_argument("--model", default=None, help="bert-base / albert-base / albert-tiny")
    p.add_argument("--device", type=int, default=None, help="-1=CPU，0=第一張 GPU；預設自動")

    p = sub.add_parser("run", help="scan + ocr-local + build（不花錢）")
    p.add_argument("pdf_dir")
    p.add_argument("--workers", type=int, default=1)

    p = sub.add_parser("gui", help="開啟瀏覽器介面")
    p.add_argument("--port", type=int, default=8501)

    args = ap.parse_args(argv)
    cfg = load_config(args.config)

    if args.cmd == "gui":
        import subprocess
        app = Path(__file__).with_name("app.py")
        cmd = [sys.executable, "-m", "streamlit", "run", str(app), "--server.port", str(args.port),
               "--server.maxUploadSize", "2000", "--", "--work", args.work]
        if args.config:
            cmd += ["--config", args.config]
        raise SystemExit(subprocess.call(cmd))

    ws = Workspace(args.work)
    try:
        _dispatch(args, ws, cfg)
    except KeyboardInterrupt:
        print("\n已中斷。進度已保存，重新執行同一個指令會從中斷處接續。")
    except Exception as e:  # 把常見的 API 錯誤轉成看得懂的訊息
        name = type(e).__name__
        hints = {
            "AuthenticationError": "API 金鑰無效。請確認 ANTHROPIC_API_KEY（或 esg_work\\.env）是否正確。",
            "PermissionDeniedError": "這把金鑰沒有權限使用此模型或功能。",
            "RateLimitError": "觸發速率限制，請稍後再試（Batch 模式較不受影響）。",
            "NotFoundError": "找不到模型或 batch。請確認 config.toml 的模型名稱。",
        }
        msg = str(e)
        if "credit balance" in msg.lower():
            hint = "API 額度不足。請到 Claude Console 的 Billing 頁確認 Max 方案額度是否已領取／已用完。"
        elif name in hints:
            hint = hints[name]
        elif "ANTHROPIC_API_KEY" in msg or "api_key" in msg:
            hint = "尚未設定 API 金鑰：把金鑰寫進 esg_work\\.env（參考 .env.example）或設定環境變數 ANTHROPIC_API_KEY。"
        else:
            raise
        print(f"\n錯誤：{hint}\n（{name}: {msg[:300]}）")
        raise SystemExit(1)


def _dispatch(args, ws: Workspace, cfg: dict) -> None:
    from . import pipeline

    if args.cmd == "scan":
        s = pipeline.scan(args.pdf_dir, ws, cfg, workers=args.workers, progress=_Bar("掃描"))
        _print_summary(s)
        print(f"\n已產生 {ws.root / 'metadata_draft.csv'}：請確認代號/公司/年度後另存為 {ws.root / 'metadata.csv'}")
    elif args.cmd == "ocr-local":
        s = pipeline.ocr_local(ws, cfg, workers=args.workers, limit=args.limit, progress=_Bar("本機OCR"))
        _print_summary(s)
    elif args.cmd == "summary":
        _print_summary(pipeline.scan_summary(ws, cfg))
    elif args.cmd == "pilot":
        from .ocr.claude_batch import run_pilot
        models = args.models.split(",") if args.models else None
        _print(run_pilot(ws, cfg, n=args.n, models=models, seed=args.seed, progress=_Bar("試點")))
    elif args.cmd == "claude-submit":
        from .ocr.claude_batch import ClaudeTranscriber
        tr = ClaudeTranscriber(ws, cfg)
        _print(tr.submit(budget=args.budget, model=args.model, max_pages=args.max_pages, dry_run=args.dry_run,
                         sync=args.sync, include_all_ocr=args.all_ocr_pages, progress=_Bar("準備送出")))
    elif args.cmd == "claude-status":
        from .ocr.claude_batch import ClaudeTranscriber
        tr = ClaudeTranscriber(ws, cfg)
        _print({"period": tr.period(), "spent_usd": round(tr.spent(), 4), "reserved_usd": round(tr.reserved(), 4),
                "remaining_usd": round(tr.remaining_budget(), 4), "batches": tr.status()})
    elif args.cmd == "claude-collect":
        from .ocr.claude_batch import ClaudeTranscriber
        _print(ClaudeTranscriber(ws, cfg).collect(wait=args.wait, poll_seconds=args.poll, progress=_Bar("收回")))
    elif args.cmd == "build":
        _print(pipeline.build(ws, cfg, progress=_Bar("組裝")))
    elif args.cmd == "segment":
        from .segment import segment_corpus
        _print(segment_corpus(ws, cfg, model=args.model, device=args.device, progress=_Bar("斷詞")))
    elif args.cmd == "run":
        pipeline.scan(args.pdf_dir, ws, cfg, workers=args.workers, progress=_Bar("掃描"))
        pipeline.ocr_local(ws, cfg, progress=_Bar("本機OCR"))
        r = pipeline.build(ws, cfg, progress=_Bar("組裝"))
        _print_summary(pipeline.scan_summary(ws, cfg))
        _print(r)


if __name__ == "__main__":
    main()
