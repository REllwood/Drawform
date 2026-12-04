"""Deterministic names for Terraform identifiers and cloud resource names."""

from __future__ import annotations

import re
import unicodedata

_NON_ALNUM = re.compile(r"[^a-z0-9]+")


def _ascii(text: str) -> str:
    return unicodedata.normalize("NFKD", text).encode("ascii", "ignore").decode("ascii")


def snake(text: str, fallback: str = "resource", max_len: int = 48) -> str:
    """Turn diagram text into a Terraform identifier such as `web_server`."""
    words = _NON_ALNUM.sub(" ", _ascii(text).lower()).split()
    ident = "_".join(words)[:max_len].strip("_")
    if not ident:
        ident = fallback
    if not (ident[0].isalpha() or ident[0] == "_"):
        ident = f"{fallback}_{ident}"
    return ident


def kebab(text: str, fallback: str = "resource", max_len: int = 40) -> str:
    """Turn diagram text into a cloud resource name fragment such as `web-server`."""
    words = _NON_ALNUM.sub(" ", _ascii(text).lower()).split()
    name = "-".join(words)[:max_len].strip("-")
    return name or fallback


def alnum(text: str, max_len: int = 24) -> str:
    """Lowercase letters and digits only (Azure storage accounts, registries)."""
    return _NON_ALNUM.sub("", _ascii(text).lower())[:max_len]


class NameRegistry:
    """Hands out unique identifiers in a stable order."""

    def __init__(self) -> None:
        self._used: set[str] = set()

    def claim(self, base: str) -> str:
        name = base
        n = 2
        while name in self._used:
            name = f"{base}_{n}"
            n += 1
        self._used.add(name)
        return name

    def reserve(self, name: str) -> None:
        self._used.add(name)
