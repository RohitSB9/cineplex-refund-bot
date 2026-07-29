"""Seat-map diffing and row-grouping. No Cineplex-specific code lives here —
this only operates on the normalized SeatMap shape produced by cineplex_client.py."""

from dataclasses import dataclass
from typing import Dict, List, Set


@dataclass(frozen=True)
class Seat:
    seat_id: str  # unique id as used by Cineplex, e.g. "A12"
    label: str  # human-readable seat label shown on Cineplex's own seat map, e.g. "CC28"
    row: str
    col: int
    available: bool


SeatMap = Dict[str, Seat]  # keyed by seat_id


def available_ids(seat_map: SeatMap) -> Set[str]:
    return {sid for sid, seat in seat_map.items() if seat.available}


def newly_available(previous: Set[str], current: Set[str]) -> Set[str]:
    """Seats that are available now but weren't in `previous` — i.e. a refund
    or release (or, when `previous` is empty, a brand-new showing's full
    current availability)."""
    return current - previous


def group_by_row(seat_map: SeatMap, seat_ids: Set[str]) -> List[List[Seat]]:
    """Group the given seat ids by row, sorted by column within each row.
    No adjacency or minimum-count requirement — every seat is reported
    individually, whether or not it sits next to another open seat."""
    by_row: Dict[str, List[Seat]] = {}
    for sid in seat_ids:
        seat = seat_map[sid]
        by_row.setdefault(seat.row, []).append(seat)
    for row_seats in by_row.values():
        row_seats.sort(key=lambda s: s.col)
    return list(by_row.values())
