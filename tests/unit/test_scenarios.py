import pytest

from cybersoc.correlation import correlate, severity_for
from cybersoc.scenarios import context_records, dataset, evidence_for, generate_events, synthetic_case
from cybersoc.schemas.events import Severity


@pytest.mark.parametrize("scenario", dataset().scenarios, ids=lambda scenario: scenario.id)
def test_replay_and_baseline(scenario):
    first = generate_events(scenario)
    second = generate_events(scenario)
    assert first == second
    assert [evidence_for(item) for item in first] == [evidence_for(item) for item in second]
    cluster = correlate(first)
    assert cluster == correlate(list(reversed(first)))
    assert severity_for(cluster, scenario.privileged, scenario.change) == scenario.expected
    assert len({item.event_id for item in [*first, *context_records(scenario)]}) == len(first) + 2


def test_optional_lookup_returns_none():
    assert synthetic_case("absent") is None


@pytest.mark.parametrize("privileged,change,expected", [
    (True, "approved", Severity.medium),
    (True, "missing", Severity.medium),
    (True, "unknown", Severity.medium),
    (True, "unapproved", Severity.critical),
    (True, "none", Severity.critical),
    (False, "unapproved", Severity.medium),
])
def test_validated_change_and_privilege_take_precedence_over_mfa_report(privileged, change, expected):
    scenario = synthetic_case("confirmed-mfa-fraud")
    cluster = correlate(generate_events(scenario))
    assert severity_for(cluster, privileged, change) == expected
    assert severity_for((), privileged, change) == Severity.low
