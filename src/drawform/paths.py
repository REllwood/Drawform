"""URL paths written on connectors, read the same way for every cloud."""

from __future__ import annotations

import re
from dataclasses import dataclass


@dataclass(frozen=True)
class UrlPath:
    parts: tuple[str, ...]
    """Literal segments, or "{name}" for a segment that varies."""
    scope: str
    """"exact", "below" for /x/*, or "both". A plain /x means /x and everything below it."""

    @property
    def stem(self) -> str:
        return "/" + "/".join(self.parts)

    @property
    def rank(self) -> tuple[int, str]:
        """Sorts the most specific path first, which is the order routers need."""
        return -sum(1000 if not p.startswith("{") else 1 for p in self.parts) - (self.scope == "exact"), self.stem

    def patterns(self) -> list[str]:
        """The path for routers that match with a * wildcard."""
        stem = "/" + "/".join("*" if p.startswith("{") else p for p in self.parts)
        return {"exact": [stem], "below": [stem + "/*"], "both": [stem, stem + "/*"]}[self.scope]


def read_path(text: str) -> UrlPath:
    segments = [s for s in text.split("/") if s]
    rest = bool(segments) and bool(re.fullmatch(r"\*+|\{[^{}]*(?:\+|=\*\*)\}", segments[-1]))
    parts: list[str] = []
    for i, segment in enumerate(segments[:-1] if rest else segments, 1):
        named = re.fullmatch(r"\{(\w+)\}", segment)
        if named and segment not in parts:
            segment = f"{{{named.group(1)}}}"
        elif re.search(r"[*{}+]", segment):
            segment = f"{{part{i}}}"
        parts.append(segment)
    scope = "below" if rest else "exact" if parts and parts[-1].startswith("{") else "both"
    return UrlPath(tuple(parts), scope)
