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
        # 用你自己的 Claude Pro／Max 訂閱登入（python -m esg_extract claude-login），不用 API 金鑰。
        # 建議寫完整模型 ID（不要只寫 sonnet），整個語料才會固定用同一個模型。
        "model": "claude-sonnet-5-5",
        "effort": "low",                  # 轉錄不需要深度思考，省用量
        "max_turns": 3,                   # 結構化輸出驗證失敗時可重試
        "max_visual_tokens": 4784,        # 圖片大小上限；調低（例如 2500）可省用量，但小字可能變模糊
        "max_long_edge": 2576,
        "jpeg_quality": 85,
        "split_spreads": True,
        "prompt_version": "transcribe_v2",
        "est_output_tokens": 1800,        # 每頁輸出 tokens 預估（估算用）
        "est_prompt_tokens": 700,
        "pilot_models": ["claude-sonnet-5-5", "claude-haiku-5-5"],
        "wait_on_limit": False,           # 撞到用量上限時是否自動等待（命令列 --wait 也可開啟）
        "limit_wait_minutes": 30,         # 不知道重置時間時，每隔幾分鐘再試
        "max_wait_hours": 48,             # 最多等多久（每週上限可能要等好幾天，超過就停）
        "stop_on_overage": True,          # 偵測到要改用付費的「額外用量」時立即停止
        "cli_path": "",                   # 自訂 Claude Code 執行檔路徑（通常留空，使用 SDK 內建）
        # 交叉比對
        "review_min_similarity": 0.60,
        "review_max_len_ratio": 1.5,
        "review_min_len_ratio": 0.6,
    },
    "build": {
        "header_footer_margin_y": 0.08,
        "header_footer_margin_x": 0.05,
        "header_footer_min_pages": 3,
        "clean_exclude_sections": ["toc", "gri_index", "sasb_index", "tcfd_index", "assurance"],
        "clean_exclude_block_types": ["header_footer", "page_number", "table", "figure_text"],
        "table_numeric_ratio": 0.35,
        "write_parquet": False,
        "workers": 1,
    },
    "photo_text": {
        # 照片裡的文字（獎盃、獎牌、獎狀、招牌、產品包裝…）：
        #   tag  = 標成 figure_text：不進 clean.txt，full.txt 與 pages.jsonl 保留（預設）
        #   drop = 直接刪除，任何輸出都不保留
        #   keep = 不偵測，當一般文字
        "mode": "tag",
        "max_lines": 4,              # 照片區內超過這麼多行或字，視為做成圖片的內文／資訊圖表，整區保留
        "max_chars": 60,
        "min_region_frac": 0.015,    # 照片區至少占頁面 1.5%
        "background_frac": 0.85,     # 蓋滿 85% 以上的圖片視為底圖或掃描影像，改用紋理判斷
        "texture": True,             # 掃描頁用影像紋理找照片區
    },
    "traditional": {
        # 輸入的 PDF 都是繁體時，把辨識或抽取結果中的簡體字形保守地改回繁體（見 traditional.py）
        "enabled": True,
        "apply_to": ["text_layer", "rapidocr", "claude"],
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
        from .textsafe import read_text_any
        text = read_text_any(candidate)            # 記事本可能存成 UTF-8 BOM 或 Big5
        try:
            cfg = _deep_merge(cfg, tomllib.loads(text))
        except tomllib.TOMLDecodeError as e:
            raise ValueError(f"設定檔格式錯誤（{candidate}）：{e}") from e
    elif path:
        raise FileNotFoundError(f"找不到設定檔：{path}")
    return cfg
