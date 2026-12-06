# P12b · Commit cost

Measured on the local Docker lab with two PostgreSQL 18.6 primaries. The
hotel standby was streaming asynchronously. Both protocols used the same
overlap check, reservation insert, deposit insert and one-night stays.
The benchmark excluded HTTP and included the database connections and
complete booking operation. It alternated execution order, ran five
warm-up pairs and measured 30 bookings per protocol.

| Protocol | Median | p95 |
| --- | ---: | ---: |
| Two plain commits | 28.32 ms | 35.21 ms |
| Two-phase commit with a durable decision | 43.54 ms | 56.22 ms |

The measured median overhead was **15.22 ms**, or about **54%**. These
are local timings. Prepared transactions, journal writes and the separate
journal connection add work to the two-phase path. A coordinator outage
can dominate this cost because a prepared transaction can retain locks
until recovery.

Repeat on disposable P12b databases. Set `P12B_TEST_HOTEL_URL` and
`P12B_TEST_PAYMENTS_URL`, then choose an unused start date.

```sh
python -m tools.measure_two_phase 2098-01-01 --pairs 30
```

The benchmark writes bookings and simulated deposits into the lab databases.
The plain-commit baseline deliberately has the crash gap documented in the
[two-database experiment](two-databases.md).
