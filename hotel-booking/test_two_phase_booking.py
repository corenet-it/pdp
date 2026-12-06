from __future__ import annotations

import os
from collections.abc import Iterator
from decimal import Decimal
from pathlib import Path
from uuid import uuid4

import psycopg
import pytest
from fastapi.testclient import TestClient
from psycopg import sql
from psycopg.conninfo import make_conninfo

from hotel_booking.api import create_app
from hotel_booking.reservations.internal import PostgresReservationStore
from hotel_booking.rooms.internal import InMemoryRoomCatalog
from test_api import MAYA, R7

DB = Path(__file__).with_name("db")
DatabasePair = tuple[str, str, psycopg.Connection, psycopg.Connection]


@pytest.fixture
def databases() -> Iterator[DatabasePair]:
    primary = os.getenv("P12B_TEST_HOTEL_URL")
    payments = os.getenv("P12B_TEST_PAYMENTS_URL")
    if not primary or not payments:
        pytest.skip("Set the P12B test URLs to two disposable PostgreSQL databases")
    schema = "p12b_" + uuid4().hex
    with (
        psycopg.connect(primary, autocommit=True) as hotel_admin,
        psycopg.connect(payments, autocommit=True) as payments_admin,
    ):
        hotel_admin.execute("CREATE EXTENSION IF NOT EXISTS btree_gist WITH SCHEMA public")
        for admin in (hotel_admin, payments_admin):
            admin.execute(sql.SQL("CREATE SCHEMA {}").format(sql.Identifier(schema)))
        hotel_url = make_conninfo(primary, options=f"-c search_path={schema},public")
        payments_url = make_conninfo(payments, options=f"-c search_path={schema},public")
        try:
            with (
                psycopg.connect(hotel_url, autocommit=True) as hotel,
                psycopg.connect(payments_url, autocommit=True) as deposit,
            ):
                hotel.execute((DB / "init.sql").read_text())
                hotel.execute((DB / "p12b-migration.sql").read_text())
                deposit.execute((DB / "payments.sql").read_text())
                yield hotel_url, payments_url, hotel, deposit
        finally:
            for admin in (hotel_admin, payments_admin):
                admin.execute("SET lock_timeout = '3s'")
                admin.execute(sql.SQL("DROP SCHEMA {} CASCADE").format(sql.Identifier(schema)))


def test_booking_deposit_commits_and_retry_does_not_charge_again(databases: DatabasePair) -> None:
    from hotel_booking.two_phase import TwoPhaseBooking

    hotel_url, payments_url, hotel, deposit = databases
    store = PostgresReservationStore(hotel_url)
    coordinator = TwoPhaseBooking(store, payments_url)
    with TestClient(create_app(InMemoryRoomCatalog([R7]), store, coordinator=coordinator)) as client:
        headers = {"Idempotency-Key": "maya"}
        booked = client.post("/reservations", json=MAYA, headers=headers)
        replay = client.post("/reservations", json=MAYA, headers=headers)
        assert booked.status_code == replay.status_code == 201
        assert booked.json() == replay.json()
        assert client.get("/stats").json()["sent"] == 1
        other = {**MAYA, "checkIn": "2026-11-14", "checkOut": "2026-11-15"}
        unkeyed = client.post("/reservations", json=other)
        assert unkeyed.status_code == 201

    reservation = booked.json()["reservationId"]
    assert hotel.execute("SELECT count(*) FROM reservations").fetchone() == (2,)
    assert deposit.execute(
        "SELECT reservation_id, amount, currency FROM deposits ORDER BY reservation_id",
    ).fetchall() == [(reservation, Decimal("240.00"), "EUR"),
                     (unkeyed.json()["reservationId"], Decimal("120.00"), "EUR")]
    assert hotel.execute(
        "SELECT decision, resolved_at IS NOT NULL FROM decisions ORDER BY reservation_id",
    ).fetchall() == [("commit", True), ("commit", True)]


def test_payment_failure_rolls_back_and_retry_can_finish(databases: DatabasePair) -> None:
    from hotel_booking.two_phase import TwoPhaseBooking

    hotel_url, payments_url, hotel, deposit = databases
    # A transaction that calls NOTIFY cannot be prepared. This only
    # fails at PREPARE, after the hotel side has already prepared.
    deposit.execute("""
        CREATE FUNCTION notify_on_deposit() RETURNS trigger LANGUAGE plpgsql AS $$
        BEGIN
            PERFORM pg_notify('p12b_test', NEW.reservation_id);
            RETURN NEW;
        END
        $$;
        CREATE TRIGGER notify_on_deposit AFTER INSERT ON deposits
        FOR EACH ROW EXECUTE FUNCTION notify_on_deposit();
    """)
    store = PostgresReservationStore(hotel_url)
    coordinator = TwoPhaseBooking(store, payments_url)
    headers = {"Idempotency-Key": "maya"}
    with TestClient(create_app(InMemoryRoomCatalog([R7]), store, coordinator=coordinator)) as client:
        assert client.post("/reservations", json=MAYA, headers=headers).status_code == 503

    assert hotel.execute("SELECT count(*) FROM reservations").fetchone() == (0,)
    assert hotel.execute("SELECT count(*) FROM idempotency_keys").fetchone() == (0,)
    assert deposit.execute("SELECT count(*) FROM deposits").fetchone() == (0,)
    assert hotel.execute(
        "SELECT decision, resolved_at IS NOT NULL FROM decisions",
    ).fetchone() == ("rollback", True)

    deposit.execute("DROP TRIGGER notify_on_deposit ON deposits")
    coordinator = TwoPhaseBooking(store, payments_url)
    with TestClient(create_app(InMemoryRoomCatalog([R7]), store, coordinator=coordinator)) as client:
        assert client.post("/reservations", json=MAYA, headers=headers).status_code == 201


def test_commit_decision_can_be_recovered_after_restart(databases: DatabasePair) -> None:
    from hotel_booking.two_phase import TwoPhaseBooking

    hotel_url, payments_url, hotel, deposit = databases
    store = PostgresReservationStore(hotel_url)
    interrupted: list[str] = []

    def lose_coordinator(gid: str) -> None:
        interrupted.append(gid)
        raise psycopg.OperationalError("coordinator disconnected after recording commit")

    coordinator = TwoPhaseBooking(store, payments_url, after_decision=lose_coordinator)
    headers = {"Idempotency-Key": "maya"}
    with TestClient(create_app(InMemoryRoomCatalog([R7]), store, coordinator=coordinator)) as client:
        assert client.post("/reservations", json=MAYA, headers=headers).status_code == 503
    gid, = interrupted
    try:
        assert hotel.execute(
            "SELECT decision, resolved_at FROM decisions WHERE gid = %s", (gid,),
        ).fetchone() == ("commit", None)
        assert hotel.execute("SELECT count(*) FROM reservations").fetchone() == (0,)
        assert deposit.execute("SELECT count(*) FROM deposits").fetchone() == (0,)
        # Exercise recovery after phase two already finished on the payment server.
        deposit.execute(sql.SQL("COMMIT PREPARED {}").format(sql.Literal(gid)))
        recovered = TwoPhaseBooking(store, payments_url)
        assert recovered.resolve(gid) == "commit"
        assert recovered.resolve(gid) == "commit"
        with TestClient(create_app(InMemoryRoomCatalog([R7]), store, coordinator=recovered)) as client:
            assert client.post("/reservations", json=MAYA, headers=headers).status_code == 201
    finally:
        TwoPhaseBooking(store, payments_url).resolve(gid)
    assert hotel.execute("SELECT count(*) FROM reservations").fetchone() == (1,)
    assert deposit.execute("SELECT count(*) FROM deposits").fetchone() == (1,)


def test_recovery_rolls_back_when_only_hotel_prepared(
    databases: DatabasePair, monkeypatch: pytest.MonkeyPatch,
) -> None:
    from hotel_booking import two_phase

    hotel_url, payments_url, hotel, deposit = databases
    store = PostgresReservationStore(hotel_url)
    coordinator = two_phase.TwoPhaseBooking(store, payments_url)
    prepare = two_phase._prepare

    def stop_after_prepare(connection: psycopg.Connection, gid: str) -> None:
        prepare(connection, gid)
        raise RuntimeError("coordinator stopped before writing commit")

    monkeypatch.setattr(two_phase, "_prepare", stop_after_prepare)
    with TestClient(create_app(InMemoryRoomCatalog([R7]), store, coordinator=coordinator)) as client:
        with pytest.raises(RuntimeError, match="coordinator stopped"):
            client.post("/reservations", json=MAYA)

    row = hotel.execute("SELECT gid, decision, resolved_at FROM decisions").fetchone()
    assert row is not None
    gid, decision, resolved = row
    try:
        assert (decision, resolved) == ("rollback", None)
        assert hotel.execute(
            "SELECT count(*) FROM pg_prepared_xacts WHERE gid = %s", (gid,),
        ).fetchone() == (1,)
        assert deposit.execute(
            "SELECT count(*) FROM pg_prepared_xacts WHERE gid = %s", (gid,),
        ).fetchone() == (0,)
    finally:
        assert coordinator.resolve(gid) == "rollback"
    assert hotel.execute("SELECT count(*) FROM reservations").fetchone() == (0,)
    assert deposit.execute("SELECT count(*) FROM deposits").fetchone() == (0,)
