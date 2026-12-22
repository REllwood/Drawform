"""Cloud-neutral architecture model built from a classified diagram.

Generators read this model. A component is one diagram shape that stands for
a cloud resource, a scope (region, VPC, subnet) or an actor (users). A relation
is one connector between two components whose meaning was recognised.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Iterable, Iterator, Optional

CLOUDS = ("aws", "gcp", "azure")
CLOUD_NAMES = {"aws": "AWS", "gcp": "Google Cloud", "azure": "Azure"}


class Props(dict):
    """The options of one component. Remembers which ones a generator looked at."""

    def __init__(self, *args: object, **kwargs: object) -> None:
        super().__init__(*args, **kwargs)
        self.seen: set[str] = set()

    def get(self, key, default=None):  # type: ignore[no-untyped-def]
        self.seen.add(key)
        return super().get(key, default)

    def __getitem__(self, key):  # type: ignore[no-untyped-def]
        self.seen.add(key)
        return super().__getitem__(key)


@dataclass
class Component:
    id: str
    kind: str
    label: str
    cloud: Optional[str] = None
    variant: Optional[str] = None
    name: str = ""
    """Terraform identifier, unique within the architecture."""
    slug: str = ""
    """Name for the cloud resource, unique within the architecture."""
    props: Props = field(default_factory=Props)
    """Checked options from shape data and label hints. Memory is in MB and storage in GB."""
    given: set[str] = field(default_factory=set)
    """The options that came from shape data, not from the label."""
    passthrough: dict[str, str] = field(default_factory=dict)
    """`tf.<attribute>` values from shape data, written verbatim to the resource."""
    parent_id: Optional[str] = None
    """Nearest enclosing container component."""
    containers: list[str] = field(default_factory=list)
    """Every enclosing container component, nearest first. Boxes may overlap,
    so an instance can sit inside both a subnet and an auto scaling group."""
    page_id: str = ""
    confidence: float = 0.0
    evidence: list[str] = field(default_factory=list)
    order: int = 0

    def prop(self, key: str, default: Optional[str] = None) -> Optional[str]:
        value = self.props.get(key)
        return value if value not in (None, "") else default

    def flag(self, key: str, default: bool = False) -> bool:
        value = self.props.get(key)
        if value is None or value == "":
            return default
        return value.strip().lower() in ("1", "true", "yes", "y", "on")

    def int_prop(self, key: str, default: int) -> int:
        value = self.props.get(key)
        try:
            return int(str(value).strip()) if value not in (None, "") else default
        except ValueError:
            return default


@dataclass
class Relation:
    id: str
    source: str
    target: str
    verb: str
    label: str = ""
    confidence: float = 1.0
    evidence: list[str] = field(default_factory=list)
    props: dict[str, str] = field(default_factory=dict)
    """Details read from the connector label: port, protocol and access (read or write)."""
    paths: list[str] = field(default_factory=list)
    """URL paths on the connector label. Empty means every path."""
    line_ids: list[str] = field(default_factory=list)
    """Every connector this relation was read from."""
    other_ports: list[str] = field(default_factory=list)
    """Ports that repeated connectors name besides `props["port"]`, which is the lowest."""


@dataclass
class Architecture:
    title: str
    components: list[Component] = field(default_factory=list)
    relations: list[Relation] = field(default_factory=list)

    def __post_init__(self) -> None:
        self._index: dict[str, Component] = {}
        self.reindex()

    def reindex(self) -> None:
        self._index = {c.id: c for c in self.components}

    def get(self, component_id: Optional[str]) -> Optional[Component]:
        if component_id is None:
            return None
        return self._index.get(component_id)

    def ancestors(self, component: Component) -> Iterator[Component]:
        for container_id in component.containers:
            container = self.get(container_id)
            if container is not None:
                yield container

    def ancestor(self, component: Component, kinds: Iterable[str]) -> Optional[Component]:
        wanted = set(kinds)
        for parent in self.ancestors(component):
            if parent.kind in wanted:
                return parent
        return None

    def children(self, component: Component, kinds: Optional[Iterable[str]] = None) -> list[Component]:
        wanted = set(kinds) if kinds is not None else None
        return [
            c
            for c in self.components
            if c.parent_id == component.id and (wanted is None or c.kind in wanted)
        ]

    def descendants(self, component: Component, kinds: Optional[Iterable[str]] = None) -> list[Component]:
        wanted = set(kinds) if kinds is not None else None
        out = []
        for c in self.components:
            if c is component:
                continue
            if any(a.id == component.id for a in self.ancestors(c)):
                if wanted is None or c.kind in wanted:
                    out.append(c)
        return out

    def of_kind(self, *kinds: str, cloud: Optional[str] = None) -> list[Component]:
        return [
            c for c in self.components if c.kind in kinds and (cloud is None or c.cloud == cloud)
        ]

    def outgoing(self, component: Component, verb: Optional[str] = None) -> list[Relation]:
        return [r for r in self.relations if r.source == component.id and (verb is None or r.verb == verb)]

    def incoming(self, component: Component, verb: Optional[str] = None) -> list[Relation]:
        return [r for r in self.relations if r.target == component.id and (verb is None or r.verb == verb)]
