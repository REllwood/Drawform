"""Format-neutral diagram model produced by every parser.

Parsers turn a Lucid export (REST API JSON, CSV, or Standard Import JSON) into
these classes. Nothing here knows about clouds or Terraform.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Optional


@dataclass(frozen=True)
class BBox:
    x: float
    y: float
    w: float
    h: float

    @property
    def area(self) -> float:
        return max(self.w, 0) * max(self.h, 0)

    def contains(self, other: "BBox", tolerance: float = 2.0) -> bool:
        return (
            other.x >= self.x - tolerance
            and other.y >= self.y - tolerance
            and other.x + other.w <= self.x + self.w + tolerance
            and other.y + other.h <= self.y + self.h + tolerance
            and self.area > other.area
        )


@dataclass
class Shape:
    id: str
    page_id: str
    shape_class: str = ""
    """Lucid's shape class (REST API) or shape name (CSV), such as an icon name."""
    library: str = ""
    """The shape library, when the format reports it (CSV export)."""
    text: str = ""
    """All text areas joined with newlines."""
    data: dict[str, str] = field(default_factory=dict)
    """Custom shape data (Lucid "Shape Data"), keys as written in Lucid."""
    bbox: Optional[BBox] = None
    container_ids: list[str] = field(default_factory=list)
    """Containers the format reports explicitly: CSV "Contained By", the REST
    API's `contains` lists (inverted), or a `parent` shape data value."""
    group_ids: list[str] = field(default_factory=list)
    order: int = 0
    """Position in the source, used to keep output stable."""


@dataclass
class Line:
    id: str
    page_id: str
    source_id: Optional[str]
    target_id: Optional[str]
    source_arrow: bool = False
    target_arrow: bool = False
    text: str = ""
    data: dict[str, str] = field(default_factory=dict)
    order: int = 0


@dataclass
class Group:
    id: str
    page_id: str
    member_ids: list[str] = field(default_factory=list)
    data: dict[str, str] = field(default_factory=dict)


@dataclass
class Page:
    id: str
    title: str = ""
    index: int = 0
    data: dict[str, str] = field(default_factory=dict)


@dataclass
class Diagram:
    title: str = ""
    source_format: str = ""
    pages: list[Page] = field(default_factory=list)
    shapes: list[Shape] = field(default_factory=list)
    lines: list[Line] = field(default_factory=list)
    groups: list[Group] = field(default_factory=list)
    data: dict[str, str] = field(default_factory=dict)
    """Document-level custom data."""
    warnings: list[str] = field(default_factory=list)

    def shape(self, shape_id: str) -> Optional[Shape]:
        for s in self.shapes:
            if s.id == shape_id:
                return s
        return None
