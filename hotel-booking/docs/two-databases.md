# P12b · A booking across two databases

## Observed in the Docker lab

| Experiment | Booking visible | Deposit visible | Evidence |
| --- | ---: | ---: | --- |
| Plain commits with the payment client killed before its commit | 1 | 0 | The hotel commit survived and the open payment transaction rolled back. |
| Both sides prepared with the original clients killed | 0 | 0 | Both databases still listed the transaction in `pg_prepared_xacts`. |
| Hand-applied the recorded commit to both prepared transactions | 1 | 1 | A two-night stay had one EUR 240 deposit. |

The running API was also killed with `SIGKILL` after writing its commit decision
for Maya's `R101` and before sending either phase-two command. Both rows
were still invisible. Omar then tried an overlapping stay. The overlap
constraint waited on a `transactionid` lock held by the prepared hotel
transaction. The lock was granted with `pid IS NULL`. Omar was still waiting
after 1.47 seconds when the operator began recovery.

Applying the decision on payments first made the deposit visible. Applying
it on the hotel primary made Maya's booking visible and Omar's waiting
POST returned 409. Maya retried with the original key and received 201
with `R101`. The payments database still contained one EUR 240 deposit.

## Reproduce the two SQL experiments

Use a disposable Compose project. Open a psql session on each participant.

```sh
docker compose exec db psql -U hotel -d hotel
docker compose exec payments psql -U hotel -d payments
```

For the plain case, run the booking on the hotel primary.

```sql
BEGIN;
INSERT INTO reservations
    (id, guest_name, guest_email, room_number, check_in, check_out, status)
VALUES ('P12bPlain', 'Maya', 'maya@example.com', 'R7',
        '2097-01-01', '2097-01-03', 'Confirmed');
COMMIT;
```

On payments, insert the deposit and disconnect before committing.

```sql
BEGIN;
INSERT INTO deposits (reservation_id, amount, currency)
VALUES ('P12bPlain', 240, 'EUR');
\q
```

A new session sees the booking and no deposit. For the prepared case,
repeat with reservation ID `P12bPrepared`, dates `2097-01-03` to
`2097-01-05`, and `PREPARE TRANSACTION 'p12b_hand_example';` at the end
of each transaction. On the hotel primary, outside those transactions,
record the decision after both prepares succeed.

```sql
INSERT INTO decisions (gid, decision, reservation_id)
VALUES ('p12b_hand_example', 'commit', 'P12bPrepared');
```

Disconnect the original sessions. From fresh sessions, check
`pg_prepared_xacts` on both sides and recover from the journal below.

## Inspect and recover an interrupted booking

For an application crash exercise on a disposable stack, pass an
`after_decision` test callback to `TwoPhaseBooking` that pauses after
reporting its GID. Kill that API process and send an overlapping booking
to a separate normal API process. The callback is supplied by the lab only.

Query the journal on the hotel primary. Run the prepared-transaction query
on both databases.

```sql
SELECT gid, reservation_id, decision, started_at
FROM decisions
WHERE resolved_at IS NULL
ORDER BY started_at;

SELECT gid, prepared, transaction, owner, database
FROM pg_prepared_xacts;
```

On the hotel primary, inspect the blocking lock and the waiting request.

```sql
SELECT p.gid, l.locktype, l.mode, l.granted, l.pid
FROM pg_prepared_xacts p
JOIN pg_locks l ON l.transactionid = p.transaction
WHERE l.pid IS NULL AND l.locktype = 'transactionid';

SELECT pid, wait_event_type, wait_event, query
FROM pg_stat_activity
WHERE wait_event_type = 'Lock';
```

For a recorded `commit`, run `COMMIT PREPARED '<gid>';` first on
payments and then on the hotel primary as separate autocommit statements.
For a recorded `rollback`, use `ROLLBACK PREPARED '<gid>';` on the
participants that still show the GID. Perform manual SQL recovery after
the original coordinator has stopped. Use the recorded decision even if
only one database still lists a prepared transaction.

The recovery command reads the decision, serializes against any active
coordinator, applies what remains, and sets `resolved_at`. It can also
record completion after a manual SQL recovery.

```sh
docker compose exec app python -m hotel_booking.two_phase <gid>
```
