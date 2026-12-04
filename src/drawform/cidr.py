"""Deterministic CIDR allocation that respects ranges the diagram already states."""

from __future__ import annotations

import ipaddress
from typing import Iterable, Optional

Network = ipaddress.IPv4Network


def parse(cidr: Optional[str]) -> Optional[Network]:
    if not cidr:
        return None
    try:
        return ipaddress.ip_network(cidr.strip(), strict=False)  # type: ignore[return-value]
    except ValueError:
        return None


class Allocator:
    """Allocates non-overlapping child ranges from a parent range.

    Explicit ranges are registered first, then automatic ranges are handed out
    in order, skipping anything that overlaps an explicit one.
    """

    def __init__(self, parent: Network, new_prefix: int) -> None:
        self.parent = parent
        self.new_prefix = max(new_prefix, parent.prefixlen)
        self._taken: list[Network] = []
        self._candidates = parent.subnets(new_prefix=self.new_prefix)

    def reserve(self, cidr: Network) -> None:
        self._taken.append(cidr)

    def next(self) -> Network:
        for candidate in self._candidates:
            if not any(candidate.overlaps(t) for t in self._taken):
                self._taken.append(candidate)
                return candidate
        raise ValueError(f"no free /{self.new_prefix} ranges left in {self.parent}")


def vpc_ranges(explicit: Iterable[Optional[Network]], base: str = "10.0.0.0/8", prefix: int = 16) -> Allocator:
    """An allocator for top-level networks (10.0.0.0/16, 10.1.0.0/16, ...)."""
    allocator = Allocator(ipaddress.ip_network(base), prefix)  # type: ignore[arg-type]
    for net in explicit:
        if net is not None:
            allocator.reserve(net)
    return allocator
