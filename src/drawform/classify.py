"""Decide what each diagram shape stands for, with ranked evidence.

Evidence is weighed in this order, strongest first:

1. Shape data the author set in Lucid (`service`, `cloud`, `terraform_type`).
   Confidence 1.0.
2. The icon itself: Lucid's shape class and shape library name.
   Confidence 0.95 for a cloud-specific icon, lower for generic shapes.
3. The label text. Confidence depends on how much of the label the matched
   service name covers, so "Amazon S3" scores higher than "Upload handler (S3)".

Every decision keeps its evidence so the report can show why it was made.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Optional

from . import catalog
from .model import Shape

CLASS_CLOUD = 0.95
CLASS_GENERIC = 0.7
LABEL_CLOUD_BASE, LABEL_CLOUD_SPAN = 0.55, 0.25
LABEL_GENERIC_BASE, LABEL_GENERIC_SPAN = 0.5, 0.3
AGREEMENT_BONUS = 0.03

# Lucid's built-in flowchart and basic shapes. Their class names describe the
# geometry ("ProcessBlock", "DatabaseBlock"), so a class match on them is weak.
_GEOMETRY_WORDS = {"block", "shape", "default", "square", "rect", "rectangle", "process", "basic"}


@dataclass
class Classification:
    kind: Optional[str] = None
    cloud: Optional[str] = None
    variant: Optional[str] = None
    confidence: float = 0.0
    evidence: list[str] = field(default_factory=list)
    props: dict[str, str] = field(default_factory=dict)
    passthrough: dict[str, str] = field(default_factory=dict)
    unknown_keys: list[str] = field(default_factory=list)
    skip: bool = False
    unsupported: Optional[str] = None
    terraform_type: Optional[str] = None
    errors: list[str] = field(default_factory=list)


@dataclass
class _Candidate:
    kind: str
    cloud: Optional[str]
    variant: Optional[str]
    score: float
    source: str
    evidence: str
    length: int
    position: int = 0


def _truthy(value: Optional[str]) -> bool:
    return (value or "").strip().lower() in ("1", "true", "yes", "y", "on")


def _significant(words: list[str]) -> list[str]:
    """Words that carry meaning for coverage: no bare numbers or size codes."""
    return [w for w in words if not w.isdigit() and len(w) > 0]


def _label_candidates(text: str) -> tuple[list[_Candidate], Optional[str]]:
    candidates: list[_Candidate] = []
    unsupported: Optional[str] = None
    best_unsupported_len = 0
    lines = [ln for ln in text.splitlines() if ln.strip()] or [text]
    for line in lines:
        words = catalog.tokens(line)
        significant = _significant(words)
        if not significant:
            continue
        matches = catalog.match_phrases(words)
        bad = catalog.match_unsupported(words)
        if bad is not None:
            bad_len = len(catalog.tokens(bad[1]))
            if bad_len > best_unsupported_len:
                best_unsupported_len = bad_len
                unsupported = bad[1]
        by_kind: dict[str, int] = {}
        for phrase, _ in matches:
            by_kind[phrase.kind] = by_kind.get(phrase.kind, 0) + len(phrase.words)
        for phrase, _ in matches:
            coverage = min(1.0, by_kind[phrase.kind] / len(significant))
            if phrase.cloud:
                score = LABEL_CLOUD_BASE + LABEL_CLOUD_SPAN * coverage
            else:
                score = LABEL_GENERIC_BASE + LABEL_GENERIC_SPAN * coverage
            if phrase.kind == "actor.user" or phrase.kind.startswith("scope."):
                # Scopes and actors only count when the label is mostly that phrase.
                score -= 0.15 * (1.0 - coverage)
            candidates.append(
                _Candidate(
                    phrase.kind,
                    phrase.cloud,
                    phrase.variant,
                    round(score, 3),
                    "label",
                    f'label "{line.strip()}" names "{phrase.text}"',
                    len(phrase.words),
                )
            )
    if unsupported is not None:
        longest_supported = max((c.length for c in candidates), default=0)
        if best_unsupported_len < longest_supported:
            unsupported = None
    return candidates, unsupported


def _class_candidates(shape: Shape) -> tuple[list[_Candidate], Optional[str], set[str]]:
    words = catalog.tokens(shape.shape_class, camel=True)
    lib_words = catalog.tokens(shape.library, camel=True)
    clouds = catalog.cloud_words(words + lib_words)
    candidates: list[_Candidate] = []
    unsupported: Optional[str] = None
    if not words:
        return candidates, unsupported, clouds
    geometric = bool(set(words) & _GEOMETRY_WORDS) and not clouds
    matches = catalog.match_phrases(words)
    other_kinds = {p.kind for p, _ in matches if p.kind != "scope.cloud"}
    for phrase, pos in matches:
        # A cloud word inside an icon name ("AWS" in "ArchAWSLambdaAWS2024")
        # is a cloud hint, not a cloud boundary shape. Only a phrase such as
        # "AWS Cloud" or "Google Cloud" makes the shape a cloud boundary.
        if phrase.kind == "scope.cloud" and (other_kinds or len(phrase.words) < 2):
            continue
        cloud = phrase.cloud
        if cloud is None and len(clouds) == 1:
            cloud = next(iter(clouds))
        specific = phrase.cloud is not None or (bool(clouds) and not geometric)
        score = CLASS_CLOUD if specific else CLASS_GENERIC
        if geometric:
            score = min(score, 0.6)
        candidates.append(
            _Candidate(
                phrase.kind,
                cloud,
                phrase.variant,
                score,
                "class",
                f'shape "{shape.shape_class}"'
                + (f' from library "{shape.library}"' if shape.library else "")
                + f' is "{phrase.text}"',
                len(phrase.words),
                pos,
            )
        )
    bad = catalog.match_unsupported(words)
    if bad is not None:
        bad_len = len(catalog.tokens(bad[1]))
        longest = max((c.length for c in candidates), default=0)
        if bad_len >= longest:
            unsupported = bad[1]
    return candidates, unsupported, clouds


def _pick(candidates: list[_Candidate]) -> Optional[_Candidate]:
    if not candidates:
        return None
    # Highest score, then the more specific (cloud-tied, longer) phrase.
    # Icon names put the resource last ("Res" + "AmazonVPC" + "NATGateway"),
    # so on a tie the later phrase wins.
    return sorted(
        candidates,
        key=lambda c: (-c.score, c.cloud is None, -c.length, c.variant is None, -c.position, c.kind),
    )[0]


def classify(shape: Shape) -> Classification:
    props, passthrough, unknown = catalog.normalise_data(shape.data)
    result = Classification(props={}, passthrough=passthrough, unknown_keys=unknown)
    hints = catalog.label_hints(shape.text)
    region_cloud = hints.pop("region_cloud", None)
    result.props = {**hints, **props}
    used = sorted(k for k in shape.data if k not in unknown)
    if used:
        result.evidence.append("shape data used: " + ", ".join(used))
    region = props.get("region")
    if region and not catalog.regions_in(region):
        result.errors.append(f'shape data region "{region}" is not an AWS, Google Cloud or Azure region code')
        result.props.pop("region", None)
    version = props.get("version")
    if version and not re.match(r"^\d+(\.\d+)*$", version):
        result.errors.append(f'shape data version "{version}" is not a version number')
        result.props.pop("version", None)

    if _truthy(props.get("skip")):
        result.skip = True
        result.evidence.append("shape data says skip")
        return result

    explicit_cloud = catalog.normalise_cloud(props.get("cloud"))
    if props.get("cloud") and explicit_cloud is None:
        result.errors.append(f'shape data cloud "{props["cloud"]}" is not aws, gcp or azure')

    # 1. Explicit shape data.
    tf_type = (props.get("terraform_type") or "").strip()
    if tf_type:
        prefix = tf_type.split("_", 1)[0]
        result.kind = "passthrough"
        result.terraform_type = tf_type
        result.cloud = explicit_cloud or {"aws": "aws", "google": "gcp", "azurerm": "azure"}.get(prefix)
        result.confidence = 1.0
        result.evidence.append(f"shape data terraform_type={tf_type}")
        return result

    service = (props.get("service") or "").strip()
    if service:
        phrase = catalog.resolve_service(service)
        if phrase is None:
            result.errors.append(f'shape data service "{service}" is not a known service')
        else:
            result.kind = phrase.kind
            result.cloud = explicit_cloud or phrase.cloud
            result.variant = props.get("variant") or phrase.variant
            result.confidence = 1.0
            result.evidence.append(f"shape data service={service}")
            if explicit_cloud:
                result.evidence.append(f"shape data cloud={props['cloud']}")
            return result

    # 2. Icon class and library. 3. Label text.
    class_words = catalog.tokens(shape.shape_class, camel=True)
    ignored = catalog.match_ignored(class_words)
    if ignored is not None:
        longest = max((len(p.words) for p, _ in catalog.match_phrases(class_words)), default=0)
        if len(catalog.tokens(ignored)) > longest:
            result.evidence.append(f'shape "{shape.shape_class}" is a {ignored} group, which creates nothing')
            return result
    if "public" in class_words and "public" not in props:
        result.props.setdefault("public", "true")
    elif "private" in class_words and "public" not in props:
        result.props.setdefault("public", "false")
    class_cands, class_unsupported, class_clouds = _class_candidates(shape)
    label_cands, label_unsupported = _label_candidates(shape.text)

    best_class = _pick(class_cands)
    best_label = _pick(label_cands)

    if best_class is None and class_unsupported:
        result.unsupported = class_unsupported
        result.evidence.append(f'shape "{shape.shape_class}" is {class_unsupported}, which is not supported')
        result.cloud = explicit_cloud or (next(iter(class_clouds)) if len(class_clouds) == 1 else None)
        return result

    chosen: Optional[_Candidate] = None
    if best_class is not None and best_class.score >= 0.7:
        chosen = best_class
        agreeing = [c for c in label_cands if c.kind == chosen.kind]
        if agreeing:
            chosen = _Candidate(**{**chosen.__dict__, "score": min(0.99, chosen.score + AGREEMENT_BONUS)})
            result.evidence.append(chosen.evidence)
            result.evidence.append(agreeing[0].evidence)
            if chosen.cloud is None:
                chosen.cloud = next((c.cloud for c in agreeing if c.cloud), None)
            if chosen.variant is None:
                chosen.variant = next((c.variant for c in agreeing if c.variant), None)
        else:
            result.evidence.append(chosen.evidence)
            if best_label is not None and best_label.kind != chosen.kind:
                result.evidence.append(f"label suggests {best_label.kind}, but the icon wins")
    else:
        if label_unsupported and (best_label is None or best_label.length <= len(catalog.tokens(label_unsupported))):
            result.unsupported = label_unsupported
            result.evidence.append(f"label names {label_unsupported}, which is not supported")
            result.cloud = explicit_cloud or region_cloud
            return result
        candidates = [c for c in [best_class, best_label] if c is not None]
        chosen = _pick(candidates)
        if chosen is not None:
            result.evidence.append(chosen.evidence)

    if chosen is None:
        result.cloud = explicit_cloud or (next(iter(class_clouds)) if len(class_clouds) == 1 else None)
        return result

    result.kind = chosen.kind
    result.variant = props.get("variant") or chosen.variant
    result.confidence = chosen.score
    cloud = explicit_cloud or chosen.cloud
    if cloud is None and len(class_clouds) == 1:
        cloud = next(iter(class_clouds))
        result.evidence.append(f"icon library is {cloud}")
    if cloud is None and region_cloud and chosen.kind != "actor.user":
        cloud = region_cloud
        result.evidence.append(f"label has a {region_cloud} region code")
    if explicit_cloud:
        result.evidence.append(f"shape data cloud={props['cloud']}")
    result.cloud = cloud
    return result
