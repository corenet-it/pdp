# Hotel booking · P03–P12

P03–P12 materiallari asosida yig‘ilgan yakuniy Python loyihasi.
Barcha joriy kod va hujjatlar shu papkada. Ishga tushirish uchun boshqa dars
papkalariga murojaat qilinmaydi. Python 3.11 yoki yangiroq versiya kerak.

## Ishga tushirish

Terminalni `hotel-booking/` papkasida oching. `.env.example` faylidan `.env`
yarating, so‘ng `docker compose up --build` bajaring. Compose PostgreSQL va API
servislarini ishga tushiradi. FastAPI hujjatlari `http://localhost:5080/docs` da.
Holatini ko‘rish uchun `docker compose ps`, loglar uchun `docker compose logs -f app`.

Compose PostgreSQL bilan birga Redis cache’ni ham ishga tushiradi;
`docker compose exec cache redis-cli ping` natijasi `PONG` bo‘lishi kerak.

P08 qidiruv o‘lchovi:

```sh
python tools/measure.py
curl http://localhost:5080/stats
```

Cache’siz bazaviy o‘lchov uchun
`CACHE_ENABLED=false docker compose up -d --force-recreate app` buyrug‘idan
foydalaning. To‘liq tartib va natija jadvali `docs/cache-experiment.md` da.

P06 konsol namoyishlari:

```sh
python -m unittest -v
python main.py
python main.py --race
```

P09 HTTP race tekshiruvi uchun API’ni ataylab kengaytirilgan check/save oralig‘i
bilan ishga tushiring, so‘ng boshqa terminaldan race tool’ni bajaring:

```sh
HOTEL_SLOW_STEP=1 python main.py
python tools/race_http.py
```

P08’dan qolgan Docker volume `db/init.sql`ni qayta bajarmaydi. Uni P09 schema’ga
bir marta ko‘tarish uchun:

```sh
docker compose exec -T db psql -v ON_ERROR_STOP=1 -U hotel -d hotel < db/p09-migration.sql
```

Migration mavjud overlapping `Confirmed` qatorlar bo‘lsa ataylab to‘xtaydi;
constraint qo‘shilishidan oldin haqiqiy bronlardan qaysi birini bekor qilish
bo‘yicha biznes qarori kerak.

Ikkinchi app instance ham o‘sha PostgreSQL’ga ulangan bo‘lsa,
`HOTEL_PORT=5081 python main.py` va `python tools/race_http.py http://localhost:5081`
constraint process chegarasidan tashqarida ham ishlashini ko‘rsatadi.

P06 domen testlari Python standart kutubxonasidan foydalanadi. API va PostgreSQL
uchun bog‘liqliklar `requirements.txt`-da keltirilgan.
Modullar chegaralarini tekshiruvchi vositani bir marta o‘rnating:

```sh
python -m venv .venv
source .venv/bin/activate
python -m pip install -r requirements-dev.txt
lint-imports --no-cache
```

Windows PowerShell uchun faollashtirish: `.venv\Scripts\Activate.ps1`.

## Papka tarkibi

```text
hotel-booking/
├── docs/
│   ├── requirements.md
│   ├── design-notes.md
│   ├── quality-scenarios.md
│   ├── contexts.md
│   ├── adr-001-modular-monolith.md
│   └── diagrams.drawio
├── hotel_booking/
│   ├── __init__.py
│   ├── rooms/           # Room, RoomCatalog; internal.py
│   ├── reservations/    # BookingService, domain, store contract; internal.py
│   ├── payments/        # PaymentService, PaymentStatus; internal.py
│   └── notifications/   # Confirmation, NotificationSender; internal.py
├── main.py
├── test_booking_service.py
├── pyproject.toml
└── requirements-dev.txt
```

`main.py` obyektlarni yig‘adi. Moduldan tashqaridagi ilova kodi faqat shu faylda
`internal.py` klasslarini tanlaydi; testlar ham ulardan foydalanishi mumkin.
Payments alohida shartnoma va simulyatsiyaga ega, lekin bron qilish oqimiga hali
ulanmagan. Demo haqiqiy to‘lov olmaydi, email yoki SMS jo‘natmaydi.

## P05 · Bajarilgan vazifalar

| Qadam | Natija |
|---|---|
| 1. Stakeholder va S1–S6 | [O‘lchanadigan sifat ssenariylari](docs/quality-scenarios.md) |
| 2. Mehmonxona atamalari | [Words](docs/contexts.md#words) |
| 3. To‘rtta kontekst | [Four contexts](docs/contexts.md#four-contexts) |
| 4. Bir so‘zning turli ma’nolari | [Same word, different meaning](docs/contexts.md#same-word-different-meaning) |
| 5. Sakkizta qoida egasi | [Rule owners](docs/contexts.md#rule-owners) |
| 6. Kontekst xaritasi | `docs/diagrams.drawio` → **Context map** |
| 7. Chegaradan o‘tuvchi ma’lumotlar | [Between contexts](docs/contexts.md#between-contexts) |
| 8. Tekshirish va topshirish | Ushbu papka va quyidagi P06 natijalari |

## P06 · Bajarilgan vazifalar

| Qadam | Natija |
|---|---|
| 1. Boshlang‘ich holat | P04: 8 ta test, 9 qator demo, ikki bronli race tekshirildi |
| 2. Modul papkalari | Rooms, Reservations, Payments, Notifications |
| 3. Rooms va Notifications | RoomCatalog va mustaqil Confirmation xabari |
| 4. Reservations va Payments | BookingService, store, PaymentService va SimulatedPaymentService |
| 5. Wiring | `main.py` katalog, store va senderni tanlaydi |
| 6. Arxitektura tekshiruvlari | `pyproject.toml`: 3 ta kontrakt |
| 7. Ataylab buzib ko‘rish | Taqiqlangan import tekshiruvni yiqitdi; import olib tashlandi |
| 8. Yakuniy tekshiruv va qaror | 8 ta test; o‘sha demo va race; ADR-001; **Modules** diagrammasi |

Tekshiruv dalillari va 7-qadamni takrorlash tartibi:
[P06 design notes](docs/design-notes.md#p06-design-notes).

## P08 · Bajarilgan vazifalar

| Qadam | Natija |
|---|---|
| 1. O‘lchash | `GET /stats`, `tools/measure.py`, average/p95 va query deltalari |
| 2. Redis | Compose ichida healthcheck’li `cache` servisi |
| 3. Cache-aside | 30 soniya TTL va versiyalangan availability kaliti |
| 4. Invalidation | Muvaffaqiyatli POST/DELETE versiyani oshiradi; 2 ta API testi |
| 5. Tahlil | Stale holat, hot key va keyingi bottleneck hujjatlashtirildi |
| 6. Qaror | [ADR-002](docs/adr-002-cache-availability.md) |

Benchmark tartibi va natija jadvali:
[P08 cache experiment](docs/cache-experiment.md). Joriy lokal o‘lchovda p95
14.26 ms dan 4.35 ms ga, database query soni 2,000 dan 2 taga tushdi.

## P09 · Bajarilgan vazifalar

| Qadam | Natija |
|---|---|
| 1. Race’ni ko‘rsatish | `tools/race_http.py`, `HOTEL_SLOW_STEP`, sequence ID |
| 2. Interleaving | [Statement-by-statement trace](docs/interleaving.md) |
| 3. Bir process lock | In-memory store check+save’ni bitta lock ichida bajaradi |
| 4. Ikkinchi instance | DB constraint processlar orasida ham qoidani saqlaydi |
| 5–6. Lock va version | Xarajatlar interleaving hujjatida solishtirildi |
| 7. Exclusion constraint | `btree_gist`, `reservations_no_overlap`, 409 mapping |
| 8. Qaror | [ADR-003](docs/adr-003-booking-concurrency.md) |

Yakuniy tekshiruv: 16 ta Python testi va 3 ta import kontrakti — jami 19 ta
yashil tekshiruv.

## P11 · Safe booking retries

Send one `Idempotency-Key` per new booking and reuse it with the same five
booking fields on retries. A successful retry returns the original `201`
and reservation ID. Reusing a committed key for different booking fields
returns `422`. See [ADR-005](docs/adr-005-idempotent-booking.md).

For an existing PostgreSQL volume that already has the P09 schema, apply
the P11 migration after starting Compose. Fresh databases get the table
through `db/init.sql`.

```sh
docker compose exec -T db psql -v ON_ERROR_STOP=1 -U hotel -d hotel < db/p11-migration.sql
```

Run the tests with `python -m pytest`. Set `P11_TEST_DATABASE_URL` to a
disposable PostgreSQL database with permission to create schemas and
`btree_gist` to include the concurrency and rollback tests.

## P12 · Read replica

Start or upgrade a P11 stack with `docker compose up -d --build --wait`.
The primary stays on port 5432. The PostgreSQL 18 standby is exposed on
port 5433 and takes its first backup from the existing primary. The
bootstrap creates the replication slot automatically for an existing
volume. Keep the volume when upgrading, and apply the P11 migration above
first if the database still has a pre-P11 schema.

```sh
docker compose exec db psql -U hotel -d hotel \
  -c "SELECT application_name, state, sync_state FROM pg_stat_replication;"
docker compose exec replica psql -U hotel -d hotel -c "SELECT pg_is_in_recovery();"
```

`GET /reservations/{reservation_id}` returns booking details. Database-backed
GET responses report their source in `Hotel-Read-From`. A successful
booking or cancellation sets the `hotel-wrote-at` cookie so the same client
reads the primary for five seconds by default. Adjust the window with
`HOTEL_READ_YOUR_WRITES_SECONDS`. Local API processes use the database URL
with `HOTEL_REPLICA_PORT` substituted, or the full `REPLICA_DATABASE_URL`
when supplied.

[API contract](docs/openapi.yaml) · [Lag and outage experiments](docs/replica-lag.md)
· [ADR-006](docs/adr-006-read-replica.md)

## P12b · Bookings and deposits

The API records a simulated EUR 120 deposit per night in a separate
PostgreSQL database. The payments database listens on port 5434 by default.
A standalone API uses `PAYMENTS_DATABASE_URL` to reach it.

For an existing P12 volume, apply the journal migration before rebuilding
the API. A fresh primary runs it during initialization.

```sh
docker compose up -d --wait db
docker compose exec -T db psql -v ON_ERROR_STOP=1 -U hotel -d hotel < db/p12b-migration.sql
docker compose up -d --build --wait
```

Run P12b integration tests by pointing `P12B_TEST_HOTEL_URL` and
`P12B_TEST_PAYMENTS_URL` at two disposable PostgreSQL instances with
prepared transactions enabled, then running `python -m pytest`.

[Crash and recovery lab](docs/two-databases.md) · [Commit cost](docs/two-phase-cost.md)
· [ADR-007](docs/adr-007-two-phase-commit.md)

## Kutilgan demo

```text
Free rooms 12-14 Nov: R7, R8
Maya books R7 12-14 Nov: Accepted R101
Omar books R7 13-15 Nov: Unavailable
Nora books R7 14-16 Nov: Accepted R102
Omar books R8 15-15 Nov: InvalidDates
Free rooms 12-14 Nov: R8
Maya cancels R101: True
Free rooms 12-14 Nov: R7, R8
Confirmation emails sent: 2
```

P09’dan keyin `--race` R7 uchun bitta `Confirmed` bronni ko‘rsatadi: bir so‘rov
`Accepted`, ikkinchisi `Unavailable`. PostgreSQL’dagi exclusion constraint yangi
endpoint yoki ikkinchi app instance qoidani chetlab o‘ta olmasligini ta’minlaydi.

## Manbalar qanday birlashtirildi

| Manba | Yakuniy loyihadagi o‘rni |
|---|---|
| `p03/hotel-booking/docs/` | R1–R5, dastlabki design notes va **Use cases** sahifasi saqlandi |
| `p04/` | 8 ta test va demo/race xulqi boshlang‘ich mezon sifatida olindi |
| `p04/docs/` | P05 kontekst va sifat hujjatlari to‘ldirildi, **Context map** qo‘shildi |
| `p06/` | To‘rtta modul kodi, 8 ta moslashtirilgan test va ADR asos qilib olindi |

P03 faylida R6 yo‘q edi; u P04 kodi va testlarida mavjud confirmation qoidasidan
tiklandi. P03 design notes matni boshida saqlandi, keyin P04/P06 bo‘limlari
qo‘shildi. Eski `Step2` testlari P03 dagi `EmailSender` va konkret
`ReservationStore` nomlarini ishlatadi; yakuniy test to‘plami ularning o‘rnini
bosgan P04/P06 dagi 8 ta testdan iborat.

## P10 · Tasdiqlash xatlari navbati

`docker compose up -d --build` buyrug‘i API, PostgreSQL va Redis’ni ishga tushiradi.
API manzili `http://localhost:5080`. Bitta ishchi tasdiqlash xatlarini yuboradi,
navbatda sakkizta xat kutishi mumkin. Har bir xat uchun bir soniya kechikish
simulyatsiya qilinadi.

`python tools/burst.py 2098-01-01` R7 uchun ketma-ket 30 ta bir kechalik bron
yaratadi va javob vaqtining medianasini hamda navbat statistikasini chiqaradi.
Har safar bo‘sh sanalar oralig‘ini tanlang. [Tajriba natijalari](docs/queue-trace.md)
va [ADR-004](docs/adr-004-notification-concurrency.md).
