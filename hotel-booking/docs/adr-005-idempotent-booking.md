# ADR-005 · Idempotent booking

## Context

A booking can commit even if the client never receives the reply. P10 treated
the next POST as a fresh request and returned `409 Unavailable` to the guest
who already held the room.

## Decision

Clients can send an `Idempotency-Key` with `POST /reservations` and reuse it
on each attempt for that booking. PostgreSQL claims the key, saves the
reservation, and links the key to its reservation ID in one transaction.
A unique key makes concurrent attempts wait for the winning transaction.
An identical retry returns the original `201` and body. Changing any of the
five booking fields while reusing a committed key returns
`422 IdempotencyKeyReused`. Refused bookings leave the key available for a
later attempt. The API sends confirmation and invalidates availability after
a new booking commits.

## Consequences

Each successful keyed booking adds a row and extra queries. Concurrent attempts
with the same key can wait for the winner's transaction. Key rows are retained
indefinitely in this project, so the table grows with successful keyed bookings.
The transaction covers the reservation and its key. Email delivery remains
best effort through the existing notification sender. A process failure
after commit can still interrupt notification or cache invalidation.

## Rejected

- A process-local cache for keys would lose them on restart and cannot
  coordinate separate API instances.
- Storing the key in a separate transaction leaves a crash window between the
  key and the booking.
- Retrying immediately increases load after a shared failure. Clients can
  use exponential backoff with jitter and a deadline.
