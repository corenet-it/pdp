# ADR-006 · Route eligible reads to a replica

## Status

Accepted for P12.

## Context

Cache misses and reservation writes shared one PostgreSQL server. A standby
can handle searches and the new reservation detail endpoint. Its answers can
lag the primary. On the local PostgreSQL 18.6 stack three 200,000-row bursts
took 76.6–142.8 ms to replay, compared with zero outstanding WAL while idle.
Pausing replay reproduced a 404 for a committed reservation.
[Measurement and outage results](replica-lag.md)

## Decision

- Send every write and its checks to the primary. Keep the existing
  PostgreSQL overlap constraint and idempotency transaction.
- Serve `GET /rooms` from Redis on a hit. On a miss, use the same database
  routing as `GET /reservations/{reservation_id}`.
- Default to the streaming replica for both database-backed reads. A
  successful booking, replayed booking response, or cancellation sets
  `hotel-wrote-at`. The same browser uses the primary for five seconds
  by default. That window is about 35 times the largest measured catch-up
  time in this lab.
- Retry the read on the primary when a replica connection or operation fails
  with an operational error. Report the database that answered in
  `Hotel-Read-From`. Redis hits omit that header.
- Keep replication asynchronous so that a stalled standby leaves the primary
  free to confirm bookings.

## Consequences

The reservation page bypasses Redis. The same browser sees its committed
booking or cancellation on the primary during the cookie window. A second
device reads the replica. If replay stays behind beyond five seconds, the
original browser can also see an older result once the window expires.

A replica read immediately after cache invalidation can refill Redis with
out-of-date availability. The 30-second TTL can make that answer visible to
every searching client, including the browser that made the booking. The
primary still returns 409 on an overlapping booking.

A connection attempt to the replica is bounded by its connection timeout.
A server that accepts a connection and then stops answering can still keep
a read waiting. A prolonged outage transfers read load back to the primary.
If the primary is lost, acknowledged writes that the replica has yet to
receive can be lost with it. There is no automatic promotion in this setup.

## Rejected

- Serve every read on the primary. This preserves immediate visibility and
  leaves the original read load on the write server.
- Require `synchronous_commit = remote_apply`. It made the booking visible
  on the replica before the API answered. When the replica stopped, a commit
  waited behind `SyncRep` and outlasted the client's 10-second deadline.
- Route using each client's last committed WAL position. This can provide
  a more precise guarantee. It requires capturing and carrying the write
  position and comparing it with replica replay progress on reads.
