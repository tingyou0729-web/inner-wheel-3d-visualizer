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
    rows = [{"模型": m, "預估頁數": e["pages"], "預估費用 (USD, Batch)": e["usd"],
             "每千頁 (USD)": e["usd_per_1000_pages"]} for m, e in s["cost_estimates"].items()]
    st.caption(f"費用估算：{s['estimate_note']}")
    st.dataframe(pd.DataFrame(rows), hide_index=True, width="stretch")


REASONS = {"no_text_layer": "沒有文字層", "garbled_bad_chars": "亂碼字元", "garbled_weird_chars": "異常文字系統",
           "garbled_ascii": "ASCII 亂碼", "image_page": "圖片頁", "existing_ocr_layer": "掃描檔舊 OCR 層",
           "text_layer_error": "文字層讀取錯誤"}

# ---------------------------------------------------------------- 側欄
st.sidebar.title("📄 永續報告書文字擷取")
work = st.sidebar.text_input("工作資料夾", value=ARGS.work,
                             help="所有進度（state.sqlite）與輸出都放在這裡。換資料夾等於開新專案。")
cfg_path = st.sidebar.text_input("設定檔（可留空）", value=ARGS.config or "")
try:
    cfg = load_config(cfg_path or None)
except FileNotFoundError as e:
    st.sidebar.error(str(e))
    st.stop()
ws = get_ws(work)
st.sidebar.caption(f"狀態庫：{ws.db_path}")

from esg_extract.ocr.claude_batch import ClaudeTranscriber, _load_dotenv  # noqa: E402

_load_dotenv(ws.root)
has_key = bool(os.environ.get("ANTHROPIC_API_KEY"))
st.sidebar.markdown("**Claude API 金鑰**：" + ("✅ 已設定" if has_key else "⚠️ 未設定（只有 Claude 步驟需要）"))
tr = ClaudeTranscriber(ws, cfg)
st.sidebar.markdown(f"**本期預算**（{tr.period()}）：已花 US${tr.spent():.2f}、進行中 US${tr.reserved():.2f}、"
                    f"剩餘 US${tr.remaining_budget():.2f}")

tab1, tab2, tab3, tab4, tab5 = st.tabs(["① 匯入與掃描", "② 本機 OCR", "③ Claude 處理難頁", "④ 品質檢查",
                                        "⑤ 匯出與斷詞"])

# ---------------------------------------------------------------- ① 掃描
with tab1:
    st.subheader("匯入 PDF 並掃描（免費）")
    st.write("讀取 PDF 文字層，判斷每一頁是否需要 OCR，並估算費用。已掃描過的檔案會自動跳過。")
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
            edited.to_csv(ws.root / "metadata.csv", index=False, encoding="utf-8-sig")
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

# ---------------------------------------------------------------- ③ Claude
with tab3:
    st.subheader("Claude 處理可疑頁")
    st.write("本機 OCR 信心低、小字、直書或疑似簡體的頁面，送 Claude 重新轉錄，並與本機結果交叉比對。"
             "預設用 Batch API（半價，通常 1 小時內完成，最長 24 小時）。")
    if not has_key:
        key = st.text_input("輸入 ANTHROPIC_API_KEY（只在這次執行使用）", type="password")
        save = st.checkbox("另存到工作資料夾的 .env（只存在你的電腦，請勿分享此資料夾）")
        if key:
            os.environ["ANTHROPIC_API_KEY"] = key.strip()
            if save:
                (ws.root / ".env").write_text(f"ANTHROPIC_API_KEY={key.strip()}\n", encoding="utf-8")
            st.rerun()
    models = list(dict.fromkeys([cfg["claude"]["model"], *cfg["claude"]["pilot_models"], "claude-opus-5-5"]))
    model = st.selectbox("模型", models, index=0)
    cap = st.number_input("這次最多花費（USD）", min_value=0.0, value=float(round(tr.remaining_budget(), 2)), step=5.0)
    c1, c2, c3, c4 = st.columns(4)
    with c1:
        n_pilot = st.number_input("試點頁數", min_value=5, max_value=200, value=30, step=5)
        if st.button("試點比較（一般價）", disabled=not has_key):
            from esg_extract.ocr.claude_batch import run_pilot
            res = run_pilot(ws, cfg, n=int(n_pilot), progress=progress_cb("試點"))
            st.session_state["pilot"] = res
    with c2:
        if st.button("估算（不送出）"):
            st.json(tr.submit(budget=cap, model=model, dry_run=True))
    with c3:
        if st.button("送出 Batch（半價）", type="primary", disabled=not has_key):
            st.json(ClaudeTranscriber(ws, cfg).submit(budget=cap, model=model, progress=progress_cb("準備圖片")))
    with c4:
        if st.button("檢查並收回結果", disabled=not has_key):
            st.json(ClaudeTranscriber(ws, cfg).collect(progress=progress_cb("收回")))
    if st.button("少量頁面直接處理（一般價、立即完成）", disabled=not has_key):
        st.json(ClaudeTranscriber(ws, cfg).submit(budget=cap, model=model, sync=True, progress=progress_cb("處理")))
    batches = tr.status()
    if batches:
        st.markdown("#### Batch 紀錄")
        st.dataframe(pd.DataFrame(batches), hide_index=True, width="stretch")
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
