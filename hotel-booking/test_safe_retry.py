import os
from collections.abc import Iterator
from concurrent.futures import ThreadPoolExecutor
from datetime import date
from pathlib import Path
from threading import Barrier
from typing import Never
from uuid import uuid4

import psycopg
import pytest
from fastapi.testclient import TestClient
from psycopg import sql
from psycopg.conninfo import make_conninfo

from hotel_booking.api import create_app
from hotel_booking.api_cache import InMemoryAvailabilityCache
from hotel_booking.api_retry import with_backoff
from hotel_booking.reservations import DateRange, Guest, Reservation, ReservationStore
from hotel_booking.reservations.internal import (
    InMemoryReservationStore,
    PostgresReservationStore,
)
from hotel_booking.rooms import Room
from hotel_booking.rooms.internal import InMemoryRoomCatalog
from test_api import MAYA, R7


def test_lost_reply_can_be_recovered_without_booking_again() -> None:
    store = InMemoryReservationStore()
    cache = InMemoryAvailabilityCache()
    app = create_app(InMemoryRoomCatalog([R7]), store, cache)
    with TestClient(app) as client:
        headers = {"Idempotency-Key": "k-7f3a"}
        first = client.post("/reservations", json=MAYA, headers=headers)
        retry = client.post(
            "/reservations", json=dict(reversed(list(MAYA.items()))), headers=headers,
        )

        assert first.status_code == 201
        assert retry.status_code == 201
        assert retry.content == first.content
        assert store.count() == 1
        assert client.get("/stats").json()["sent"] == 1
        assert cache.version == 2


def test_reused_key_rejects_a_different_request() -> None:
    store = InMemoryReservationStore()
    catalog = InMemoryRoomCatalog([R7, Room("R8", "Deluxe")])
    with TestClient(create_app(catalog, store)) as client:
        headers = {"Idempotency-Key": "original"}
        first = client.post("/reservations", json=MAYA, headers=headers)
        other_room = {**MAYA, "roomNumber": "R8"}
        rejected = client.post("/reservations", json=other_room, headers=headers)
        second = client.post(
            "/reservations", json=other_room, headers={"Idempotency-Key": "another"},
        )

        assert rejected.status_code == 422
        assert rejected.headers["content-type"] == "application/problem+json"
        assert rejected.json()["title"] == "IdempotencyKeyReused"
        assert first.status_code == second.status_code == 201
        assert first.json()["reservationId"] != second.json()["reservationId"]
        assert store.count() == 2


@pytest.mark.parametrize(
    ("attempt_ms", "expected_attempts", "expected_waits"),
    [(0, 4, [100, 200, 400]), (300, 3, [100, 200])],
)
def test_retry_deadline_includes_attempt_time(
    attempt_ms: int, expected_attempts: int, expected_waits: list[int],
) -> None:
    clock_ms = attempts = 0
    waits: list[int] = []
    failure = TimeoutError("reply lost")

    def operation() -> None:
        nonlocal clock_ms, attempts
        attempts += 1
        clock_ms += attempt_ms
        raise failure

    def sleep(pause_ms: int) -> None:
        nonlocal clock_ms
        waits.append(pause_ms)
        clock_ms += pause_ms

    with pytest.raises(TimeoutError) as stopped:
        with_backoff(operation, 1000, wait=lambda ceiling: ceiling,
                     sleep=sleep, now=lambda: clock_ms)

    assert stopped.value is failure
    assert attempts == expected_attempts
    assert waits == expected_waits


@pytest.fixture(params=["fresh", "migrated"])
def postgres_dsn(request: pytest.FixtureRequest) -> Iterator[str]:
    base_dsn = os.getenv("P11_TEST_DATABASE_URL")
    if base_dsn is None:
        pytest.skip("Set P11_TEST_DATABASE_URL to a disposable PostgreSQL database")
    schema = f"p11_test_{uuid4().hex}"
    with psycopg.connect(base_dsn, autocommit=True) as admin:
        admin.execute("CREATE EXTENSION IF NOT EXISTS btree_gist WITH SCHEMA public")
        admin.execute(sql.SQL("CREATE SCHEMA {}").format(sql.Identifier(schema)))
        try:
            dsn = make_conninfo(base_dsn, options=f"-c search_path={schema},public")
            db_dir = Path(__file__).with_name("db")
            with psycopg.connect(dsn, autocommit=True) as connection:
                initial_schema = (db_dir / "init.sql").read_text()
                if request.param == "fresh":
                    connection.execute(initial_schema)
                else:
                    connection.execute(initial_schema.split("-- P11:", maxsplit=1)[0])
                    migration = (db_dir / "p11-migration.sql").read_text()
                    connection.execute(migration)
                    connection.execute(migration)
            yield dsn
        finally:
            admin.execute(sql.SQL("DROP SCHEMA {} CASCADE").format(sql.Identifier(schema)))


def test_postgres_concurrent_retry_and_rollback(postgres_dsn: str) -> None:
    first_store = PostgresReservationStore(postgres_dsn)
    second_store = PostgresReservationStore(postgres_dsn)
    catalog = InMemoryRoomCatalog([R7])
    first_app = create_app(catalog, first_store, slow_step_seconds=0.2)
    second_app = create_app(catalog, second_store, slow_step_seconds=0.2)
    start = Barrier(2)
    headers = {"Idempotency-Key": "concurrent"}

    def book(client: TestClient) -> tuple[int, bytes]:
        start.wait(timeout=5)
        response = client.post("/reservations", json=MAYA, headers=headers)
        return response.status_code, response.content

    with TestClient(first_app) as first, TestClient(second_app) as second:
        with ThreadPoolExecutor(max_workers=2) as pool:
            original = pool.submit(book, first)
            retry = pool.submit(book, second)
            assert original.result() == retry.result()
            assert original.result()[0] == 201
        assert first_store.count() == 1
        assert sum(client.get("/stats").json()["sent"] for client in (first, second)) == 1

        later = {**MAYA, "checkIn": "2026-11-14", "checkOut": "2026-11-16"}
        failed_headers = {"Idempotency-Key": "rollback"}

        def fail_after_insert(store: ReservationStore) -> Never:
            stay = DateRange(date(2026, 11, 14), date(2026, 11, 16))
            guest = Guest(MAYA["guestName"], MAYA["guestEmail"])
            store.save(Reservation(store.next_reservation_id(), guest, R7, stay))
            raise RuntimeError("failure before commit")

        with pytest.raises(RuntimeError, match="failure before commit"):
            first_store.reserve_once("rollback", "old hash", fail_after_insert)

        assert first_store.count() == 1
        assert first.post("/reservations", json=MAYA, headers=failed_headers).status_code == 409
        assert second.post("/reservations", json=later, headers=failed_headers).status_code == 201
        assert first_store.count() == 2
