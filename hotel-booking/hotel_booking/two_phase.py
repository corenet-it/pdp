"""P12b PostgreSQL coordinator and operator recovery command."""
from __future__ import annotations

import logging
import os
from collections.abc import Callable, Iterator
from contextlib import closing, contextmanager
from typing import Literal, cast
from uuid import uuid4

import psycopg
from psycopg import Connection, Error, errors, sql

from hotel_booking.payments.internal import record_deposit
from hotel_booking.reservations import (
    BookingResult,
    BookingUnavailable,
    DateRange,
    ReservationStore,
)
from hotel_booking.reservations.internal import PostgresReservationStore

Decision = Literal["commit", "rollback"]
_LOG = logging.getLogger(__name__)


def payments_database_url() -> str:
    return os.getenv(
        "PAYMENTS_DATABASE_URL",
        "postgresql://hotel:hotel@localhost:5434/payments?connect_timeout=2",
    )


def _prepare(connection: Connection, gid: str) -> None:
    connection.execute(sql.SQL("PREPARE TRANSACTION {}").format(sql.Literal(gid)))


def _finish(connection: Connection, gid: str, decision: Decision) -> None:
    command = sql.SQL("COMMIT PREPARED {}") if decision == "commit" else sql.SQL("ROLLBACK PREPARED {}")
    try:
        connection.execute(command.format(sql.Literal(gid)))
    except errors.UndefinedObject:
        # A prior recovery may have already applied this same decision.
        # The journal is authoritative, including when psql is used.
        pass


class TwoPhaseBooking:
    def __init__(
        self,
        store: PostgresReservationStore,
        payments_url: str,
        *,
        after_decision: Callable[[str], None] | None = None,
    ) -> None:
        self._store = store
        self._payments_url = payments_url
        self._after_decision = after_decision

    @contextmanager
    def _journal(self, gid: str) -> Iterator[Connection]:
        with psycopg.connect(self._store.dsn, autocommit=True) as connection:
            connection.execute("SET synchronous_commit = on")
            # Hold a session lock across the journal writes and phase two.
            # Closing the session releases it even when the process dies.
            connection.execute("SELECT pg_advisory_lock(hashtextextended(%s, 0))", (gid,))
            yield connection

    def commit_booking(
        self,
        stay: DateRange,
        book: Callable[[ReservationStore], BookingResult],
        *,
        key: str | None = None,
        request_hash: str | None = None,
    ) -> BookingResult:
        gid = f"p12b_{uuid4().hex}"
        try:
            # Close instead of committing on context exit. An early rejection
            # or a failure discards any transaction still on the connection.
            with closing(psycopg.connect(self._store.dsn, autocommit=True)) as hotel:
                hotel.execute("BEGIN ISOLATION LEVEL READ COMMITTED")
                try:
                    result = self._store.book_in_transaction(
                        hotel, book, key=key, request_hash=request_hash,
                    )
                except errors.DeadlockDetected:
                    if key is None:
                        raise
                    # As in P11, retry the aborted keyed transaction once.
                    # No deposit or journal entry exists at this point.
                    hotel.execute("ROLLBACK")
                    hotel.execute("BEGIN ISOLATION LEVEL READ COMMITTED")
                    result = self._store.book_in_transaction(
                        hotel, book, key=key, request_hash=request_hash,
                    )
                if result.reservation_id is None or result.replayed:
                    return result

                with closing(psycopg.connect(self._payments_url, autocommit=True)) as payment:
                    payment.execute("BEGIN")
                    nights = (stay.check_out - stay.check_in).days
                    record_deposit(payment, result.reservation_id, nights)
                    self._commit_participants(hotel, payment, gid, result.reservation_id)
                return result
        except Error as error:
            _LOG.warning("Booking coordination interrupted for %s (%s)", gid, type(error).__name__)
            raise BookingUnavailable from error

    def _commit_participants(
        self, hotel: Connection, payment: Connection, gid: str, reservation_id: str,
    ) -> None:
        with self._journal(gid) as journal:
            # Once PREPARE can run, recovery must already know the default decision.
            journal.execute(
                "INSERT INTO decisions (gid, decision, reservation_id) VALUES (%s, 'rollback', %s)",
                (gid, reservation_id),
            )
            try:
                _prepare(hotel, gid)
                _prepare(payment, gid)
            except Error:
                try:
                    self._resolve_locked(journal, gid)
                except Error:
                    _LOG.warning("Rollback for %s needs operator recovery", gid)
                raise

            # If this write has an uncertain outcome, recovery reads the
            # log. Never issue a rollback based on a failed acknowledgment.
            journal.execute("UPDATE decisions SET decision = 'commit' WHERE gid = %s", (gid,))
            if self._after_decision is not None:
                self._after_decision(gid)

            # Finishing the deposit first prevents a newly visible booking
            # from pointing at an unfinished deposit.
            _finish(payment, gid, "commit")
            _finish(hotel, gid, "commit")
            self._mark_resolved(journal, gid)

    def resolve(self, gid: str) -> Decision:
        """Finish a recorded decision after an interruption."""
        with self._journal(gid) as journal:
            return self._resolve_locked(journal, gid)

    def _resolve_locked(self, journal: Connection, gid: str) -> Decision:
        row = journal.execute(
            "SELECT decision, resolved_at FROM decisions WHERE gid = %s",
            (gid,),
        ).fetchone()
        if row is None:
            raise ValueError("No decision recorded for this transaction")
        decision = cast(Decision, row[0])
        if row[1] is not None:
            return decision

        participants = (self._payments_url, self._store.dsn)
        if decision == "rollback":
            participants = participants[::-1]
        for dsn in participants:
            with psycopg.connect(dsn, autocommit=True) as participant:
                _finish(participant, gid, decision)
        self._mark_resolved(journal, gid)
        return decision

    @staticmethod
    def _mark_resolved(journal: Connection, gid: str) -> None:
        journal.execute("UPDATE decisions SET resolved_at = now() WHERE gid = %s", (gid,))



if __name__ == "__main__":
    import argparse

    from dotenv import load_dotenv

    parser = argparse.ArgumentParser(description="Finish a recorded P12b transaction")
    parser.add_argument("gid", help="Transaction ID from the decisions table")
    arguments = parser.parse_args()
    load_dotenv()
    coordinator = TwoPhaseBooking(PostgresReservationStore(), payments_database_url())
    print(f"{arguments.gid}: {coordinator.resolve(arguments.gid)}")
