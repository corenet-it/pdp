from __future__ import annotations

from collections.abc import Callable
from contextlib import asynccontextmanager
from dataclasses import asdict
from datetime import date, datetime, timezone
from hashlib import sha256
import json
from pathlib import Path
import threading
from typing import Annotated

from fastapi import FastAPI, Header, Query, Request
from fastapi.responses import JSONResponse, Response
from starlette.concurrency import run_in_threadpool

from hotel_booking.api_cache import AvailabilityCache
from hotel_booking.api_reads import (
    COOKIE_NAME,
    READ_FROM_HEADER,
    ReadYourWrites,
    read_from_store,
)
from hotel_booking.notifications.internal import EmailNotificationSender, QueuedNotificationSender
from hotel_booking.notifications import NotificationCounts
from hotel_booking.reservations import (
    BookingCoordinator,
    BookingService,
    BookingUnavailable,
    DateRange,
    Guest,
    IdempotentReservationStore,
    ReservationStore,
)
from hotel_booking.rooms import RoomCatalog


BOOKING_FIELDS = ("guestName", "guestEmail", "roomNumber", "checkIn", "checkOut")


class ApiStats:
    def __init__(self) -> None:
        self._database_queries = 0
        self._cache_hits = 0
        self._cache_misses = 0
        self._lock = threading.Lock()

    def database_query(self) -> None:
        with self._lock:
            self._database_queries += 1

    def cache_hit(self) -> None:
        with self._lock:
            self._cache_hits += 1

    def cache_miss(self) -> None:
        with self._lock:
            self._cache_misses += 1

    def snapshot(self) -> dict[str, int]:
        with self._lock:
            return {
                "databaseQueries": self._database_queries,
                "cacheHits": self._cache_hits,
                "cacheMisses": self._cache_misses,
            }


def create_app(
    catalog: RoomCatalog,
    store: IdempotentReservationStore,
    cache: AvailabilityCache | None = None,
    stats: ApiStats | None = None,
    slow_step_seconds: float = 0,
    *,
    notification_capacity: int | None = None,
    email_delay: float = 0,
    replica_store: ReservationStore | None = None,
    read_window_seconds: int = 5,
    read_clock: Callable[[], datetime] | None = None,
    coordinator: BookingCoordinator | None = None,
) -> FastAPI:
    email = EmailNotificationSender(email_delay)
    queue = None
    own_writes = ReadYourWrites(
        read_clock if read_clock is not None else lambda: datetime.now(timezone.utc),
        read_window_seconds,
    )

    @asynccontextmanager
    async def lifespan(app):
        nonlocal queue
        if notification_capacity is not None:
            queue = QueuedNotificationSender(email, notification_capacity)
        try:
            yield
        finally:
            if queue is not None:
                await run_in_threadpool(queue.close)

    app = FastAPI(lifespan=lifespan, title="Hotel Booking API", version="1.4.0")
    app_stats = stats or ApiStats()
    rooms = catalog.all()

    def service(source: ReservationStore = store) -> BookingService:
        return BookingService(
            rooms, source, queue or email, slow_step_seconds, coordinator=coordinator,
        )

    def selected_replica(request: Request) -> ReservationStore | None:
        if own_writes.prefers_primary(request.cookies.get(COOKIE_NAME)):
            return None
        return replica_store

    @app.get("/openapi.yaml", include_in_schema=False)
    def openapi_yaml():
        return Response((Path(__file__).parent.parent / "docs/openapi.yaml").read_text(), media_type="text/yaml")

    @app.get("/stats")
    def get_stats():
        counts = queue.counts() if queue else NotificationCounts(sent=email.sent)
        return {**app_stats.snapshot(), **asdict(counts)}

    @app.get("/rooms")
    def search(
        request: Request, response: Response, checkIn: date, checkOut: date,
        limit: int = Query(20, ge=1, le=100), after: str = "",
    ):
        stay = DateRange(checkIn, checkOut)
        if not stay.is_valid():
            return JSONResponse({"error": "checkOut must be after checkIn"}, status_code=400)
        lookup = cache.get(checkIn, checkOut) if cache is not None else None
        if lookup is not None and lookup.rooms is not None:
            app_stats.cache_hit()
            available = lookup.rooms
        else:
            if cache is not None:
                app_stats.cache_miss()
            available, source = read_from_store(
                lambda reader: service(reader).find_free_rooms(stay),
                store, selected_replica(request),
            )
            response.headers[READ_FROM_HEADER] = source
            if cache is not None:
                cache.put(checkIn, checkOut, lookup.version if lookup is not None else None, available)
        return {"rooms": [{"number": room.number, "type": room.type} for room in available if room.number > after][:limit]}

    @app.post(
        "/reservations", status_code=201,
        responses={
            422: {"description": "Idempotency key used for a different booking",
                  "content": {"application/problem+json": {}}},
            503: {"description": "Booking and deposit confirmation unavailable"},
        },
    )
    async def book(
        request: Request,
        idempotency_key: Annotated[str | None, Header(
            description="Reuse the same key when retrying the same booking.",
        )] = None,
    ) -> JSONResponse:
        try:
            body = await request.json()
            stay = DateRange(date.fromisoformat(body["checkIn"]), date.fromisoformat(body["checkOut"]))
            guest = Guest(body["guestName"], body["guestEmail"])
            room = next(room for room in rooms if room.number == body["roomNumber"])
        except (KeyError, TypeError, ValueError, StopIteration):
            return JSONResponse({"error": "Invalid booking request"}, status_code=400)
        # BookingService is synchronous (and the P09 race demo deliberately
        # pauses it). Run it outside the event loop so concurrent HTTP requests
        # can actually overlap.
        booking = service()
        try:
            if idempotency_key is None:
                result = await run_in_threadpool(booking.reserve, guest, room, stay)
            else:
                fields = tuple(body[field] for field in BOOKING_FIELDS)
                request_hash = sha256(json.dumps(fields, separators=(",", ":")).encode()).hexdigest()
                result = await run_in_threadpool(
                    booking.reserve_once, store, idempotency_key, request_hash, guest, room, stay,
                )
        except BookingUnavailable:
            return JSONResponse({"error": "BookingConfirmationUnavailable"}, status_code=503)
        if result.outcome == "InvalidDates":
            return JSONResponse({"error": result.outcome}, status_code=400)
        if result.outcome == "Unavailable":
            return JSONResponse({"error": result.outcome}, status_code=409)
        if result.outcome == "IdempotencyKeyReused":
            return JSONResponse(
                {"title": result.outcome, "status": 422,
                 "detail": "This key was used for a different request."},
                status_code=422, media_type="application/problem+json",
            )
        if cache is not None and not result.replayed:
            cache.invalidate()
        response = JSONResponse(
            {"reservationId": result.reservation_id, "status": "Confirmed"},
            status_code=201,
        )
        own_writes.remember(response)
        return response

    @app.get("/reservations/{reservation_id}", operation_id="getReservation")
    def read_reservation(request: Request, reservation_id: str) -> JSONResponse:
        reservation, source = read_from_store(
            lambda reader: service(reader).find_reservation(reservation_id),
            store,
            selected_replica(request),
        )
        headers = {READ_FROM_HEADER: source}
        if reservation is None:
            return JSONResponse(
                {
                    "title": "NotFound",
                    "status": 404,
                    "detail": f"There is no reservation {reservation_id}.",
                },
                status_code=404,
                headers=headers,
                media_type="application/problem+json",
            )
        return JSONResponse(
            {
                "id": reservation.id,
                "room": reservation.room.number,
                "checkIn": reservation.stay.check_in.isoformat(),
                "checkOut": reservation.stay.check_out.isoformat(),
                "status": reservation.status.value,
            },
            headers=headers,
        )

    @app.delete("/reservations/{reservation_id}", status_code=204)
    def cancel(reservation_id: str):
        if not service().cancel(reservation_id):
            return JSONResponse({"error": "NotFound"}, status_code=404)
        if cache is not None:
            cache.invalidate()
        response = Response(status_code=204)
        own_writes.remember(response)
        return response

    return app
