# Disk admission invariants

For a volume group G with members m:

```
size(m)      declared full size
durable(m)   bytes already on disk (partial download)
physical(G)  = SUM durable(m)                      # already excluded from free
reserve(G)   = SUM over runnable m of max(0, size(m) - durable(m))
accounted(G) = physical(G) + reserve(G) <= SUM size(m)
available    = free - floor - SUM reserve(active groups)
```

Invariants:

1. Physical bytes are counted once: they are in `used`, never again in `reserve`.
2. A partially downloaded member reserves only its remaining bytes.
3. A held member reserves nothing more; it cannot block unrelated groups.
4. A group is admitted only when `reserve(G) <= free - floor - reserve(other admitted groups)`.
5. When a held member resumes, admission is re-checked atomically before it starts.
6. If capacity is insufficient it stays queued without blocking others.
7. A multipart group is complete only when every member is verified.
8. `available` is computed with signed integers and a negative value always means "no admission".
9. Admission decisions are serialized (`BEGIN IMMEDIATE`), so two workers never spend the same bytes.
10. Recovery is idempotent: re-running it changes nothing when the state is already consistent.
