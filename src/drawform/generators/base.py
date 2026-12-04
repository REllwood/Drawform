"""Shared machinery for the AWS, Google Cloud and Azure generators."""

from __future__ import annotations

import json
import re
from collections import defaultdict
from dataclasses import dataclass, field
from typing import Any, Callable, Optional, Union

from .. import hcl
from ..catalog import KINDS
from ..hcl import Block, Comment, Expr
from ..ir import Architecture, Component, Relation
from ..naming import kebab, snake
from ..report import Report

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
        self.primary: dict[str, Block] = {}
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
            self.primary.setdefault(component.id, block)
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


def apply_passthrough(block: Block, attrs: dict[str, str], allow_expressions: bool = False) -> list[str]:
    """Set `tf.` attributes on a block. Dotted keys create nested blocks."""
    applied = []
    for key in sorted(attrs):
        parts = [p for p in key.split(".") if p]
        if not parts or not all(re.fullmatch(r"[A-Za-z_][A-Za-z0-9_-]*", p) for p in parts):
            continue
        target = block
        for part in parts[:-1]:
            existing = next((b for b in target.body if isinstance(b, Block) and b.type == part and not b.labels), None)
            target = existing if existing is not None else target.block(part)
        name = parts[-1]
        target.body = [item for item in target.body if not (isinstance(item, hcl.Attr) and item.name == name)]
        target.set(name, literal(attrs[key], allow_expressions))
        applied.append(key)
    return applied


class BaseGenerator:
    cloud = ""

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

    # -- helpers -------------------------------------------------------------

    def of(self, *kinds: str) -> list[Component]:
        return [c for c in self.comps if c.kind in kinds]

    def comp(self, component_id: str) -> Optional[Component]:
        c = self.arch.get(component_id)
        return c if c is not None and c.cloud == self.cloud else None

    def label(self, c: Component) -> str:
        return c.label or KINDS[c.kind].title if c.kind in KINDS else (c.label or c.kind)

    def res_name(self, c: Component, max_len: int = 40) -> Expr:
        """A cloud resource name like "${var.name_prefix}-orders-db"."""
        suffix = kebab(c.props.get("resource_name") or c.label or c.name, fallback=c.name.replace("_", "-"), max_len=max_len)
        return hcl.template(Expr("var.name_prefix"), "-" + suffix)

    def env_name(self, c: Component, suffix: str) -> str:
        return (snake(c.label or c.name, fallback=c.name) + "_" + suffix).upper()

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
            if decision.line_id == rel.id:
                decision.effects.append(text)

    def unwired(self, rel: Relation, why: str) -> None:
        src, dst = self.arch.get(rel.source), self.arch.get(rel.target)
        for decision in self.report.relations:
            if decision.line_id == rel.id:
                decision.status = "unsupported"
                decision.evidence.append(why)
        self.warn(
            "unsupported-connection",
            f'Connector "{src.label if src else rel.source}" {rel.verb} "{dst.label if dst else rel.target}" was not wired: {why}',
        )

    # -- driver --------------------------------------------------------------

    def generate(self) -> Module:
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
        for c in self.comps:
            if c.passthrough and c.id in self.m.primary and c.kind != "passthrough":
                applied = apply_passthrough(self.m.primary[c.id], c.passthrough, self.settings.allow_expressions)
                self._expression_note(c)
                if applied:
                    self.info("passthrough", f'"{self.label(c)}": set {", ".join(applied)} from shape data', c)
        for c in self.comps:
            decision = self.report.shape(c.id)
            if decision is not None:
                decision.addresses = list(self.m.addresses.get(c.id, []))
                absorbed = c.props.get("absorbed_by")
                if absorbed:
                    decision.addresses = list(self.m.addresses.get(absorbed, []))
        return self.m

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
        apply_passthrough(block, c.passthrough, self.settings.allow_expressions)
        self._expression_note(c)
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
