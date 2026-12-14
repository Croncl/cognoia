"""Local telemetry of tool calls (tokens, latency), never sent anywhere.

A mixin of `CognoiaDB`: use it through `CognoiaDB`, never alone.
"""

from __future__ import annotations

from typing import Any

from cognoia.storage.base import StoreBase
from cognoia.storage.records import utc_now_iso


class TelemetryStore(StoreBase):
    def record_telemetry(
        self,
        event_type: str,
        *,
        tokens_delivered: int = 0,
        baseline_tokens: int = 0,
        tokens_saved_est: int | None = None,
        gated_skip: int = 0,
        guard_redirect: int = 0,
    ) -> None:
        saved = (
            max(0, int(baseline_tokens) - int(tokens_delivered))
            if tokens_saved_est is None
            else max(0, int(tokens_saved_est))
        )
        self.struct_conn.execute(
            """
            INSERT INTO telemetry_events(
                event_type, tokens_delivered, baseline_tokens,
                tokens_saved_est, gated_skip, guard_redirect, created_at
            )
            VALUES (?, ?, ?, ?, ?, ?, ?)
            """,
            (
                event_type,
                int(tokens_delivered),
                int(baseline_tokens),
                saved,
                int(gated_skip),
                int(guard_redirect),
                utc_now_iso(),
            ),
        )
        self.struct_conn.commit()

    def get_telemetry_summary(self) -> dict[str, Any]:
        """Aggregate local token usage, estimated savings vs full-file reads, and gating stats."""
        agg = self.struct_conn.execute(
            """
            SELECT
                COUNT(*) AS events,
                COALESCE(SUM(tokens_delivered), 0) AS tokens_delivered,
                COALESCE(SUM(baseline_tokens), 0) AS baseline_tokens,
                COALESCE(SUM(tokens_saved_est), 0) AS estimated_tokens_saved,
                COALESCE(SUM(gated_skip), 0) AS gated_skips,
                COALESCE(SUM(guard_redirect), 0) AS guard_redirects
            FROM telemetry_events
            """
        ).fetchone()
        by_type_rows = self.struct_conn.execute(
            """
            SELECT
                event_type,
                COUNT(*) AS events,
                COALESCE(SUM(tokens_delivered), 0) AS tokens_delivered,
                COALESCE(SUM(baseline_tokens), 0) AS baseline_tokens,
                COALESCE(SUM(tokens_saved_est), 0) AS estimated_tokens_saved,
                COALESCE(SUM(gated_skip), 0) AS gated_skips,
                COALESCE(SUM(guard_redirect), 0) AS guard_redirects
            FROM telemetry_events
            GROUP BY event_type
            ORDER BY events DESC, event_type ASC
            """
        ).fetchall()
        baseline = int(agg["baseline_tokens"])
        saved = int(agg["estimated_tokens_saved"])
        pct = round((saved / baseline) * 100.0, 1) if baseline > 0 else 0.0
        return {
            "events": int(agg["events"]),
            "tokens_delivered": int(agg["tokens_delivered"]),
            "baseline_tokens": baseline,
            "estimated_tokens_saved": saved,
            "estimated_savings_pct": pct,
            "gated_skips": int(agg["gated_skips"]),
            "guard_redirects": int(agg["guard_redirects"]),
            "by_event": [dict(r) for r in by_type_rows],
        }
