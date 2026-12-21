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
import math
import re
import zipfile
from typing import Any, Optional

from ..model import BBox, Diagram, Group, Line, Page, Shape
from ._json import Ids, UnknownFormat, as_dict, as_list, as_text, items
from .lucid_api import custom_data

NO_ARROW = {"", "none"}
_TAGS = re.compile(r"<[^>]+>")
MAX_DOCUMENT = 50 * 2**20


def looks_like(doc: Any) -> bool:
    if not isinstance(doc, dict) or not isinstance(doc.get("pages"), list):
        return False
    pages = [p for p in doc["pages"] if isinstance(p, dict)]
    return any("shapes" in p for p in pages) and not any("items" in p for p in pages)


def read_lucid_zip(data: bytes) -> dict[str, Any]:
    try:
        with zipfile.ZipFile(io.BytesIO(data)) as zf:
            info = zf.getinfo("document.json")
            if info.file_size > MAX_DOCUMENT:
                raise UnknownFormat(f"document.json is {info.file_size // 2**20} MB. Lucid files are at most 2 MB")
            return json.loads(zf.read(info).decode("utf-8"))
    except KeyError:
        raise UnknownFormat("This zip file has no document.json, so it is not a .lucid file. Export JSON or CSV of shape data from Lucid instead") from None
    except (zipfile.BadZipFile, UnicodeDecodeError, json.JSONDecodeError, RuntimeError, OSError) as exc:
        raise UnknownFormat(f"The .lucid file cannot be read: {exc}") from None


def _text(value: Any) -> str:
    if isinstance(value, str):
        return _TAGS.sub("", value).strip()
    return "\n".join(filter(None, (_text(v.get("text") if isinstance(v, dict) else v) for v in as_list(value))))


def _bbox(raw: Any) -> Optional[BBox]:
    try:
        x, y, w, h = (float(as_dict(raw)[k]) for k in ("x", "y", "w", "h"))
    except (KeyError, TypeError, ValueError):
        return None
    return BBox(x, y, w, h) if all(map(math.isfinite, (x, y, w, h))) else None


def parse(doc: dict[str, Any]) -> Diagram:
    diagram = Diagram(title=as_text(doc.get("title")), source_format="lucid-standard-import")
    ids = Ids()
    order = 0
    for index, page in enumerate(as_list(doc.get("pages"))):
        if not isinstance(page, dict):
            continue
        page_id = str(page.get("id") or f"page{index}")
        diagram.pages.append(Page(id=page_id, title=as_text(page.get("title")), index=index, data=custom_data(page.get("customData"))))
        shapes, lines, groups = (items(page.get(k)) for k in ("shapes", "lines", "groups"))
        own = ids.page(page_id, [str(raw["id"]) for raw in shapes + lines + groups])

        def ref(value: Any) -> Optional[str]:
            return own.get(str(value), str(value)) if value not in (None, "") else None

        for raw in shapes:
            order += 1
            diagram.shapes.append(
                Shape(
                    id=ref(raw["id"]),
                    page_id=page_id,
                    shape_class=as_text(raw.get("className")) or as_text(raw.get("type")),
                    text=_text(raw.get("text")),
                    data=custom_data(raw.get("customData")),
                    bbox=_bbox(raw.get("boundingBox")),
                    order=order,
                )
            )
        for raw in lines:
            order += 1
            ends = [as_dict(raw.get(k)) for k in ("endpoint1", "endpoint2")]
            arrows = [str(e.get("style") or "").strip().lower() not in NO_ARROW for e in ends]
            diagram.lines.append(
                Line(
                    id=ref(raw["id"]),
                    page_id=page_id,
                    source_id=ref(ends[0].get("shapeId") or ends[0].get("lineId")),
                    target_id=ref(ends[1].get("shapeId") or ends[1].get("lineId")),
                    source_arrow=arrows[0],
                    target_arrow=arrows[1],
                    text=_text(raw.get("text")),
                    data=custom_data(raw.get("customData")),
                    order=order,
                )
            )
        for raw in groups:
            diagram.groups.append(
                Group(id=ref(raw["id"]), page_id=page_id, member_ids=[ref(i) for i in as_list(raw.get("items")) if ref(i)], data=custom_data(raw.get("customData")))
            )
    return diagram
