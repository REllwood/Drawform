"""Parser for Lucidchart's "CSV of Shape Data" export.

Columns are read by header name, because exports differ: the common header is

    Id,Name,Shape Library,Page ID,Contained By,Group,Line Source,Line Destination,
    Source Arrow,Destination Arrow,Status,Text Area 1,...,Comments

followed by one column per custom shape data key. Row kinds:

- `Document`: the title is in Text Area 1.
- `Page`: one row per page, title in Text Area 1. Other rows point at it via Page ID.
- `Line`: Line Source and Line Destination hold row Ids.
- `Group 1`, `Group 2`...: members carry the group's Id in the Group column.
- Anything else is a shape. Name is the shape's name in its library (for
  example "Amazon EC2"), and Shape Library is the library (for example
  "AWS Architecture 2021").

Contained By lists every enclosing container, separated by `|`. Swim lanes add
a lane number after a colon (`3:2`), which is dropped.
"""

from __future__ import annotations

import csv
import io
import re

from ..model import Diagram, Group, Line, Page, Shape
from ._json import UnknownFormat

_STANDARD = {
    "id", "name", "shape library", "page id", "contained by", "group", "line source",
    "line destination", "source arrow", "destination arrow", "status", "comments",
    "notes", "shape id",
}
_TEXT_AREA = re.compile(r"^text area \d+$", re.IGNORECASE)
_GROUP_NAME = re.compile(r"^group( \d+)?$", re.IGNORECASE)
NO_ARROW = {"", "none"}


def looks_like(text: str) -> bool:
    first = text.lstrip("\ufeff").splitlines()[0] if text.strip() else ""
    cols = {c.strip().lower() for c in first.split(",")}
    return "name" in cols and ("id" in cols) and ("shape library" in cols or "page id" in cols)


def _ids(value: str) -> list[str]:
    out = []
    for part in (value or "").split("|"):
        part = part.strip()
        if not part:
            continue
        out.append(part.split(":", 1)[0].strip())
    return out


def parse(text: str) -> Diagram:
    csv.field_size_limit(2**27)  # A long note is not an error.
    reader = csv.DictReader(io.StringIO(text.lstrip("\ufeff").replace("\0", ""), newline=""))
    try:
        rows = list(reader)
    except csv.Error as exc:
        raise UnknownFormat(f"The CSV file cannot be read: {exc}") from None
    if reader.fieldnames is None:
        return Diagram(source_format="lucid-csv", warnings=["The CSV file is empty"])
    header = {name: (name or "").strip().lower() for name in reader.fieldnames}
    text_cols = sorted(
        [h for h, low in header.items() if _TEXT_AREA.match(low)],
        key=lambda h: int(h.strip().split()[-1]),
    )
    custom_cols = [h for h, low in header.items() if h and low not in _STANDARD and not _TEXT_AREA.match(low) and not low.startswith("comment")]

    def col(row: dict[str, str], name: str) -> str:
        for h, low in header.items():
            if low == name:
                return (row.get(h) or "").strip()
        return ""

    def custom(row: dict[str, str]) -> dict[str, str]:
        return {h.strip(): (row.get(h) or "").strip() for h in custom_cols if (row.get(h) or "").strip()}

    def joined_text(row: dict[str, str]) -> str:
        return "\n".join((row.get(h) or "").strip() for h in text_cols if (row.get(h) or "").strip())

    diagram = Diagram(source_format="lucid-csv")
    groups: dict[str, Group] = {}
    pending_group: list[tuple[str, str]] = []
    order = 0
    for row in rows:
        rid = col(row, "id")
        name = col(row, "name")
        if not rid:
            continue
        order += 1
        if name == "Document" and not col(row, "page id"):
            first = (row.get(text_cols[0]) or "").strip() if text_cols else ""
            diagram.title = first
            diagram.data = custom(row)
            continue
        if name == "Page" and not col(row, "page id"):
            first = (row.get(text_cols[0]) or "").strip() if text_cols else ""
            diagram.pages.append(Page(id=rid, title=first, index=len(diagram.pages), data=custom(row)))
            continue
        page_id = col(row, "page id")
        group_id = col(row, "group")
        if name == "Line":
            diagram.lines.append(
                Line(
                    id=rid,
                    page_id=page_id,
                    source_id=col(row, "line source") or None,
                    target_id=col(row, "line destination") or None,
                    source_arrow=col(row, "source arrow").lower() not in NO_ARROW,
                    target_arrow=col(row, "destination arrow").lower() not in NO_ARROW,
                    text=joined_text(row),
                    data=custom(row),
                    order=order,
                )
            )
            if group_id:
                pending_group.append((group_id, rid))
            continue
        if _GROUP_NAME.match(name) and not col(row, "shape library"):
            groups[rid] = Group(id=rid, page_id=page_id, data=custom(row))
            if group_id:
                pending_group.append((group_id, rid))
            continue
        shape = Shape(
            id=rid,
            page_id=page_id,
            shape_class=name,
            library=col(row, "shape library"),
            text=joined_text(row),
            data=custom(row),
            container_ids=_ids(col(row, "contained by")),
            order=order,
        )
        diagram.shapes.append(shape)
        if group_id:
            pending_group.append((group_id, rid))

    for group_id, member in pending_group:
        group = groups.get(group_id)
        if group is None:
            group = groups.setdefault(group_id, Group(id=group_id, page_id=""))
        group.member_ids.append(member)
    diagram.groups = list(groups.values())
    shapes = {s.id: s for s in diagram.shapes}

    def members(group_id: str, depth: int = 0) -> list[str]:
        out: list[str] = []
        for m in groups[group_id].member_ids if group_id in groups else []:
            if m in groups and depth < 16:
                out.extend(members(m, depth + 1))
            else:
                out.append(m)
        return out

    for gid in groups:
        for m in members(gid):
            if m in shapes:
                shapes[m].group_ids.append(gid)
    if not diagram.pages and diagram.shapes:
        diagram.pages.append(Page(id=diagram.shapes[0].page_id or "page", title=""))
    return diagram
