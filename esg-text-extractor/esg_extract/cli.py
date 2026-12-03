"""命令列介面。

    python -m esg_extract scan <PDF資料夾>        # 抽文字層、判斷哪些頁要 OCR
    python -m esg_extract ocr-local                # 本機 RapidOCR
    python -m esg_extract claude-login             # 用你的 Claude Pro 帳號登入（只需一次）
    python -m esg_extract pilot --n 10             # 抽樣比較 Claude 模型與 RapidOCR（用訂閱用量）
    python -m esg_extract claude-run [--wait]      # 可疑頁送 Claude（用訂閱用量，撞上限可自動等待）
    python -m esg_extract build                    # 組裝語料
    python -m esg_extract segment                  # CKIP 斷詞
    python -m esg_extract run <PDF資料夾>          # scan + ocr-local + build（不用 Claude）
    python -m esg_extract gui                      # 開啟瀏覽器介面
"""

from __future__ import annotations

import argparse
import json
import sys
import time
from pathlib import Path

from . import __version__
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
    e = s["claude_estimate"]
    print(f"送 Claude 的預估（{s['estimate_note']}）：{e['pages']} 頁，約 {e['total_tokens']:,} tokens"
          f"（每頁約 {e['input_tokens_per_page'] + e['output_tokens_per_page']:,}；訂閱用量官方未公布換算）")


def main(argv: list[str] | None = None) -> None:
    ap = argparse.ArgumentParser(prog="esg-extract", description="台灣永續報告書文字擷取工具")
    ap.add_argument("--work", default="esg_work", help="工作資料夾（狀態庫與輸出都放這裡），預設 ./esg_work")
    ap.add_argument("--config", default=None, help="設定檔路徑，預設讀取目前目錄的 config.toml（若存在）")
    ap.add_argument("--version", action="version",
                    version=f"esg-text-extractor {__version__}（Claude：訂閱模式，指令 claude-login / claude-run）")
    sub = ap.add_subparsers(dest="cmd", required=True)

    p = sub.add_parser("scan", help="掃描 PDF：抽文字層並判斷每頁是否需要 OCR（免費）")
    p.add_argument("pdf_dir")
    p.add_argument("--workers", type=int, default=1)

    p = sub.add_parser("ocr-local", help="本機 RapidOCR（免費）")
    p.add_argument("--workers", type=int, default=None)
    p.add_argument("--limit", type=int, default=None, help="最多處理幾頁（測試用）")
    p.add_argument("--recheck", action="store_true",
                   help="不重新辨識，只對已完成的 OCR 結果套用簡繁修正、標記照片文字並重新判斷可疑頁")

    sub.add_parser("summary", help="顯示目前進度與用量估算")

    sub.add_parser("claude-login", help="用 Claude Pro／Max 帳號登入（會開瀏覽器，只需一次）")
    sub.add_parser("claude-check", help="檢查 Claude 登入狀態（不消耗用量）")

    p = sub.add_parser("pilot", help="抽樣比較 Claude 模型與 RapidOCR（會用掉訂閱用量）")
    p.add_argument("--n", type=int, default=10)
    p.add_argument("--models", default=None, help="逗號分隔，例如 claude-sonnet-5-5,claude-haiku-5-5")
    p.add_argument("--seed", type=int, default=42)

    p = sub.add_parser("claude-run", help="把可疑頁送 Claude 轉錄（用訂閱用量）")
    p.add_argument("--model", default=None, help="預設讀 config.toml，例如 claude-sonnet-5-5 或 claude-haiku-5-5")
    p.add_argument("--max-pages", type=int, default=None, help="這次最多處理幾頁")
    p.add_argument("--wait", action="store_true", help="撞到用量上限時等到重置後自動接續")
    p.add_argument("--all-ocr-pages", action="store_true", help="不只可疑頁，所有 OCR 頁都送")

    sub.add_parser("claude-status", help="查看待處理頁數、今日用量與最近一次用量上限")

    p = sub.add_parser("build", help="組裝語料並輸出")

    p = sub.add_parser("segment", help="CKIP 斷詞（需先 build，且安裝 .[ckip]）")
    p.add_argument("--model", default=None, help="bert-base / albert-base / albert-tiny")
    p.add_argument("--device", type=int, default=None, help="-1=CPU，0=第一張 GPU；預設自動")

    p = sub.add_parser("run", help="scan + ocr-local + build（不用 Claude）")
    p.add_argument("pdf_dir")
    p.add_argument("--workers", type=int, default=1)

    p = sub.add_parser("gui", help="開啟瀏覽器介面")
    p.add_argument("--port", type=int, default=8501)

    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(errors="replace")
        except (AttributeError, ValueError):
            pass
    args = ap.parse_args(argv)
    try:
        cfg = load_config(args.config)
    except (FileNotFoundError, ValueError) as e:
        print(f"錯誤：{e}")
        raise SystemExit(1)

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
    except Exception as e:  # 把常見錯誤轉成看得懂的訊息
        name = type(e).__name__
        if name == "NotLoggedIn":
            hint = f"{e}\n請先執行：python -m esg_extract claude-login"
        elif name in ("CLINotFoundError", "CLIConnectionError"):
            hint = "找不到或無法啟動 Claude Code。請重新安裝：pip install -U claude-agent-sdk"
        else:
            raise
        print(f"\n錯誤：{hint}")
        raise SystemExit(1)


def _dispatch(args, ws: Workspace, cfg: dict) -> None:
    from . import pipeline

    if args.cmd == "scan":
        s = pipeline.scan(args.pdf_dir, ws, cfg, workers=args.workers, progress=_Bar("掃描"))
        _print_summary(s)
        print(f"\n已產生 {ws.root / 'metadata_draft.csv'}：請確認代號/公司/年度後另存為 {ws.root / 'metadata.csv'}")
    elif args.cmd == "ocr-local":
        if args.recheck:
            r = pipeline.recheck_ocr(ws, cfg, progress=_Bar("重新檢查"))
            print(f"\n重新檢查 {r['pages']} 頁：修正簡體字 {r['chars_fixed']} 個；照片裡的文字 {r['photo_lines']} 行；"
                  f"可疑頁 {r['suspicious_before']} → {r['suspicious_after']}")
            print("請再執行 build 讓輸出檔套用修正。")
        else:
            s = pipeline.ocr_local(ws, cfg, workers=args.workers, limit=args.limit, progress=_Bar("本機OCR"))
            _print_summary(s)
    elif args.cmd == "summary":
        _print_summary(pipeline.scan_summary(ws, cfg))
    elif args.cmd == "claude-login":
        from .ocr.claude_sub import auth_status, login
        print("即將開啟瀏覽器，請用你的 Claude 帳號（Pro／Max）登入。登入的是訂閱，不是 API。")
        login(cfg)
        _print(auth_status(cfg))
    elif args.cmd == "claude-check":
        from .ocr.claude_sub import API_KEY_VARS, auth_status
        import os
        st = auth_status(cfg)
        _print(st)
        if [k for k in API_KEY_VARS if os.environ.get(k)]:
            print("注意：環境中有 ANTHROPIC_API_KEY／ANTHROPIC_AUTH_TOKEN。本工具執行 Claude 時會自動移除，"
                  "確保使用訂閱用量而不是 API 計費。")
        if not st.get("loggedIn"):
            print("尚未登入，請執行：python -m esg_extract claude-login")
    elif args.cmd == "pilot":
        from .ocr.claude_sub import run_pilot
        models = args.models.split(",") if args.models else None
        _print(run_pilot(ws, cfg, n=args.n, models=models, seed=args.seed, progress=_Bar("試點")))
    elif args.cmd == "claude-run":
        from .ocr.claude_sub import SubscriptionTranscriber
        res = SubscriptionTranscriber(ws, cfg).run(model=args.model, max_pages=args.max_pages, wait=args.wait,
                                                    include_all_ocr=args.all_ocr_pages, progress=_Bar("Claude"))
        _print(res)
        if res.get("removed_env"):
            print(f"（已在本次執行中移除 {', '.join(res['removed_env'])}，以確保使用訂閱用量）")
        if res.get("stopped"):
            print(f"\n{res['stopped']}。進度已保存，重置後再執行同一個指令即可接續"
                  "（或加上 --wait 讓程式自動等待）。")
    elif args.cmd == "claude-status":
        from .ocr.claude_sub import SubscriptionTranscriber
        _print(SubscriptionTranscriber(ws, cfg).status())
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
