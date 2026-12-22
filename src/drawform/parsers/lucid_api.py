"""Parser for Lucid's document contents JSON.

This is the response of `GET https://api.lucid.co/documents/{id}/contents`
and the file from Lucid's in-app "Export > JSON". Both share one shape:

    {"id", "title", "product", "pages": [{"id", "title", "index",
      "items": {"shapes": [...], "lines": [...], "groups": [...], "layers": [...]},
      "customData": [...]}]}

The format carries no positions or sizes. Containment comes only from the
`contains` list that container shapes may report, from groups, and from
`parent` shape data.
"""

from __future__ import annotations

from typing import Any, Optional

from ..model import Diagram, Group, Line, Page, Shape
from ._json import Ids, as_dict, as_int, as_list, as_text, items

NO_ARROW = {"", "none"}


def custom_data(raw: Any) -> dict[str, str]:
    """Read Lucid custom data pairs. Lucid writes `key`, its docs say `name`."""
    out: dict[str, str] = {}
    for item in as_list(raw):
        if not isinstance(item, dict):
            continue
        key = item.get("key", item.get("name"))
        if key is None:
            continue
        value = item.get("value")
        out[str(key)] = "" if value is None else str(value)
    return out


def _text(areas: Any) -> str:
    parts = [as_text(as_dict(area).get("text")).strip() for area in as_list(areas)]
    return "\n".join(p for p in parts if p)


def _arrow(endpoint: Any) -> bool:
    return str(as_dict(endpoint).get("style") or "").strip().lower() not in NO_ARROW


def looks_like(doc: Any) -> bool:
    if not isinstance(doc, dict) or not isinstance(doc.get("pages"), list):
        return False
    pages = [p for p in doc["pages"] if isinstance(p, dict)]
    return not pages or any("items" in p for p in pages)


def parse(doc: dict[str, Any]) -> Diagram:
    diagram = Diagram(title=as_text(doc.get("title")), source_format="lucid-api")
    ids = Ids()
    order = 0
    for index, page in enumerate(as_list(doc.get("pages"))):
        if not isinstance(page, dict):
            continue
        page_id = str(page.get("id") or f"page{index}")
        diagram.pages.append(
            Page(id=page_id, title=as_text(page.get("title")), index=as_int(page.get("index"), index), data=custom_data(page.get("customData")))
        )
        content = as_dict(page.get("items"))
        shapes, lines, groups = (items(content.get(k)) for k in ("shapes", "lines", "groups"))
        own = ids.page(page_id, [str(raw["id"]) for raw in shapes + lines + groups])

        def ref(value: Any) -> Optional[str]:
            return own.get(str(value), str(value)) if value not in (None, "") else None

        contains: list[tuple[str, dict]] = []
        members = {ref(raw["id"]): [ref(m) for m in as_list(raw.get("members")) if ref(m)] for raw in groups}
        page_shapes: dict[str, Shape] = {}
        for raw in shapes:
            order += 1
            shape = Shape(
                id=ref(raw["id"]),
                page_id=page_id,
                shape_class=as_text(raw.get("class")),
                text=_text(raw.get("textAreas")),
                data=custom_data(raw.get("customData")),
                order=order,
            )
            page_shapes[shape.id] = shape
            contains.append((shape.id, as_dict(raw.get("contains"))))
        for raw in lines:
            order += 1
            e1, e2 = raw.get("endpoint1"), raw.get("endpoint2")
            diagram.lines.append(
                Line(
                    id=ref(raw["id"]),
                    page_id=page_id,
                    source_id=ref(as_dict(e1).get("connectedTo")),
                    target_id=ref(as_dict(e2).get("connectedTo")),
                    source_arrow=_arrow(e1),
                    target_arrow=_arrow(e2),
                    text=_text(raw.get("textAreas")),
                    data=custom_data(raw.get("customData")),
                    order=order,
                )
            )

        def expand(wanted: list, depth: int = 0) -> list[str]:
            out: list[str] = []
            for i in wanted:
                out.extend(expand(members[i], depth + 1) if i in members and depth < 16 else [i])
            return out

        for container_id, inner in contains:
            children = [ref(x) for x in as_list(inner.get("shapes"))] + expand([ref(g) for g in as_list(inner.get("groups"))])
            for child in children:
                shape = page_shapes.get(child)
                if shape is not None and child != container_id and container_id not in shape.container_ids:
                    shape.container_ids.append(container_id)
        for raw in groups:
            gid = ref(raw["id"])
            diagram.groups.append(Group(id=gid, page_id=page_id, member_ids=members[gid], data=custom_data(raw.get("customData"))))
            for member in expand(members[gid]):
                if member in page_shapes and gid not in page_shapes[member].group_ids:
                    page_shapes[member].group_ids.append(gid)
        diagram.shapes.extend(page_shapes.values())
    return diagram
