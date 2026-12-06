"""Hotel booking API and console demos.

python main.py          -> API on HOTEL_PORT (or PORT), default 5080
python main.py --demo   -> the in-memory console demo
python main.py --race   -> the repaired in-memory concurrency demo

HOTEL_SLOW_STEP widens the HTTP check/save gap for tools/race_http.py.
"""
from __future__ import annotations

import sys
import os
import threading
import time
from datetime import date

from hotel_booking.notifications.internal import EmailNotificationSender
from hotel_booking.reservations import BookingResult, BookingService, DateRange, Guest
from hotel_booking.reservations.internal import InMemoryReservationStore
from hotel_booking.rooms import Room
from hotel_booking.rooms.internal import InMemoryRoomCatalog

R7 = Room("R7", "Standard")
R8 = Room("R8", "Deluxe")
MAYA = Guest("Maya", "maya@example.com")
OMAR = Guest("Omar", "omar@example.com")
NORA = Guest("Nora", "nora@example.com")

# The wiring: the only app code that imports the internal modules.
CATALOG = InMemoryRoomCatalog([R7, R8])


def nov(check_in: int, check_out: int) -> DateRange:
    return DateRange(date(2026, 11, check_in), date(2026, 11, check_out))


def names(rooms: list[Room]) -> str:
    return ", ".join(room.number for room in rooms)


def run_demo() -> None:
    store = InMemoryReservationStore()
    email = EmailNotificationSender()
    service = BookingService(CATALOG.all(), store, email)

    print(f"Free rooms 12-14 Nov: {names(service.find_free_rooms(nov(12, 14)))}")
    print(f"Maya books R7 12-14 Nov: {service.reserve(MAYA, R7, nov(12, 14))}")
    print(f"Omar books R7 13-15 Nov: {service.reserve(OMAR, R7, nov(13, 15))}")
    print(f"Nora books R7 14-16 Nov: {service.reserve(NORA, R7, nov(14, 16))}")
    print(f"Omar books R8 15-15 Nov: {service.reserve(OMAR, R8, nov(15, 15))}")
    print(f"Free rooms 12-14 Nov: {names(service.find_free_rooms(nov(12, 14)))}")
    print(f"Maya cancels R101: {service.cancel('R101')}")
    print(f"Free rooms 12-14 Nov: {names(service.find_free_rooms(nov(12, 14)))}")
    print(f"Confirmation emails sent: {email.sent}")


def run_race() -> None:
    store = InMemoryReservationStore()
    # Each request now spends half a second between checking and saving.
    service = BookingService(CATALOG.all(), store, EmailNotificationSender(), slow_step_seconds=0.5)
    stay = nov(12, 14)
    results: dict[str, BookingResult] = {}

    print("Maya and Omar both book R7 for 12-14 Nov at the same moment...")
    maya_request = threading.Thread(target=lambda: results.update(Maya=service.reserve(MAYA, R7, stay)))
    omar_request = threading.Thread(target=lambda: results.update(Omar=service.reserve(OMAR, R7, stay)))
    maya_request.start()
    time.sleep(0.1)  # Omar clicks a moment after Maya
    omar_request.start()
    maya_request.join()
    omar_request.join()

    print(f"Maya: {results['Maya']}")
    print(f"Omar: {results['Omar']}")
    confirmed = store.count_confirmed(R7, stay)
    print(f"Confirmed reservations for R7 on 12-14 Nov: {confirmed}")
    print("Double booking! Both requests checked before either one saved."
          if confirmed > 1 else "Only one guest has R7.")


if __name__ == "__main__":
    if "--demo" in sys.argv:
        run_demo()
    elif "--race" in sys.argv:
        run_race()
    else:
        from dotenv import load_dotenv
        from psycopg.conninfo import make_conninfo
        import uvicorn
        from hotel_booking.api import ApiStats, create_app
        from hotel_booking.api_cache import RedisAvailabilityCache
        from hotel_booking.reservations.internal import PostgresReservationStore
        from hotel_booking.rooms.internal import PostgresRoomCatalog
        from hotel_booking.two_phase import TwoPhaseBooking, payments_database_url

        load_dotenv()
        stats = ApiStats()
        catalog = PostgresRoomCatalog(on_query=stats.database_query)
        store = PostgresReservationStore(on_query=stats.database_query)
        replica_dsn = os.getenv("REPLICA_DATABASE_URL") or make_conninfo(
            store.dsn, port=os.getenv("HOTEL_REPLICA_PORT", "5433"), connect_timeout=2,
        )
        replica = PostgresReservationStore(replica_dsn, on_query=stats.database_query)
        cache = None
        if os.getenv("CACHE_ENABLED", "true").lower() not in {"0", "false", "no"}:
            cache = RedisAvailabilityCache.from_url(os.getenv("REDIS_URL", "redis://localhost:6379/0"))
        slow_step = float(os.getenv("HOTEL_SLOW_STEP", "0"))
        capacity = os.getenv("NOTIFICATION_CAPACITY", "8")
        app = create_app(
            catalog,
            store,
            cache,
            stats,
            slow_step,
            notification_capacity=None if capacity == "sync" else int(capacity),
            email_delay=float(os.getenv("EMAIL_DELAY_SECONDS", "1")),
            replica_store=replica,
            read_window_seconds=int(os.getenv("HOTEL_READ_YOUR_WRITES_SECONDS", "5")),
            coordinator=TwoPhaseBooking(store, payments_database_url()),
        )
        uvicorn.run(
            app,
            host=os.getenv("HOST", "0.0.0.0"),
            port=int(os.getenv("HOTEL_PORT", os.getenv("PORT", "5080"))),
        )
