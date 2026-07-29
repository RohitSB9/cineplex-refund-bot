"""Sends alerts to a Discord channel via webhook."""

import re
from typing import List
import requests

from seat_logic import Seat

_LABEL_RE = re.compile(r"^([A-Za-z]+)(\d+)$")


def _format_seat_label(label: str) -> str:
    match = _LABEL_RE.match(label)
    return f"{match.group(1)}-{match.group(2)}" if match else label


def send_discord_alert(
    webhook_url: str,
    theatre: str,
    movie: str,
    showtime_label: str,
    experience: str,
    checkout_url: str,
    seats_remaining: int,
    blocks: List[List[Seat]],
) -> None:
    # Flatten every group into one seat list — each label already carries its
    # own row prefix (e.g. "E-18"), so a separate "Row X:" heading per group
    # isn't needed to tell rows apart.
    seat_labels = ", ".join(_format_seat_label(seat.label) for block in blocks for seat in block)

    session_line = f"{showtime_label} — {experience} — {seats_remaining} seats left"
    if checkout_url:
        session_line = f"[{session_line}]({checkout_url})"

    description = (
        f"**Movie:** {movie}\n"
        f"**Theatre:** {theatre}\n\n"
        f"{session_line}\n"
        f"**New seats: {seat_labels}**"
    )

    embed = {
        "title": "Refund seat(s) appeared!",
        "description": description,
        "color": 0x2ECC71,
    }
    if checkout_url:
        embed["url"] = checkout_url

    resp = requests.post(webhook_url, json={"embeds": [embed]}, timeout=10)
    resp.raise_for_status()


_MAX_SESSIONS_PER_MESSAGE = 15


def send_new_showings_alert(webhook_url: str, movie: str, theatre: str, entries: List[dict]) -> None:
    """entries: [{"showtime": cineplex_client.Showtime, "seats_remaining": int}, ...]
    Announces newly-published showtimes at the session level (no per-seat/row
    detail) — distinct from send_discord_alert's per-showtime refund alerts."""
    entries = sorted(entries, key=lambda e: e["showtime"].start_time)
    chunks = [
        entries[i : i + _MAX_SESSIONS_PER_MESSAGE] for i in range(0, len(entries), _MAX_SESSIONS_PER_MESSAGE)
    ]
    total_parts = len(chunks)

    for part_index, chunk in enumerate(chunks, start=1):
        lines = []
        for entry in chunk:
            showtime = entry["showtime"]
            date_label = showtime.start_time.strftime("%a %b %d, %Y %I:%M %p")
            if showtime.checkout_url:
                date_label = f"[{date_label}]({showtime.checkout_url})"
            lines.append(f"{date_label} — {showtime.experience} — {entry['seats_remaining']} seats left")

        title = "Tickets available!"
        if total_parts > 1:
            title += f" (part {part_index}/{total_parts})"

        description = (
            f"**Movie:** {movie}\n"
            f"**Theatre:** {theatre}\n"
            f"**Sessions:** {len(entries)}\n\n" + "\n".join(lines)
        )

        embed = {
            "title": title,
            "description": description,
            "color": 0x5865F2,
        }

        resp = requests.post(webhook_url, json={"embeds": [embed]}, timeout=10)
        resp.raise_for_status()
