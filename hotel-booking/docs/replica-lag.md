# P12 replica lag

Measured on PostgreSQL 18.6 in Docker on one machine. The standby reported
`streaming | async` on the primary and `pg_is_in_recovery() = true` on the
replica. A direct insert on the replica failed with SQLSTATE `25006`.

| Run | When measured | `replay_lag` (ms) | `bytes_behind` |
| --- | --- | ---: | ---: |
| — | Quiet | NULL | 0 |
| 1 | Immediately after 200,000 inserts | 43.222 | 26,695,712 |
| 1 | One second later | 75.332 | 0 |
| 2 | Immediately after 200,000 inserts | 61.168 | 21,340,656 |
| 2 | One second later | 0.802 | 0 |
| 3 | Immediately after 200,000 inserts | 67.565 | 22,181,848 |
| 3 | One second later | 143.069 | 0 |

The replica reached the sampled post-commit WAL position in **76.6 ms,
112.0 ms, and 142.8 ms**. A read on the replica then returned all 200,000 rows
in each run. Immediately after a burst, use `bytes_behind` to measure the
outstanding work. `replay_lag` describes a WAL position the replica has
already reported. On an idle, fully caught-up standby it can be NULL.

## Repeat the lag measurement

Run this SQL in `docker compose exec db psql -U hotel -d hotel` on a lab
database. Repeat the burst three times.

```sql
SELECT replay_lag, pg_wal_lsn_diff(pg_current_wal_lsn(), replay_lsn) AS bytes_behind
FROM pg_stat_replication;
CREATE TABLE p12_lag_test (id int, note text);
INSERT INTO p12_lag_test
SELECT g, repeat('x', 100) FROM generate_series(1, 200000) g;
SELECT replay_lag, pg_wal_lsn_diff(pg_current_wal_lsn(), replay_lsn) AS bytes_behind
FROM pg_stat_replication;
SELECT pg_sleep(1);
SELECT replay_lag, pg_wal_lsn_diff(pg_current_wal_lsn(), replay_lsn) AS bytes_behind
FROM pg_stat_replication;
DROP TABLE p12_lag_test;
```

For catch-up timing, start the timer when the insert commits and capture
`pg_current_wal_lsn()` on the primary. Poll `pg_last_wal_replay_lsn()` on the
replica until it reaches that position, then check the replica row count.

## Paused replay

With replay paused, a booking returned 201. The detail request with its
cookie returned `200 primary`. A request without the cookie and a
request after expiry both returned `404 replica`. After replay resumed,
the same reservation returned `200 replica`.

To repeat, call `SELECT pg_wal_replay_pause();` in psql on the replica
and wait for `pg_get_wal_replay_pause_state()` to report `paused`.
POST an unused stay, saving the cookie with `curl -c /tmp/hotel-cookies.txt`.
GET the returned reservation ID once with `-b /tmp/hotel-cookies.txt`,
once with no cookie, and again after five seconds. Finish with
`SELECT pg_wal_replay_resume();` on the replica.

## Standby outage

- **Asynchronous.** With the replica stopped, GET returned `200 primary`
  and POST returned 201 in 25 ms.
- **Synchronous with remote apply.** With the replica running, POST
  returned 201 in 24 ms and an immediate cookie-free GET returned
  `200 replica`. With the replica stopped, POST exceeded the client's
  10-second timeout while the primary reported a `SyncRep` wait. The
  new booking was invisible to a separate session during the wait. It
  became visible after the replica restarted.

To reproduce on a disposable database, stop and start the standby with
`docker compose stop replica` and `docker compose start replica`. Switch
to synchronous remote apply with these commands in psql on the primary.
`pg_stat_replication.sync_state` should report `sync` before the test.

```sql
ALTER SYSTEM SET synchronous_standby_names = '*';
ALTER SYSTEM SET synchronous_commit = 'remote_apply';
SELECT pg_reload_conf();
```

Use an unused stay for each request. Send the cookie-free GET after a
successful POST with the replica up. After stopping the replica, send
another POST with `curl --max-time 10` and inspect
`pg_stat_activity` for `wait_event = 'SyncRep'`. Restart the replica,
check that the booking appears, and restore asynchronous replication.

```sql
ALTER SYSTEM RESET synchronous_standby_names;
ALTER SYSTEM RESET synchronous_commit;
SELECT pg_reload_conf();
SELECT state, sync_state FROM pg_stat_replication;
```

The verification stack finished with the replica streaming asynchronously.
