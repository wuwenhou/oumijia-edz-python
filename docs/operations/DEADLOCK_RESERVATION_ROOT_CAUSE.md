# Reservation deadlock - root cause

## Evidence (incident 2026-12-16, live production)

- 8 admitted volume groups reserved 86.99 GB while only 33.66 GB of members could ever run.
- 13 held members reserved 51.07 GB: `group_reserved` counted every member of an admitted group in state `queued`/`held` at full declared size.
- Disk admission then reported `available_bytes = -1.3 GB` even with 75 GiB physically free, so download claims returned None, the processor had no eligible work and publishers received no new output.

## Causal chain

```
network loss -> downloads fail -> members become held
             -> group stays admitted -> full size still reserved
             -> available = free - floor - group_reserved -> negative
             -> no download can start (including the held group's own members)
             -> self-deadlock; only an external un-admission breaks it
```

## Why un-admission is the correct recovery

The reservation is no longer justified: a held member cannot consume the reserved bytes until it is retried, and its partial bytes are already counted in `free`. Releasing the reservation preserves source metadata and partial files; the group is re-admitted when capacity allows.
