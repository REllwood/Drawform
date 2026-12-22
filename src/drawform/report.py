"""The conversion report: every decision the converter made, and why.

The report is the main tool for checking accuracy. Each shape and each line
gets an entry saying what it became, how confident the match was and what
evidence it rested on. Anything the converter could not map is listed as a
finding instead of being guessed.
"""

from __future__ import annotations

import json
from dataclasses import asdict, dataclass, field
from typing import Optional

LEVELS = ("info", "warning", "error")


@dataclass
class Finding:
    level: str
    code: str
    message: str
    shape_id: Optional[str] = None
    page_id: Optional[str] = None


@dataclass
class ShapeDecision:
    shape_id: str
    label: str
    page_id: str
    status: str
    """resource, scope, actor, passthrough, ignored, skipped, below-threshold or unresolved."""
    kind: Optional[str] = None
    cloud: Optional[str] = None
    variant: Optional[str] = None
    confidence: float = 0.0
    evidence: list[str] = field(default_factory=list)
    addresses: list[str] = field(default_factory=list)


@dataclass
class RelationDecision:
    line_id: str
    source_id: Optional[str]
    target_id: Optional[str]
    status: str
    """applied, ignored, unsupported or dangling."""
    verb: Optional[str] = None
    direction: str = ""
    effects: list[str] = field(default_factory=list)
    evidence: list[str] = field(default_factory=list)


class ConversionError(RuntimeError):
    """The diagram could not be converted. The report says why."""

    def __init__(self, message: str, report: "Report") -> None:
        super().__init__(message)
        self.report = report


@dataclass
class Report:
    title: str = ""
    source_format: str = ""
    clouds: list[str] = field(default_factory=list)
    shapes: list[ShapeDecision] = field(default_factory=list)
    relations: list[RelationDecision] = field(default_factory=list)
    findings: list[Finding] = field(default_factory=list)

    def add(self, level: str, code: str, message: str, shape_id: Optional[str] = None, page_id: Optional[str] = None) -> None:
        self.findings.append(Finding(level, code, message, shape_id, page_id))

    def shape(self, shape_id: str) -> Optional[ShapeDecision]:
        for decision in self.shapes:
            if decision.shape_id == shape_id:
                return decision
        return None

    @property
    def errors(self) -> list[Finding]:
        return [f for f in self.findings if f.level == "error"]

    @property
    def warnings(self) -> list[Finding]:
        return [f for f in self.findings if f.level == "warning"]

    def to_dict(self) -> dict:
        return {
            "title": self.title,
            "source_format": self.source_format,
            "clouds": self.clouds,
            "summary": self.counts(),
            "shapes": [asdict(s) for s in self.shapes],
            "relations": [asdict(r) for r in self.relations],
            "findings": [asdict(f) for f in self.findings],
        }

    def to_json(self) -> str:
        return json.dumps(self.to_dict(), indent=2, sort_keys=False) + "\n"

    def counts(self) -> dict[str, int]:
        out: dict[str, int] = {}
        for s in self.shapes:
            out[f"shapes_{s.status}"] = out.get(f"shapes_{s.status}", 0) + 1
        for r in self.relations:
            out[f"lines_{r.status}"] = out.get(f"lines_{r.status}", 0) + 1
        for f in self.findings:
            out[f.level + "s"] = out.get(f.level + "s", 0) + 1
        return dict(sorted(out.items()))

    def summary(self) -> str:
        """A short plain-text summary for the command line."""
        lines = [f"Diagram: {self.title or '(untitled)'} ({self.source_format})"]
        if self.clouds:
            lines.append("Clouds: " + ", ".join(self.clouds))
        resources = [s for s in self.shapes if s.status in ("resource", "passthrough")]
        lines.append(f"Resources: {len(resources)}")
        for s in resources:
            label = s.label.replace("\n", " ").strip() or s.shape_id
            lines.append(
                f"  - {label} -> {s.cloud}:{s.kind}{'/' + s.variant if s.variant else ''}"
                f" (confidence {s.confidence:.2f})"
            )
        applied = [r for r in self.relations if r.status == "applied"]
        lines.append(f"Connections applied: {len(applied)} of {len(self.relations)}")
        for f in self.findings:
            if f.level == "info":
                continue
            lines.append(f"{f.level.upper()}: [{f.code}] {f.message}")
        return "\n".join(lines) + "\n"
