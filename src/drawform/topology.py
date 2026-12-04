"""Turn a parsed diagram into the cloud-neutral architecture model.

This step classifies every shape, works out which boxes enclose which shapes,
settles each component's cloud and region, names everything, and reads each
connector through a fixed table of supported pairs. Anything it cannot settle
is written to the report, never guessed.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Optional

from . import catalog
from .classify import Classification, classify
from .ir import CLOUDS, Architecture, Component, Relation
from .model import Diagram, Line, Shape
from .naming import NameRegistry, snake
from .report import RelationDecision, Report, ShapeDecision


@dataclass
class Options:
    default_cloud: Optional[str] = None
    """Cloud for shapes that name no cloud and have no cloud context."""
    min_confidence: float = 0.6
    """Resource shapes below this confidence are reported and not generated."""
    strict: bool = False
    """Fail when any shape is ambiguous, unsupported or below the threshold."""
    name_prefix: Optional[str] = None
    regions: dict[str, str] = field(default_factory=dict)
    """Region per cloud, overriding what the diagram says."""
    allow_expressions: bool = False
    """Write `tf.` shape data values that start with `expr:` as raw HCL."""


SCOPE_MIN_CONFIDENCE = 0.5

COMPUTE = set(catalog.COMPUTE_KINDS)
NETWORKED_DATA = {"database.sql", "database.cache"}
IAM_TARGETS = {
    "storage.object",
    "database.nosql",
    "messaging.queue",
    "messaging.topic",
    "security.secret",
    "security.kms",
}
ENDPOINTS = {"edge.load_balancer", "edge.cdn", "edge.api_gateway", "compute.vm", "compute.container_service", "compute.function", "compute.autoscaling"}
KMS_ENCRYPTABLE = {"storage.object", "database.sql", "database.nosql", "messaging.queue", "messaging.topic", "security.secret"}

# Verbs whose effect does not depend on which way the arrow points.
SYMMETRIC = {"connects", "uses", "pulls", "egress", "encrypts"}


def _pair_table() -> dict[tuple[str, str], str]:
    table: dict[tuple[str, str], str] = {}
    for target in ("edge.load_balancer", "edge.cdn", "edge.api_gateway", "edge.dns", "compute.vm",
                   "compute.container_service", "compute.function", "compute.autoscaling", "compute.kubernetes"):
        table[("actor.user", target)] = "ingress"
    for target in ("edge.load_balancer", "edge.cdn", "edge.api_gateway", "compute.vm"):
        table[("edge.dns", target)] = "alias"
    for target in ("storage.object", "edge.load_balancer", "compute.container_service", "compute.function"):
        table[("edge.cdn", target)] = "origin"
    for target in ("compute.vm", "compute.autoscaling", "compute.container_service", "compute.function"):
        table[("edge.load_balancer", target)] = "routes"
    table[("edge.load_balancer", "storage.object")] = "routes"
    for target in ("compute.function", "compute.container_service", "edge.load_balancer"):
        table[("edge.api_gateway", target)] = "routes"
    for source in COMPUTE:
        for target in NETWORKED_DATA:
            table[(source, target)] = "connects"
        for target in IAM_TARGETS:
            table[(source, target)] = "uses"
        table[(source, "devops.container_registry")] = "pulls"
        table[(source, "network.nat_gateway")] = "egress"
        table[(source, "network.internet_gateway")] = "egress"
    for source in ("messaging.queue", "messaging.topic", "storage.object"):
        table[(source, "compute.function")] = "triggers"
    table[("messaging.topic", "messaging.queue")] = "subscribes"
    for source in KMS_ENCRYPTABLE:
        table[(source, "security.kms")] = "encrypts"
    table[("network.nat_gateway", "network.internet_gateway")] = "egress"
    return table


PAIRS = _pair_table()

_PATH = re.compile(r"(?<![\w/])(/[A-Za-z0-9_\-./{}*+]*)")
_READ = {"read", "reads", "get", "gets", "query", "queries", "fetch", "fetches", "download", "downloads", "consume", "consumes", "receive", "receives", "poll", "polls", "subscribe"}
_WRITE = {"write", "writes", "put", "puts", "upload", "uploads", "send", "sends", "publish", "publishes", "store", "stores", "save", "saves", "enqueue", "enqueues", "produce", "produces"}


def _line_props(text: str) -> dict[str, str]:
    props: dict[str, str] = {}
    if not text.strip():
        return props
    if m := catalog.PORT.search(text):
        props["port"] = m.group(1)
    if m := _PATH.search(text):
        props["path"] = m.group(1)
    words = set(catalog.tokens(text))
    reads, writes = bool(words & _READ), bool(words & _WRITE)
    if reads and not writes:
        props["access"] = "read"
    elif writes and not reads:
        props["access"] = "write"
    if "https" in words:
        props["protocol"] = "https"
    return props


def _first_line(text: str) -> str:
    for line in text.splitlines():
        if line.strip():
            return line.strip()
    return ""


class _Builder:
    def __init__(self, diagram: Diagram, options: Options) -> None:
        self.diagram = diagram
        self.options = options
        self.report = Report(title=diagram.title, source_format=diagram.source_format)
        self.classes: dict[str, Classification] = {}
        self.shapes: dict[str, Shape] = {s.id: s for s in diagram.shapes}
        self.components: dict[str, Component] = {}
        self.absorbed: dict[str, str] = {}

    # -- classification ------------------------------------------------------

    def classify_all(self) -> None:
        for shape in sorted(self.diagram.shapes, key=lambda s: s.order):
            cls = classify(shape)
            self.classes[shape.id] = cls
            label = shape.text.strip()
            decision = ShapeDecision(
                shape_id=shape.id,
                label=label,
                page_id=shape.page_id,
                status="ignored",
                kind=cls.kind,
                cloud=cls.cloud,
                variant=cls.variant,
                confidence=round(cls.confidence, 3),
                evidence=list(cls.evidence),
            )
            self.report.shapes.append(decision)
            for err in cls.errors:
                self.report.add("error", "bad-shape-data", f"{self._describe(shape)}: {err}", shape.id, shape.page_id)
            for key in cls.unknown_keys:
                self.report.add("info", "unknown-shape-data", f'{self._describe(shape)}: shape data "{key}" is not a known option and was ignored', shape.id, shape.page_id)
            if cls.skip:
                decision.status = "skipped"
                continue
            if cls.unsupported:
                decision.status = "unresolved"
                self.report.add(
                    "warning",
                    "unsupported-service",
                    f"{self._describe(shape)} looks like {cls.unsupported}, which drawform does not generate yet. "
                    "Add shape data terraform_type and tf.* attributes to emit it directly.",
                    shape.id,
                    shape.page_id,
                )
                continue
            if cls.kind is None:
                if cls.props.get("service") or cls.errors:
                    decision.status = "unresolved"
                continue
            if cls.kind == "passthrough":
                decision.status = "passthrough"
                self._add_component(shape, cls)
                continue
            kind = catalog.KINDS[cls.kind]
            threshold = self.options.min_confidence if kind.resource else SCOPE_MIN_CONFIDENCE
            if self.options.strict and kind.resource:
                threshold = max(threshold, 0.75)
            if cls.confidence < threshold:
                decision.status = "below-threshold"
                level = "error" if self.options.strict and kind.resource else "warning"
                self.report.add(
                    level,
                    "low-confidence",
                    f"{self._describe(shape)} might be a {kind.title.lower()} (confidence {cls.confidence:.2f}, "
                    f"threshold {threshold:.2f}). Set shape data service={cls.kind.split('.', 1)[1]} to confirm it.",
                    shape.id,
                    shape.page_id,
                )
                continue
            decision.status = "resource" if kind.resource else ("actor" if cls.kind == "actor.user" else "scope")
            self._add_component(shape, cls)

    def _describe(self, shape: Shape) -> str:
        label = _first_line(shape.text)
        page = next((p for p in self.diagram.pages if p.id == shape.page_id), None)
        where = f' on page "{page.title}"' if page and page.title and len(self.diagram.pages) > 1 else ""
        if label:
            return f'Shape "{label}"{where}'
        return f"Shape {shape.id}" + (f' ("{shape.shape_class}")' if shape.shape_class else "") + where

    def _add_component(self, shape: Shape, cls: Classification) -> None:
        self.components[shape.id] = Component(
            id=shape.id,
            kind=cls.kind or "passthrough",
            label=_first_line(shape.text),
            cloud=cls.cloud,
            variant=cls.variant,
            props=dict(cls.props),
            passthrough=dict(cls.passthrough),
            page_id=shape.page_id,
            confidence=cls.confidence,
            evidence=list(cls.evidence),
            order=shape.order,
        )
        if cls.terraform_type:
            self.components[shape.id].props["terraform_type"] = cls.terraform_type

    # -- containment ---------------------------------------------------------

    def _is_container(self, comp: Component) -> bool:
        kind = catalog.KINDS.get(comp.kind)
        return bool(kind and kind.container)

    def containment(self) -> None:
        containers = [c for c in self.components.values() if self._is_container(c)]
        groups_by_member: dict[str, list[list[str]]] = {}
        for group in self.diagram.groups:
            for member in group.member_ids:
                groups_by_member.setdefault(member, []).append(group.member_ids)

        for comp in self.components.values():
            shape = self.shapes[comp.id]
            found: list[tuple[float, int, str]] = []
            seen: set[str] = set()
            # Geometry: every container whose box encloses this shape's box.
            if shape.bbox is not None:
                for cont in containers:
                    if cont.id == comp.id or cont.page_id != comp.page_id:
                        continue
                    cbox = self.shapes[cont.id].bbox
                    if cbox is not None and cbox.contains(shape.bbox):
                        found.append((cbox.area, 0, cont.id))
                        seen.add(cont.id)
            # Explicit containers (CSV "Contained By", REST "contains", or a
            # `parent` shape data value), ordered innermost first below.
            for parent_id in self._explicit_containers(shape):
                if parent_id in self.components and parent_id not in seen and parent_id != comp.id:
                    if self._is_container(self.components[parent_id]):
                        found.append((float("inf"), -self._depth(parent_id), parent_id))
                        seen.add(parent_id)
            # Groups: a group holding exactly one container encloses the rest.
            if not found:
                for members in groups_by_member.get(comp.id, []):
                    conts = [m for m in members if m in self.components and m != comp.id and self._is_container(self.components[m])]
                    if len(conts) == 1 and conts[0] not in seen:
                        found.append((float("inf"), 99, conts[0]))
                        seen.add(conts[0])
            found.sort(key=lambda item: (item[0], item[1]))
            comp.containers = [cid for _, _, cid in found]
            comp.parent_id = comp.containers[0] if comp.containers else None

        # Fill in each container's own containers, keeping nearest first.
        for comp in self.components.values():
            chain = list(comp.containers)
            i = 0
            while i < len(chain) and len(chain) < 64:
                for up in self.components[chain[i]].containers:
                    if up not in chain and up != comp.id:
                        chain.append(up)
                i += 1
            comp.containers = chain
            comp.parent_id = chain[0] if chain else None

        placed = sum(1 for c in self.components.values() if c.containers)
        placing = ("network.vpc", "network.subnet", "network.security_group", "scope.zone", "scope.region", "scope.resource_group")
        containers = [c for c in self.components.values() if c.kind in placing]
        if containers and placed == 0 and self.diagram.source_format == "lucid-api":
            self.report.add(
                "warning",
                "placement-unknown",
                "The Lucid API reports no shape positions and none of the container shapes listed their contents, "
                "so nothing could be placed inside VPCs, subnets or groups. Export \"CSV of shape data\" from Lucid "
                "instead, or add shape data parent=<container label> to each resource.",
            )

    def _explicit_containers(self, shape: Shape) -> list[str]:
        ids = list(shape.container_ids)
        props, _, _ = catalog.normalise_data(shape.data)
        parent = (props.get("parent") or "").strip()
        if parent:
            if parent in self.shapes:
                ids.append(parent)
            else:
                wanted = parent.lower()
                matches = [s.id for s in self.diagram.shapes if _first_line(s.text).lower() == wanted and s.page_id == shape.page_id]
                if len(matches) == 1:
                    ids.append(matches[0])
                else:
                    self.report.add(
                        "error" if matches else "warning",
                        "bad-parent",
                        f'{self._describe(shape)}: parent "{parent}" matches {len(matches)} shapes on its page. Use a unique label or the shape id',
                        shape.id,
                        shape.page_id,
                    )
        return ids

    def _depth(self, shape_id: str, guard: int = 0) -> int:
        """How many explicit containers enclose a shape. Deeper means nearer."""
        shape = self.shapes.get(shape_id)
        if shape is None or guard > 32:
            return 0
        return len(set(shape.container_ids))

    # -- cloud, region, zone -------------------------------------------------

    def _doc_cloud(self, comp: Component) -> tuple[Optional[str], str]:
        page = next((p for p in self.diagram.pages if p.id == comp.page_id), None)
        for source, data in (("page", page.data if page else {}), ("document", self.diagram.data)):
            props, _, _ = catalog.normalise_data(data)
            cloud = catalog.normalise_cloud(props.get("cloud"))
            if cloud:
                return cloud, f"{source} shape data cloud={props['cloud']}"
        if self.options.default_cloud:
            return self.options.default_cloud, f"default cloud option {self.options.default_cloud}"
        return None, ""

    def resolve_clouds(self) -> None:
        comps = sorted(self.components.values(), key=lambda c: c.order)

        def from_containers(comp: Component) -> Optional[Component]:
            for cid in comp.containers:
                cont = self.components[cid]
                if cont.cloud:
                    return cont
            return None

        for _ in range(3):
            for comp in comps:
                if comp.cloud:
                    continue
                cont = from_containers(comp)
                if cont is not None:
                    comp.cloud = cont.cloud
                    comp.evidence.append(f'inside "{cont.label or cont.kind}" ({cont.cloud})')
            # Containers with no cloud of their own take it from what they hold.
            for comp in comps:
                if comp.cloud or not self._is_container(comp):
                    continue
                inner = {c.cloud for c in comps if comp.id in c.containers and c.cloud}
                if len(inner) == 1:
                    comp.cloud = next(iter(inner))
                    comp.evidence.append(f"everything inside it is {comp.cloud}")

        present = sorted({c.cloud for c in comps if c.cloud and catalog.KINDS.get(c.kind, None) is not None})
        for comp in comps:
            if comp.cloud or comp.kind == "actor.user":
                continue
            cloud, why = self._doc_cloud(comp)
            if cloud:
                comp.cloud = cloud
                comp.evidence.append(why)
            elif len(present) == 1:
                comp.cloud = present[0]
                comp.evidence.append(f"the rest of the diagram is {present[0]}")
        for comp in comps:
            decision = self.report.shape(comp.id)
            if decision is not None:
                decision.cloud = comp.cloud
                decision.evidence = list(comp.evidence)
            if comp.cloud is None and comp.kind != "actor.user" and comp.kind != "scope.cloud":
                kind = catalog.KINDS.get(comp.kind)
                if kind is None or kind.resource or kind.container:
                    level = "error"
                    self.report.add(
                        level,
                        "unknown-cloud",
                        f'Shape "{comp.label or comp.id}" ({comp.kind}) could be on AWS, Google Cloud or Azure. '
                        "Set shape data cloud=aws|gcp|azure on it or on the page, or pass a default cloud.",
                        comp.id,
                        comp.page_id,
                    )
                    if decision is not None:
                        decision.status = "unresolved"

        self.components = {cid: c for cid, c in self.components.items() if c.cloud or c.kind in ("actor.user", "scope.cloud")}
        self.report.clouds = sorted({c.cloud for c in self.components.values() if c.cloud in CLOUDS and c.kind != "scope.cloud"})

    def resolve_regions(self) -> None:
        for comp in self.components.values():
            if not comp.cloud:
                continue
            override = self.options.regions.get(comp.cloud)
            if override:
                comp.props["region"] = override
                continue
            if comp.props.get("region"):
                continue
            for cid in comp.containers:
                cont = self.components[cid]
                if cont.kind == "scope.region" and cont.props.get("region"):
                    comp.props["region"] = cont.props["region"]
                    break
        for comp in self.components.values():
            if comp.props.get("zone"):
                continue
            for cid in comp.containers:
                cont = self.components[cid]
                if cont.kind == "scope.zone":
                    comp.props["zone_of"] = cont.id
                    if cont.props.get("zone"):
                        comp.props["zone"] = cont.props["zone"]
                    break

    # -- absorption: instances drawn inside an auto scaling group ---------------

    def absorb(self) -> None:
        for comp in self.components.values():
            if comp.kind != "compute.vm":
                continue
            for cid in comp.containers:
                cont = self.components[cid]
                if cont.kind == "compute.autoscaling" and cont.cloud == comp.cloud:
                    self.absorbed[comp.id] = cont.id
                    comp.props["absorbed_by"] = cont.id
                    decision = self.report.shape(comp.id)
                    if decision is not None:
                        decision.evidence.append(f'becomes the instance template of "{cont.label or cont.kind}"')
                    break

    # -- naming --------------------------------------------------------------

    def assign_names(self) -> None:
        registry = NameRegistry()
        for comp in sorted(self.components.values(), key=lambda c: c.order):
            explicit = comp.props.get("name")
            base_text = explicit or comp.label or comp.kind.split(".", 1)[-1]
            comp.name = registry.claim(snake(base_text, fallback=comp.kind.split(".", 1)[-1]))

    # -- relations -----------------------------------------------------------

    def _endpoint(self, shape_id: Optional[str]) -> Optional[Component]:
        if shape_id is None:
            return None
        shape_id = self.absorbed.get(shape_id, shape_id)
        return self.components.get(shape_id)

    def relations(self) -> list[Relation]:
        out: list[Relation] = []
        for line in sorted(self.diagram.lines, key=lambda ln: ln.order):
            rel, decision = self._relation(line)
            self.report.relations.append(decision)
            if rel is not None:
                out.append(rel)
        return out

    def _relation(self, line: Line) -> tuple[Optional[Relation], RelationDecision]:
        decision = RelationDecision(line.id, line.source_id, line.target_id, status="ignored")
        a, b = self._endpoint(line.source_id), self._endpoint(line.target_id)
        if line.source_id is None or line.target_id is None:
            decision.status = "dangling"
            decision.evidence.append("connector is not attached at both ends")
            return None, decision
        if a is None or b is None:
            decision.evidence.append("one end is not a recognised component")
            return None, decision
        if a.id == b.id:
            decision.evidence.append("both ends are the same component")
            return None, decision
        if a.cloud and b.cloud and a.cloud != b.cloud:
            decision.status = "unsupported"
            decision.evidence.append(f"connects {a.cloud} to {b.cloud}. Cross-cloud wiring is not generated")
            self.report.add("warning", "cross-cloud", f'Connector between "{a.label}" ({a.cloud}) and "{b.label}" ({b.cloud}) crosses clouds and was not wired', line.id, line.page_id)
            return None, decision

        if line.target_arrow and not line.source_arrow:
            orientations = [(a, b, "as drawn")]
            directed = True
        elif line.source_arrow and not line.target_arrow:
            orientations = [(b, a, "as drawn")]
            directed = True
        else:
            orientations = [(a, b, "undirected"), (b, a, "undirected")]
            directed = False

        matches: list[tuple[Component, Component, str, str]] = []
        for src, dst, how in orientations:
            verb = PAIRS.get((src.kind, dst.kind))
            if verb:
                matches.append((src, dst, verb, how))
        if directed and not matches:
            src, dst, _ = orientations[0]
            verb = PAIRS.get((dst.kind, src.kind))
            if verb in SYMMETRIC:
                matches.append((dst, src, verb, "arrow points from the resource to its user"))
        if not matches:
            if not catalog.KINDS.get(a.kind, catalog.KINDS["actor.user"]).resource and a.kind != "actor.user":
                decision.evidence.append("connector to a scope or boundary shape")
                return None, decision
            if not catalog.KINDS.get(b.kind, catalog.KINDS["actor.user"]).resource and b.kind != "actor.user":
                decision.evidence.append("connector to a scope or boundary shape")
                return None, decision
            decision.status = "unsupported"
            decision.evidence.append(f"no rule for {a.kind} and {b.kind}")
            self.report.add(
                "warning",
                "unsupported-connection",
                f'Connector between "{a.label or a.kind}" and "{b.label or b.kind}" has no Terraform meaning in drawform yet, so it was not wired',
                line.id,
                line.page_id,
            )
            return None, decision
        verbs = {(m[0].id, m[1].id, m[2]) for m in matches}
        if len(verbs) > 1 and len({m[2] for m in matches}) > 1:
            decision.status = "unsupported"
            decision.evidence.append("direction is ambiguous: " + " or ".join(f"{m[0].label} {m[2]} {m[1].label}" for m in matches))
            self.report.add(
                "warning",
                "ambiguous-direction",
                f'Connector between "{a.label}" and "{b.label}" has no arrowhead and could mean either '
                + " or ".join(f'"{m[0].label} {m[2]} {m[1].label}"' for m in matches)
                + ". Add an arrowhead to choose.",
                line.id,
                line.page_id,
            )
            return None, decision
        src, dst, verb, how = matches[0]
        decision.status = "applied"
        decision.verb = verb
        decision.source_id, decision.target_id = src.id, dst.id
        decision.direction = how
        decision.evidence.append(f'"{src.label or src.kind}" {verb} "{dst.label or dst.kind}" ({how})')
        rel = Relation(
            id=line.id,
            source=src.id,
            target=dst.id,
            verb=verb,
            label=line.text.strip(),
            confidence=1.0 if directed else 0.9,
            evidence=list(decision.evidence),
            props=_line_props(line.text),
        )
        return rel, decision


def build(diagram: Diagram, options: Optional[Options] = None) -> tuple[Architecture, Report]:
    """Classify a diagram and build its architecture model and report."""
    options = options or Options()
    b = _Builder(diagram, options)
    for warning in diagram.warnings:
        b.report.add("warning", "parse", warning)
    b.classify_all()
    b.containment()
    b.resolve_clouds()
    b.resolve_regions()
    b.absorb()
    b.assign_names()
    relations = b.relations()
    arch = Architecture(
        title=diagram.title,
        components=sorted(b.components.values(), key=lambda c: c.order),
        relations=relations,
    )
    return arch, b.report
