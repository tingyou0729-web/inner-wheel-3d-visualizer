"""Streamlit 瀏覽器介面：python -m esg_extract gui

大量（數百份以上）處理建議用命令列；介面適合少量處理、確認中繼資料與檢查品質。
"""

from __future__ import annotations

import argparse
import json
import os
import sys
from pathlib import Path

import pandas as pd
import streamlit as st
import streamlit.components.v1 as components

from esg_extract import pipeline
from esg_extract.config import load_config
from esg_extract.store import Workspace


def _args() -> argparse.Namespace:
    ap = argparse.ArgumentParser()
    ap.add_argument("--work", default="esg_work")
    ap.add_argument("--config", default=None)
    args, _ = ap.parse_known_args(sys.argv[1:])
    return args


ARGS = _args()
st.set_page_config(page_title="永續報告書文字擷取", page_icon="📄", layout="wide")


@st.cache_resource
def get_ws(path: str) -> Workspace:
    return Workspace(path)


def progress_cb(label: str):
    bar = st.progress(0.0, text=label)

    def cb(done: int, total: int, msg: str) -> None:
        frac = done / total if total else 1.0
        bar.progress(min(max(frac, 0.0), 1.0), text=f"{label}：{done}/{total}　{msg}")

    return cb


def show_summary(s: dict) -> None:
    c = st.columns(5)
    c[0].metric("報告書", f"{s['docs_ok']}", help=f"讀取失敗 {s['docs_error']} 份")
    c[1].metric("總頁數", f"{s['pages']:,}")
    c[2].metric("需要 OCR", f"{s['pages_need_ocr']:,}")
    c[3].metric("可疑頁（送 Claude）", f"{s['pages_suspicious']:,}")
    c[4].metric("Claude 已完成", f"{s['pages_claude_done']:,}")
    if s["need_ocr_reasons"]:
        st.caption("需要 OCR 的原因：" + "、".join(f"{REASONS.get(k, k)} {v}" for k, v in s["need_ocr_reasons"].items()))
    e = s["claude_estimate"]
    st.caption(f"送 Claude 的預估（{s['estimate_note']}）：{e['pages']:,} 頁，約 {e['total_tokens']:,} tokens"
               f"（每頁約 {e['input_tokens_per_page'] + e['output_tokens_per_page']:,}）。"
               "扣的是你的 Claude 訂閱用量；官方未公布用量與 tokens 的換算，實際能處理幾頁請用試點觀察。")


REASONS = {"no_text_layer": "沒有文字層", "garbled_bad_chars": "亂碼字元", "garbled_weird_chars": "異常文字系統",
           "garbled_ascii": "ASCII 亂碼", "image_page": "圖片頁", "existing_ocr_layer": "掃描檔舊 OCR 層",
           "text_layer_error": "文字層讀取錯誤"}

# ---------------------------------------------------------------- 側欄
st.sidebar.title("📄 永續報告書文字擷取")


def _disk_version() -> str | None:
    """讀取磁碟上的版本號，用來偵測「檔案已更新但伺服器還在跑舊程式」。"""
    import re
    import esg_extract
    try:
        m = re.search(r'__version__ = "([^"]+)"', Path(esg_extract.__file__).read_text("utf-8"))
        return m.group(1) if m else None
    except OSError:
        return None


_running = __import__("esg_extract").__version__
_on_disk = _disk_version()
st.sidebar.caption(f"版本 {_running}")
if _on_disk and _on_disk != _running:
    st.warning(f"程式檔案已更新為 {_on_disk}，但目前執行中的還是 {_running}。"
               "請關閉 run_gui.bat 的黑色視窗後重新開啟，新版才會生效。")
work = st.sidebar.text_input("工作資料夾", value=ARGS.work,
                             help="所有進度（state.sqlite）與輸出都放在這裡。換資料夾等於開新專案。")
cfg_path = st.sidebar.text_input("設定檔（可留空）", value=ARGS.config or "")
try:
    cfg = load_config(cfg_path or None)
except (FileNotFoundError, ValueError) as e:
    st.sidebar.error(str(e))
    st.stop()
ws = get_ws(work)
st.sidebar.caption(f"狀態庫：{ws.db_path}")

from esg_extract.ocr.claude_sub import (  # noqa: E402
    API_KEY_VARS, SubscriptionTranscriber, auth_status, run_pilot,
)

tr = SubscriptionTranscriber(ws, cfg)
cst = tr.status()
st.sidebar.markdown(f"**Claude（訂閱）**：待處理 {cst['pending_pages']:,} 頁｜今日 {cst['calls_today']} 次呼叫")
if cst.get("last_limit") and cst["last_limit"].get("resets_at_text"):
    st.sidebar.caption(f"最近一次撞到用量上限，重置時間：{cst['last_limit']['resets_at_text']}")

tab1, tab2, tab3, tab4, tab5 = st.tabs(["① 匯入與掃描", "② 本機 OCR", "③ Claude 處理難頁", "④ 品質檢查",
                                        "⑤ 匯出與斷詞"])

# ---------------------------------------------------------------- ① 掃描
with tab1:
    st.subheader("匯入 PDF 並掃描")
    st.write("讀取 PDF 文字層，判斷每一頁是否需要 OCR。已掃描過的檔案會自動跳過。")
    col_a, col_b = st.columns(2)
    with col_a:
        folder = st.text_input("方法一：PDF 所在資料夾（會包含子資料夾）", placeholder=r"例如 D:\永續報告書\2023")
        if st.button("掃描資料夾", type="primary", disabled=not folder):
            if not Path(folder).exists():
                st.error("找不到這個資料夾")
            else:
                s = pipeline.scan(folder, ws, cfg, progress=progress_cb("掃描"))
                st.success("掃描完成")
    with col_b:
        files = st.file_uploader("方法二：直接拖放 PDF", type=["pdf"], accept_multiple_files=True)
        if st.button("掃描上傳的檔案", disabled=not files):
            ws.uploads.mkdir(parents=True, exist_ok=True)
            for f in files:
                (ws.uploads / Path(f.name).name).write_bytes(f.getbuffer())
            pipeline.scan(ws.uploads, ws, cfg, progress=progress_cb("掃描"))
            st.success(f"已掃描 {len(files)} 個檔案")
    if ws.docs():
        show_summary(pipeline.scan_summary(ws, cfg))
        st.markdown("#### 確認報告書資料（股票代號、公司、報告年度）")
        st.caption("系統從檔名與內文猜測，請檢查後按「儲存」。注意：鋼鐵業代號 20xx 容易和年份混淆。"
                   "報告年度＝報告涵蓋的年度，不是發布年度。")
        draft = pipeline.write_metadata_draft(ws)
        df = pd.read_csv(draft, dtype=str, keep_default_na=False, encoding="utf-8-sig")
        edited = st.data_editor(df, hide_index=True, width="stretch", num_rows="fixed",
                                disabled=["doc_id", "filename", "guess_source", "guess_note"], key="meta_editor")
        if st.button("儲存為 metadata.csv"):
            edited.to_csv(ws.root / "metadata.csv", index=False, encoding="utf-8-sig", errors="replace")
            st.success(f"已儲存：{ws.root / 'metadata.csv'}")
        errs = ws.errors()
        if errs:
            with st.expander(f"⚠️ 錯誤紀錄（{len(errs)}）"):
                st.dataframe(pd.DataFrame([dict(e) for e in errs]), width="stretch")

# ---------------------------------------------------------------- ② 本機 OCR
with tab2:
    st.subheader("本機 OCR（RapidOCR，免費、離線）")
    st.write("只處理「需要 OCR」的頁面。CPU 上每頁約 2–5 秒，可隨時中斷，下次會接續。")
    limit = st.number_input("最多處理幾頁（0 = 全部）", min_value=0, value=0, step=50)
    if st.button("開始本機 OCR", type="primary"):
        s = pipeline.ocr_local(ws, cfg, workers=1, limit=limit or None, progress=progress_cb("本機 OCR"))
        st.success("完成")
        show_summary(s)
    st.markdown("**已經跑過的 OCR 結果有簡體字，或混進獎盃、招牌等照片裡的文字？** 不用重新辨識，"
                "按下面按鈕即可套用簡繁修正、標記照片文字，並重新判斷哪些頁需要送 Claude；之後到「⑤ 匯出」重新組裝語料。")
    if st.button("重新檢查已完成的 OCR"):
        r = pipeline.recheck_ocr(ws, cfg, progress=progress_cb("重新檢查"))
        st.success(f"重新檢查 {r['pages']} 頁：修正簡體字 {r['chars_fixed']} 個；照片裡的文字 {r['photo_lines']} 行；"
                   f"可疑頁 {r['suspicious_before']} → {r['suspicious_after']}")

# ---------------------------------------------------------------- ③ Claude
with tab3:
    st.subheader("Claude 處理可疑頁（使用你的 Claude Pro 訂閱）")
    st.write("本機 OCR 信心低、小字、直書或疑似簡體的頁面，送 Claude 重新轉錄，並與本機結果交叉比對。"
             "扣的是你的訂閱用量（和你平常用 Claude 共用，有 5 小時與每週上限），不需要 API 金鑰。")
    with st.expander("第一次使用：登入 Claude", expanded=False):
        st.markdown("1. 雙擊 `open_terminal.bat`\n"
                    "2. 輸入 `python -m esg_extract claude-login`，在跳出的瀏覽器用你的 Claude 帳號登入\n"
                    "3. 回到這裡按「檢查登入狀態」\n\n"
                    "請到 claude.ai 設定確認**沒有開啟額外用量（usage credits）**，以免超過訂閱額度後被另外計費。"
                    "本工具偵測到要改用額外用量時也會自動停止。")
    if st.button("檢查登入狀態（不消耗用量）"):
        info = auth_status(cfg)
        if info.get("loggedIn"):
            st.success(f"已登入（方式：{info.get('authMethod')}）")
        else:
            st.error("尚未登入：請依上面步驟執行 claude-login。" + (f"（{info['error']}）" if info.get("error") else ""))
        if any(os.environ.get(k) for k in API_KEY_VARS):
            st.warning("偵測到 ANTHROPIC_API_KEY 環境變數；執行 Claude 時會自動移除，確保使用訂閱用量。")
    models = list(dict.fromkeys([cfg["claude"]["model"], *cfg["claude"]["pilot_models"]]))
    model = st.selectbox("模型（整份語料請固定用同一個）", models, index=0)
    c1, c2 = st.columns(2)
    with c1:
        st.markdown("**試點比較**：抽幾頁讓各模型與本機 OCR 對照，看品質與每頁用量。")
        n_pilot = st.number_input("試點頁數", min_value=1, max_value=100, value=5, step=1)
        if st.button("開始試點"):
            res = run_pilot(ws, cfg, n=int(n_pilot), progress=progress_cb("試點"))
            st.session_state["pilot"] = res
    with c2:
        st.markdown("**正式處理**：依序處理可疑頁，每頁完成即存檔，可隨時中斷。")
        max_pages = st.number_input("這次最多處理幾頁（0 = 全部）", min_value=0, value=50, step=10)
        wait = st.checkbox("撞到用量上限時自動等待重置後接續（需讓這個視窗一直開著）")
        if st.button("開始處理", type="primary"):
            res = SubscriptionTranscriber(ws, cfg).run(model=model, max_pages=max_pages or None, wait=wait,
                                                       progress=progress_cb("Claude"))
            if res.get("stopped"):
                st.warning(f"{res['stopped']}。進度已保存，之後再按一次即可接續。")
            st.json(res)
    st.markdown("#### 狀態")
    st.json(SubscriptionTranscriber(ws, cfg).status())
    report = ws.pilot_dir / "report.html"
    if report.exists():
        st.markdown("#### 試點比較報告")
        if "pilot" in st.session_state:
            st.json(st.session_state["pilot"])
        st.download_button("下載 report.html", report.read_bytes(), file_name="pilot_report.html")
        with st.expander("在這裡檢視（頁數多時較慢）"):
            components.html(report.read_text("utf-8"), height=900, scrolling=True)

# ---------------------------------------------------------------- ④ 品質檢查
with tab4:
    st.subheader("品質檢查")
    qc_path = ws.output / "qc_pages.csv"
    if st.button("重新組裝語料（build）", key="build_qc"):
        pipeline.build(ws, cfg, progress=progress_cb("組裝"))
    if not qc_path.exists():
        st.info("尚未組裝語料，請先按上方按鈕或到「⑤ 匯出」執行 build。")
    else:
        qc = pd.read_csv(qc_path, dtype=str, keep_default_na=False, encoding="utf-8-sig")
        c = st.columns(4)
        c[0].metric("頁數", f"{len(qc):,}")
        c[1].metric("需人工檢查", f"{(qc['needs_review'] == '1').sum():,}")
        c[2].metric("OCR 頁比例", f"{(qc['method'] != 'text_layer').mean():.1%}")
        c[3].metric("樣板頁（目錄/對照表/確信）", f"{(qc['section_type'] != 'body').sum():,}")
        only = st.checkbox("只看需人工檢查的頁", value=True)
        view = qc[qc["needs_review"] == "1"] if only else qc
        st.dataframe(view, hide_index=True, width="stretch", height=280)
        if len(view):
            opts = [f"{r.report_id} | 第 {r.page} 頁 | {r.method} | {r.flags}" for r in view.itertuples()]
            pick = st.selectbox("選一頁對照原圖與文字", range(len(opts)), format_func=lambda i: opts[i])
            row = view.iloc[pick]
            doc = ws.get_doc(row["doc_id"])
            left, right = st.columns(2)
            with left:
                from esg_extract.pdf_text import open_pdf, page_png
                try:
                    d = open_pdf(doc["path"])
                    st.image(page_png(d[int(row["page"]) - 1], dpi=110), caption=doc["filename"])
                    d.close()
                except Exception as e:
                    st.warning(f"無法開啟原始 PDF：{e}")
            with right:
                pages_file = ws.output / "reports" / row["report_id"] / "pages.jsonl"
                for line in pages_file.read_text("utf-8").splitlines():
                    rec = json.loads(line)
                    if rec["page_no"] == int(row["page"]):
                        st.caption(f"來源：{rec['method']}｜頁面類型：{rec['section_type']}｜旗標：{rec['flags']}")
                        for b in rec["blocks"]:
                            st.markdown(f"<small style='color:#888'>[{b['type']}]</small> {b['text']}",
                                        unsafe_allow_html=True)
                        break

# ---------------------------------------------------------------- ⑤ 匯出
with tab5:
    st.subheader("匯出語料")
    if st.button("組裝語料（build）", type="primary"):
        r = pipeline.build(ws, cfg, progress=progress_cb("組裝"))
        st.success(f"完成：{r['reports']} 份報告，輸出在 {r['output']}")
    out = ws.output
    if (out / "corpus_reports.csv").exists():
        st.markdown(f"輸出資料夾：`{out}`")
        st.markdown("""
- `reports/<報告ID>/clean.txt`：文字探勘用（已去除頁首頁尾、目錄、GRI/SASB/TCFD 對照表、確信聲明、表格）
- `reports/<報告ID>/full.txt`：全文（含 `[p.頁碼]` 標記）
- `corpus_paragraphs.csv`：一段一列，含頁碼、段落類型、頁面類型、來源（文字層/OCR）
- `corpus_reports.csv`：一份報告一列，含 OCR 頁比例（可當穩健性檢驗的控制變數）
- `qc_pages.csv`、`errors.csv`、`spend.csv`、`manifest.json`（版本與參數，寫研究方法用）
""")
        for name in ("corpus_reports.csv", "qc_pages.csv", "corpus_paragraphs.csv"):
            p = out / name
            if p.stat().st_size < 150 * 1024 * 1024:
                st.download_button(f"下載 {name}", p.read_bytes(), file_name=name)
            else:
                st.caption(f"{name} 太大（{p.stat().st_size / 1e6:.0f} MB），請直接到輸出資料夾開啟。")
        st.markdown("#### CKIP 斷詞")
        try:
            import ckip_transformers  # noqa: F401
            ckip_ok = True
        except ImportError:
            ckip_ok = False
            st.info("尚未安裝 CKIP。安裝：在命令列執行 `pip install -e .[ckip]`。大量報告建議在有 GPU 的電腦或 Colab 執行。")
        seg_model = st.selectbox("模型", ["自動（GPU: bert-base / CPU: albert-base）", "bert-base", "albert-base",
                                          "albert-tiny"])
        if st.button("開始斷詞", disabled=not ckip_ok):
            from esg_extract.segment import segment_corpus
            m = None if seg_model.startswith("自動") else seg_model
            st.json(segment_corpus(ws, cfg, model=m, progress=progress_cb("斷詞")))
