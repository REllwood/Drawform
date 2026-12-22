"""Deterministic IPv4 ranges that respect what the diagram already states."""

from __future__ import annotations

import ipaddress
from typing import Iterable, Optional

Network = ipaddress.IPv4Network
SMALLEST = 28
_PRIVATE = [Network("10.0.0.0/8"), Network("172.16.0.0/12"), Network("192.168.0.0/16")]


class NoRoom(ValueError):
    """Every address in the range is taken."""


def parse(cidr: Optional[str]) -> Optional[Network]:
    """An IPv4 range, or None for anything else, IPv6 included."""
    try:
        return Network(cidr.strip(), strict=False) if cidr else None
    except ValueError:
        return None


class Allocator:
    """Hands out child ranges in order, skipping any that are taken.

    When none of the preferred size is left it tries smaller ones, down to /28.
    """

    def __init__(self, parent: Network, prefix: int, taken: Iterable[Network] = ()) -> None:
        self.parent = parent
        self.prefix = max(prefix, parent.prefixlen)
        self._taken = list(taken)

    def reserve(self, net: Network) -> None:
        self._taken.append(net)

    def next(self) -> Network:
        for prefix in range(self.prefix, max(self.prefix, SMALLEST) + 1):
            for candidate in self.parent.subnets(new_prefix=prefix):
                if not any(candidate.overlaps(t) for t in self._taken):
                    self._taken.append(candidate)
                    return candidate
        raise NoRoom(f"{self.parent} has no room for another subnet")


def child_prefix(parent: Network, count: int) -> int:
    """A subnet size that fits `count` subnets in the parent. /24 when there is room."""
    needed = parent.prefixlen + max(count - 1, 1).bit_length()
    return min(max(24, needed), max(SMALLEST, parent.prefixlen))


class NetworkRanges:
    """Ranges for whole networks: 10.0.0.0/16, 10.1.0.0/16 and so on."""

    def __init__(self, taken: Iterable[Network]) -> None:
        self._taken = list(taken)

    def next(self) -> Network:
        for pool in _PRIVATE:
            for candidate in pool.subnets(new_prefix=16):
                if not any(candidate.overlaps(t) for t in self._taken):
                    self._taken.append(candidate)
                    return candidate
        return Network("10.0.0.0/16")  # Separate networks may share a range.


def enclosing(net: Network, largest: int) -> Network:
    """The /16 around a range, or something larger when the range needs it."""
    return net if net.prefixlen <= 16 or net.prefixlen <= largest else net.supernet(new_prefix=max(16, largest))
