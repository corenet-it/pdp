from collections.abc import Callable
from datetime import datetime, timedelta, timezone

from fastapi import FastAPI
from fastapi.testclient import TestClient
from psycopg import OperationalError

from hotel_booking.api import create_app
from hotel_booking.api_cache import AvailabilityCache, InMemoryAvailabilityCache
from hotel_booking.reservations import DateRange, Reservation
from hotel_booking.rooms import Room
from hotel_booking.reservations.internal import InMemoryReservationStore
from hotel_booking.rooms.internal import InMemoryRoomCatalog
from test_api import MAYA, R7

READ_FROM = "Hotel-Read-From"
SEARCH = "/rooms?checkIn=2026-11-12&checkOut=2026-11-14"


def make_app(
    replica: InMemoryReservationStore | None = None,
    *,
    cache: AvailabilityCache | None = None,
    read_clock: Callable[[], datetime] | None = None,
) -> FastAPI:
    return create_app(
        InMemoryRoomCatalog([R7]),
        InMemoryReservationStore(),
        cache=cache,
        replica_store=replica,
        read_clock=read_clock,
    )


def test_booking_can_be_read_back() -> None:
    with TestClient(make_app()) as client:
        booking = client.post("/reservations", json=MAYA)
        page = client.get(f"/reservations/{booking.json()['reservationId']}")
        missing = client.get("/reservations/R999")
    assert page.json() == {
        "id": "R101",
        "room": "R7",
        "checkIn": "2026-11-12",
        "checkOut": "2026-11-14",
        "status": "Confirmed",
    }
    assert missing.status_code == 404
    assert missing.json()["title"] == "NotFound"


def test_guest_sees_own_booking_and_cancellation_while_replica_lags() -> None:
    with TestClient(make_app(InMemoryReservationStore())) as client:
        booking = client.post("/reservations", json=MAYA, headers={"Idempotency-Key": "maya"})
        path = f"/reservations/{booking.json()['reservationId']}"
        page = client.get(path)
        assert page.status_code == 200
        assert page.headers[READ_FROM] == "primary"
        assert "HttpOnly" in booking.headers["Set-Cookie"]
        assert "Max-Age=5" in booking.headers["Set-Cookie"]

        client.cookies.clear()
        replay = client.post("/reservations", json=MAYA, headers={"Idempotency-Key": "maya"})
        assert replay.json() == booking.json()
        assert client.get(path).headers[READ_FROM] == "primary"

        client.cookies.clear()
        cancelled = client.delete(path)
        assert cancelled.status_code == 204
        page = client.get(path)
        assert page.json()["status"] == "Cancelled"
        assert page.headers[READ_FROM] == "primary"


def test_other_guest_and_expired_cookie_read_from_replica() -> None:
    now = datetime(2026, 11, 12, tzinfo=timezone.utc)
    app = make_app(InMemoryReservationStore(), read_clock=lambda: now)
    with TestClient(app) as client, TestClient(app) as other:
        booking = client.post("/reservations", json=MAYA)
        path = f"/reservations/{booking.json()['reservationId']}"
        page = other.get(path)
        assert page.status_code == 404
        assert page.headers[READ_FROM] == "replica"

        now += timedelta(seconds=4, milliseconds=900)
        assert client.get(path).headers[READ_FROM] == "primary"
        now += timedelta(milliseconds=100)
        page = client.get(path)
        assert page.status_code == 404
        assert page.headers[READ_FROM] == "replica"
        assert other.get(path, headers={"Cookie": "hotel-wrote-at=999999999999999"}).headers[
            READ_FROM
        ] == "replica"


class OfflineReplica(InMemoryReservationStore):
    def has_overlap(self, room: Room, stay: DateRange) -> bool:
        raise OperationalError("replica offline")

    def find(self, reservation_id: str) -> Reservation | None:
        raise OperationalError("replica offline")


def test_search_cache_and_replica_outage_fallback() -> None:
    with TestClient(make_app(InMemoryReservationStore(), cache=InMemoryAvailabilityCache())) as client:
        assert client.get(SEARCH).headers[READ_FROM] == "replica"
        assert READ_FROM not in client.get(SEARCH).headers
        client.post("/reservations", json=MAYA)
        search = client.get(SEARCH)
        assert search.headers[READ_FROM] == "primary"
        assert search.json() == {"rooms": []}

    with TestClient(make_app(OfflineReplica())) as client:
        client.post("/reservations", json=MAYA)
        client.cookies.clear()
        assert client.get(SEARCH).headers[READ_FROM] == "primary"
        page = client.get("/reservations/R101")
        assert page.status_code == 200
        assert page.headers[READ_FROM] == "primary"
