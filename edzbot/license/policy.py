"""Shared quota period and plan policy (single source: the `plans` table).

Entitlement periods are plan-configured windows anchored at the license's
FIRST SUCCESSFUL ACTIVATION (owner decision v1). Both the online reservation
path (LicenseService) and the offline lease issuer use these helpers, so the
two can never disagree about quota or period boundaries.
"""
from __future__ import annotations

import calendar
import time

FREE_PLAN = "FREE"
FREE_QUOTA = 30
DEFAULT_PERIOD_SECONDS = 30 * 86400


def iso(stamp: float) -> str:
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(stamp))


def epoch(text: str) -> int:
    return calendar.timegm(time.strptime(text, "%Y-%m-%dT%H:%M:%SZ"))


def period_bounds(activated_at, now: float, period_seconds: int):
    """Return (period_index, start_epoch, end_epoch) for the anchor."""
    if not activated_at:
        raise ValueError("activation anchor required")
    if type(period_seconds) is not int or period_seconds <= 0:
        raise ValueError("invalid period")
    anchor = epoch(activated_at) if isinstance(activated_at, str) else int(activated_at)
    index = max(0, int((now - anchor) // period_seconds))
    start = anchor + index * period_seconds
    return index, start, start + period_seconds
