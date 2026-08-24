# System Design Write-up

*Rate calculation, zone detection, auto-assignment and failed-delivery handling.*

## Shape of the system

Three roles (customer, agent, admin) sit on one FastAPI process that also serves
the frontend. Routers are thin — authenticate, validate, map exceptions to status
codes; every real decision lives in `app/services/`, which knows nothing about
HTTP and is unit-tested directly.

One constraint drove most decisions: **operations must be able to explain any
number the system produced, months later.** Hence snapshotted prices, reasoning
returned alongside every automated choice, and a tamper-evident audit trail.

## Rate calculation engine

No pricing literal exists in the code. Every input comes from a `rate_cards` row
or a `system_settings` value, so admins retune without a redeploy.

The order of operations is fixed: volumetric weight (`L×B×H ÷ divisor`),
chargeable weight as `max(actual, volumetric)` rounded *up* to the card's step;
then base price (covering an included weight), per-kg charge on the excess, fuel
surcharge, a minimum-charge floor, COD surcharge, tax. COD is the **higher** of a
flat fee and a percentage — the same "whichever is greater" shape as the weight
rule. It lives on the rate card, already scoped to B2B or B2C, so "COD surcharge
per order type" needs no separate table. Money uses `Decimal` with
`ROUND_HALF_UP`; floats are for distances only.

Card resolution walks three tiers, most specific first: exact zone-pair lane,
partial lane, then the generic INTRA/INTER card for the order type, with
`priority` breaking ties. A promotional corridor can coexist with standard
pricing without special-casing the engine.

The decision I'd defend hardest: **prices are snapshotted onto the order** —
every component, the line items, and the card id, frozen at booking. Cards are
versioned by deactivation, never deleted. A quote is a commitment; recomputing it
from mutable configuration would make "why was I charged this?" unanswerable.

## Zone detection

Pincode mapping is authoritative, geography is the fallback. Each serviceable
pincode maps to exactly one zone (unique constraint), making the common path
deterministic — coordinates a customer typed cannot override an operational
mapping.

For an unmapped pincode the resolver falls back to the active zone whose centre
is within `radius_km` by haversine distance. Where zones nest, the **tightest**
wins: a small zone inside a metro-wide one is the more specific answer. If none
contains the point, the nearest is accepted while within `zoning.geo_slack_km` of
its boundary; past that the address is unserviceable and the order is refused,
naming the nearest zone and the overshoot — better than silently pricing a
delivery nobody can make. The resolver returns *why*, and that is stored in the
order's breakdown.

## Auto-assignment

Availability is three facts, all required: shift status is `AVAILABLE`, live load
is under capacity, and the agent is reachable. Load is counted from the orders
table on every run, not cached in a counter column — a counter drifts the first
time a transaction rolls back, silently starving a real agent of work.

Reachability is a live location within `assignment.max_radius_km`, or a home-zone
match for agents who have never reported a position. Ranking: zone ownership
first (configurable), then distance bucketed to 100 m, then current load, then
least-recently-assigned. Bucketing matters — without it a 40-metre difference
decides the assignment and load balancing never engages. Zone ownership
outranking proximity is a judgement call for dense networks, where an agent
already working those streets beats a marginally closer stranger;
`prefer_zone_match` disables it.

Every candidate is returned with the reason it won or lost, which the admin
console renders directly. Dispatchers override automated systems constantly; one
that cannot explain itself gets ignored.

When nobody is eligible the order is still created and waits in the unassigned
pool. Booking must never fail because the fleet is momentarily busy.

## Failed delivery and the audit trail

A failure moves the order to `FAILED`, writes a `delivery_attempts` row, frees
capacity, and notifies the customer to pick a date. Rescheduling captures the
date, releases the agent via `RESCHEDULED`, and re-runs assignment **excluding
agents who already tried** — falling back to a previous agent, and saying so,
rather than stranding the parcel.

Every status change appends one `order_status_history` row, protected three ways:
no endpoint mutates them; ORM `before_update`/`before_delete` events raise; and
rows are hash-chained (`sha256(content ‖ prev_hash)`), so an edit made directly in
SQL is still detectable through a verification endpoint. Admin overrides bypass
the state machine but not the trail — flagged, attributed, reason required.
Overriding must never mean logging less.

Notifications use a transactional outbox: written in the same transaction as the
status change, flushed in the background. A slow mail relay cannot fail a
delivery update; a restart cannot lose a message.

## Trade-offs

SQLite by default (Postgres via one env var) — zero setup beats scale here. A
no-build frontend keeps the repo to one toolchain. Straight-line haversine ranks
agents rather than routed distance; a real fleet would swap in a routing API
behind the same interface. Tables are created on startup rather than migrated —
the first thing I would replace with Alembic in production.
