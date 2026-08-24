# Last-Mile Delivery Tracker

A delivery management platform where customers and admins create orders with
auto-calculated charges, agents are assigned intelligently, and the customer is
notified at every step of the journey.

Built with **FastAPI + SQLAlchemy 2.0 + SQLite/PostgreSQL**, with a dependency-free
vanilla-JS frontend served by the same process — clone, install, run, done.

```bash
pip install -r requirements.txt
python -m app.seed          # demo zones, rate cards, agents, orders
python run.py               # http://localhost:8000
```

### Live demo

**[https://lastmile-delivery-tracker-dvw3.onrender.com](https://lastmile-delivery-tracker-dvw3.onrender.com)**

Sign in with `admin@lastmile-demo.com` / `Admin@123` — the login screen has
one-click buttons for the admin, customer and delivery-agent accounts.

| | Live | Local |
|---|---|---|
| **App** | [open](https://lastmile-delivery-tracker-dvw3.onrender.com) | http://localhost:8000 |
| **API docs (Swagger)** | [/docs](https://lastmile-delivery-tracker-dvw3.onrender.com/docs) | http://localhost:8000/docs |
| **Health check** | [/api/health](https://lastmile-delivery-tracker-dvw3.onrender.com/api/health) | http://localhost:8000/api/health |
| **Tests** | — | `python -m pytest` — 170 tests |

> Hosted on Render's free tier, which sleeps after 15 minutes idle: the first
> request after a pause takes ~50 seconds to wake. Everything after that is
> immediate.

---

## Table of contents

- [What it does](#what-it-does)
- [Quick start](#quick-start)
- [Demo accounts](#demo-accounts)
- [Architecture](#architecture)
- [The rate calculation engine](#the-rate-calculation-engine)
- [Zone detection](#zone-detection)
- [Auto-assignment](#auto-assignment)
- [Order lifecycle & immutable tracking](#order-lifecycle--immutable-tracking)
- [Failed delivery & reschedule](#failed-delivery--reschedule)
- [Notifications](#notifications)
- [Configuration](#configuration)
- [API reference](#api-reference)
- [Database schema](#database-schema)
- [Testing](#testing)
- [Deployment](#deployment)
- [Project layout](#project-layout)

---

## What it does

**Customers** get a price *before* they commit. Enter two addresses and a package,
and the system detects both zones, picks the right rate card, bills on the higher
of actual and volumetric weight, adds a COD surcharge where it applies, and shows
an itemised breakdown. Confirming books the order at exactly that price, and an
agent is assigned automatically.

**Delivery agents** get a queue. They go on shift, share a location, and walk each
parcel through picked up → in transit → out for delivery → delivered. If an
attempt fails they report why, which releases the parcel and notifies the customer.

**Admins** configure the network — zones, pincode mappings, rate cards, agents,
and the tuning constants the engines read at runtime — then watch the queue and
step in when needed: assign manually, see exactly why the engine ranked agents
the way it did, or override a status (recorded permanently, with a reason).

Everything a parcel does is written to an append-only, hash-chained tracking
trail that can be independently verified.

---

## Quick start

**Requirements:** Python 3.11+. Nothing else — no Node, no database server.

```bash
git clone git@github.com:suryansh4053/lastmile-delivery-tracker.git
cd lastmile-delivery-tracker

python -m venv .venv
source .venv/bin/activate          # Windows: .venv\Scripts\activate

pip install -r requirements.txt
cp .env.example .env               # Windows: copy .env.example .env
```

Open `.env` and set a real `JWT_SECRET`:

```bash
python -c "import secrets; print(secrets.token_urlsafe(48))"
```

Seed the demo data and start the server:

```bash
python -m app.seed --reset
python run.py
```

Visit **http://localhost:8000** and use one of the demo accounts below — the login
screen has one-click buttons for each.

> Running without a `.env` also works; every setting has a development default.
> The only one you must change before deploying is `JWT_SECRET`.

### Using PostgreSQL instead of SQLite

The driver already ships in `requirements.txt`, so only the URL changes:

```bash
# .env
DATABASE_URL=postgresql+psycopg://user:password@localhost:5432/lastmile
```

Hosted providers hand out `postgres://…` or a bare `postgresql://…`; both are
normalised to `postgresql+psycopg://` at startup, so paste whatever they give
you verbatim.

Tables are created on startup; no migration step is required. Or bring up the
whole stack with `docker compose up --build`.

---

## Demo accounts

Created by `python -m app.seed`:

| Role | Email | Password |
|---|---|---|
| Admin | `admin@lastmile-demo.com` | `Admin@123` |
| Customer | `meera@lastmile-demo.com` | `Passw0rd@123` |
| Customer | `arjun@lastmile-demo.com` | `Passw0rd@123` |
| Business customer | `ops@sunrisetraders-demo.com` | `Passw0rd@123` |
| Agent (Bengaluru Central) | `ravi.agent@lastmile-demo.com` | `Passw0rd@123` |
| Agent (South / East / North) | `priya.agent@` · `imran.agent@` · `anjali.agent@` | `Passw0rd@123` |
| Agent (off shift, on purpose) | `suresh.agent@lastmile-demo.com` | `Passw0rd@123` |

The seed also creates **5 Bengaluru zones** with mapped pincodes, **5 rate cards**
(B2B/B2C × intra/inter, plus one zone-pair override), and **5 orders** spread
across the lifecycle — including one that failed and was rescheduled onto a
different agent, so the interesting paths are visible immediately.

---

## Architecture

```
                    ┌──────────────────────────────────────┐
   Browser  ───────▶│  FastAPI (app/main.py)               │
   (vanilla JS SPA) │  ├── routers/   HTTP, auth, RBAC     │
                    │  ├── services/  the domain logic     │
                    │  ├── schemas.py the API contract     │
                    │  └── models.py  the ORM              │
                    └───────────────┬──────────────────────┘
                                    │
                          SQLite  or  PostgreSQL
```

Routers stay thin: they authenticate, validate and translate errors into HTTP
status codes. Every real decision lives in `app/services/`, which has no
knowledge of HTTP and is unit-testable on its own:

| Module | Responsibility |
|---|---|
| `services/pricing.py` | The rate engine. Weights, rate-card resolution, surcharges, totals. |
| `services/zoning.py` | Address → zone, by pincode first and geography second. |
| `services/assignment.py` | Ranks agents and explains every inclusion and rejection. |
| `services/lifecycle.py` | The status state machine and the hash-chained audit trail. |
| `services/notifications.py` | Transactional outbox; console / SMTP / Twilio backends. |
| `services/order_service.py` | Orchestration: quote → create → assign → serialise. |
| `services/settings_store.py` | Runtime-tunable business constants. |

**Three roles**, enforced by dependency injection on every route:
`customer` · `agent` · `admin`.

---

## The rate calculation engine

`app/services/pricing.py`. There is **no pricing literal anywhere in the code** —
every number comes from a `rate_cards` row or a `system_settings` value, so an
admin retunes the platform from the UI without a redeploy.

### The calculation, in order

```
1.  volumetric_weight = (L × B × H) ÷ divisor            [cm → kg]
2.  chargeable_weight = max(actual, volumetric)          → records the basis
3.  billed_weight     = chargeable rounded UP to weight_step_kg
4.  base_charge       = card.base_price                  (covers base_weight_kg)
5.  weight_charge     = (billed − base_weight) × per_kg_price, floored at 0
6.  fuel_surcharge    = (base + weight) × fuel_percent
7.  minimum floor     = top up if the running subtotal < min_charge
8.  cod_surcharge     = COD only: the HIGHER of flat fee and percent-of-subtotal
9.  tax               = (subtotal + cod) × tax_percent
10. total             = subtotal + cod + tax             [half-up to 2 dp]
```

Money is computed with `Decimal` and `ROUND_HALF_UP`, never binary floats.

### Rate card resolution

Cards are filtered by order type (B2B/B2C), scope (INTRA when both zones match,
INTER otherwise), active flag and effective-date window — then the **most
specific** one wins:

| Tier | Match | Use case |
|---|---|---|
| 1 | `origin_zone` **and** `destination_zone` both set | A promotional corridor |
| 2 | one side set, the other `NULL` | "anything leaving this zone" |
| 3 | both `NULL` — the scope default | The standard intra/inter card |

Within a tier, higher `priority` wins, then the most recently created card.
If nothing matches, the order is refused with an actionable message rather than
being priced at zero.

### A worked example (from the seeded data)

A 60×45×40 cm parcel weighing 4 kg, BLR_CENTRAL → BLR_EAST, B2C, cash on delivery:

| Step | Working | Amount |
|---|---|---|
| Volumetric weight | 60 × 45 × 40 ÷ 5000 = **21.6 kg** vs 4 kg actual | — |
| Billed weight | 21.6 rounded up to the 0.5 kg step | **22 kg** |
| Rate card | Tier 1 lane override beats the generic INTER card | *Central → East (promo)* |
| Base charge | includes the first 1 kg | ₹69.00 |
| Additional weight | 21 kg × ₹24/kg | ₹504.00 |
| Fuel surcharge | 6% of ₹573.00 | ₹34.38 |
| COD handling | higher of flat ₹35 and 1.75% (₹10.63) | ₹35.00 |
| Tax | 18% of ₹642.38 | ₹115.63 |
| **Total** | | **₹758.01** |

Every one of those lines is returned by `POST /api/orders/quote` and shown to the
customer before they confirm.

### Prices are snapshotted

When an order is created, the full breakdown is frozen onto the `orders` row
(every component, plus the JSON line items and the id of the card used). Editing
or retiring a rate card tomorrow cannot change what a customer was quoted today —
there is a test for exactly this.

---

## Zone detection

`app/services/zoning.py`. Two steps, in order:

1. **Pincode mapping (authoritative).** Admins map each serviceable pincode to
   exactly one zone. Deterministic and audit-friendly — whatever the customer
   typed for city or coordinates cannot override it. Separators are ignored, so
   `560 001`, `560-001` and `560001` are the same pincode.
2. **Geographic fallback (best effort).** If the pincode is unmapped and the
   request carried coordinates, pick the active zone containing the point
   (haversine distance ≤ `radius_km`). Ties go to the **tightest** zone, because a
   small zone nested inside a big one is the more specific answer. If no zone
   contains the point, the nearest one is accepted while it is within
   `zoning.geo_slack_km` of its boundary; beyond that the address is
   **unserviceable** and the order is refused.

The resolver always returns *why* it chose a zone. That explanation is echoed in
the quote and stored in the order's pricing breakdown, so support can justify a
charge months later. Admins can dry-run it at **Admin → Zones → Zone detection tester**
or `GET /api/admin/zones/lookup`.

---

## Auto-assignment

`app/services/assignment.py`. An agent is eligible only if **all** of these hold:

- their account is active and their shift status is `AVAILABLE`;
- their live load — orders in `ASSIGNED`/`PICKED_UP`/`IN_TRANSIT`/`OUT_FOR_DELIVERY`
  — is below `max_active_orders`. Load is counted from the orders table on every
  run rather than cached in a counter column, so it cannot drift;
- they are reachable: within `assignment.max_radius_km` of the pickup point, or
  (if they have never reported a position) their home zone is the pickup zone.

Eligible agents are then ranked:

1. **home zone owns the pickup zone** (when `assignment.prefer_zone_match` is on) —
   zone ownership beats raw proximity in dense last-mile networks, because the
   agent already works those streets. Toggle it off for pure nearest-first;
2. **distance from the pickup point**, bucketed to 100 m so near-ties fall through;
3. **current load**, fewest first — spreads work across the shift;
4. **least recently assigned** — round-robin, so the same agent is not hammered
   when several are equidistant and idle.

Every candidate is returned with the reason it won or lost, which is what the
admin **Assign** dialog and `GET /api/admin/orders/{n}/assignment-preview` display:

```
Ravi Kumar     AVAILABLE  0.64 km  0/6  Available - 0.6 km from pickup, load 0/6   [Choose]
Imran Shaikh   AVAILABLE  4.79 km  1/5  Available - 4.8 km from pickup, load 1/5   [Choose]
Suresh Babu    OFFLINE    —        0/5  Agent is OFFLINE, not AVAILABLE
```

If nobody is eligible the order is **not** rejected — it stays in the unassigned
pool for a retry or a manual assignment. Booking a delivery must never fail
because the fleet happens to be busy.

---

## Order lifecycle & immutable tracking

The state machine is declared once, in `lifecycle.ALLOWED_TRANSITIONS`, and every
path that changes a status goes through `lifecycle.transition()`:

```
CREATED ──▶ ASSIGNED ──▶ PICKED_UP ──▶ IN_TRANSIT ──▶ OUT_FOR_DELIVERY ──▶ DELIVERED
   │            │             │             │                │
   │            └──▶ CREATED  └─────────────┴────────────────┴──▶ FAILED
   │              (unassign)                                        │
   └──▶ CANCELLED ◀───────────────────────────────────────────  RESCHEDULED ──▶ ASSIGNED
```

`DELIVERED` and `CANCELLED` are terminal. Roles are gated on top of the machine:
agents may set the five field statuses on their own orders, customers may cancel
or reschedule their own, admins may do anything.

### Why the history is trustworthy

Each transition appends one `order_status_history` row, protected three ways:

1. **No route updates or deletes them.** There is no such endpoint.
2. **The ORM refuses.** `before_update` and `before_delete` events raise
   `ImmutableRecordError`, so application code cannot rewrite history by accident.
3. **Rows are hash-chained.** `entry_hash = sha256(row_content ‖ prev_entry_hash)`.
   An edit or deletion made *directly in SQL* — bypassing both guards above —
   breaks the chain and is detectable:

```bash
curl http://localhost:8000/api/tracking/LMD-20260822-CD030E/verify
# {"valid": true, "entries": 8, "detail": "Tracking history is intact and unmodified"}
```

Both tamper paths are covered by tests that mutate the database with raw SQL and
assert the chain reports the exact sequence number where it diverges.

> The hash is computed over a canonicalised UTC timestamp, because SQLite has no
> timezone type and returns a naive datetime. Without that normalisation every
> chain fails verification the moment a row is re-read.

### Admin overrides

An admin can force any status, bypassing the machine, for operational
corrections. The override still appends an entry — flagged `is_override`, naming
the admin, carrying the mandatory reason, and keeping the chain valid. Overriding
must never mean logging less.

---

## Failed delivery & reschedule

1. The agent reports a failure with a reason (`POST /api/agent/me/orders/{n}/fail`).
   The order moves to `FAILED`, a `delivery_attempts` row is written, and the
   agent's capacity is freed.
2. The customer is notified by email and SMS that they can pick a new date.
3. The customer reschedules (`POST /api/orders/{n}/reschedule`). The new date is
   captured on both the order and the failed attempt, and the order moves through
   `RESCHEDULED`, which releases the agent binding.
4. Auto-assignment re-runs, **excluding the agents who already tried** — because
   sending the same person back to the door that just failed is rarely the answer.
   If nobody else is free, the previous agent is re-selected rather than leaving
   the parcel stranded, and the reason says so.
5. `delivery.max_attempts` caps how many times this can repeat.

---

## Notifications

Email is sent on **every** status change; SMS on the ones that matter
(out for delivery, delivered, failed, rescheduled).

Delivery uses a **transactional outbox**. `queue_status_change()` inserts a
`notifications` row inside the same transaction as the status change — if the
order commits the message exists, if it rolls back so does the message. A
background task then flushes queued rows and records `SENT`/`FAILED` with the
provider error. A slow mail relay can never fail a status update, and a restart
never silently loses a message. Admins can inspect the outbox, re-queue failures
and flush on demand.

| Backend | `NOTIFY_EMAIL_BACKEND` / `NOTIFY_SMS_BACKEND` | Setup |
|---|---|---|
| Console (default) | `console` | None — logs and persists to the outbox |
| Email over SMTP | `smtp` | Any free tier: Brevo, Mailtrap, Resend, Gmail app password |
| SMS | `twilio` | Twilio account SID / auth token / from-number |

Email uses the standard library's `smtplib` and Twilio the plain REST API, so
neither adds a dependency.

---

## Configuration

Two layers, deliberately separated.

**Infrastructure** lives in the environment (`.env`) — see
[`.env.example`](.env.example) for every key with comments:

| Variable | Default | Notes |
|---|---|---|
| `DATABASE_URL` | `sqlite:///./lastmile.db` | Any SQLAlchemy URL |
| `JWT_SECRET` | dev placeholder | **Change before deploying** |
| `ACCESS_TOKEN_EXPIRE_MINUTES` | `720` | |
| `CORS_ORIGINS` | `*` | Comma-separated in production |
| `NOTIFY_EMAIL_BACKEND` | `console` | `console` or `smtp` |
| `NOTIFY_SMS_BACKEND` | `console` | `console` or `twilio` |
| `PUBLIC_BASE_URL` | `http://localhost:8000` | Builds tracking links in emails |
| `BCRYPT_ROUNDS` | `12` | |

**Business rules** live in the `system_settings` table and are editable at
**Admin → Settings** — they take effect on the next request, no redeploy:

| Key | Default | Effect |
|---|---|---|
| `pricing.default_volumetric_divisor` | `5000` | Fallback when a card omits one |
| `pricing.currency` | `INR` | |
| `zoning.geo_fallback_enabled` | `true` | Resolve unmapped pincodes by coordinates |
| `zoning.geo_slack_km` | `5` | Tolerance beyond a zone's radius |
| `assignment.max_radius_km` | `25` | Agents further away are never auto-assigned |
| `assignment.prefer_zone_match` | `true` | Zone ownership outranks raw distance |
| `assignment.default_agent_capacity` | `5` | Concurrent orders for a new agent |
| `assignment.avoid_previous_agent_on_reschedule` | `true` | Try someone new after a failure |
| `delivery.max_attempts` | `3` | Failures before reschedules are refused |
| `delivery.min_reschedule_lead_days` | `0` | Earliest selectable new date |
| `notifications.email_enabled` / `sms_enabled` | `true` | Channel switches |

---

## API reference

Full reference with request/response examples: **[docs/API.md](docs/API.md)**.
Live, executable docs: **`/docs`** (Swagger UI) and **`/redoc`**.

Authenticate with `Authorization: Bearer <token>` from `POST /api/auth/login`.

<details>
<summary><strong>All 51 operations across 44 routes</strong></summary>

**Public** — `GET /api/health` · `GET /api/zones` · `GET /api/serviceability` ·
`GET /api/tracking/{n}` · `GET /api/tracking/{n}/verify`

**Auth** — `POST /api/auth/register` · `POST /api/auth/login` ·
`GET|PATCH /api/auth/me` · `POST /api/auth/change-password`

**Orders** — `POST /api/orders/quote` · `POST|GET /api/orders` ·
`GET /api/orders/{n}` · `GET /api/orders/{n}/tracking` ·
`POST /api/orders/{n}/cancel` · `POST /api/orders/{n}/reschedule`

**Agent** — `GET /api/agent/me` · `PATCH /api/agent/me/status` ·
`PATCH /api/agent/me/location` · `GET /api/agent/me/orders` ·
`GET /api/agent/me/orders/{n}` · `POST /api/agent/me/orders/{n}/status` ·
`POST /api/agent/me/orders/{n}/fail`

**Admin — zones** — `GET|POST /api/admin/zones` · `PATCH|DELETE /api/admin/zones/{id}` ·
`POST /api/admin/zones/{id}/pincodes` · `DELETE /api/admin/zones/{id}/pincodes/{p}` ·
`GET /api/admin/zones/lookup`

**Admin — rates** — `GET|POST /api/admin/rate-cards` ·
`PATCH|DELETE /api/admin/rate-cards/{id}` · `POST /api/admin/rate-cards/preview`

**Admin — people** — `GET /api/admin/users` · `PATCH /api/admin/users/{id}` ·
`GET|POST /api/admin/agents` · `PATCH /api/admin/agents/{id}`

**Admin — operations** — `GET /api/admin/orders/{n}/assignment-preview` ·
`POST /api/admin/orders/{n}/assign` · `POST /api/admin/orders/{n}/unassign` ·
`POST /api/admin/orders/{n}/status` · `GET /api/admin/stats`

**Admin — platform** — `GET /api/admin/notifications` ·
`POST /api/admin/notifications/flush` · `POST /api/admin/notifications/retry` ·
`GET /api/admin/settings` · `PUT /api/admin/settings/{key}`

</details>

### A 60-second tour with curl

```bash
BASE=http://localhost:8000

TOKEN=$(curl -s $BASE/api/auth/login -H 'Content-Type: application/json' \
  -d '{"email":"meera@lastmile-demo.com","password":"Passw0rd@123"}' \
  | python -c "import sys,json; print(json.load(sys.stdin)['access_token'])")

curl -s $BASE/api/orders/quote -H "Authorization: Bearer $TOKEN" \
  -H 'Content-Type: application/json' -d '{
    "pickup": {"contact_name":"Meera","contact_phone":"+919900000001",
               "address_line":"12 Church Street","city":"Bengaluru","pincode":"560001"},
    "drop":   {"contact_name":"Nikhil","contact_phone":"+919900000012",
               "address_line":"220 Whitefield Main Rd","city":"Bengaluru","pincode":"560066"},
    "package":{"length_cm":60,"breadth_cm":45,"height_cm":40,"actual_weight_kg":4},
    "order_type":"B2C","payment_type":"COD"}'
```

---

## Database schema

Full column-by-column reference: **[docs/SCHEMA.md](docs/SCHEMA.md)**.

```
users ─────┬── delivery_agents ──┐            zones ──── zone_pincodes
           │        (1:1)        │              │  (1:N)
           │                     │              │
           └── orders ───────────┘              ├── rate_cards (origin / destination)
                 │  (agent)                     └── orders (pickup_zone / drop_zone)
                 │
                 ├── order_status_history   append-only, hash-chained
                 ├── delivery_attempts      one row per physical attempt
                 └── notifications          the outbox

system_settings   runtime business constants (key → JSON)
```

Ten tables. Points worth calling out:

- **`orders` carries a full pricing snapshot** — every charge component plus the
  JSON breakdown and the rate card id, so historical orders are immune to later
  rate changes.
- **`order_status_history`** has `sequence`, `prev_hash` and `entry_hash`, with a
  uniqueness constraint on `(order_id, sequence)`.
- **`zone_pincodes.pincode` is globally unique** — a pincode can belong to exactly
  one zone, which is what makes detection deterministic.
- Zones and rate cards referenced by orders are **deactivated, never deleted**, so
  historical orders keep their context.

---

## Testing

```bash
pip install -r requirements-dev.txt
python -m pytest              # 170 tests
python -m pytest -v tests/test_pricing.py
```

| File | Covers |
|---|---|
| `tests/test_pricing.py` | Volumetric vs actual, step rounding, all four surcharges, the three resolution tiers, effective-date windows, component sums |
| `tests/test_zoning.py` | Pincode precedence, nested-zone tie-breaks, slack boundaries, runtime toggles, unserviceable addresses |
| `tests/test_assignment.py` | Nearest-first, capacity, shift status, radius, zone fallback, load balancing, reschedule exclusions |
| `tests/test_lifecycle.py` | Every legal and illegal transition, role gates, overrides, ORM immutability, **SQL-level tamper detection** |
| `tests/test_api.py` | End-to-end journeys, RBAC boundaries, quote-equals-booked-price, the full failure → reschedule → reassign path |

Tests run against a throwaway SQLite file in a temp directory; the schema is
rebuilt per test, so they are order-independent.

---

## Deployment

The app is a single process serving both the API and the frontend, so anything
that can run Python can host it.

**Render** — push, then *New → Blueprint* pointed at the repo. `render.yaml`
provisions the web service and a free Postgres, generates a `JWT_SECRET`, and
seeds the database on boot (the free tier has no shell, and the seeder is
idempotent, so it runs as part of `startCommand`). Once the URL is assigned, set
`PUBLIC_BASE_URL` to it so tracking links inside notification emails resolve.

> Free instances sleep after ~15 minutes idle; the first request afterwards takes
> roughly 50 seconds to wake. That is the free tier, not the app.

**Railway / Fly / Heroku** — the `Procfile` is enough. `run.py` honours `$PORT`.

**Vercel** — `vercel.json` rewrites every path to `api/index.py`, which exposes
the FastAPI app as an ASGI function. Two serverless constraints apply and are
handled in code:

* **No writable disk**, so SQLite is impossible. Provision a free Postgres
  (Neon, Supabase, or Vercel's own) and set `DATABASE_URL` to
  `postgresql+psycopg://…`. Startup refuses to boot on SQLite with a clear
  message rather than failing later on the first write.
* **The process freezes once a response is sent**, so notification delivery
  runs inline instead of in a `BackgroundTask` — detected automatically via the
  `VERCEL` environment variable.

Seed the database once from your machine, pointed at the hosted Postgres:

```bash
DATABASE_URL="postgresql+psycopg://…" python -m app.seed
```

Note that free serverless plans cold-start on every idle period, so the first
request after a pause is slow. For a long-lived demo URL, Render is the better
fit — it runs the app as an ordinary process.

**Docker**

```bash
docker build -t lastmile .
docker run -p 8000:8000 -e JWT_SECRET=$(openssl rand -hex 32) lastmile
# or the full stack with Postgres:
docker compose up --build
```

**Before going live:** set a real `JWT_SECRET`, set `ENVIRONMENT=production`,
narrow `CORS_ORIGINS` to your domain, use PostgreSQL rather than SQLite, and
point `NOTIFY_EMAIL_BACKEND=smtp` at a real relay.

---

## Project layout

```
lastmile-delivery-tracker/
├── app/
│   ├── main.py              FastAPI app, CORS, error handlers, static mount
│   ├── config.py            Environment settings (infrastructure only)
│   ├── database.py          Engine, session factory, declarative base
│   ├── models.py            10 ORM models + the immutability guards
│   ├── schemas.py           Pydantic request/response contracts
│   ├── security.py          bcrypt, JWT, role dependencies
│   ├── enums.py             Domain enumerations
│   ├── seed.py              Demo dataset
│   ├── routers/             auth · orders · agent · admin · tracking · public
│   ├── services/            pricing · zoning · assignment · lifecycle ·
│   │                        notifications · order_service · settings_store · geo
│   └── static/              Vanilla-JS SPA (no build step)
│       ├── index.html
│       ├── css/styles.css
│       └── js/              api.js · ui.js · app.js · views/
├── tests/                   170 tests
├── docs/                    API.md · SCHEMA.md
├── DESIGN.md                System design write-up
├── run.py                   Entry point (honours $PORT)
├── Dockerfile · docker-compose.yml · render.yaml · Procfile
└── .github/workflows/ci.yml
```

### Why a vanilla-JS frontend?

No build step means the repo runs with one command and one language toolchain.
The SPA is ~1,900 lines of plain ES modules: a hash router, a fetch wrapper that
centralises auth and error unwrapping, and a small `el()` DOM builder that
composes real nodes — so user-supplied text is never parsed as markup.

---

## License

MIT — see [LICENSE](LICENSE).
