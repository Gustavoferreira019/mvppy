"""Retention policy for new recordings and explicitly migrated archives."""

from datetime import datetime
from math import isfinite
from pathlib import Path

DAY = 86400
POLICY_VERSION = 2
MIGRATION_MARKER = ".retention-v2"
CASE_DAYS = 30
FALSE_ALARM_DAYS = 7
PRESERVED_DAYS = 90
INCIDENT_DAYS = 7


def uses_current_policy(metadata, output_dir=None):
    return metadata.get("retention_version") == POLICY_VERSION or (
        output_dir is not None and (Path(output_dir) / MIGRATION_MARKER).is_file()
    )


def current_case_deadline(case):
    ended = float(case.get("ended_at") or 0)
    if not isfinite(ended) or ended <= 0:
        return 0
    review = case.get("review") or {}
    if review.get("preserved"):
        return ended + PRESERVED_DAYS * DAY
    deadline = ended + CASE_DAYS * DAY
    if review.get("decision") == "false_alarm" and review.get("reviewed_at"):
        try:
            reviewed_at = datetime.fromisoformat(review["reviewed_at"]).timestamp()
        except (ValueError, TypeError, OverflowError):
            return deadline
        return min(deadline, reviewed_at + FALSE_ALARM_DAYS * DAY)
    return deadline
