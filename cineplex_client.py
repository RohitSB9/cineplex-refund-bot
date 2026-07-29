"""
Talks to Cineplex's undocumented internal API (apis.cineplex.com).

Endpoints and JSON shapes below were captured from the live site's own network
calls (DevTools), since Cineplex publishes no official API. Confirmed working
with just the subscription key below — no session cookies required, which
matters since cookies expire and can't be maintained by a long-running poller.

If Cineplex ever rotates OCP_APIM_SUBSCRIPTION_KEY (it's embedded in their web
app's JS bundle) or reshapes these responses, this file will need a fresh
DevTools capture — everything else in the project is API-shape-agnostic.
"""

from dataclasses import dataclass
from datetime import datetime
from typing import Dict, List, Set, Tuple
import requests

from seat_logic import Seat, SeatMap

BASE_THEATRICAL = "https://apis.cineplex.com/prod/cpx/theatrical/api/v1"
BASE_TICKETING = "https://apis.cineplex.com/prod/ticketing/api/v1"
OCP_APIM_SUBSCRIPTION_KEY = "dcdac5601d864addbc2675a2e96cb1f8"

session = requests.Session()
session.headers.update(
    {
        "accept": "*/*",
        "accept-language": "en",
        "ocp-apim-subscription-key": OCP_APIM_SUBSCRIPTION_KEY,
        "origin": "https://www.cineplex.com",
        "referer": "https://www.cineplex.com/",
        "user-agent": (
            "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
            "(KHTML, like Gecko) Chrome/125.0.0.0 Safari/537.36"
        ),
    }
)

FILM_IDS = {
    "Spider-Man: Brand New Day": 37997,
    "Dune: Part 3": 37998,
    "Avengers: Doomsday": 34362,
}

# Known theatres, name -> Cineplex theatreId. config.yaml refers to theatres
# by name per-movie; names are resolved to ids here before querying.
THEATRE_IDS = {
    "Scotiabank Theatre Toronto": 7402,
    "Cineplex Junxion Erin Mills": 7313,
    "Cineplex Cinemas Mississauga Square One": 7420,
    "SilverCity Brampton Cinemas": 7411,
    "Cineplex Cinemas Vaughan": 7408,
    "Cineplex Cinemas Winston Churchill & VIP": 7123,
}

# Seat-layout (auditorium geometry) is static per showtime — cache it so each
# poll only re-fetches the part that actually changes (seat-availability).
_layout_cache: Dict[str, dict] = {}


@dataclass(frozen=True)
class Showtime:
    id: str  # "{theatreId}:{vistaSessionId}" — opaque, round-tripped to get_seat_map
    theatre: str
    movie: str
    start_time: datetime
    experience: str  # e.g. "UltraAVX, 3D, Dolby Atmos" or "Regular"
    checkout_url: str  # direct link straight to the ticket checkout flow


def get_showtimes_for_movie(movie: str, theatre_ids: Set[int]) -> List[Showtime]:
    """Fetch every showtime for this movie across every theatre in one call —
    Cineplex returns all theatres/dates when locationId/date are omitted, so
    we filter to the given theatre_ids locally instead of querying per theatre."""
    if movie not in FILM_IDS:
        raise ValueError(f"Unknown movie {movie!r} — add its filmId to FILM_IDS in cineplex_client.py")
    film_id = FILM_IDS[movie]

    resp = session.get(
        f"{BASE_THEATRICAL}/showtimes",
        params={"language": "en", "filmId": film_id},
        timeout=15,
    )
    resp.raise_for_status()
    if not resp.text.strip():
        # Cineplex returns an empty 200 body (not an error) when nothing is
        # scheduled yet for this film anywhere (e.g. not yet released).
        return []
    return _parse_showtimes(resp.json(), movie, theatre_ids)


def _parse_showtimes(raw: list, movie: str, theatre_ids: Set[int]) -> List[Showtime]:
    # The same underlying showing (vistaSessionId) is repeated once per
    # experience/ticket-format combo it's sold under (e.g. with/without an
    # optional D-BOX add-on) — dedupe on (theatreId, vistaSessionId) so we
    # don't poll it multiple times, but union the experience tags across
    # duplicates so the alert reflects everything it's sold as.
    sessions: Dict[Tuple[int, int], dict] = {}
    for theatre_block in raw:
        theatre_id = theatre_block.get("theatreId")
        if theatre_id not in theatre_ids:
            continue
        theatre_name = theatre_block.get("theatre", "")
        for date_block in theatre_block.get("dates", []):
            for movie_block in date_block.get("movies", []):
                for experience in movie_block.get("experiences", []):
                    exp_types = experience.get("experienceTypes", [])
                    for sess in experience.get("sessions", []):
                        if sess.get("isInThePast") or not sess.get("isShowtimeEnabledOnline", True):
                            continue
                        vista_id = sess["vistaSessionId"]
                        key = (theatre_id, vista_id)
                        entry = sessions.setdefault(
                            key,
                            {
                                "theatre_name": theatre_name,
                                "start": sess["showStartDateTime"],
                                "experience_types": [],
                                "checkout_url": sess.get("ticketingUrl", ""),
                            },
                        )
                        for et in exp_types:
                            if et not in entry["experience_types"]:
                                entry["experience_types"].append(et)

    return [
        Showtime(
            id=f"{theatre_id}:{vista_id}",
            theatre=data["theatre_name"],
            movie=movie,
            start_time=datetime.fromisoformat(data["start"]),
            experience=", ".join(data["experience_types"]) if data["experience_types"] else "Regular",
            checkout_url=data["checkout_url"],
        )
        for (theatre_id, vista_id), data in sessions.items()
    ]


def get_seat_map(showtime_id: str) -> SeatMap:
    theatre_id, vista_id = showtime_id.split(":")

    layout = _layout_cache.get(showtime_id)
    if layout is None:
        layout_resp = session.get(
            f"{BASE_TICKETING}/theatre/{theatre_id}/showtime/{vista_id}/seat-layout", timeout=10
        )
        layout_resp.raise_for_status()
        layout = layout_resp.json()
        _layout_cache[showtime_id] = layout

    avail_resp = session.get(
        f"{BASE_TICKETING}/theatre/{theatre_id}/showtime/{vista_id}/seat-availability", timeout=10
    )
    avail_resp.raise_for_status()
    return _parse_seat_map(layout, avail_resp.json())


def _parse_seat_map(layout: dict, availability: dict) -> SeatMap:
    statuses = availability.get("seatAvailabilities", {})
    seat_map: SeatMap = {}
    # standardSeats / dboxSeats / balconySeats can reuse the same row labels
    # (e.g. both standard and D-BOX sections may have a row "H") on
    # different coordinate grids, so the row is namespaced per area to keep
    # row-grouping from crossing between physically separate sections.
    for area_key in ("standardSeats", "dboxSeats", "balconySeats"):
        area = layout.get(area_key) or {}
        for row in area.get("rows", []):
            row_id = f"{area_key}:{row['label']}"
            for seat in row.get("seats", []):
                if seat.get("type") in ("Wheelchair", "Companion"):
                    # Accessibility-designated seats aren't a normal booking
                    # option for most parties — exclude from refund alerts.
                    continue
                seat_id = seat["id"]
                seat_map[seat_id] = Seat(
                    seat_id=seat_id,
                    label=seat["label"],
                    row=row_id,
                    col=seat["column"],
                    available=statuses.get(seat_id) == "Available",
                )
    return seat_map
