from __future__ import annotations

import time
from dataclasses import dataclass, replace
from typing import Callable, Protocol

from hotel_booking.notifications import Confirmation, NotificationSender
from hotel_booking.reservations.domain import DateRange, Guest, Reservation
from hotel_booking.rooms import Room


class OverlapRejected(Exception):
    """Saving would create two confirmed reservations for the same room and night.

    Every reservation store keeps this promise. The in-memory adapter checks
    while holding its lock; PostgreSQL enforces the same promise with the
    ``reservations_no_overlap`` exclusion constraint.
    """


class BookingUnavailable(Exception):
    """The booking could not be confirmed by the database coordinator."""


class ReservationStore(Protocol):
    """What BookingService needs from storage. Today a list in memory; from P07 a database."""

    def count(self) -> int: ...
    def has_overlap(self, room: Room, stay: DateRange) -> bool: ...

    def next_reservation_id(self) -> str:
        """Return an id that cannot be handed to another concurrent request."""
        ...

    def save(self, reservation: Reservation) -> None:
        """Save the reservation or raise OverlapRejected."""
        ...

    def find(self, reservation_id: str) -> Reservation | None: ...
    def count_confirmed(self, room: Room, stay: DateRange) -> int: ...


@dataclass(frozen=True)
class BookingResult:
    outcome: str
    reservation_id: str | None = None
    notification_failed: bool = False
    replayed: bool = False

    def __str__(self) -> str:
        return self.outcome if self.reservation_id is None else f"{self.outcome} {self.reservation_id}"


class IdempotentReservationStore(ReservationStore, Protocol):
    def reserve_once(
        self,
        key: str,
        request_hash: str,
        book: Callable[[ReservationStore], BookingResult],
    ) -> BookingResult:
        """Run the booking and commit its key together, or replay the saved result."""
        ...


class BookingCoordinator(Protocol):
    def commit_booking(
        self,
        stay: DateRange,
        book: Callable[[ReservationStore], BookingResult],
        *,
        key: str | None = None,
        request_hash: str | None = None,
    ) -> BookingResult: ...


class BookingService:
    """Owns the booking rule. Uses only the public contracts of Rooms and Notifications."""

    def __init__(self, rooms: list[Room], store: ReservationStore, notifications: NotificationSender,
                 slow_step_seconds: float = 0, *,
                 coordinator: BookingCoordinator | None = None) -> None:
        self.rooms = rooms
        self.store = store
        self.notifications = notifications
        self.slow_step_seconds = slow_step_seconds
        self.coordinator = coordinator

    def find_free_rooms(self, stay: DateRange) -> list[Room]:
        return [room for room in self.rooms if not self.store.has_overlap(room, stay)]

    def find_reservation(self, reservation_id: str) -> Reservation | None:
        return self.store.find(reservation_id)

    def reserve(self, guest: Guest, room: Room, stay: DateRange) -> BookingResult:
        if self.coordinator is None:
            result = self._save_booking(self.store, guest, room, stay)
        else:
            result = self.coordinator.commit_booking(
                stay, lambda transaction: self._save_booking(transaction, guest, room, stay),
            )
        return self._notify(result, guest, room, stay)

    def reserve_once(
        self,
        store: IdempotentReservationStore,
        key: str,
        request_hash: str,
        guest: Guest,
        room: Room,
        stay: DateRange,
    ) -> BookingResult:
        def book(transaction: ReservationStore) -> BookingResult:
            return self._save_booking(transaction, guest, room, stay)

        if self.coordinator is None:
            result = store.reserve_once(key, request_hash, book)
        else:
            result = self.coordinator.commit_booking(stay, book, key=key, request_hash=request_hash)
        return self._notify(result, guest, room, stay)

    def _save_booking(
        self, store: ReservationStore, guest: Guest, room: Room, stay: DateRange,
    ) -> BookingResult:
        if not stay.is_valid():
            return BookingResult("InvalidDates")
        if store.has_overlap(room, stay):
            return BookingResult("Unavailable")

        time.sleep(self.slow_step_seconds)  # 0 normally; the race demo makes this step slow

        reservation = Reservation(store.next_reservation_id(), guest, room, stay)
        try:
            store.save(reservation)
        except OverlapRejected:
            # Another request saved after the pre-check. Give the guest the
            # same result as an overlap found by the pre-check.
            return BookingResult("Unavailable")
        return BookingResult("Accepted", reservation.id)

    def _notify(
        self, result: BookingResult, guest: Guest, room: Room, stay: DateRange,
    ) -> BookingResult:
        if result.reservation_id is None or result.replayed:
            return result
        try:
            # Notifications gets its own message: the five fields it needs, not the Reservation.
            self.notifications.send_confirmation(
                Confirmation(result.reservation_id, guest.email, room.number,
                             stay.check_in, stay.check_out))
        except Exception:
            # R6: the booking is already saved, so a failed message must not undo or hide it.
            return replace(result, notification_failed=True)
        return result

    def cancel(self, reservation_id: str) -> bool:
        cancel = getattr(self.store, "cancel", None)
        if cancel is not None:
            return cancel(reservation_id)
        reservation = self.store.find(reservation_id)
        return reservation is not None and reservation.cancel()
