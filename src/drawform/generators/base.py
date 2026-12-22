"""Shared machinery for the AWS, Google Cloud and Azure generators."""

from __future__ import annotations

import json
import re
from collections import defaultdict
from dataclasses import dataclass, field
from typing import Any, Callable, Optional, Union

from .. import cidr as cidrlib
from .. import hcl
from ..catalog import KINDS, PLACEMENT_OPTIONS
from ..hcl import Block, Comment, Expr
from ..ir import CLOUD_NAMES, Architecture, Component, Relation
from ..naming import PREFIX_MAX, PREFIX_PATTERN, PREFIX_RULE, RESERVED_STARTS, kebab, shorten, snake
from ..report import ConversionError, Report

SECTIONS = [
    ("versions", "versions.tf"),
    ("providers", "providers.tf"),
    ("variables", "variables.tf"),
    ("locals", "locals.tf"),
    ("apis", "apis.tf"),
    ("network", "network.tf"),
    ("security", "security.tf"),
    ("data", "data.tf"),
    ("messaging", "messaging.tf"),
    ("compute", "compute.tf"),
    ("iam", "iam.tf"),
    ("edge", "edge.tf"),
    ("custom", "custom.tf"),
    ("outputs", "outputs.tf"),
]

BUILD_ORDER = [
    "scope.resource_group",
    "network.vpc",
    "network.subnet",
    "network.security_group",
    "network.internet_gateway",
    "network.nat_gateway",
    "security.kms",
    "security.secret",
    "storage.object",
    "database.nosql",
    "messaging.topic",
    "messaging.queue",
    "devops.container_registry",
    "database.sql",
    "database.cache",
    "compute.vm",
    "compute.autoscaling",
    "compute.kubernetes",
    "compute.container_service",
    "compute.function",
    "edge.load_balancer",
    "edge.api_gateway",
    "edge.cdn",
    "edge.dns",
]


@dataclass
class Settings:
    name_prefix: str = "app"
    provider_versions: dict[str, str] = field(default_factory=dict)
    region: Optional[str] = None
    allow_expressions: bool = False
    """Let `tf.` values starting with `expr:` write raw HCL expressions."""


class Module:
    """Terraform files for one cloud, built block by block."""

    def __init__(self, cloud: str) -> None:
        self.cloud = cloud
        self.sections: dict[str, list[Union[Block, Comment]]] = defaultdict(list)
        self.variables: dict[str, Block] = {}
        self.outputs: dict[str, Block] = {}
        self.locals: dict[str, Any] = {}
        self.providers: dict[str, dict[str, str]] = {}
        self.provider_blocks: list[Block] = []
        self.extra_files: dict[str, str] = {}
        self.addresses: dict[str, list[str]] = defaultdict(list)
        self._resources: dict[tuple[str, str], Block] = {}
        self._data: dict[tuple[str, str], Block] = {}

    # -- blocks --------------------------------------------------------------

    def has(self, rtype: str, name: str) -> bool:
        return (rtype, name) in self._resources

    def get(self, rtype: str, name: str) -> Optional[Block]:
        return self._resources.get((rtype, name))

    def resource(self, section: str, rtype: str, name: str, component: Optional[Component] = None) -> Block:
        base, n = name, 2
        while (rtype, name) in self._resources:
            name = f"{base}_{n}"
            n += 1
        block = Block("resource", [rtype, name])
        self._resources[(rtype, name)] = block
        self.sections[section].append(block)
        if component is not None:
            self.addresses[component.id].append(f"{rtype}.{name}")
        return block

    def data(self, section: str, dtype: str, name: str) -> tuple[Block, bool]:
        """Return the data block, creating it once. The flag says whether it is new."""
        key = (dtype, name)
        if key in self._data:
            return self._data[key], False
        block = Block("data", [dtype, name])
        self._data[key] = block
        self.sections[section].append(block)
        return block, True

    def drop(self, section: str, block: Block) -> None:
        """Take back a resource that turned out not to be needed."""
        self.sections[section].remove(block)
        rtype, name = block.labels
        del self._resources[(rtype, name)]
        for addresses in self.addresses.values():
            if f"{rtype}.{name}" in addresses:
                addresses.remove(f"{rtype}.{name}")

    def comment(self, section: str, text: str) -> None:
        self.sections[section].append(Comment(text))

    def variable(
        self,
        name: str,
        type_: str,
        description: str,
        default: Any = None,
        has_default: bool = True,
        sensitive: bool = False,
        validation: Optional[tuple[str, str]] = None,
    ) -> Expr:
        if name not in self.variables:
            block = Block("variable", [name])
            block.set("description", description)
            block.set("type", Expr(type_))
            if has_default:
                block.set("default", default if default is not None else Expr("null"))
            if sensitive:
                block.set("sensitive", True)
            if validation:
                v = block.block("validation")
                v.set("condition", Expr(validation[0]))
                v.set("error_message", validation[1])
            self.variables[name] = block
        return Expr(f"var.{name}")

    def output(self, name: str, value: Any, description: str, sensitive: bool = False) -> None:
        base, n = name, 2
        while name in self.outputs:
            name = f"{base}_{n}"
            n += 1
        block = Block("output", [name])
        block.set("description", description)
        block.set("value", value)
        if sensitive:
            block.set("sensitive", True)
        self.outputs[name] = block

    def require(self, local_name: str, source: str, version: str) -> None:
        self.providers.setdefault(local_name, {"source": source, "version": version})

    # -- rendering -----------------------------------------------------------

    def render(self) -> dict[str, str]:
        files: dict[str, str] = {}
        terraform = Block("terraform")
        terraform.set("required_version", ">= 1.5.0")
        rp = terraform.block("required_providers")
        for local_name in sorted(self.providers):
            rp.set(local_name, dict(self.providers[local_name]))
        files["versions.tf"] = hcl.render([terraform])
        if self.provider_blocks:
            files["providers.tf"] = hcl.render(self.provider_blocks)
        if self.variables:
            files["variables.tf"] = hcl.render(self.variables[k] for k in self.variables)
        if self.locals:
            block = Block("locals")
            for k, v in self.locals.items():
                block.set(k, v)
            files["locals.tf"] = hcl.render([block])
        for section, filename in SECTIONS:
            if section in ("versions", "providers", "variables", "locals", "outputs"):
                continue
            items = self.sections.get(section)
            if items:
                files[filename] = hcl.render(items)
        if self.outputs:
            files["outputs.tf"] = hcl.render(self.outputs[k] for k in self.outputs)
        files.update(self.extra_files)
        return files


def literal(value: str, allow_expressions: bool = False) -> Any:
    """Read a shape data value for a `tf.` passthrough attribute.

    `expr:` values become raw HCL only when expressions are allowed. Otherwise
    they stay quoted strings, so diagram text cannot inject HCL by default.
    """
    v = value.strip()
    if v.startswith("expr:") and allow_expressions:
        return Expr(v[5:].strip())
    if v.startswith("json:"):
        try:
            return hcl.jsonencode(json.loads(v[5:]))
        except ValueError:
            return v
    low = v.lower()
    if low in ("true", "false"):
        return low == "true"
    if re.fullmatch(r"-?\d+", v):
        return int(v)
    if re.fullmatch(r"-?\d+\.\d+", v):
        return float(v)
    if (v.startswith("[") and v.endswith("]")) or (v.startswith("{") and v.endswith("}")):
        try:
            return json.loads(v)
        except ValueError:
            return v
    return v


def apply_passthrough(block: Block, attrs: dict[str, str], allow_expressions: bool = False) -> tuple[list[str], list[str]]:
    """Set `tf.` attributes on a block and return the ones applied and refused.

    Dotted keys create nested blocks.
    """
    applied, refused = [], []
    for key in sorted(attrs):
        parts = [p for p in key.split(".") if p]
        if not parts or not all(re.fullmatch(r"[A-Za-z_][A-Za-z0-9_-]*", p) for p in parts):
            refused.append(key)
            continue
        target = block
        for part in parts[:-1]:
            existing = next((b for b in target.body if isinstance(b, Block) and b.type == part and not b.labels), None)
            target = existing if existing is not None else target.block(part)
        name = parts[-1]
        target.body = [item for item in target.body if not (isinstance(item, hcl.Attr) and item.name == name)]
        target.set(name, literal(attrs[key], allow_expressions))
        applied.append(key)
    return applied, refused


SHORT_PREFIX_MAX = 11


RESERVED_DATABASES = {
    "admin", "database", "databases", "db", "default", "group", "index", "information_schema", "key", "master", "model", "msdb", "mysql", "order",
    "performance_schema", "postgres", "public", "rdsadmin", "schema", "select", "session_user", "sys", "system", "table", "template0", "template1", "tempdb", "test", "user", "users",
    "azure_maintenance", "azure_sys",
}


def database_name(c: Component) -> str:
    """A database name that no engine reserves or creates by itself."""
    name = snake(c.props.get("name") or c.label or c.name, fallback="app")[:60]
    return f"{name}_db" if name in RESERVED_DATABASES else name


def domain_in(text: str) -> Optional[str]:
    """The first domain name in a label. Instance types such as t3.micro do not count."""
    m = re.search(r"\b((?:[a-z0-9-]+\.)+[a-z]{2,})\b", (text or "").lower())
    if not m or re.fullmatch(r"[a-z]+\d*[a-z]*\.(?:nano|micro|small|medium|large|\d*xlarge|metal)", m.group(1)):
        return None
    return m.group(1)


def scaling(c: Component, low: int, high: int, desired: Optional[int] = None) -> tuple[int, int, int]:
    """Minimum, desired and maximum size, always in that order. Stated values win over defaults."""
    given = {k: c.int_prop(k, 0) for k in ("min", "count", "max") if c.props.get(k)}
    if "max" in given:
        given["max"] = max(given["max"], given.get("min", 0), 1)
    bounds = [v for k, v in given.items()]
    low = given.get("min", min([low, *bounds]))
    want = given.get("count", max(low, min(desired if desired is not None else low, given.get("max", high))))
    top = given.get("max", max(high, want, low))
    return low, min(max(want, low), max(top, want)), max(top, want)


class BaseGenerator:
    cloud = ""
    main: dict[str, tuple[str, ...]] = {}
    """The resource types that `tf.` shape data reaches, per component kind."""
    network_word = "VPC"

    def __init__(self, arch: Architecture, report: Report, settings: Settings) -> None:
        self.arch = arch
        self.report = report
        self.settings = settings
        self.m = Module(self.cloud)
        self.comps = [c for c in arch.components if c.cloud == self.cloud]
        self.ids = {c.id for c in self.comps}
        self.relations = [
            r for r in arch.relations if r.source in self.ids or r.target in self.ids
        ]
        self.h: dict[str, dict[str, Any]] = defaultdict(dict)
        """Handles per component id: references other builders need."""
        self.skipped: set[str] = set()
        """Components that were not generated, so connectors to them are not wired."""
        self.listens: dict[str, set[int]] = defaultdict(set)
        """The ports a load balancer or a managed container listens on, per component id."""
        self.implicit_vpc: Optional[Component] = None

    # -- helpers -------------------------------------------------------------

    def of(self, *kinds: str) -> list[Component]:
        return [c for c in self.comps if c.kind in kinds]

    def comp(self, component_id: str) -> Optional[Component]:
        c = self.arch.get(component_id)
        return c if c is not None and c.cloud == self.cloud else None

    def within(self, c: Component, *kinds: str) -> Optional[Component]:
        """The nearest enclosing box of these kinds that belongs to this cloud."""
        return next((a for a in self.arch.ancestors(c) if a.kind in kinds and a.cloud == self.cloud), None)

    def main_block(self, c: Component) -> Optional[Block]:
        for address in self.m.addresses.get(c.id, []):
            rtype, name = address.split(".", 1)
            if rtype in self.main.get(c.kind, ()):
                return self.m.get(rtype, name)
        return None

    def label(self, c: Component) -> str:
        return c.label or KINDS[c.kind].title if c.kind in KINDS else (c.label or c.kind)

    def some(self, comps: list[Component]) -> str:
        """The labels of a few components, for a message about all of them."""
        return ", ".join(f'"{self.label(c)}"' for c in comps[:4]) + (f" and {len(comps) - 4} more" if len(comps) > 4 else "")

    def slug(self, c: Component, max_len: int = 40) -> str:
        """The component's unique cloud name, cut to length without losing uniqueness."""
        return shorten(c.slug or c.name.replace("_", "-"), max_len)

    def named(self, stem: str, limit: int = 100, end: str = "") -> Expr:
        """`${var.name_prefix}-stem` plus an ending, within a length limit for every valid prefix.

        Stems are unique, so they are cut with a hash. Where the limit leaves
        little room, the prefix is the part that gets shorter.
        """
        room = limit - PREFIX_MAX - 1 - len(end)
        if room >= min(len(stem), 16):
            return hcl.template(Expr("var.name_prefix"), "-" + shorten(stem, min(room, 40)) + end)
        self.m.locals.setdefault("short_prefix", Expr(
            f'length(var.name_prefix) <= {SHORT_PREFIX_MAX} ? var.name_prefix : "${{trimsuffix(substr(var.name_prefix, 0, 6), "-")}}-${{substr(sha1(var.name_prefix), 0, 4)}}"'
        ))
        return hcl.template(Expr("local.short_prefix"), "-" + shorten(stem, limit - SHORT_PREFIX_MAX - 1 - len(end)) + end)

    def stem(self, block: Block) -> str:
        """A name for a resource no shape names, as unique as its address."""
        return kebab(block.labels[1], max_len=200)

    def res_name(self, c: Component, limit: int = 100, end: str = "") -> Expr:
        """A cloud resource name like "${var.name_prefix}-orders-db"."""
        return self.named(self.slug(c), limit, end)

    def env_name(self, c: Component, suffix: str) -> str:
        return f"{c.name}_{suffix}".upper()

    def pick_region(self, default: str) -> str:
        regions = sorted({c.props["region"] for c in self.comps if c.props.get("region")})
        if len(regions) > 1 and not self.settings.region:
            self.warn("multiple-regions", f"The diagram shows several {CLOUD_NAMES[self.cloud]} regions ({', '.join(regions)}). Everything is generated in {regions[0]}")
        return self.settings.region or (regions[0] if regions else default)

    def prefix_variable(self) -> None:
        checks = [f'can(regex("{PREFIX_PATTERN}", var.name_prefix))', "length(var.name_prefix) >= 2", f"length(var.name_prefix) <= {PREFIX_MAX}"]
        checks += [f'!startswith("${{var.name_prefix}}-", "{start}")' for start in RESERVED_STARTS]
        self.m.variable("name_prefix", "string", "Prefix for resource names.", self.settings.name_prefix,
                        validation=(" && ".join(checks + ['!strcontains(var.name_prefix, "google")']), f"{PREFIX_RULE}, not internal-, sg- or a Google name."))

    # -- addresses -----------------------------------------------------------

    def plan_addresses(self, networks: tuple[int, int], subnets: tuple[int, int], contained: bool = True) -> None:
        """Settle every address range before anything uses one.

        `networks` and `subnets` are the largest and smallest prefix lengths the
        cloud accepts. `contained` says whether a subnet must sit inside its
        network's range. Ranges that cannot work are reported and replaced.
        """
        self.nets: dict[str, cidrlib.Network] = {}
        vpcs = self.of("network.vpc")
        drawn: dict[str, list[Component]] = defaultdict(list)
        for sub in self.of("network.subnet"):
            home = self.within(sub, "network.vpc") or (vpcs[0] if vpcs else None)
            drawn[home.id if home else ""].append(sub)

        def usable(c: Component, sizes: tuple[int, int]) -> Optional[cidrlib.Network]:
            text = c.props.get("cidr")
            net = cidrlib.parse(text)
            if net is not None and sizes[0] <= net.prefixlen <= sizes[1]:
                return net
            if text:
                self._bad_range(c, text, f"is not an IPv4 range between /{sizes[0]} and /{sizes[1]}")
            return None

        stated = {c.id: usable(c, networks) for c in vpcs}
        inner = {c.id: usable(c, subnets) for subs in drawn.values() for c in subs}
        for home in [c.id for c in vpcs] + [""]:
            ranges = [inner[s.id] for s in drawn[home] if inner[s.id]]
            if stated.get(home) is None and ranges:
                stated[home] = cidrlib.enclosing(ranges[0], networks[0])
        pool = cidrlib.NetworkRanges(net for net in stated.values() if net)
        for home in [c.id for c in vpcs] + [""]:
            net = self.nets[home] = stated.get(home) or pool.next()
            taken: list[cidrlib.Network] = []
            for sub in drawn[home]:
                wanted = inner[sub.id]
                if wanted is None:
                    continue
                if contained and not wanted.subnet_of(net):
                    self._bad_range(sub, str(wanted), f"is outside its network, {net}")
                elif any(wanted.overlaps(t) for t in taken):
                    self._bad_range(sub, str(wanted), "overlaps another subnet")
                else:
                    taken.append(wanted)
                    self.nets[sub.id] = wanted
            self.h[home or "implicit"]["alloc"] = cidrlib.Allocator(net, cidrlib.child_prefix(net, len(drawn[home]) + 2), taken)
        self.more_ranges = pool
        chosen = [c for c in vpcs if contained and not stated[c.id]] + [s for subs in drawn.values() for s in subs if s.id not in self.nets]
        if chosen:
            self.info("chosen-cidr", f"Address ranges were chosen for {self.some(chosen)}, in the order they are drawn. Write the ranges into the diagram before you deploy, "
                      "because a range that changes later replaces the subnet and everything in it")

    def _bad_range(self, c: Component, text: str, why: str) -> None:
        self.warn("bad-cidr", f'"{self.label(c)}": {text} {why}, so another range was chosen', c)

    def next_range(self, vpc: Component) -> cidrlib.Network:
        try:
            return self.h[vpc.id]["alloc"].next()
        except cidrlib.NoRoom as exc:
            message = f'"{self.label(vpc)}": {exc}. Draw a larger range, or remove it to let drawform choose'
            self.error("no-address-space", message, vpc)
            raise ConversionError(message, self.report) from None

    # -- placement -----------------------------------------------------------

    def _vpc_of(self, c: Component) -> Component:
        """The network a component is placed in. One is added when none is drawn."""
        if "home" not in self.h[c.id]:
            vpc = self.within(c, "network.vpc")
            if vpc is None:
                vpcs = self.of("network.vpc") + ([self.implicit_vpc] if self.implicit_vpc else [])
                ends = [self.arch.get(r.target if r.source == c.id else r.source) for r in self.relations if c.id in (r.source, r.target)]
                near = {v.id: v for v in (self.within(e, "network.vpc") for e in ends if e is not None) if v is not None}
                if len(vpcs) > 1 and len(near) != 1:
                    self.warn("ambiguous-vpc", f'"{self.label(c)}" is not inside a {self.network_word} and the diagram has several, so it was placed in "{self.label(vpcs[0])}"', c)
                vpc = next(iter(near.values())) if len(near) == 1 else vpcs[0] if vpcs else self._implicit_vpc(c)
            self.h[c.id]["home"] = vpc
        return self.h[c.id]["home"]

    def _implicit_vpc(self, reason: Component) -> Component:  # pragma: no cover - overridden
        raise NotImplementedError

    def placed(self, c: Component, chosen: list[dict[str, Any]], candidates: list[dict[str, Any]]) -> None:
        """Name the subnets a component was given, when drawn ones were left out."""
        if any(s["component"] is not None and s not in chosen for s in candidates):
            names = " and ".join(f'"{self.label(s["component"])}"' for s in chosen if s["component"] is not None)
            self.info("placed-in-subnet", f'"{self.label(c)}" could use several subnets, and was placed in {names}. Draw it inside the one you want', c)

    def one_subnet(self, group: Component, members: list[Component]) -> None:
        """A template holds one subnet, so servers drawn in others are reported."""
        homes = [(m, self.within(m, "network.subnet")) for m in members]
        for m, home in homes[1:]:
            if home is not None and home is not homes[0][1]:
                used = f'"{self.label(homes[0][1])}"' if homes[0][1] else "the one of its network"
                self.warn("shared-template", f'"{self.label(m)}" is drawn in "{self.label(home)}", but the servers of "{self.label(group)}" share one template and one subnet, which is {used}', m)

    def _check_overlaps(self) -> None:
        """A shape inside two boxes of one kind gets the nearest. Boxes inside each other are no choice."""
        for c in self.comps:
            for kind in ("network.vpc", "network.subnet", "network.security_group", "scope.resource_group", "compute.autoscaling"):
                if kind == "compute.autoscaling" and c.kind != "compute.vm":
                    continue
                boxes = [a for a in self.arch.ancestors(c) if a.kind == kind and a.cloud == self.cloud]
                left = [b for b in boxes[1:] if b.id not in boxes[0].containers or boxes[0].id in b.containers]
                if left:
                    self.warn("overlapping-boxes", f'"{self.label(c)}" is inside "{self.label(boxes[0])}" and also inside {" and ".join(chr(34) + self.label(b) + chr(34) for b in left)}. '
                                                   f'Only "{self.label(boxes[0])}" was used', c)

    def _same_vpc(self, a: Component, b: Component) -> bool:
        return self._vpc_of(a) is self._vpc_of(b)

    def new_network(self, name: str = "main") -> Component:
        """A network the diagram does not draw. The caller builds it."""
        vpc = Component(id=f"__{self.cloud}_vpc__", kind="network.vpc", label=name, cloud=self.cloud, name=name)
        while any(c.name == vpc.name for c in self.comps):
            vpc.name += "_vpc"
        self.implicit_vpc = vpc
        self.nets[vpc.id] = self.nets[""]
        self.h[vpc.id]["alloc"] = self.h["implicit"]["alloc"]
        return vpc

    # -- options -------------------------------------------------------------

    def bounded(self, c: Component, key: str, default: int, low: int, high: int) -> int:
        """A numeric option, moved into the range the service accepts. A change is reported."""
        value = c.int_prop(key, default)
        kept = min(max(value, low), high)
        if kept != value:
            self.warn("adjusted-option", f'"{self.label(c)}": {key} {value} is outside {low} to {high}, so {kept} is used', c)
        return kept

    def check_port(self, rel: Relation, src: Component, dst: Component, port: int) -> None:
        if rel.props.get("port") and int(rel.props["port"]) != port:
            self.warn("port-mismatch", f'The connector from "{self.label(src)}" to "{self.label(dst)}" says port {rel.props["port"]}, but "{self.label(dst)}" listens on {port}. Port {port} was opened', dst)

    # Services that let the internet in on the port a connector names.
    PUBLIC_PORT_KINDS: tuple[str, ...] = ("compute.vm", "edge.load_balancer")

    def _check_unused_ports(self) -> None:
        """Report every port that a wired connector names and nothing listens on."""
        wired = {d.line_id for d in self.report.relations if d.status == "applied"}
        no_https = {f.shape_id for f in self.report.findings if f.code == "https-not-generated"}
        for rel in self.relations:
            if rel.verb == "connects" or not rel.props.get("port") or not wired.intersection(rel.line_ids):
                continue  # check_port covers the connectors between servers and databases.
            dst, listens = self.arch.get(rel.target), self.listens.get(rel.target, set())
            takes = dst.kind in self.PUBLIC_PORT_KINDS if rel.verb == "ingress" else rel.verb in ("routes", "origin") and dst.kind in ("compute.vm", "compute.autoscaling", "compute.container_service", "edge.load_balancer")
            for port in [rel.props["port"], *rel.other_ports]:
                says = f'The connector from "{self.label(self.arch.get(rel.source))}" to "{self.label(dst)}" names port {port}'
                if int(port) in listens or port == "443" and (not takes or dst.id in no_https):
                    continue  # Managed services answer on 443, so that one needs no word.
                if takes:
                    used = sorted(listens or {int(rel.props["port"])})
                    if int(port) not in used:
                        self.warn("port-mismatch", f'{says}, but "{self.label(dst)}" is reached on {" and ".join(map(str, used))}, so {port} is not used', dst)
                else:
                    hint = f'. Set shape data port={port} on "{self.label(dst)}" if its container listens there' if dst.kind == "compute.container_service" else ""
                    self.warn("ignored-option", f"{says}, which has no effect between these two{hint}", dst)

    def zone_domain(self, c: Component) -> Optional[str]:
        return c.props.get("domain") or domain_in(c.label)

    def merged_zone(self, c: Component, domain: Optional[str]) -> bool:
        """Two DNS shapes for one domain are the same zone, drawn twice."""
        first = self.h["zones"].setdefault(domain, c) if domain else c
        if first is c:
            return False
        self.h[c.id] = self.h[first.id]
        self.m.addresses[c.id] = list(self.m.addresses[first.id])
        self.info("dns-merged", f'"{self.label(c)}" and "{self.label(first)}" are both the zone {domain}, so one zone was generated', c)
        return True

    def record_name(self, rel: Relation, zone: Component, dst: Component) -> Optional[tuple[str, bool]]:
        """The name a DNS connector asks for, and whether it is a full domain name.

        An empty name is the zone itself. None means it cannot be made, which is reported.
        """
        records = self.h[zone.id].setdefault("records", {})
        wanted, domain = domain_in(rel.label), self.zone_domain(zone)
        if wanted and domain and wanted != domain and not wanted.endswith("." + domain):
            self.unwired(rel, f"{wanted} is not inside the zone {domain}")
            return None
        name = "" if wanted and wanted == domain else wanted or ("" if "" not in records else self.slug(dst))
        if name in records:
            self.unwired(rel, f"the zone already has a record for {name or domain}")
            return None
        records[name] = dst
        if name and not wanted:
            self.warn("chosen-domain", f'"{self.label(dst)}" gets the name {name} in the zone "{self.label(zone)}", because the zone itself points at "{self.label(records[""])}". '
                                       "Write the name on the connector to choose", dst)
        return name, bool(name and wanted)

    def _public_ingress(self, c: Component) -> bool:
        return any(r.verb == "ingress" and r.target == c.id for r in self.relations)

    def connector_ports(self, c: Component, *verbs: str) -> set[int]:
        """Ports that connectors name for a component."""
        return {int(r.props["port"]) for r in self.relations if r.target == c.id and r.verb in (verbs or ("ingress", "routes", "connects")) and r.props.get("port")}

    def port_of(self, c: Component, default: int) -> int:
        """The port a component listens on: its own, or else the one its connectors name."""
        ports = self.connector_ports(c)
        return c.int_prop("port", min(ports) if ports else default)

    def engine_of(self, c: Component) -> str:
        engine = (c.props.get("engine") or "postgres").lower().replace(" ", "")
        return {"postgresql": "postgres", "pg": "postgres", "mssql": "sqlserver"}.get(engine, engine)

    def runtime_of(self, c: Component, offered: dict[str, tuple[str, ...]]) -> Optional[tuple[str, Optional[str]]]:
        """Language and version of a function, checked against what the cloud runs.

        A language with no versions gives None as its version. Anything the
        cloud does not run is reported, and the function is not generated.
        """
        text = c.props.get("runtime") or "python"
        m = re.fullmatch(r"(python|node(?:\.?js)?|javascript|typescript|java|go(?:lang)?|rust|ruby|php|dotnet|\.net|c#)[\s_-]*v?(\d+(?:\.\d+)?)?(?:\.x)?", text.strip().lower())
        family = {"javascript": "node", "typescript": "node", "golang": "go", ".net": "dotnet", "c#": "dotnet"}.get(m.group(1), m.group(1)) if m else ""
        family = "node" if family.startswith("node") else family
        if family in offered:
            versions, wanted = offered[family], m.group(2)
            if not versions:
                return family, None
            if wanted and family in ("python", "ruby", "php", "go") and "." not in wanted and len(wanted) > 1:
                wanted = f"{wanted[0]}.{wanted[1:]}"  # Google writes python312.
            match = next((v for v in versions if wanted is None or v == wanted or v.startswith(f"{wanted}.")), None)
            if match:
                return family, match
        choices = ", ".join(f"{name} {'/'.join(sorted(v))}".strip() for name, v in offered.items())
        self.skip(c, "unsupported-runtime", f'"{self.label(c)}" uses runtime "{text}", which {CLOUD_NAMES[self.cloud]} functions do not offer here. Set shape data runtime to one of: {choices}')
        return None

    def info(self, code: str, message: str, c: Optional[Component] = None) -> None:
        self.report.add("info", code, message, c.id if c else None, c.page_id if c else None)

    def warn(self, code: str, message: str, c: Optional[Component] = None) -> None:
        self.report.add("warning", code, message, c.id if c else None, c.page_id if c else None)

    def error(self, code: str, message: str, c: Optional[Component] = None) -> None:
        self.report.add("error", code, message, c.id if c else None, c.page_id if c else None)

    def skip(self, c: Component, code: str, message: str) -> None:
        """Report a component as not generated, rather than emit a guess."""
        self.error(code, message, c)
        self.skipped.add(c.id)
        decision = self.report.shape(c.id)
        if decision is not None:
            decision.status = "unresolved"

    def effect(self, rel: Relation, text: str) -> None:
        for decision in self.report.relations:
            if decision.line_id in rel.line_ids:
                decision.effects.append(text)

    def unwired(self, rel: Relation, why: str) -> None:
        src, dst = self.arch.get(rel.source), self.arch.get(rel.target)
        for decision in self.report.relations:
            if decision.line_id in rel.line_ids:
                decision.status = "unsupported"
                decision.evidence.append(why)
        self.warn(
            "unsupported-connection",
            f'Connector "{src.label if src else rel.source}" {rel.verb} "{dst.label if dst else rel.target}" was not wired: {why}',
        )

    # -- driver --------------------------------------------------------------

    def generate(self) -> Module:
        for c in self.comps:
            c.props.seen.clear()
        self._check_overlaps()
        self.setup()
        for kind in BUILD_ORDER:
            builder: Optional[Callable[[Component], None]] = getattr(self, "build_" + kind.replace(".", "_"), None)
            for c in self.of(kind):
                if builder is None:
                    self.error("unsupported-kind", f'"{self.label(c)}" ({c.kind}) is not generated for {self.cloud} yet', c)
                    continue
                builder(c)
        for c in self.of("passthrough"):
            self.build_passthrough(c)
        # Encryption first, so later grants know which resources use a customer managed key.
        for rel in sorted(self.relations, key=lambda r: r.verb != "encrypts"):
            handler = getattr(self, "wire_" + rel.verb, None)
            if handler is None:
                self.unwired(rel, f"{rel.verb} connectors are not generated for {self.cloud}")
                continue
            if rel.source in self.skipped or rel.target in self.skipped:
                self.unwired(rel, "one end was not generated")
                continue
            handler(rel, self.arch.get(rel.source), self.arch.get(rel.target))
        self.finish()
        self._check_unused_ports()
        for c in self.comps:
            if c.id not in self.skipped and not c.props.get("absorbed_by"):
                self._apply_shape_data(c)
        for c in self.comps:
            decision = self.report.shape(c.id)
            if decision is not None:
                decision.addresses = list(self.m.addresses.get(c.id, []))
                absorbed = c.props.get("absorbed_by")
                if absorbed:
                    decision.addresses = list(self.m.addresses.get(absorbed, []))
        return self.m

    def _apply_shape_data(self, c: Component) -> None:
        """Write `tf.` attributes, and report every option that had no effect."""
        if c.passthrough and c.kind != "passthrough":
            block = self.main_block(c)
            if block is None:
                self.warn("ignored-option", f'"{self.label(c)}": {", ".join("tf." + k for k in sorted(c.passthrough))} not applied, because the shape has no resource of its own', c)
            else:
                applied = self._passthrough(block, c)
                if applied:
                    self.info("passthrough", f'"{self.label(c)}": set {", ".join(applied)} from shape data', c)
        unused = sorted(c.given - c.props.seen - PLACEMENT_OPTIONS)
        if unused and c.kind != "passthrough" and KINDS[c.kind].resource:
            self.warn("ignored-option", f'"{self.label(c)}": {", ".join(unused)} has no effect on this kind of shape on {CLOUD_NAMES[self.cloud]}', c)

    def _passthrough(self, block: Block, c: Component) -> list[str]:
        applied, refused = apply_passthrough(block, c.passthrough, self.settings.allow_expressions)
        self._expression_note(c)
        if refused:
            self.error("bad-shape-data", f'"{self.label(c)}": {", ".join("tf." + k for k in refused)} is not a valid Terraform attribute name', c)
        return applied

    def setup(self) -> None:  # pragma: no cover - overridden
        raise NotImplementedError

    def finish(self) -> None:
        pass

    def build_passthrough(self, c: Component) -> None:
        rtype = c.props.get("terraform_type", "")
        if not re.fullmatch(r"[a-z][a-z0-9_]*", rtype):
            self.error("bad-shape-data", f'terraform_type "{rtype}" is not a valid resource type', c)
            return
        block = self.m.resource("custom", rtype, c.name, c)
        self._passthrough(block, c)
        self.warn("passthrough", f'"{self.label(c)}" emitted as {rtype}.{block.labels[1]} from shape data. drawform does not check its attributes', c)

    def _expression_note(self, c: Component) -> None:
        exprs = sorted(k for k, v in c.passthrough.items() if v.strip().startswith("expr:"))
        if not exprs:
            return
        if self.settings.allow_expressions:
            self.warn("raw-expression", f'"{self.label(c)}": {", ".join("tf." + k for k in exprs)} written as raw HCL from shape data', c)
        else:
            self.warn("expression-blocked", f'"{self.label(c)}": {", ".join("tf." + k for k in exprs)} kept as plain text. Pass allow_expressions to write expr: values as HCL', c)

    # Relations that need no resources in any cloud.
    def wire_egress(self, rel: Relation, src: Component, dst: Component) -> None:
        self.effect(rel, "outbound traffic path, no extra resources needed")
