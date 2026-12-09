from datetime import timedelta
from enum import StrEnum

from cybersoc.schemas.events import SecurityEvent, Severity

WINDOW = timedelta(minutes=5)


class ChangeContext(StrEnum):
    approved = "approved"
    missing = "missing"
    unapproved = "unapproved"

    @classmethod
    def from_status(cls, status: str) -> "ChangeContext":
        # Legacy fixtures record a completed negative lookup as "none" and unavailable records as "unknown".
        return cls({"none": "unapproved", "unknown": "missing"}.get(status, status))


def correlate(events: list[SecurityEvent]) -> tuple[SecurityEvent, ...]:
    ordered = sorted(events, key=lambda item: (item.timestamp, item.event_id))
    for success in reversed(ordered):
        if success.event_type != "auth_success":
            continue
        failures = tuple(
            item for item in ordered
            if item.asset_id == success.asset_id and item.event_type == "auth_failure"
            and success.timestamp - WINDOW <= item.timestamp < success.timestamp
        )
        if len(failures) >= 3:
            reports = tuple(
                item for item in ordered
                if item.asset_id == success.asset_id and item.event_type == "mfa_fraud_report"
                and success.timestamp <= item.timestamp <= success.timestamp + WINDOW
            )
            return (*failures, success, *reports)
    return ()


def severity_for(cluster: tuple[SecurityEvent, ...], privileged: bool, change: str) -> Severity:
    if not cluster:
        return Severity.low
    if ChangeContext.from_status(change) != ChangeContext.unapproved or not privileged:
        return Severity.medium
    return Severity.critical if has_mfa_fraud(cluster) else Severity.high


def has_mfa_fraud(cluster: tuple[SecurityEvent, ...]) -> bool:
    return any(event.event_type == "mfa_fraud_report" for event in cluster)
