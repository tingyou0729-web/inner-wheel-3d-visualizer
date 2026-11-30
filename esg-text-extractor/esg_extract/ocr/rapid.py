"""本機 OCR：RapidOCR（PP-OCR 模型、ONNX Runtime，免費離線）。"""

from __future__ import annotations

from typing import Any

import numpy as np

from ..layout import group_lines_into_blocks
from ..models import Line, PageResult


class RapidEngine:
    name = "rapidocr"

    def __init__(self, cfg: dict[str, Any]):
        from rapidocr import RapidOCR
        import rapidocr

        o = cfg["ocr"]
        params = {
            "Global.log_level": "error",
            "Global.max_side_len": int(o["max_side_len"]),
            "Det.ocr_version": o["ocr_version"],
            "Rec.ocr_version": o["ocr_version"],
            "Det.model_type": o["model_type"],
            "Rec.model_type": o["model_type"],
        }
        if o.get("threads", -1) and int(o["threads"]) > 0:
            params["EngineConfig.onnxruntime.intra_op_num_threads"] = int(o["threads"])
        self._engine = self._build(RapidOCR, params, o)
        self.version = getattr(rapidocr, "__version__", "?")
        self.info = {"engine": "rapidocr", "rapidocr_version": self.version,
                     "ocr_version": o["ocr_version"], "model_type": o["model_type"],
                     "dpi": o["dpi"], "max_side_len": o["max_side_len"]}

    @staticmethod
    def _build(cls, params: dict[str, Any], o: dict[str, Any]):
        try:
            from rapidocr.utils.typings import ModelType, OCRVersion
            typed = dict(params)
            typed["Det.ocr_version"] = OCRVersion(o["ocr_version"])
            typed["Rec.ocr_version"] = OCRVersion(o["ocr_version"])
            typed["Det.model_type"] = ModelType(o["model_type"])
            typed["Rec.model_type"] = ModelType(o["model_type"])
            return cls(params=typed)
        except (ImportError, ValueError, TypeError):
            return cls(params={k: v for k, v in params.items() if "ocr_version" not in k and "model_type" not in k})

    def cache_tag(self) -> str:
        i = self.info
        return f"rapidocr-{i['rapidocr_version']}-{i['ocr_version']}-{i['model_type']}-{i['dpi']}-{i['max_side_len']}"

    def ocr(self, img_rgb: np.ndarray, scale: float, page_no: int, width: float, height: float) -> PageResult:
        """img_rgb：渲染後影像；scale：每 pt 的像素數。座標換回 PDF pt。"""
        bgr = np.ascontiguousarray(img_rgb[:, :, ::-1])
        res = self._engine(bgr)
        lines: list[Line] = []
        boxes = getattr(res, "boxes", None)
        if boxes is not None and len(boxes):
            for box, txt, score in zip(boxes, res.txts, res.scores):
                pts = np.asarray(box, dtype=float)
                x0, y0 = float(pts[:, 0].min() / scale), float(pts[:, 1].min() / scale)
                x1, y1 = float(pts[:, 0].max() / scale), float(pts[:, 1].max() / scale)
                txt = (txt or "").strip()
                if not txt:
                    continue
                vertical = bool((y1 - y0) > 2.0 * (x1 - x0) and len(txt) >= 2)
                lines.append(Line(text=txt, bbox=(x0, y0, x1, y1), conf=float(score),
                                  size=(y1 - y0), vertical=vertical))
        pr = PageResult(page_no=page_no, width=width, height=height, source="rapidocr",
                        blocks=group_lines_into_blocks(lines, "rapidocr"), engine=dict(self.info))
        return pr
