from __future__ import annotations

from decimal import Decimal
from typing import TYPE_CHECKING

from hotel_booking.payments import PaymentStatus

if TYPE_CHECKING:
    from psycopg import Connection

DEPOSIT_PER_NIGHT = Decimal("120.00")


def record_deposit(connection: Connection, reservation_id: str, nights: int) -> None:
    """Record a simulated EUR deposit in the caller's payment transaction."""
    connection.execute(
        "INSERT INTO deposits (reservation_id, amount, currency) VALUES (%s, %s, 'EUR')",
        (reservation_id, DEPOSIT_PER_NIGHT * nights),
    )


class SimulatedPaymentService:
    """Simulated: no card and no network. A positive amount is Paid; anything else is Declined."""

    def take_deposit(self, reservation_id: str, amount: Decimal) -> PaymentStatus:
        return PaymentStatus.PAID if amount > 0 else PaymentStatus.DECLINED
