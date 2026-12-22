"""Deterministic names for Terraform identifiers and cloud resource names."""

from __future__ import annotations

import hashlib
import re
import unicodedata
from typing import Optional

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


def clip(text: str, limit: int) -> str:
    """Text cut to a number of bytes, which is how clouds and providers count a length."""
    return text.encode("utf-8")[:limit].decode("utf-8", "ignore").strip()


def alnum(text: str, max_len: int = 24) -> str:
    """Lowercase letters and digits only (Azure storage accounts, registries)."""
    return _NON_ALNUM.sub("", _ascii(text).lower())[:max_len]


PREFIX_PATTERN = "^[a-z][a-z0-9]*(-[a-z0-9]+)*$"
PREFIX_MAX = 21
PREFIX_RULE = "Use 2 to 21 lowercase letters, digits or single hyphens, starting with a letter"
RESERVED_STARTS = ("internal-", "sg-", "goog")
"""AWS refuses load balancers named internal-* and security groups named sg-*, and Google refuses goog*."""


def prefix_problem(prefix: str) -> Optional[str]:
    """Why a name prefix would be refused by one of the clouds, or None."""
    if not re.fullmatch(PREFIX_PATTERN, prefix) or not 2 <= len(prefix) <= PREFIX_MAX:
        return PREFIX_RULE
    if f"{prefix}-".startswith(RESERVED_STARTS) or "google" in prefix:
        return "It may not contain google, or start with goog, internal- or sg-, because the clouds refuse such names"
    return None


def prefix_from(title: str) -> str:
    """A valid name prefix from a diagram title."""
    words = [w for w in kebab(title, fallback="app", max_len=200).split("-") if not w.startswith("goog") and "google" not in w]
    if not words or not words[0][0].isalpha() or f"{words[0]}-".startswith(RESERVED_STARTS):
        words.insert(0, "app")
    prefix = "-".join(words)[:PREFIX_MAX - 1].strip("-")
    return prefix if prefix_problem(prefix) is None else "app"


class NameRegistry:
    """Hands out unique identifiers in a stable order."""

    def __init__(self, separator: str = "_") -> None:
        self._used: set[str] = set()
        self._separator = separator

    def claim(self, base: str) -> str:
        name = base
        n = 2
        while name in self._used:
            name = f"{base}{self._separator}{n}"
            n += 1
        self._used.add(name)
        return name


def shorten(name: str, max_len: int) -> str:
    """Cut a unique name to length and keep it unique, with a short hash of the whole."""
    if len(name) <= max_len:
        return name
    digest = hashlib.sha256(name.encode("utf-8")).hexdigest()[:4]
    return name[: max_len - 5].rstrip("-") + "-" + digest
