"""RC23: opt-in adaptive shared-destination pacing.

Per-bot SlotGap remains independent; destination admission is still authoritative.
Never shorten an existing send deadline or any Telegram/proof cooldown.
Only increase rate after verified progress, not merely ACKs or a free slot.
"""
from __future__ import annotations

from .rate_v4 import RatePolicy

# Five successful 9-minute observation windows from 12s to 3s.
STEP_WINDOW_SECONDS = 9 * 60
STEP_FACTOR = 0.75


class AdaptiveRatePolicy(RatePolicy):
    """Separate ACK lag from reservations that are still preparing/sending.

    Retain the legacy post-flood safety window, manual commands and flood backoff.
    A three-second minimum is a conservative configured trial ceiling,
    not a Telegram entitlement or a throughput guarantee.
    """
    def __init__(self, db, *, default=12, minimum=3, **kwargs):
        super().__init__(db, default=default, minimum=max(3, float(minimum)), **kwargs)
        # Do not spend pre-RC23 evidence to accelerate immediately at cutover.
        # Subsequent restarts retain the persistent observation window.
        with db.tx():
            if not self._get("v23_adaptive_initialized"):
                self._set("v4_clean_since",max(self.clock(),self._get("v4_clean_since"),
                                              self._get("flood_until"),self._get("v5_proof_until")))
                self._set("v23_adaptive_initialized",1)
        self.last_decision = "startup"
        self.last_sample = {}

    def status(self):
        return super().status() + "; RC23 adaptive: " + self.last_decision

    def _decision(self, reason, **sample):
        self.last_decision = reason
        self.last_sample = sample

    def tick(self, queue):
        now = self.clock()
        # Delegate all server wait handling and manual/legacy AUTO modes.
        flood = self._get("flood_until")
        if (flood > self._get("v4_seen_flood") or not self._get("v4_auto")
                or not self._get("v8_max_mode") or flood > now
                or self._get("v5_proof_until") > now):
            outcome = super().tick(queue)
            self._decision(outcome or "cooldown_or_non_max")
            return outcome

        with self.db.tx():
            since = self._get("v4_clean_since")
            if now - since < STEP_WINDOW_SECONDS:
                self._decision("clean_window")
                return None
            if now - self._get("v8_last_flood_at") < 3600:
                self._decision("post_flood_guard")
                return None
            if (self.db.conn.execute("SELECT paused FROM runtime_control WHERE id=1").fetchone()[0]
                    or not self.db.conn.execute("SELECT enabled FROM publish_policy WHERE id=1").fetchone()[0]):
                self._decision("operator_gate")
                return None
            n, b = queue._usage()
            # Match the existing RecoveryWorker/normal-lane distinction.
            # Historic failed ACKs are recovery work, not fresh proof latency.
            # Still count every reservation in the hard pressure gate, and
            # every ACK in this observation window in the completion ratio.
            pending, oldest = self.db.conn.execute("""SELECT count(*),min(q.ack_at)
                FROM publisher_v4_queue q JOIN publish_attempts a USING(token)
                WHERE a.stage='ambiguous' AND q.ack_at IS NOT NULL
                AND a.candidate_message_id IS NOT NULL AND q.failures=0
                AND a.reason='ACK_PENDING_VERIFY'""").fetchone()
            all_pending = self.db.conn.execute("""SELECT count(*)
                FROM publisher_v4_queue WHERE ack_at IS NOT NULL""").fetchone()[0]
            age = max(0, now-oldest) if oldest is not None else 0
            sample = dict(reserved=n, reserved_bytes=b, ack_pending=pending,
                          recovery_ack_pending=all_pending-pending,
                          oldest_ack_seconds=round(age,3))
            # Retain conservative total file/byte headroom, but do not mistake
            # reservations without ACK for a saturated proof pipeline.
            if n*4 >= 3*queue.max_files or b*4 >= 3*queue.max_bytes:
                self._decision("reservation_pressure", **sample)
                return None
            if pending*4 >= queue.max_files or age > 30:
                self._decision("proof_backlog", **sample)
                return None
            confirmed = self.db.conn.execute("""SELECT count(*) FROM publisher_v4_confirmed
                WHERE ack_at>=? AND ack_at<=? AND verified_at>=? AND verified_at<=?""",
                (since,now,since,now)).fetchone()[0]
            unverified = self.db.conn.execute("""SELECT count(*) FROM publisher_v4_queue
                WHERE ack_at>=? AND ack_at<=?""",(since,now)).fetchone()[0]
            sample.update(confirmed=confirmed, unverified=unverified)
            if confirmed < 20 or confirmed*100 < 95*(confirmed+unverified):
                self._decision("insufficient_verified_progress", **sample)
                return None
            target = self._bound(self._get("v4_target"))
            if self.interval <= target:
                self._decision("target_reached", **sample)
                return None
            previous = self.interval
            self._set("v4_interval",max(target,previous*STEP_FACTOR))
            self._set("v4_clean_since",now)
            # next_send is deliberately unchanged. No new grant before the
            # existing persisted deadline, even after a rate increase.
            self._decision("adaptive_step", previous=previous,
                           interval=self.interval, **sample)
            return "rc23_adaptive_step"
