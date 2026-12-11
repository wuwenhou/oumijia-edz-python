# OUMIJIA EDZ Library API — Phase 1

## Scope

This adds a private, read-only catalog and a verified download API to the existing
EDZ Telegram service. It reuses the service's authenticated Telethon client and the
existing SQLite `artifacts` catalog. It does not create a second Telegram session,
change Publisher state, or write to any EPLAN database.

## Enablement

The API is **disabled by default**. Set a unique token of at least 32 characters in
the existing service `.env`:

```sh
EDZ_LIBRARY_API_TOKEN=<random secret, at least 32 characters>
EDZ_LIBRARY_API_HOST=127.0.0.1
EDZ_LIBRARY_API_PORT=19475
EDZ_LIBRARY_API_MAX_DOWNLOADS=2
EDZ_LIBRARY_API_MAX_DOWNLOAD_GIB=60
```

Generate a token locally with `python3 -c "import secrets; print(secrets.token_urlsafe(48))"`.
Do not put the token in Git, issue comments, shell history, or screenshots. Keep the
listener loopback-only and expose it to Windows only through Tailscale Serve. Do not
use `--https=off`, public port-forwarding, or a public reverse proxy.

The current systemd service already runs `python -m edzbot run`; the API starts
inside that same process after Telegram authorization and destination resolution.
No second Telethon client is created. If the token is empty, the API remains off.

## API

All routes require `Authorization: Bearer <token>`. Responses set `Cache-Control: no-store`.
No CORS or cookie authentication is enabled.

- `GET /api/v1/health`
- `GET /api/v1/edz?q=<part-or-file>&brand=<brand>&limit=30&offset=0`
- `GET /api/v1/edz/<sha256>`
- `POST /api/v1/downloads` with JSON `{"sha256":"<64 hex chars>"}`
- `GET /api/v1/downloads/<job_id>`
- `GET /api/v1/downloads/<job_id>/content` (supports a single HTTP Range)
- `DELETE /api/v1/downloads/<job_id>`

Search returns only records with `state='posted'`, non-null `target_message`, and
validation not marked unverified/unproven. It searches part number, file name and brand.
A richer designation/description index is a later catalog-enrichment phase.

Download jobs are persisted in SQLite. A Telegram file is retrieved using the existing
client from the configured destination channel and `target_message`. Protected/missing
messages, size mismatch, disk reserve failure, and SHA-256 mismatch fail closed. The
server exposes content only after a successful hash check. Ready job files expire after
24 hours; the cleanup is conservative and never touches the main `library` folder.
On process restart, in-progress jobs become `interrupted`, not blindly retried.

## Tests

Run:

```sh
python3 -m unittest tests.test_library_api -v
```

The tests use a disposable in-memory SQLite database, a fake Telethon client, and a
loopback HTTP listener. They do not access real Telegram or production data.
