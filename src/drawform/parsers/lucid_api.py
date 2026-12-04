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

from typing import Any, Iterable, Optional

from ..model import Diagram, Group, Line, Page, Shape

NO_ARROW = {"", "none"}


def custom_data(items: Optional[Iterable[Any]]) -> dict[str, str]:
    """Read Lucid custom data pairs. Lucid writes `key`, its docs say `name`."""
    out: dict[str, str] = {}
    for item in items or []:
        if not isinstance(item, dict):
            continue
        key = item.get("key", item.get("name"))
        if key is None:
            continue
        value = item.get("value")
        out[str(key)] = "" if value is None else str(value)
    return out


def _text(areas: Optional[Iterable[Any]]) -> str:
    parts = []
    for area in areas or []:
        if isinstance(area, dict):
            text = area.get("text")
            if text:
                parts.append(str(text).strip())
    return "\n".join(p for p in parts if p)


def _arrow(endpoint: Any) -> bool:
    if not isinstance(endpoint, dict):
        return False
    style = endpoint.get("style")
    return str(style or "").strip().lower() not in NO_ARROW


def _connected(endpoint: Any) -> Optional[str]:
    if not isinstance(endpoint, dict):
        return None
    target = endpoint.get("connectedTo")
    return str(target) if target else None


def looks_like(doc: Any) -> bool:
    if not isinstance(doc, dict) or not isinstance(doc.get("pages"), list):
        return False
    pages = doc["pages"]
    return not pages or isinstance(pages[0], dict) and "items" in pages[0]


def parse(doc: dict[str, Any]) -> Diagram:
    diagram = Diagram(title=str(doc.get("title") or ""), source_format="lucid-api")
    order = 0
    group_members: dict[str, list[str]] = {}
    contains: list[tuple[str, dict[str, Any]]] = []
    for index, page in enumerate(doc.get("pages") or []):
        if not isinstance(page, dict):
            continue
        page_id = str(page.get("id") or f"page{index}")
        diagram.pages.append(
            Page(
                id=page_id,
                title=str(page.get("title") or ""),
                index=int(page.get("index", index) or 0),
                data=custom_data(page.get("customData")),
            )
        )
        items = page.get("items") or {}
        for raw in items.get("shapes") or []:
            if not isinstance(raw, dict) or "id" not in raw:
                continue
            order += 1
            shape = Shape(
                id=str(raw["id"]),
                page_id=page_id,
                shape_class=str(raw.get("class") or ""),
                text=_text(raw.get("textAreas")),
                data=custom_data(raw.get("customData")),
                order=order,
            )
            diagram.shapes.append(shape)
            if isinstance(raw.get("contains"), dict):
                contains.append((shape.id, raw["contains"]))
        for raw in items.get("lines") or []:
            if not isinstance(raw, dict) or "id" not in raw:
                continue
            order += 1
            e1, e2 = raw.get("endpoint1"), raw.get("endpoint2")
            diagram.lines.append(
                Line(
                    id=str(raw["id"]),
                    page_id=page_id,
                    source_id=_connected(e1),
                    target_id=_connected(e2),
                    source_arrow=_arrow(e1),
                    target_arrow=_arrow(e2),
                    text=_text(raw.get("textAreas")),
                    data=custom_data(raw.get("customData")),
                    order=order,
                )
            )
        for raw in items.get("groups") or []:
            if not isinstance(raw, dict) or "id" not in raw:
                continue
            members = [str(m) for m in raw.get("members") or []]
            group_members[str(raw["id"])] = members
            diagram.groups.append(Group(id=str(raw["id"]), page_id=page_id, member_ids=members, data=custom_data(raw.get("customData"))))

    shapes = {s.id: s for s in diagram.shapes}

    def expand(ids: Iterable[str], depth: int = 0) -> list[str]:
        out: list[str] = []
        for i in ids:
            if i in group_members and depth < 16:
                out.extend(expand(group_members[i], depth + 1))
            else:
                out.append(i)
        return out

    for container_id, inner in contains:
        children = [str(x) for x in inner.get("shapes") or []]
        children += expand(str(g) for g in inner.get("groups") or [])
        for child in children:
            shape = shapes.get(child)
            if shape is not None and child != container_id and container_id not in shape.container_ids:
                shape.container_ids.append(container_id)
    for group in diagram.groups:
        for member in expand(group.member_ids):
            shape = shapes.get(member)
            if shape is not None and group.id not in shape.group_ids:
                shape.group_ids.append(group.id)
    return diagram
