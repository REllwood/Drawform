"""Parser for Lucid's Standard Import format (`document.json` inside a `.lucid` file).

Standard Import is the format for creating Lucid documents through the API.
It is supported here because, unlike the REST contents JSON, it has bounding
boxes, so containment can be computed from geometry. Cloud icons use
`"type": "namedShape"` or `"namedContainer"` with a `className` such as
`ArchAmazonEC2AWS2024` or `VirtualPrivateCloudVPCAWS2024`.
"""

from __future__ import annotations

import io
import json
import re
import zipfile
from typing import Any, Optional

from ..model import BBox, Diagram, Group, Line, Page, Shape
from .lucid_api import custom_data

NO_ARROW = {"", "none"}
_TAGS = re.compile(r"<[^>]+>")


def looks_like(doc: Any) -> bool:
    if not isinstance(doc, dict) or not isinstance(doc.get("pages"), list):
        return False
    pages = doc["pages"]
    return bool(pages) and isinstance(pages[0], dict) and "shapes" in pages[0] and "items" not in pages[0]


def read_lucid_zip(data: bytes) -> dict[str, Any]:
    with zipfile.ZipFile(io.BytesIO(data)) as zf:
        with zf.open("document.json") as fh:
            return json.loads(fh.read().decode("utf-8"))


def _text(value: Any) -> str:
    if isinstance(value, str):
        return _TAGS.sub("", value).strip()
    if isinstance(value, list):
        return "\n".join(_text(v.get("text") if isinstance(v, dict) else v) for v in value if v).strip()
    return ""


def _bbox(raw: Any) -> Optional[BBox]:
    if not isinstance(raw, dict):
        return None
    try:
        return BBox(float(raw["x"]), float(raw["y"]), float(raw["w"]), float(raw["h"]))
    except (KeyError, TypeError, ValueError):
        return None


def _endpoint(raw: Any) -> tuple[Optional[str], bool]:
    if not isinstance(raw, dict):
        return None, False
    target = raw.get("shapeId") or raw.get("lineId")
    style = str(raw.get("style") or "").strip().lower()
    return (str(target) if target else None), style not in NO_ARROW


def parse(doc: dict[str, Any]) -> Diagram:
    diagram = Diagram(title=str(doc.get("title") or ""), source_format="lucid-standard-import")
    order = 0
    for index, page in enumerate(doc.get("pages") or []):
        if not isinstance(page, dict):
            continue
        page_id = str(page.get("id") or f"page{index}")
        diagram.pages.append(Page(id=page_id, title=str(page.get("title") or ""), index=index, data=custom_data(page.get("customData"))))
        for raw in page.get("shapes") or []:
            if not isinstance(raw, dict) or "id" not in raw:
                continue
            order += 1
            diagram.shapes.append(
                Shape(
                    id=str(raw["id"]),
                    page_id=page_id,
                    shape_class=str(raw.get("className") or raw.get("type") or ""),
                    text=_text(raw.get("text")),
                    data=custom_data(raw.get("customData")),
                    bbox=_bbox(raw.get("boundingBox")),
                    order=order,
                )
            )
        for raw in page.get("lines") or []:
            if not isinstance(raw, dict) or "id" not in raw:
                continue
            order += 1
            src, src_arrow = _endpoint(raw.get("endpoint1"))
            dst, dst_arrow = _endpoint(raw.get("endpoint2"))
            diagram.lines.append(
                Line(
                    id=str(raw["id"]),
                    page_id=page_id,
                    source_id=src,
                    target_id=dst,
                    source_arrow=src_arrow,
                    target_arrow=dst_arrow,
                    text=_text(raw.get("text")),
                    data=custom_data(raw.get("customData")),
                    order=order,
                )
            )
        for raw in page.get("groups") or []:
            if not isinstance(raw, dict) or "id" not in raw:
                continue
            diagram.groups.append(
                Group(id=str(raw["id"]), page_id=page_id, member_ids=[str(i) for i in raw.get("items") or []], data=custom_data(raw.get("customData")))
            )
    return diagram
