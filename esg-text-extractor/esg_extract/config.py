"""設定：內建預設值 + 使用者 config.toml 覆寫。"""

from __future__ import annotations

import copy
import sys
from pathlib import Path
from typing import Any

if sys.version_info >= (3, 11):
    import tomllib
else:  # pragma: no cover
    import tomli as tomllib

DEFAULTS: dict[str, Any] = {
    "scan": {
        # 文字層判斷門檻
        "min_chars": 20,              # 少於這個字數視為「幾乎沒有文字」
        "max_bad_ratio": 0.05,        # 亂碼字元（PUA、U+FFFD、控制字元）比例上限
        "max_weird_ratio": 0.20,      # 非預期文字系統（如拉丁擴充、西里爾）比例上限
        "image_page_coverage": 0.60,  # 圖片覆蓋率超過此值且字很少 → 當作圖片頁
        "image_page_max_chars": 200,
        "ink_ratio_threshold": 0.005,  # 幾乎沒字但頁面有墨跡（深色像素比例）→ 需要 OCR
        "redo_existing_ocr_layer": True,  # 掃描檔自帶的隱形 OCR 文字層 → 重新 OCR
        "dedupe_iou": 0.6,            # 假粗體重疊字去重的重疊門檻
        "spread_aspect_ratio": 1.2,   # 寬/高 超過此值視為跨頁（雙頁）
    },
    "ocr": {
        "dpi": 300,
        "max_side_len": 3000,         # RapidOCR 影像最長邊上限（太小會讓小字消失）
        "model_type": "small",        # PP-OCRv6: tiny / small / medium
        "ocr_version": "PP-OCRv6",
        "threads": -1,
        "workers": 1,
        # 可疑頁判斷（會送 Claude）
        "suspicious_mean_conf": 0.90,
        "suspicious_low_conf": 0.80,
        "suspicious_low_conf_share": 0.15,
        "suspicious_simplified_ratio": 0.02,
        "suspicious_min_chars": 15,
        "suspicious_small_text_px": 18,   # 中位數行高（像素）低於此值 → 小字頁
        "suspicious_vertical_share": 0.30,
    },
    "claude": {
        "model": "claude-sonnet-5-5",
        "max_tokens": 8192,
        "effort": "low",
        "max_visual_tokens": 4784,
        "max_long_edge": 2576,
        "jpeg_quality": 85,
        "split_spreads": True,
        "prompt_version": "transcribe_v1",
        "max_batch_bytes": 100_000_000,   # 每批上限（API 上限 256MB，保守設定）
        "max_requests_per_batch": 2000,
        "est_output_tokens": 1800,        # 每頁輸出 tokens 預估（估價用）
        "est_prompt_tokens": 700,         # 系統提示＋schema 等文字 tokens 預估
        "monthly_budget_usd": 100.0,
        "budget_period_start_day": 1,     # 預算週期起始日（對齊 Max 帳單日）
        "pilot_models": ["claude-sonnet-5-5", "claude-haiku-5-5"],
        "use_server_fallbacks_sync": True,  # 同步呼叫（pilot/--sync）時啟用伺服器端 fallback
        # 交叉比對
        "review_min_similarity": 0.60,
        "review_max_len_ratio": 1.5,
        "review_min_len_ratio": 0.6,
    },
    # 每百萬 tokens 價格（USD，一般價；Batch 自動套用 batch_discount）。價格會變，請自行更新。
    "prices": {
        "batch_discount": 0.5,
        "claude-sonnet-5-5": {"input": 2.0, "output": 10.0},
        "claude-haiku-5-5": {"input": 0.10, "output": 0.50},
        "claude-opus-5-5": {"input": 4.0, "output": 20.0},
    },
    "build": {
        "header_footer_margin_y": 0.08,
        "header_footer_margin_x": 0.05,
        "header_footer_min_pages": 3,
        "clean_exclude_sections": ["toc", "gri_index", "sasb_index", "tcfd_index", "assurance"],
        "clean_exclude_block_types": ["header_footer", "page_number", "table", "figure_text"],
        "table_numeric_ratio": 0.35,
        "opencc_convert": False,
        "write_parquet": False,
        "workers": 1,
    },
    "metadata": {
        # 檔名解析樣式（Python regex，具名群組 code / year / roc_year / company）。依序嘗試。
        "filename_patterns": [
            r"(?P<code>\d{4})[_\-\s]+(?P<year>20\d{2})",
            r"(?P<year>20\d{2})[_\-\s]+(?P<code>\d{4})",
            r"(?P<code>\d{4})[_\-\s]+(?P<roc_year>1\d{2})",
        ],
    },
    "segment": {
        "model_cpu": "albert-base",
        "model_gpu": "bert-base",
        "batch_size": 64,
        "max_length": 500,
        "pos": False,
    },
}


def _deep_merge(base: dict, override: dict) -> dict:
    out = copy.deepcopy(base)
    for k, v in override.items():
        if isinstance(v, dict) and isinstance(out.get(k), dict):
            out[k] = _deep_merge(out[k], v)
        else:
            out[k] = v
    return out


def load_config(path: str | Path | None = None) -> dict[str, Any]:
    """讀設定。沒指定時，若目前目錄有 config.toml 就讀它。"""
    cfg = copy.deepcopy(DEFAULTS)
    candidate = Path(path) if path else Path("config.toml")
    if candidate.exists():
        with open(candidate, "rb") as f:
            cfg = _deep_merge(cfg, tomllib.load(f))
    elif path:
        raise FileNotFoundError(f"找不到設定檔：{path}")
    return cfg
