# OUMIJIA EDZ Library API — Phase 1

## Scope
Private read-only EDZ search and verified downloads over the existing Telegram artifact catalog.
This API runs inside the existing EDZ Telegram process and reuses its Telethon client.

## Enablement
The API is disabled by default. In a staging copy of the service only, configure:
- `EDZ_LIBRARY_API_TOKEN`: a unique random token, at least 32 characters.
- `EDZ_LIBRARY_API_HOST=127.0.0.1`
- `EDZ_LIBRARY_API_PORT=19475`
- `EDZ_LIBRARY_API_MAX_DOWNLOADS=2`
- `EDZ_LIBRARY_API_MAX_DOWNLOAD_GIB=60`

Generate locally using `python3 -c "import secrets; print(secrets.token_urlsafe(48))"`.
Never commit, log, paste into issues, or screenshot the token. Keep the API on loopback;
expose it only through Tailscale Serve after staging UAT. Do not use public port forwarding.

## Endpoints
Every route requires `Authorization: Bearer <token>`.
- `GET /api/v1/health`
- `GET /api/v1/edz?q=<part-or-file>&brand=<brand>&limit=30&offset=0`
- `GET /api/v1/edz/<sha256>`
- `POST /api/v1/downloads` JSON body `{"sha256":"<64 hex chars>"}`
- `GET /api/v1/downloads/<job_id>`
- `GET /api/v1/downloads/<job_id>/content` supports a single HTTP Range.
- `DELETE /api/v1/downloads/<job_id>`

The API searches only artifact records with `state='posted'`, a non-null Telegram
`target_message`, and validation not marked unverified/unproven. Initial search fields
are part number, filename and brand. Designation/description/EAN search is a later catalog
enrichment phase.

## Download integrity
The server resolves the exact Telegram destination message using the already-running
Telethon client. It checks document presence, protection flag, Telegram size, disk reserve,
download size and SHA-256. It serves content only when server-side SHA-256 equals the
catalog record. The Windows client independently checks length and SHA-256.
Download job artifacts expire after 24 hours. In-progress jobs are marked interrupted
on service restart, not blindly replayed.

## Non-goals
No second Telethon session, no source-channel access, no Publisher state changes,
no API writes to the artifact catalog, no Tailscale Serve mutation, no EPLAN DB operation.
