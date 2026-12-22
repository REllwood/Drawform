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
CLASS_PICTOGRAM = 0.5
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
    cloud_from: str = ""
    """What named the cloud: "data", "icon" or "label"."""
    variant: Optional[str] = None
    confidence: float = 0.0
    evidence: list[str] = field(default_factory=list)
    props: dict[str, str] = field(default_factory=dict)
    given: set[str] = field(default_factory=set)
    """Options that came from shape data."""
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


def _icon(shape: Shape, words: list[str], cloud: str) -> tuple[list[_Candidate], Optional[str]]:
    """Read an icon from one cloud's own library.

    The match must explain the whole name. If a word is left over, the icon is
    a different service that merely contains a known word, such as "RDS Proxy",
    and it is returned as unsupported.
    """
    source = f'shape "{shape.shape_class}"' + (f' from library "{shape.library}"' if shape.library else "")
    matches = [(p, i) for p, i in catalog.match_phrases(words, cloud) if not (p.kind == "scope.cloud" and len(p.words) < 2)]
    # "instance" and "server" name a virtual machine only when nothing else does.
    if len({p.kind for p, _ in matches}) > 1:
        matches = [(p, i) for p, i in matches if not (p.kind == "compute.vm" and p.cloud is None)]
    # A gateway's name starts with the network it belongs to.
    if any(p.kind in ("network.nat_gateway", "network.internet_gateway") for p, _ in matches):
        matches = [(p, i) for p, i in matches if p.kind != "network.vpc"]
    explained = {j for p, i in matches for j in range(i, i + len(p.words))}
    kinds = {p.kind for p, _ in matches}
    engines = {w for _, needle in catalog.ENGINES for w in needle}
    vpc_prefix = "network.nat_gateway" in kinds or "network.internet_gateway" in kinds
    left = [
        w for j, w in enumerate(words)
        if j not in explained and not w.isdigit() and w not in catalog.CLOUD_WORDS and w not in catalog.ICON_NOISE
        and not ("database.sql" in kinds and (w in engines or w == "database"))
        and not ("compute.vm" in kinds and re.fullmatch(r"[a-z]{1,3}\d[a-z0-9]*", w))
        and not (vpc_prefix and w == "vpc")
    ]
    if left or len(kinds) != 1:
        return [], " ".join(w for w in words if not w.isdigit() and w not in ("arch", "res", "icon"))
    drawn_small = "48" in words and {"light", "dark"} & set(words)
    weak = drawn_small and set(words) & catalog.PICTOGRAMS
    return [
        _Candidate(p.kind, cloud, p.variant, CLASS_PICTOGRAM if weak else CLASS_CLOUD, "class", f'{source} is "{p.text}"', len(p.words), i)
        for p, i in matches
    ], None


def _class_candidates(shape: Shape, words: list[str]) -> tuple[list[_Candidate], Optional[str], set[str]]:
    clouds = catalog.cloud_words(words + catalog.tokens(shape.library, camel=True))
    if not words:
        return [], None, clouds
    if len(clouds) == 1:
        candidates, unsupported = _icon(shape, words, next(iter(clouds)))
        return candidates, unsupported, clouds
    # A shape from a general library. Its name says little about the cloud.
    geometric = bool(set(words) & _GEOMETRY_WORDS)
    candidates = [
        _Candidate(
            p.kind, p.cloud, p.variant, 0.6 if geometric else CLASS_CLOUD if p.cloud else CLASS_GENERIC,
            "class", f'shape "{shape.shape_class}" is "{p.text}"', len(p.words), i,
        )
        for p, i in catalog.match_phrases(words)
    ]
    bad = catalog.match_unsupported(words)
    if bad is not None and len(catalog.tokens(bad[1])) >= max((c.length for c in candidates), default=0):
        return [], bad[1], clouds
    return candidates, None, clouds


def _grouping(words: list[str], candidates: list[_Candidate]) -> Optional[str]:
    """The name of a shape that only groups others, unless a service name covers more of it."""
    ignored = catalog.match_ignored(words)
    if ignored is None or len(catalog.tokens(ignored)) <= max((c.length for c in candidates), default=0):
        return None
    return ignored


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
    for key in list(props):
        if not props[key]:
            del props[key]
            continue
        checked = catalog.check_value(key, props[key])
        if checked is None:
            result.errors.append(f'shape data {key} "{props.pop(key)}" is not a usable value')
        else:
            props[key] = checked
    result.given = set(props)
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
    class_cands, class_unsupported, class_clouds = _class_candidates(shape, class_words)
    label_cands, label_unsupported = _label_candidates(shape.text)
    if grouping := _grouping(class_words, class_cands) or (None if class_cands else _grouping(catalog.tokens(shape.text), label_cands)):
        result.evidence.append(f'"{grouping}" only groups or decorates, so it creates nothing')
        return result
    if "public" in class_words and "public" not in props:
        result.props.setdefault("public", "true")
    elif "private" in class_words and "public" not in props:
        result.props.setdefault("public", "false")
    if engine := catalog.engine_in(class_words):
        result.props.setdefault("engine", engine)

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
    result.cloud = explicit_cloud or chosen.cloud
    result.cloud_from = "data" if explicit_cloud else ("icon" if chosen.source == "class" else "label") if chosen.cloud else ""
    if result.cloud is None and region_cloud and chosen.kind != "actor.user":
        result.cloud, result.cloud_from = region_cloud, "label"
        result.evidence.append(f"label has a {region_cloud} region code")
    if explicit_cloud:
        result.evidence.append(f"shape data cloud={props['cloud']}")
    return result
