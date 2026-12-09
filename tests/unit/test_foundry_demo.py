import json
from contextlib import nullcontext
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from cybersoc import foundry_demo
from cybersoc.foundry_demo import INVESTIGATION_AGENT, TRIAGE_AGENT, FoundryPacer, ModelResponse, run_foundry_case


def triage_reply(evidence_id, severity="high"):
    return ModelResponse(json.dumps({"severity": severity, "reason": "Synthetic sign-in signal.", "evidence_ids": [evidence_id]}))


def investigation_reply(evidence_id):
    return ModelResponse(json.dumps({"summary": "Review the sign-in.", "limitations": ["Simulated"],
                                     "evidence_ids": [evidence_id], "next_step": "Ask an analyst to verify the sign-in."}))


def test_foundry_case_passes_triage_evidence_and_omits_untrusted_notes():
    calls = []

    def invoke(name, input_text, _budget):
        payload = json.loads(input_text)
        calls.append((name, payload))
        assert "raw_data" not in input_text and "expected" not in input_text
        evidence_id = payload["evidence"][0]["evidence_id"]
        if name == TRIAGE_AGENT:
            return triage_reply(evidence_id)
        return investigation_reply(evidence_id)

    result = run_foundry_case("untrusted-log", invoke)
    assert [name for name, _ in calls] == [TRIAGE_AGENT, INVESTIGATION_AGENT]
    assert "triage" not in calls[0][1]
    assert calls[1][1]["triage"]["severity"] == "high"
    policy = calls[0][1]["severity_policy_in_first_match_order"]
    assert [entry["severity"] for entry in policy] == ["low", "medium", "medium", "critical", "high"]
    assert "severity_policy_in_first_match_order" not in calls[1][1]
    assert result["status"] == "reported"
    assert result["human_review_required"] is True
    assert result["report"]["findings"][0]["unverified"] is True
    assert result["report"]["severity"] == "high"
    assert result["report"]["recommendations"][0].endswith(result["investigation"]["next_step"])
    assert [stage["agent"] for stage in result["stages"]] == [
        "intake", "enrichment", "detection", "triage", "investigation", "reporting",
    ]
    assert all(stage["trace_id"] == result["trace_id"] for stage in result["stages"])


@pytest.mark.parametrize("evidence_ids", [["invented"], ["evidence:privileged-sign-in-01"] * 2])
def test_invalid_evidence_stops_handoff(evidence_ids):
    calls = []

    def invoke(name, _input_text, _budget):
        calls.append(name)
        return ModelResponse(json.dumps({"severity": "high", "reason": "Unverified.", "evidence_ids": evidence_ids}))

    result = run_foundry_case("privileged-sign-in", invoke)
    assert result["status"] == "manual_review"
    assert result["report"] is result["triage"] is result["investigation"] is None
    assert result["stages"][-1]["agent"] == "triage"
    assert result["stages"][-1]["model_attempts"][0]["issue"] == "invalid_evidence_ids"
    assert calls == [TRIAGE_AGENT]


@pytest.mark.parametrize("model,tools", [
    ("gpt-6-luna", []),
    ("gpt-4.1-mini", ["toolbox"]),
])
def test_live_replay_rejects_agent_configuration(monkeypatch, model, tools):
    settings = foundry_demo.FoundrySettings("https://demo.services.ai.azure.com/api/projects/demo", "3", "4")
    project = Mock()
    project.agents.get_version.return_value = SimpleNamespace(
        definition=SimpleNamespace(model=model, tools=tools)
    )
    with_client = Mock()
    project.get_openai_client.return_value = nullcontext(with_client)
    monkeypatch.setattr(foundry_demo, "project_client", lambda _endpoint: nullcontext(project))

    with pytest.raises(RuntimeError, match="configured deployment with no tools"):
        foundry_demo.run_live_case(settings, "privileged-sign-in")

    project.agents.get_version.assert_called_once_with(agent_name=TRIAGE_AGENT, agent_version="3")
    with_client.with_options.assert_not_called()


@pytest.mark.parametrize("deployment,reasoning", [("gpt-4.1-mini", False), ("gpt-6-luna", True)])
def test_live_replay_references_pinned_agent_versions(monkeypatch, deployment, reasoning):
    settings = foundry_demo.FoundrySettings("https://demo.services.ai.azure.com/api/projects/demo", "3", "4", deployment, 61)
    project = Mock()
    project.agents.get_version.return_value = SimpleNamespace(
        definition=SimpleNamespace(model=deployment, tools=[])
    )
    sdk = Mock()
    project.get_openai_client.return_value = nullcontext(sdk)
    monkeypatch.setattr(foundry_demo, "project_client", lambda _endpoint: nullcontext(project))

    def respond(**request):
        payload = json.loads(request["input"])
        ids = [payload["evidence"][0]["evidence_id"]]
        if "triage" not in payload:
            result = {"severity": "high", "reason": "Synthetic correlation.", "evidence_ids": ids}
        else:
            result = {"summary": "Review case.", "limitations": ["Synthetic only."],
                      "next_step": "Verify with an analyst.", "evidence_ids": ids}
        return SimpleNamespace(status="completed", output_text=json.dumps(result))

    pauses = []
    monkeypatch.setattr(foundry_demo, "sleep", pauses.append)
    responses = sdk.with_options.return_value.responses
    responses.create.side_effect = respond
    output = foundry_demo.run_live_case(settings, "privileged-sign-in")
    refs = [call.kwargs["extra_body"]["agent_reference"] for call in responses.create.call_args_list]
    assert [(ref["name"], ref["version"]) for ref in refs] == [(TRIAGE_AGENT, "3"), (INVESTIGATION_AGENT, "4")]
    assert output["deployment"] == deployment
    assert pauses == [pytest.approx(61, abs=.1)]
    assert all(("reasoning" in call.kwargs) is reasoning for call in responses.create.call_args_list)
    assert [call.kwargs["max_output_tokens"] for call in responses.create.call_args_list] == ([900, 1100] if reasoning else [180, 400])
    for call in responses.create.call_args_list:
        assert "text" not in call.kwargs
        assert call.kwargs["store"] is False


@pytest.mark.parametrize("bad_response,issue,retry_limit", [
    (ModelResponse('```json\n{"secret":"private-model-text"}\n```'), "schema_validation", 400),
    (ModelResponse('{"summary":"safe","private-model-field":"private-model-text"}'), "schema_validation", 400),
    (ModelResponse(), "empty_output", 400),
    (ModelResponse("private-model-text", "incomplete", "max_output_tokens", 591, 400), "max_output_tokens", 460),
])
def test_investigation_recovers_with_pacing_and_safe_diagnostics(monkeypatch, bad_response, issue, retry_limit):
    calls = []
    pauses = []
    monkeypatch.setattr(foundry_demo, "monotonic", lambda: sum(pauses))
    monkeypatch.setattr(foundry_demo, "sleep", pauses.append)

    def invoke(name, raw, budget):
        payload = json.loads(raw)
        calls.append((name, payload, budget))
        evidence_id = payload["evidence"][0]["evidence_id"]
        if name == TRIAGE_AGENT:
            return triage_reply(evidence_id, "low")
        return bad_response if len(calls) == 2 else investigation_reply(evidence_id)

    result = run_foundry_case("routine-sign-in", invoke, pacer=FoundryPacer(61))
    assert result["status"] == "reported"
    assert [call[2] for call in calls] == [180, 400, retry_limit]
    assert pauses == [61, 61]
    assert calls[-1][1]["triage"] == calls[-2][1]["triage"]
    stage = result["stages"][-2]
    assert stage["retries"] == 1
    assert stage["model_attempts"][0]["issue"] == issue
    assert "private-model" not in json.dumps([result, calls])
    if issue == "schema_validation":
        assert stage["model_attempts"][0]["validation_error_count"] >= 1
        assert stage["model_attempts"][0]["validation_issues"]
        feedback = calls[-1][1]["validation_feedback"]
        assert feedback["fields"] == stage["model_attempts"][0]["validation_issues"]
        assert "exact ID from evidence" in feedback["check"]


@pytest.mark.parametrize("response,issue,calls_expected", [
    (ModelResponse("{broken"), "schema_validation", 2),
    (ModelResponse("partial", "incomplete", "max_output_tokens"), "max_output_tokens", 2),
    (ModelResponse(status="incomplete", incomplete_reason="content_filter"), "content_filter", 1),
    (ModelResponse(status="failed"), "response_not_completed", 1),
    (ModelResponse(issue="refusal"), "refusal", 1),
    (ModelResponse(issue="unexpected_output"), "unexpected_output", 1),
    (ModelResponse(status="failed", issue="provider_error", http_status=400), "provider_error", 1),
    (ModelResponse(status="failed", issue="rate_limited", http_status=429, retry_after_seconds=120), "rate_limited", 1),
])
def test_persistent_and_nonrecoverable_outputs_fail_closed(response, issue, calls_expected):
    calls = []

    def invoke(name, _raw, _budget):
        calls.append(name)
        return response

    result = run_foundry_case("routine-sign-in", invoke)
    assert result["status"] == "manual_review"
    assert result["report"] is result["triage"] is result["investigation"] is None
    assert calls == [TRIAGE_AGENT] * calls_expected
    assert result["stages"][-1]["model_attempts"][-1]["issue"] == issue


@pytest.mark.parametrize("corrects_on_retry", [False, True])
def test_expired_window_rejects_high_without_replacing_model_prediction(corrects_on_retry):
    def invoke(name, raw, _budget):
        payload = json.loads(raw)
        assert payload["correlation"]["matched"] is False
        assert payload["correlation"]["mfa_fraud_reported"] is False
        assert "no qualifying sign-in cluster" in payload["correlation"]["assessment"]
        assert payload["correlation_evidence_ids"] == []
        assert "enrichment" not in payload
        assert "severity_policy_in_first_match_order" not in payload
        assert next(item["change"] for item in payload["evidence"] if "change" in item) == "unapproved"
        evidence_id = payload["evidence"][0]["evidence_id"]
        if name == TRIAGE_AGENT:
            severity = "low" if corrects_on_retry and "validation_feedback" in payload else "high"
            return triage_reply(evidence_id, severity)
        return investigation_reply(evidence_id)

    result = run_foundry_case("expired-window", invoke)
    first, second = result["stages"][3]["model_attempts"]
    assert first["observed_severity"] == "high" and first["issue"] == "severity_policy_mismatch"
    if corrects_on_retry:
        assert second["observed_severity"] == result["report"]["severity"] == "low"
    else:
        assert second["observed_severity"] == "high"
        assert result["status"] == "manual_review" and result["report"] is None


@pytest.mark.parametrize("scenario,change,account_type,assessment,severity", [
    ("approved-maintenance", "approved", "privileged", "confirm approval", "medium"),
    ("ambiguous-sign-in", "missing", "privileged", "Approval is undetermined", "medium"),
    ("privileged-sign-in", "unapproved", "privileged", "confirmed no approved change", "high"),
    ("nonprivileged-sign-in", "unapproved", "standard", "confirmed no approved change", "medium"),
])
def test_triage_handoff_names_enrichment_and_preserves_change_evidence(scenario, change, account_type, assessment, severity):
    def invoke(name, raw, _budget):
        payload = json.loads(raw)
        assert "expected" not in payload
        assert payload["enrichment"]["change"] == change
        assert payload["enrichment"]["account_type"] == account_type
        assert assessment in payload["enrichment"]["change_assessment"]
        change_row = next(item for item in payload["evidence"] if item["event_type"] == "change_status")
        assert change_row["change"] == change
        evidence_id = change_row["evidence_id"]
        return triage_reply(evidence_id, severity) if name == TRIAGE_AGENT else investigation_reply(evidence_id)

    assert run_foundry_case(scenario, invoke)["status"] == "reported"


def test_rate_limit_retry_and_cooldown_are_shared_with_sequential_runs(monkeypatch):
    pauses = []
    calls = []
    monkeypatch.setattr(foundry_demo, "monotonic", lambda: sum(pauses))
    monkeypatch.setattr(foundry_demo, "sleep", pauses.append)
    pacer = FoundryPacer(61)

    def invoke(name, raw, _budget):
        calls.append(name)
        evidence_id = json.loads(raw)["evidence"][0]["evidence_id"]
        if len(calls) == 1:
            return ModelResponse(status="failed", issue="rate_limited", http_status=429, retry_after_seconds=64)
        if len(calls) == 4:
            return ModelResponse(status="failed", issue="rate_limited", http_status=429, retry_after_seconds=100)
        return triage_reply(evidence_id, "low") if name == TRIAGE_AGENT else investigation_reply(evidence_id)

    assert run_foundry_case("routine-sign-in", invoke, pacer=pacer)["status"] == "reported"
    assert run_foundry_case("routine-sign-in", invoke, pacer=pacer)["status"] == "manual_review"
    cooldown = run_foundry_case("routine-sign-in", invoke, pacer=pacer)
    assert cooldown["stages"][-1]["error_class"] == "FoundryQuotaCooldown"
    assert cooldown["stages"][-1]["model_attempts"] == []
    assert pauses == [64, 61, 61] and len(calls) == 4


@pytest.mark.parametrize("headers,seconds", [({"retry-after-ms": "64000"}, 64), ({"retry-after": "63"}, 63), ({"retry-after": "nan"}, 61), ({}, 61)])
def test_retry_delay_uses_azure_headers(headers, seconds):
    assert foundry_demo.retry_delay(headers) == seconds


def test_foundry_default_pacing_and_local_configuration_preview(monkeypatch, capsys):
    monkeypatch.delenv("FOUNDRY_PROJECT_ENDPOINT", raising=False)
    monkeypatch.delenv("FOUNDRY_STAGE_DELAY_SECONDS", raising=False)
    monkeypatch.delenv("FOUNDRY_DEPLOYMENT", raising=False)
    monkeypatch.setenv("FOUNDRY_TRIAGE_VERSION", "2")
    monkeypatch.setenv("FOUNDRY_INVESTIGATION_VERSION", "2")
    settings = foundry_demo.FoundrySettings.from_environment("https://demo.services.ai.azure.com/api/projects/demo")
    assert settings.stage_delay_seconds == 61
    monkeypatch.setattr(foundry_demo.sys, "argv", ["foundry_demo", "configure", "--dry-run"])
    assert foundry_demo.main() == 0
    definitions = json.loads(capsys.readouterr().out)
    assert set(definitions) == {TRIAGE_AGENT, INVESTIGATION_AGENT}
    for definition in definitions.values():
        fmt = definition["text"]["format"]
        assert not definition["tools"] and fmt["type"] == "json_schema" and fmt["strict"] is True
        assert fmt["schema"]["additionalProperties"] is False
        assert set(fmt["schema"]["required"]) == set(fmt["schema"]["properties"])


def test_response_metadata_distinguishes_refusal_truncation_and_unknown_values():
    partial = SimpleNamespace(status="incomplete", incomplete_details=SimpleNamespace(reason="max_output_tokens"),
                              output_text="partial", output=[], usage=SimpleNamespace(input_tokens=420, output_tokens=400),
                              text=SimpleNamespace(format=SimpleNamespace(type="json_schema")))
    response = foundry_demo.read_model_response(partial)
    assert response == ModelResponse("partial", "incomplete", "max_output_tokens", 420, 400, response_format="json_schema")

    refusal = SimpleNamespace(type="message", content=[SimpleNamespace(type="refusal", refusal="private text")])
    response = foundry_demo.read_model_response(SimpleNamespace(status="completed", output=[refusal], output_text=""))
    assert response == ModelResponse(issue="refusal")

    response = foundry_demo.read_model_response(SimpleNamespace(status="private value", output_text="",
                                                               incomplete_details=SimpleNamespace(reason="private reason")))
    assert response == ModelResponse(status="unknown")


def test_live_evaluation_exposes_failed_classification_and_uses_nonzero_exit(monkeypatch, capsys):
    monkeypatch.setenv("FOUNDRY_PROJECT_ENDPOINT", "https://demo.services.ai.azure.com/api/projects/demo")
    monkeypatch.setenv("FOUNDRY_TRIAGE_VERSION", "3")
    monkeypatch.setenv("FOUNDRY_INVESTIGATION_VERSION", "3")

    def invoke(_name, raw, _budget):
        return triage_reply(json.loads(raw)["evidence"][0]["evidence_id"], "high")

    def run_live_case(_settings, scenario, *, pacer):
        return run_foundry_case(scenario, invoke)

    monkeypatch.setattr(foundry_demo, "run_live_case", run_live_case)
    monkeypatch.setattr(foundry_demo.sys, "argv", ["foundry_demo", "evaluate", "--scenario", "expired-window"])
    assert foundry_demo.main() == 1
    output = capsys.readouterr()
    case, = json.loads(output.out)["cases"]
    assert (case["status"], case["expected"], case["observed"], case["passed"]) == ("manual_review", "low", "high", False)
    assert case["stages"][-1]["retries"] == 1
    assert "manual_review" in output.err
