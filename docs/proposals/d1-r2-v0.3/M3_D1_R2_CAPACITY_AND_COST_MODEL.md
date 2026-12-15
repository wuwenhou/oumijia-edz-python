# M3 — D1 / R2 capacity and cost model

Date: 2026-12-12
Status: planning estimate only; no live resource or billing change.

## 1. Owner sizing assumption

The owner clarified that "3 million EDZ" was a possible upper planning figure, not a measured production count. It must not be treated as the actual catalogue size or used alone to select a Cloudflare plan.

The M2 SQLite benchmark at 3 million synthetic artifacts produced a 6.56 GiB normalized SQLite database. This is useful stress evidence for that synthetic schema and distribution. It is not a forecast of actual D1 storage: D1 page/index accounting and actual catalogue row distributions have not been measured remotely.

## 2. Observed account state

Cloudflare Dashboard was inspected in read-only mode on 2026-12-12:
- Workers plan: Free.
- D1: zero databases and zero current usage.
- R2: subscription inactive and no buckets.
- No Worker script, route or production binding was deployed.

These values are a time-stamped observation, not a permanent guarantee.

## 3. D1 limits currently documented by Cloudflare

As checked on 2026-12-12:
- Workers Free: up to 10 databases, 500 MB maximum size per database, 5 GB maximum account storage, 5 million rows read/day, 100,000 rows written/day, 7-day Time Travel.
- Workers Paid: up to 10 GB per database and up to 1 TB account storage (first 5 GB included); 25 billion rows read/month and 50 million rows written/month included; 30-day Time Travel.
- A D1 database is single-threaded and processes queries serially. Query latency and index selectivity therefore affect throughput directly.
- D1 scales to zero. Compute is not billed while the database is idle; storage beyond included limits and usage above included allowances may be billed.

Official sources:
- https://developers.cloudflare.com/d1/platform/limits/
- https://developers.cloudflare.com/d1/platform/pricing/

## 4. R2 limits and prices currently documented

R2 Standard currently includes, per month:
- 10 GB-month storage;
- 1 million Class A operations;
- 10 million Class B operations;
- free internet egress.

Published standard rates checked on 2026-12-12:
- Standard storage for a new pay-as-you-go subscription started on/after 2027-01-01: USD 0.0185 per GB-month.
- A pay-as-you-go subscription started before 2027-01-01 retains USD 0.015 per GB-month until 2027-03-15; the published rate then changes to USD 0.0185.
- Class A: USD 4.50 per million; Class B: USD 0.36 per million; internet egress is free.
- Infrequent Access has retrieval fees and is not the default recommendation without a measured access profile.

Official source:
- https://developers.cloudflare.com/r2/pricing/

R2 subscription activation and bucket creation are not authorized by this planning note.

## 5. Correct sizing method

D1 stores metadata/control-plane rows only; it does not store EDZ binary payloads. EDZ binaries are stored in R2. Do not multiply binary file size by artifact count when estimating D1.

Once a safe, privacy-reviewed metadata sample is available, measure:
- observed artifact count and current-version distribution;
- product links per artifact;
- median and p95 filename, description and metadata lengths;
- publication/evidence/provenance rows per artifact;
- index bytes and table bytes;
- query plan and rows-read behavior for exact part, filename prefix and manufacturer filters;
- real D1 storage_bytes after an authorized low-volume sample.

Project 1x, 2x and 5x from the observed sample. If no real sample can be safely shared, use small synthetic envelopes (for example 5k, 20k and 100k artifacts) and clearly label the results synthetic.

Recommended decision path:
1. Stay on Free if the measured 1x/5x storage, per-database cap and daily query/write budget fit with operational headroom.
2. Optimize schema, indexes and retention of non-customer control events before upgrading.
3. Consider one Paid D1 database if measured data exceeds the Free per-database cap but fits within 10 GB.
4. Consider sharding only after measured storage or serial throughput requires it and a cross-shard consistency design is approved.

Do not create a D1 database for a speculative 3M scenario.

## 6. Cost and safety controls

- No plan upgrade, R2 subscription, live bucket, remote D1, Worker deployment, route, domain binding or production secret is changed by M3 code work.
- Before any remote provisioning, present the exact resource name, purpose, quota forecast, included monthly allowance, worst-case overage estimate and deletion/rollback plan; obtain separate owner approval.
- Set an account spending limit before enabling public API traffic.
- Keep page sizes bounded, keyset pagination, request authentication, idempotent writes, and usage telemetry.
- R2 object eviction must not remove D1 catalogue or provenance history.

No deployment or billing option is selected by this document.
