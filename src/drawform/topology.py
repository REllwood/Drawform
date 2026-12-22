"""Turn a parsed diagram into the cloud-neutral architecture model.

This step classifies every shape, works out which boxes enclose which shapes,
settles each component's cloud and region, names everything, and reads each
connector through a fixed table of supported pairs. Anything it cannot settle
is written to the report, never guessed.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field, replace
from typing import Optional

from . import catalog
from .classify import Classification, classify
from .ir import CLOUD_NAMES, CLOUDS, Architecture, Component, Props, Relation
from .model import Diagram, Line, Shape
from .naming import NameRegistry, kebab, snake
from .paths import read_path
from .report import Finding, RelationDecision, Report, ShapeDecision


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
    pages: list[str] = field(default_factory=list)
    """Pages to read, by title or number. Empty means every page."""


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

_URL = re.compile(r"\b[a-z][a-z0-9+.-]*://[^/\s]*", re.IGNORECASE)
_PATH = re.compile(r"(?<![\w/.])(/[A-Za-z0-9_*{][A-Za-z0-9_\-./{}*+]*)")
_READ = {"read", "reads", "get", "gets", "query", "queries", "fetch", "fetches", "download", "downloads", "consume", "consumes", "receive", "receives", "poll", "polls", "subscribe"}
_WRITE = {"write", "writes", "put", "puts", "upload", "uploads", "send", "sends", "publish", "publishes", "store", "stores", "save", "saves", "enqueue", "enqueues", "produce", "produces"}


def _line_props(text: str) -> dict[str, str]:
    props: dict[str, str] = {}
    if not text.strip():
        return props
    if port := catalog.port_in(text):
        props["port"] = str(port)
    if m := _PATH.search(_URL.sub(" ", text)):
        props["path"] = m.group(1)
    words = set(catalog.tokens(text))
    reads, writes = bool(words & _READ), bool(words & _WRITE)
    if reads and not writes:
        props["access"] = "read"
    elif writes and not reads:
        props["access"] = "write"
    elif reads and writes:
        props["access"] = "readwrite"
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
        self.cloud_from: dict[str, str] = {}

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
            props=Props(cls.props),
            given=set(cls.given),
            passthrough=dict(cls.passthrough),
            page_id=shape.page_id,
            confidence=cls.confidence,
            evidence=list(cls.evidence),
            order=shape.order,
        )
        self.cloud_from[shape.id] = cls.cloud_from
        if cls.kind == "actor.user":
            # People use every cloud, whichever library their icon came from.
            self.components[shape.id].cloud = None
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

    def _depth(self, shape_id: str) -> int:
        """How many explicit containers enclose a shape. Deeper means nearer."""
        shape = self.shapes.get(shape_id)
        return len(set(shape.container_ids)) if shape else 0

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

        present = sorted({c.cloud for c in comps if c.cloud})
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
            if comp.cloud is None and comp.kind != "actor.user":
                kind = catalog.KINDS.get(comp.kind)
                if kind is None or kind.resource:
                    self.report.add(
                        "error",
                        "unknown-cloud",
                        f'Shape "{comp.label or comp.id}" ({comp.kind}) could be on AWS, Google Cloud or Azure. '
                        "Set shape data cloud=aws|gcp|azure on it or on the page, or pass a default cloud.",
                        comp.id,
                        comp.page_id,
                    )
                    if decision is not None:
                        decision.status = "unresolved"
            box = from_containers(comp)
            if box is not None and comp.cloud and box.cloud != comp.cloud:
                self.report.add(
                    "warning",
                    "cloud-conflict",
                    f'"{comp.label or comp.id}" is read as {CLOUD_NAMES[comp.cloud]} but is drawn inside "{box.label or box.kind}", which is read as {CLOUD_NAMES[box.cloud]}. '
                    "It is generated outside that box. Set shape data cloud on one of them",
                    comp.id,
                    comp.page_id,
                )

        self.components = {cid: c for cid, c in self.components.items() if c.cloud or c.kind == "actor.user"}
        for comp in self.components.values():
            comp.containers = [cid for cid in comp.containers if cid in self.components]
            comp.parent_id = comp.containers[0] if comp.containers else None
        self.report.clouds = sorted({c.cloud for c in self.components.values() if c.cloud in CLOUDS and self._creates_something(c)})

    @staticmethod
    def _creates_something(comp: Component) -> bool:
        kind = catalog.KINDS.get(comp.kind)
        return kind is None or kind.resource

    def _check_region(self, comp: Component) -> None:
        """Keep a region only when it is one of this component's cloud."""
        region = comp.props.get("region")
        if region and comp.cloud not in {cloud for cloud, _, _ in catalog.regions_in(region)}:
            self._bad_region(comp, f'region "{region}" is not a region of {comp.cloud}')
            del comp.props["region"]
        elif comp.kind == "scope.region" and not region:
            named = catalog.aws_region_named(comp.label) if comp.cloud == "aws" else None
            if named:
                comp.props["region"] = named
            elif comp.cloud not in self.options.regions:
                self._bad_region(comp, f'region box "{comp.label}" does not name a region drawform knows')

    def _bad_region(self, comp: Component, why: str) -> None:
        self.report.add("warning", "bad-region", f"{why[0].upper()}{why[1:]}, so the default region is used. Set shape data region, or pass one", comp.id, comp.page_id)

    @staticmethod
    def _zone_letter(comp: Component) -> Optional[str]:
        """Zone "a" for "eu-west-1a", "us-central1-a", "AZ A", "Zone 1" or "1"."""
        text = (comp.props.get("zone") or (comp.label if comp.kind == "scope.zone" else "")).strip().lower()
        m = re.search(r"(?:^|\d-?|[\s_-])([a-f]|[1-6])$", text)
        if not m:
            return None
        return m.group(1) if m.group(1).isalpha() else "abcdef"[int(m.group(1)) - 1]

    def resolve_regions(self) -> None:
        for comp in self.components.values():
            if comp.cloud:
                self._check_region(comp)
            letter = self._zone_letter(comp)
            if letter:
                comp.props["zone"] = letter
            elif comp.props.pop("zone", None):
                self.report.add("warning", "bad-shape-data", f'"{comp.label or comp.id}": the zone is not a zone drawform knows, so it was ignored', comp.id, comp.page_id)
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
        for group in self.components.values():
            members = [self.components[m] for m, into in self.absorbed.items() if into == group.id]
            if members:
                self._share_template(group, members)

    def _share_template(self, group: Component, members: list[Component]) -> None:
        """The servers of a group come from one template, which takes its options from the first that has them."""
        title = group.label or group.kind
        for key in catalog.TEMPLATE_OPTIONS:
            holders = [c for c in (*members, group) if c.props.get(key)]
            if not holders:
                continue
            used = holders[0]
            for other in holders[1:]:
                if other.props[key] != used.props[key]:
                    self.report.add("warning", "shared-template", f'"{other.label or other.kind}" says {key} {other.props[key]}, but the servers of "{title}" share one template, '
                                                                  f'which uses {used.props[key]} from "{used.label or used.kind}"', other.id, other.page_id)
            group.props[key] = used.props[key]
            group.given.add(key)
        for member in members:
            lost = sorted(member.given - set(catalog.TEMPLATE_OPTIONS) - catalog.PLACEMENT_OPTIONS) + [f"tf.{k}" for k in sorted(member.passthrough)]
            if lost:
                self.report.add("warning", "ignored-option", f'"{member.label or member.kind}": {", ".join(lost)} has no effect, because the server comes from the template of "{title}". '
                                                             "Set it on the group", member.id, member.page_id)

    def note_pages(self) -> None:
        used = {c.page_id for c in self.components.values() if c.cloud and self._creates_something(c)}
        titles = [p.title or p.id for p in self.diagram.pages if p.id in used]
        if len(used) > 1 and not self.options.pages:
            self.report.add(
                "warning",
                "several-pages",
                "Resources were read from several pages and combined into one deployment: " + ", ".join(f'"{t}"' for t in titles)
                + ". If the pages are alternatives or versions, choose one with --page",
            )

    # -- naming --------------------------------------------------------------

    def assign_names(self) -> None:
        """Name everything uniquely: Terraform identifiers and cloud resource names.

        Equal labels are told apart by shape id, not by drawing order, so moving a
        shape to the front or back does not rename, and so replace, a resource.
        """
        idents, slugs = NameRegistry("_"), NameRegistry("-")

        def base(comp: Component) -> str:
            return comp.props.get("name") or comp.label or comp.kind.split(".", 1)[-1]

        for comp in sorted(self.components.values(), key=lambda c: (snake(base(c)), len(c.id), c.id)):
            fallback = comp.kind.split(".", 1)[-1]
            comp.name = idents.claim(snake(base(comp), fallback=fallback))
            comp.slug = slugs.claim(kebab(comp.props.get("resource_name") or comp.props.get("name") or comp.label or comp.name, fallback=fallback.replace("_", "-"), max_len=60))

    # -- relations -----------------------------------------------------------

    def _endpoint(self, shape_id: Optional[str]) -> Optional[Component]:
        if shape_id is None:
            return None
        shape_id = self.absorbed.get(shape_id, shape_id)
        return self.components.get(shape_id)

    def relations(self) -> list[Relation]:
        found: list[tuple[Line, Optional[Relation], RelationDecision, Optional[Finding]]] = []
        for line in sorted(self.diagram.lines, key=lambda ln: ln.order):
            decision = RelationDecision(line.id, line.source_id, line.target_id, status="ignored")
            rel, problem = self._relation(line, decision)
            self.report.relations.append(decision)
            found.append((line, rel, decision, problem))

        out: dict[tuple, Relation] = {}
        for _, rel, decision, _ in found:
            if rel is None:
                continue
            first = out.setdefault(self._merge_key(rel), rel)
            if first is not rel:
                self._merge(first, rel)
                decision.evidence.append(f"drawn more than once, wired together with connector {first.id}")
        wired = {(r.source, r.target) for r in out.values()}
        for line, _, decision, problem in found:
            if problem is None:
                continue
            a, b = self._endpoint(line.source_id), self._endpoint(line.target_id)
            if problem.code == "unsupported-connection" and a and b and ((b.id, a.id) in wired or (a.id, b.id) in wired):
                decision.status = "ignored"
                decision.evidence.append("the reply to a connector that is already wired")
                continue
            self.report.findings.append(problem)
        return list(out.values())

    @staticmethod
    def _merge_key(rel: Relation) -> tuple:
        """Connectors with the same key ask for the same thing."""
        port = rel.props.get("port") if rel.verb in ("routes", "ingress", "connects") else None
        label = rel.label if rel.verb == "alias" else None
        return rel.source, rel.target, rel.verb, port, label

    def _merge(self, first: Relation, other: Relation) -> None:
        first.line_ids += other.line_ids
        if first.props.get("access", "readwrite") != other.props.get("access", "readwrite"):
            first.props["access"] = "readwrite"
        # A connector without a path already covers every path.
        first.paths = [] if not first.paths or not other.paths else first.paths + [p for p in other.paths if p not in first.paths]
        if "protocol" in other.props:
            first.props.setdefault("protocol", other.props["protocol"])
        if "port" in other.props:
            ports = {first.props.get("port", other.props["port"]), other.props["port"]}
            # Where a port has no effect, only an odd one is worth a finding, so it wins over 443.
            first.props["port"] = min(ports, key=lambda p: (p == "443" and first.verb != "origin", int(p)))
            if len(ports) > 1 and first.verb == "origin":
                a, b = self.components[first.source], self.components[first.target]
                self.report.add("warning", "port-mismatch", f'Two connectors from "{a.label or a.kind}" to "{b.label or b.kind}" name different ports, so the lower one, {first.props["port"]}, is used', b.id, b.page_id)

    def _relation(self, line: Line, decision: RelationDecision) -> tuple[Optional[Relation], Optional[Finding]]:
        """What one connector means. A problem comes back as a finding, not yet reported."""

        def problem(status: str, level: str, code: str, why: str, message: str) -> tuple[None, Finding]:
            decision.status = status
            decision.evidence.append(why)
            return None, Finding(level, code, message, line.id, line.page_id)

        def ignore(why: str) -> tuple[None, None]:
            decision.evidence.append(why)
            return None, None

        def name(comp: Component) -> str:
            return f'"{comp.label or comp.kind}"'

        a, b = self._endpoint(line.source_id), self._endpoint(line.target_id)
        if line.source_id is None or line.target_id is None:
            decision.status = "dangling"
            end = a or b
            if end is None:
                return ignore("connector is not attached at both ends")
            return problem("dangling", "warning", "dangling-connection", "connector is not attached at both ends",
                           f"A connector at {name(end)} is not attached at its other end in Lucid, so it was not wired. Drag its end onto the shape it should reach")
        if a is None or b is None:
            end, other = (a or b), self.shapes.get((line.target_id if a else line.source_id) or "")
            if end is None or other is None or self.report_status(other.id) != "ignored":
                return ignore("one end is not a recognised component")
            return problem("ignored", "info", "unread-connection", "one end is not a recognised component",
                           f'The connector between {name(end)} and "{_first_line(other.text) or other.shape_class or other.id}" was not wired, because the second is not a service drawform knows')
        if a.id == b.id:
            return ignore("both ends are the same component")
        if a.cloud and b.cloud and a.cloud != b.cloud:
            return problem("unsupported", "warning", "cross-cloud", f"connects {a.cloud} to {b.cloud}. Cross-cloud wiring is not generated",
                           f"Connector between {name(a)} ({a.cloud}) and {name(b)} ({b.cloud}) crosses clouds and was not wired")

        directed = line.source_arrow != line.target_arrow
        if line.target_arrow and directed:
            orientations = [(a, b)]
        elif directed:
            orientations = [(b, a)]
        else:
            orientations = [(a, b), (b, a)]
        how = "as drawn" if directed else "undirected"
        matches = [(src, dst, PAIRS[src.kind, dst.kind], how) for src, dst in orientations if (src.kind, dst.kind) in PAIRS]
        if directed and not matches:
            src, dst = orientations[0]
            verb = PAIRS.get((dst.kind, src.kind))
            if verb in SYMMETRIC:
                matches = [(dst, src, verb, "arrow points from the resource to its user")]
        if not matches:
            for end in (a, b):
                kind = catalog.KINDS.get(end.kind)
                if kind is not None and not kind.resource and kind.id != "actor.user":
                    return ignore("connector to a scope or boundary shape")
            return problem("unsupported", "warning", "unsupported-connection", f"no rule for {a.kind} and {b.kind}",
                           f"Connector between {name(a)} and {name(b)} has no Terraform meaning in drawform yet, so it was not wired")
        if len({verb for _, _, verb, _ in matches}) > 1:
            readings = " or ".join(f"{src.label or src.kind} {verb} {dst.label or dst.kind}" for src, dst, verb, _ in matches)
            why = "has an arrowhead at both ends" if line.source_arrow else "has no arrowhead"
            return problem("unsupported", "warning", "ambiguous-direction", f"direction is ambiguous: {readings}",
                           f"Connector between {name(a)} and {name(b)} {why} and could mean {readings}. Draw one arrow for each meaning")
        src, dst, verb, how = matches[0]
        decision.status = "applied"
        decision.verb = verb
        decision.source_id, decision.target_id = src.id, dst.id
        decision.direction = how
        decision.evidence.append(f"{name(src)} {verb} {name(dst)} ({how})")
        props = _line_props(line.text)
        path = props.pop("path", None)
        if path and not read_path(path).parts:
            path = None  # /* means every path, like no path at all.
        if verb == "uses" and "access" not in props:
            # The arrow shows which way messages travel.
            leaves = directed and (a if line.target_arrow else b).id == dst.id
            if dst.kind == "messaging.topic":
                props["access"] = "read" if leaves else "write"
            elif dst.kind == "security.secret" or dst.kind == "messaging.queue" and leaves:
                props["access"] = "read"
        return Relation(
            id=line.id,
            source=src.id,
            target=dst.id,
            verb=verb,
            label=line.text.strip(),
            confidence=1.0 if directed else 0.9,
            evidence=list(decision.evidence),
            props=props,
            paths=[path] if path else [],
            line_ids=[line.id],
        ), None

    def report_status(self, shape_id: str) -> Optional[str]:
        decision = self.report.shape(shape_id)
        return decision.status if decision else None


def select_pages(diagram: Diagram, wanted: list[str]) -> Diagram:
    """Keep only the chosen pages, given by title or by number starting at 1."""
    if not wanted:
        return diagram
    chosen: set[str] = set()
    for want in wanted:
        key = want.strip().casefold()
        hits = [p.id for p in diagram.pages if p.title.strip().casefold() == key]
        if not hits and key.isdecimal() and 1 <= int(key) <= len(diagram.pages):
            hits = [diagram.pages[int(key) - 1].id]
        # Ids come last, because in a CSV export they are row numbers.
        hits = hits or [p.id for p in diagram.pages if p.id == want]
        if not hits:
            titles = ", ".join(f'"{p.title or i}"' for i, p in enumerate(diagram.pages, 1))
            raise ValueError(f'there is no page "{want}". This document has {titles or "no pages"}')
        chosen.update(hits)
    keep = lambda items: [item for item in items if item.page_id in chosen]  # noqa: E731
    return replace(diagram, pages=[p for p in diagram.pages if p.id in chosen], shapes=keep(diagram.shapes), lines=keep(diagram.lines), groups=keep(diagram.groups))


def build(diagram: Diagram, options: Optional[Options] = None) -> tuple[Architecture, Report]:
    """Classify a diagram and build its architecture model and report."""
    options = options or Options()
    diagram = select_pages(diagram, options.pages)
    b = _Builder(diagram, options)
    for warning in diagram.warnings:
        b.report.add("warning", "parse", warning)
    b.classify_all()
    b.containment()
    b.resolve_clouds()
    b.resolve_regions()
    b.absorb()
    b.assign_names()
    b.note_pages()
    relations = b.relations()
    arch = Architecture(
        title=diagram.title,
        components=sorted(b.components.values(), key=lambda c: c.order),
        relations=relations,
    )
    return arch, b.report
