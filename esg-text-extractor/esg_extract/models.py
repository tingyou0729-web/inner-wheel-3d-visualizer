"""資料結構：行、區塊、頁面結果。所有座標都是 PDF 點（pt），原點左上。"""

from __future__ import annotations

from dataclasses import asdict, dataclass, field
from typing import Any

BBox = tuple[float, float, float, float]  # x0, y0, x1, y1

BLOCK_TYPES = (
    "heading", "paragraph", "list", "table", "figure_text",
    "header_footer", "page_number", "other",
)
SECTION_TYPES = ("body", "toc", "gri_index", "sasb_index", "tcfd_index", "assurance")


@dataclass
class Line:
    text: str
    bbox: BBox
    conf: float | None = None
    size: float | None = None      # 字級（文字層）或行高（OCR）
    vertical: bool = False
    in_photo: bool = False         # 照片裡的文字（獎盃、招牌…），見 photo.py

    def to_dict(self) -> dict[str, Any]:
        d = {"text": self.text, "bbox": [round(v, 2) for v in self.bbox],
             "conf": None if self.conf is None else round(self.conf, 4),
             "size": None if self.size is None else round(self.size, 2),
             "vertical": self.vertical}
        if self.in_photo:
            d["in_photo"] = True
        return d

    @classmethod
    def from_dict(cls, d: dict[str, Any]) -> "Line":
        return cls(text=d["text"], bbox=tuple(d["bbox"]), conf=d.get("conf"),
                   size=d.get("size"), vertical=d.get("vertical", False), in_photo=d.get("in_photo", False))


@dataclass
class Block:
    lines: list[Line]
    source: str                    # text_layer | rapidocr | claude
    type: str = "paragraph"
    text: str = ""                 # 合併、正規化後的文字（build 階段填入）
    bbox: BBox | None = None

    def __post_init__(self) -> None:
        if self.bbox is None and self.lines:
            self.bbox = union_bbox([ln.bbox for ln in self.lines])

    @property
    def conf(self) -> float | None:
        vals = [ln.conf for ln in self.lines if ln.conf is not None]
        return sum(vals) / len(vals) if vals else None

    def raw_text(self) -> str:
        return "\n".join(ln.text for ln in self.lines)

    def to_dict(self) -> dict[str, Any]:
        return {"source": self.source, "type": self.type, "text": self.text,
                "bbox": None if self.bbox is None else [round(v, 2) for v in self.bbox],
                "lines": [ln.to_dict() for ln in self.lines]}

    @classmethod
    def from_dict(cls, d: dict[str, Any]) -> "Block":
        return cls(lines=[Line.from_dict(x) for x in d.get("lines", [])], source=d["source"],
                   type=d.get("type", "paragraph"), text=d.get("text", ""),
                   bbox=tuple(d["bbox"]) if d.get("bbox") else None)


@dataclass
class PageResult:
    """單一頁、單一來源（文字層 / RapidOCR / Claude）的結果。"""
    page_no: int                   # 1 起算
    width: float
    height: float
    source: str
    blocks: list[Block] = field(default_factory=list)
    metrics: dict[str, Any] = field(default_factory=dict)
    flags: list[str] = field(default_factory=list)
    engine: dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        return {"page_no": self.page_no, "width": self.width, "height": self.height,
                "source": self.source, "blocks": [b.to_dict() for b in self.blocks],
                "metrics": self.metrics, "flags": self.flags, "engine": self.engine}

    @classmethod
    def from_dict(cls, d: dict[str, Any]) -> "PageResult":
        return cls(page_no=d["page_no"], width=d["width"], height=d["height"], source=d["source"],
                   blocks=[Block.from_dict(b) for b in d.get("blocks", [])],
                   metrics=d.get("metrics", {}), flags=list(d.get("flags", [])),
                   engine=d.get("engine", {}))

    def text(self) -> str:
        return "\n".join(b.text or b.raw_text() for b in self.blocks)


def union_bbox(boxes: list[BBox]) -> BBox:
    return (min(b[0] for b in boxes), min(b[1] for b in boxes),
            max(b[2] for b in boxes), max(b[3] for b in boxes))


def bbox_iou(a: BBox, b: BBox) -> float:
    ix0, iy0 = max(a[0], b[0]), max(a[1], b[1])
    ix1, iy1 = min(a[2], b[2]), min(a[3], b[3])
    if ix1 <= ix0 or iy1 <= iy0:
        return 0.0
    inter = (ix1 - ix0) * (iy1 - iy0)
    area_a = max(a[2] - a[0], 0) * max(a[3] - a[1], 0)
    area_b = max(b[2] - b[0], 0) * max(b[3] - b[1], 0)
    union = area_a + area_b - inter
    return inter / union if union > 0 else 0.0


def asdict_safe(obj: Any) -> Any:
    return asdict(obj)
