"""Read JSON values that may not have the shape their format promises.

Exports come from outside, so every list, object and number is checked here
once. A value of the wrong type is treated as missing.
"""

from __future__ import annotations

from typing import Any


class UnknownFormat(ValueError):
    """The input is not a Lucid document drawform can read."""


def as_dict(value: Any) -> dict:
    return value if isinstance(value, dict) else {}


def as_list(value: Any) -> list:
    return value if isinstance(value, list) else []


def items(value: Any) -> list[dict]:
    """The objects in a list that carry an id."""
    return [v for v in as_list(value) if isinstance(v, dict) and v.get("id") not in (None, "")]


def as_int(value: Any, default: int) -> int:
    try:
        return int(value)
    except (TypeError, ValueError, OverflowError):
        return default


def as_text(value: Any) -> str:
    return value if isinstance(value, str) else ""


class Ids:
    """Keeps ids unique across pages. A copied page may repeat them."""

    def __init__(self) -> None:
        self._used: set[str] = set()

    def page(self, page_id: str, raw_ids: list[str]) -> dict[str, str]:
        out = {i: (f"{page_id}/{i}" if i in self._used else i) for i in raw_ids}
        self._used.update(out.values())
        return out
