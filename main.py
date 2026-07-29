"""Entry point: loads config, polls every tracked movie across all GTA
theatres on a loop, alerts on refunds/new showings via Discord.
Run with: python main.py"""

import json
import os
import sys
import time
from collections import defaultdict
from datetime import date, datetime
from pathlib import Path
from typing import Dict, List, Optional

import yaml

import cineplex_client
from notifier import send_discord_alert, send_new_showings_alert
from seat_logic import available_ids, group_by_row, newly_available

CONFIG_PATH = Path(__file__).parent / "config.yaml"
STATE_PATH = Path(__file__).parent / "state.json"

MIN_ROW_LETTER = "D"


def log(msg: str) -> None:
    print(f"[{datetime.now().isoformat(timespec='seconds')}] {msg}", flush=True)


def load_config() -> dict:
    with open(CONFIG_PATH, "r", encoding="utf-8") as f:
        return yaml.safe_load(f)


def load_state() -> dict:
    if STATE_PATH.exists():
        with open(STATE_PATH, "r", encoding="utf-8") as f:
            try:
                return json.load(f)
            except json.JSONDecodeError as exc:
                log(f"WARNING: state.json is corrupted ({exc}) — starting with empty state")
                return {}
    return {}


def save_state(state: dict) -> None:
    # Write to a temp file and atomically rename over the target — since
    # this is called after every showtime (not just once per sweep), a
    # process kill mid-write (e.g. a systemd restart) must never be able to
    # leave state.json truncated/corrupted, which would crash the bot on
    # every subsequent startup attempt.
    tmp_path = STATE_PATH.with_suffix(".json.tmp")
    with open(tmp_path, "w", encoding="utf-8") as f:
        json.dump(state, f)
    os.replace(tmp_path, STATE_PATH)


def passes_row_filter(row: str) -> bool:
    """Filter out front rows — only alert for row MIN_ROW_LETTER or further back.
    Doubled-letter rows (AA, BB, CC...GG) are a separate front tier closest
    to the screen — always excluded regardless of which letter is doubled.
    Single-letter rows (A, B, C...K) are compared against MIN_ROW_LETTER."""
    row_label = row.rsplit(":", 1)[-1]
    if len(row_label) == 2 and row_label[0] == row_label[1]:
        return False
    return row_label >= MIN_ROW_LETTER


def poll_movie(
    movie: str,
    theatre_ids: set,
    start_date: Optional[date],
    end_date: Optional[date],
    webhook_url: str,
    state: dict,
    is_first_cycle: bool,
) -> None:
    showtimes = cineplex_client.get_showtimes_for_movie(movie, theatre_ids)
    if start_date is not None and end_date is not None:
        showtimes = [s for s in showtimes if start_date <= s.start_time.date() <= end_date]

    # Brand-new showtimes are batched per theatre into one "Tickets
    # available!" summary at the end of this sweep, instead of being run
    # through the seat-level refund path (which would just report whichever
    # scattered seats happen to pass the row filter, not the whole session).
    new_showtimes_by_theatre: Dict[str, List[dict]] = defaultdict(list)

    for showtime in showtimes:
        seat_map = cineplex_client.get_seat_map(showtime.id)
        current = available_ids(seat_map)
        is_new_showtime = showtime.id not in state

        if is_new_showtime and is_first_cycle:
            # Bot just (re)started — record the baseline without alerting at
            # all (neither refund- nor new-showing-style), since every
            # currently-scheduled showtime would otherwise look "new" at once.
            state[showtime.id] = sorted(current)
            save_state(state)
            continue

        if is_new_showtime:
            # A showtime that didn't exist in any prior cycle — a genuinely
            # new showing just published. Queue it for a session-level
            # announcement rather than a seat-level one.
            new_showtimes_by_theatre[showtime.theatre].append(
                {"showtime": showtime, "seats_remaining": len(current)}
            )
            state[showtime.id] = sorted(current)
            save_state(state)
            continue

        # already_seen accumulates every seat ever reported for this showtime
        # (rather than just last poll's snapshot), so a seat that flickers
        # open -> taken -> open again doesn't trigger a duplicate alert.
        already_seen = set(state.get(showtime.id, []))
        fresh = newly_available(already_seen, current)
        fresh = {sid for sid in fresh if passes_row_filter(seat_map[sid].row)}

        if fresh:
            groups = group_by_row(seat_map, fresh)
            log(
                f"{movie} @ {showtime.theatre}: {sum(len(g) for g in groups)} refunded "
                f"seat(s) at {showtime.start_time.isoformat()}"
            )
            send_discord_alert(
                webhook_url,
                showtime.theatre,
                showtime.movie,
                showtime.start_time.strftime("%Y-%m-%d %I:%M %p"),
                showtime.experience,
                showtime.checkout_url,
                len(current),
                groups,
            )

        # Accumulate rather than overwrite — once a seat has been reported,
        # it stays "seen" even if it later gets held/booked and reopens.
        state[showtime.id] = sorted(already_seen | current)
        # Persist after every showtime (not just once per full sweep) so an
        # interruption mid-cycle can't leave state.json stuck on a stale
        # baseline — that staleness is exactly what caused a burst of
        # "refund" alerts after a restart to look new when they weren't.
        save_state(state)

    for theatre, entries in new_showtimes_by_theatre.items():
        log(f"{movie} @ {theatre}: {len(entries)} new showtime(s) published")
        send_new_showings_alert(webhook_url, movie, theatre, entries)


def _resolve_theatre_ids(theatre_names: List[str]) -> set:
    ids = set()
    for name in theatre_names:
        if name not in cineplex_client.THEATRE_IDS:
            raise ValueError(f"Unknown theatre {name!r} — add its theatreId to THEATRE_IDS in cineplex_client.py")
        ids.add(cineplex_client.THEATRE_IDS[name])
    return ids


def main() -> None:
    config = load_config()
    state = load_state()
    interval = config["poll_interval_seconds"]
    webhook_url = config["discord_webhook_url"]
    movies = config["movies"]

    log(f"Starting: {len(movies)} movie(s), polling every {interval}s")
    for movie in movies:
        date_range = (
            f"{movie['start_date']} to {movie['end_date']}" if "start_date" in movie else "all dates"
        )
        log(f"  {movie['name']}: {len(movie['theatres'])} theatre(s), {date_range}")

    is_first_cycle = True
    while True:
        for movie in movies:
            try:
                theatre_ids = _resolve_theatre_ids(movie["theatres"])
                start_date = date.fromisoformat(movie["start_date"]) if "start_date" in movie else None
                end_date = date.fromisoformat(movie["end_date"]) if "end_date" in movie else None
                poll_movie(movie["name"], theatre_ids, start_date, end_date, webhook_url, state, is_first_cycle)
            except Exception as exc:  # keep the loop alive if one movie/API call fails
                log(f"ERROR polling '{movie.get('name')}': {exc}")
        save_state(state)
        is_first_cycle = False
        time.sleep(interval)


if __name__ == "__main__":
    try:
        main()
    except KeyboardInterrupt:
        sys.exit(0)
