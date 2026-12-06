# ADR-007 · Coordinate bookings and deposits with PostgreSQL two-phase commit

## Status

Accepted for the P12b practice.

## Context

Bookings and simulated EUR deposits live on separate PostgreSQL servers.
In the lab, killing the payment session between two ordinary commits left a
confirmed booking with no deposit. An overlapping request also demonstrated
that a prepared hotel transaction can hold a lock after its coordinator dies.
[Crash and lock evidence](two-databases.md)

## Decision

- Keep the overlap constraint, booking write and optional idempotency key
  in one transaction on the hotel primary. Record EUR 120 per night in the
  separate payments transaction.
- Record a durable rollback decision before either transaction can prepare.
  After both prepares succeed, update that decision to commit. Then commit
  payments first and the booking second. Return 201 and enqueue the
  confirmation only after both participants finish.
- On recovery, follow the recorded decision. Serialize recovery and an
  active coordinator for the same GID with a session advisory lock on the
  primary. Use the same decision when one participant has already finished.
- Keep the P12 standby asynchronous and configure its prepared-transaction
  limit to match the primary so it can replay WAL and keep serving reads.

## Consequences

There is one durable outcome, and phase-two visibility can be staggered.
A crash after the payment commit can leave the deposit visible while
the reservation waits for recovery. A client can receive 503 or lose the
response while a commit decision remains recoverable. Reusing the original
idempotency key returns the reservation after recovery without creating a
second deposit. Historical bookings continue to replay their original result.

A prepared transaction retains its locks until it finishes. The lab saw
another guest wait on a lock with no owning backend PID. The coordinator
journal on the hotel primary must be reachable to determine the outcome.
This practice uses operator-triggered recovery. Out-of-band recovery does
not enqueue confirmation emails and availability cached before recovery
expires under the existing Redis TTL.

The protocol adds extra database round trips and durable writes.
[Measured commit costs](two-phase-cost.md)

## Rejected

- Two plain commits leave a gap in which the booking is visible after the
  deposit transaction has been lost.
- A single PostgreSQL transaction would provide the simpler solution if the
  two sets of data shared a database. The P12b exercise uses separate servers.
- Real card charges usually go through a payment provider that does not
  participate in PostgreSQL's prepare protocol. The deposit in this
  exercise is a simulated database row.
