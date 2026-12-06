from __future__ import annotations

import os
import threading
from contextlib import AbstractContextManager, nullcontext
from datetime import date
from typing import TYPE_CHECKING, Callable

from hotel_booking.reservations.booking import (
    BookingResult,
    OverlapRejected,
    ReservationStore,
)
from hotel_booking.reservations.domain import DateRange, Guest, Reservation, ReservationStatus
from hotel_booking.rooms import Room

if TYPE_CHECKING:
    from psycopg import Connection


NO_OVERLAP_CONSTRAINT = "reservations_no_overlap"


def _replay(
    stored_hash: str, reservation_id: str, request_hash: str,
) -> BookingResult:
    if stored_hash != request_hash:
        return BookingResult("IdempotencyKeyReused")
    return BookingResult("Accepted", reservation_id, replayed=True)


class InMemoryReservationStore:
    """Keeps reservations in a list. P07 adds a PostgreSQL store with the same methods."""

    def __init__(self) -> None:
        self._rows: list[Reservation] = []
        self._next_id = 101
        self._lock = threading.Lock()
        self._key_lock = threading.Lock()
        self._keys: dict[str, tuple[str, str]] = {}

    def reserve_once(
        self, key: str, request_hash: str,
        book: Callable[[ReservationStore], BookingResult],
    ) -> BookingResult:
        with self._key_lock:
            if key in self._keys:
                stored_hash, reservation_id = self._keys[key]
                return _replay(stored_hash, reservation_id, request_hash)
            result = book(self)
            if result.reservation_id is not None:
                self._keys[key] = (request_hash, result.reservation_id)
            return result

    def count(self) -> int:
        return len(self._rows)

    def has_overlap(self, room: Room, stay: DateRange) -> bool:
        return any(row.blocks(room, stay) for row in self._rows)

    def next_reservation_id(self) -> str:
        with self._lock:
            reservation_id = f"R{self._next_id}"
            self._next_id += 1
            return reservation_id

    def save(self, reservation: Reservation) -> None:
        # Checking and appending must be one critical section. Otherwise two
        # threads can both observe an empty list and both append.
        with self._lock:
            if self.has_overlap(reservation.room, reservation.stay):
                raise OverlapRejected(
                    f"{reservation.room.number} already has a confirmed reservation for these nights."
                )
            self._rows.append(reservation)

    def find(self, reservation_id: str) -> Reservation | None:
        return next((row for row in self._rows if row.id == reservation_id), None)

    def count_confirmed(self, room: Room, stay: DateRange) -> int:
        return sum(1 for row in self._rows if row.blocks(room, stay))


class PostgresReservationStore:
    def __init__(
        self, dsn: str | None = None, on_query: Callable[[], None] | None = None,
        *, _transaction_connection: Connection | None = None,
    ) -> None:
        self.dsn = dsn or os.getenv("DATABASE_URL", "postgresql://hotel:hotel@localhost:5432/hotel")
        self.on_query = on_query or (lambda: None)
        self._transaction_connection = _transaction_connection

    def _connect(self, *, autocommit: bool = False) -> Connection:
        import psycopg

        return psycopg.connect(self.dsn, autocommit=autocommit)

    def _booking_connection(self) -> AbstractContextManager[Connection]:
        if self._transaction_connection is not None:
            return nullcontext(self._transaction_connection)
        return self._connect()

    def _read_connection(self) -> AbstractContextManager[Connection]:
        if self._transaction_connection is not None:
            return nullcontext(self._transaction_connection)
        return self._connect(autocommit=True)

    def reserve_once(
        self, key: str, request_hash: str,
        book: Callable[[ReservationStore], BookingResult],
    ) -> BookingResult:
        from psycopg import errors

        try:
            return self._reserve_once(key, request_hash, book)
        except errors.DeadlockDetected:
            # PostgreSQL aborted the transaction. The whole booking can run again.
            return self._reserve_once(key, request_hash, book)

    def _reserve_once(
        self, key: str, request_hash: str,
        book: Callable[[ReservationStore], BookingResult],
    ) -> BookingResult:
        from psycopg import IsolationLevel

        with self._connect() as connection:
            connection.isolation_level = IsolationLevel.READ_COMMITTED
            return self.book_in_transaction(connection, book, key=key, request_hash=request_hash)

    def book_in_transaction(
        self,
        connection: Connection,
        book: Callable[[ReservationStore], BookingResult],
        *,
        key: str | None = None,
        request_hash: str | None = None,
    ) -> BookingResult:
        transaction_store = PostgresReservationStore(
            self.dsn, self.on_query, _transaction_connection=connection,
        )
        if key is None:
            return book(transaction_store)
        if request_hash is None:
            raise ValueError("A keyed booking requires a request hash")

        self.on_query()
        claimed = connection.execute(
            "INSERT INTO idempotency_keys (key, request_hash) VALUES (%s, %s) "
            "ON CONFLICT (key) DO NOTHING RETURNING key",
            (key, request_hash),
        ).fetchone()
        if claimed is None:
            # Under READ COMMITTED this statement sees the winning commit,
            # including when the INSERT had to wait for it.
            self.on_query()
            stored = connection.execute(
                "SELECT request_hash, reservation_id FROM idempotency_keys WHERE key=%s",
                (key,),
            ).fetchone()
            if stored is None or stored[1] is None:
                raise RuntimeError("Committed idempotency key has no reservation")
            return _replay(stored[0], stored[1], request_hash)

        result = book(transaction_store)
        self.on_query()
        if result.reservation_id is None:
            connection.execute("DELETE FROM idempotency_keys WHERE key=%s", (key,))
        else:
            connection.execute(
                "UPDATE idempotency_keys SET reservation_id=%s WHERE key=%s",
                (result.reservation_id, key),
            )
        return result

    def count(self) -> int:
        with self._connect() as connection:
            self.on_query()
            return connection.execute("SELECT count(*) FROM reservations").fetchone()[0]

    def has_overlap(self, room: Room, stay: DateRange) -> bool:
        with self._read_connection() as connection:
            self.on_query()
            return connection.execute(
                "SELECT EXISTS (SELECT 1 FROM reservations WHERE room_number=%s "
                "AND status='Confirmed' AND check_in < %s AND check_out > %s)",
                (room.number, stay.check_out, stay.check_in),
            ).fetchone()[0]

    def next_reservation_id(self) -> str:
        with self._booking_connection() as connection:
            self.on_query()
            value = connection.execute("SELECT nextval('reservation_ids')").fetchone()[0]
            return f"R{value}"

    def save(self, reservation: Reservation) -> None:
        from psycopg import errors

        try:
            # A savepoint keeps the key transaction usable after an overlap.
            with self._booking_connection() as connection, connection.transaction():
                self.on_query()
                connection.execute(
                    "INSERT INTO reservations "
                    "(id, guest_name, guest_email, room_number, check_in, check_out, status) "
                    "VALUES (%s,%s,%s,%s,%s,%s,%s)",
                    (
                        reservation.id,
                        reservation.guest.name,
                        reservation.guest.email,
                        reservation.room.number,
                        reservation.stay.check_in,
                        reservation.stay.check_out,
                        reservation.status.value,
                    ),
                )
        except errors.ExclusionViolation as error:
            # SQLSTATE 23P01 can describe any exclusion constraint. Only map
            # the named booking rule; every other database error remains real.
            if error.diag.constraint_name == NO_OVERLAP_CONSTRAINT:
                raise OverlapRejected(
                    f"{reservation.room.number} already has a confirmed reservation for these nights."
                ) from error
            raise

    def find(self, reservation_id: str) -> Reservation | None:
        with self._read_connection() as connection:
            self.on_query()
            row = connection.execute(
                "SELECT id, guest_name, guest_email, room_number, check_in, check_out, "
                "status, type FROM reservations "
                "JOIN rooms ON rooms.number=reservations.room_number WHERE id=%s",
                (reservation_id,),
            ).fetchone()
        if row is None:
            return None
        reservation = Reservation(
            row[0], Guest(row[1], row[2]), Room(row[3], row[7]), DateRange(row[4], row[5])
        )
        reservation.status = ReservationStatus(row[6])
        return reservation

    def count_confirmed(self, room: Room, stay: DateRange) -> int:
        with self._connect() as connection:
            self.on_query()
            return connection.execute(
                "SELECT count(*) FROM reservations WHERE room_number=%s "
                "AND status='Confirmed' AND check_in < %s AND check_out > %s",
                (room.number, stay.check_out, stay.check_in),
            ).fetchone()[0]

    def cancel(self, reservation_id: str) -> bool:
        with self._connect() as connection:
            self.on_query()
            cursor = connection.execute(
                "UPDATE reservations SET status='Cancelled' "
                "WHERE id=%s AND status='Confirmed'",
                (reservation_id,),
            )
            return cursor.rowcount > 0
