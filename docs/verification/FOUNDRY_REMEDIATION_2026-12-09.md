# Foundry reliability remediation

## Baseline and diagnosis

The historical live evaluation passed 3 of 8 scenarios on GPT-4.1 mini. Intake,
enrichment, detection and triage completed in all eight cases. Four workflows
stopped at investigation and one completed with the wrong severity. `artifacts/`
contained one historical live log. The repository also contained the tracked
offline evaluation baseline. The SHA-256 of the original live log remains
`0c591b1c427dc6ac29681b7ab7c25f08b3ae4b72e5f8a6c7986dbad56a34ea73`.
[Original live evaluation](../../artifacts/foundry-live-retest.json) · [Offline baseline](evaluation-baseline.json)

| Historical failure | Version 2 diagnostic replay |
|---|---|
| `routine-sign-in` stopped at investigation with `ValidationError`. | Azure marked investigation `completed` at 211 output tokens. Pydantic rejected invalid JSON. |
| `nonprivileged-sign-in` stopped at investigation with `RuntimeError`. | Azure marked investigation `incomplete` with `max_output_tokens` after 350 output tokens. |
| `approved-maintenance` stopped at investigation with `RuntimeError`. | Investigation completed on replay. Triage returned High for the approved change. The original investigation error retained insufficient metadata for a specific diagnosis. |
| `ambiguous-sign-in` stopped at investigation with `RuntimeError`. | Azure marked investigation `incomplete` with `max_output_tokens` after 350 output tokens. |
| `expired-window` expected Low and returned High. | Triage returned High again with zero validated correlation evidence IDs. |

The deployed version 2 triage prompt asked the model to infer the signal and
specified overlapping cases for missing change records and no approved change.
The application accepted a valid severity enum and valid citations even when
the classification disagreed with detection. Both version 2 agents used
prompt-only JSON. The client applied one 350-token ceiling to both roles and
collapsed incomplete and empty responses into a generic runtime error. The
historical log stored validation exception classes without error categories or
field names.
[Version 2 diagnostic replay](../../artifacts/foundry-v2-diagnostic-replay.json) · [Agent version verification](../../artifacts/foundry-agent-version-verification.json)

## Remediation

- The existing GPT-4.1 mini deployment is Global Standard, model version
  `2025-04-14`, with one request per minute and 1,000 tokens per minute. The
  adapter sets triage to 180 output tokens and investigation to 400. A single
  truncation retry can use up to 260 and 460 tokens, respectively. The default
  61-second interval applies across stages, retries and sequential cases in a
  runner. The CLI and dashboard each pace their own requests, so live runs
  sharing this deployment must be sequenced.
  [Verified Azure deployment limits](../../artifacts/foundry-deployment-quota.json)
- The authorized cloud change created version 3 of each existing prompt agent.
  Azure returned the expected instructions, strict JSON schemas and empty tool
  and skill lists for both. The schema uses Azure's supported subset. Local
  Pydantic validation retains required fields, length and array bounds, enum
  validation and rejection of extra fields. The workflow checks citation
  uniqueness and membership against canonical evidence IDs.
  [Foundry agent response format](https://learn.microsoft.com/en-us/azure/foundry/reference/rest/agents-get-agent-version) · [Azure schema constraints](https://learn.microsoft.com/en-us/azure/foundry/openai/how-to/structured-outputs)
- Detection supplies the validated correlation and correlated MFA fraud flag.
  Triage applies precedence in order. No cluster is Low. A cluster involving a
  standard account, an approved change, or unavailable change records is
  Medium. A privileged cluster with a verified absence of approval is High,
  rising to Critical when it includes a correlated MFA fraud report. Legacy
  `none` and `unknown` statuses are normalized in enrichment while fixtures,
  expected labels and evidence hashes are preserved.
- The workflow records the model's severity attempt and checks it against the
  same evidence-based policy used by the offline workflow. A disagreement
  triggers one retry without supplying the correct label. Persistent
  disagreements or invalid responses require manual review. The application
  publishes the model's validated prediction. Each attempt records only
  sanitized status, token counts, failure categories and known schema fields.
- Foundry receives synthetic data only. Free-form log notes stay out of the
  model payload. The agents remain advisory and tool-free. The local reviewer
  still authorizes the simulated action, and the case report marks model
  findings unverified. Both agent version 2 pins remain accessible for rollback
  with the prior application build.

## Live verification history

1. The initial version 3 targeted run passed 0 of 3. Azure returned HTTP 400
   before generation when the Responses request supplied a schema in addition
   to the pinned agent reference. The next run used the schema stored on the
   agent definition. [Initial targeted evaluation](../../artifacts/foundry-v3-targeted-evaluation.json)
2. With the definition-level schema, `nonprivileged-sign-in` passed with a
   complete investigation. `routine-sign-in` and `expired-window` still
   disagreed with the validated no-cluster result on both triage attempts. Both
   cases stopped for manual review. The handoff now includes an explicit
   description of the detector's result and the correlation prerequisite.
   [Definition-level targeted evaluation](../../artifacts/foundry-v3-targeted-definition-format.json)
3. With the explicit detector assessment, both `routine-sign-in` and
   `expired-window` returned Low and completed all six stages on the first
   attempt. Azure reported `json_schema` for all four model responses. Triage
   used 50 and 58 output tokens, and investigation used 85 and 95.
   [Targeted evaluation with detector assessment](../../artifacts/foundry-v3-targeted-correlation.json)
4. The first full version 3 evaluation passed 7 of 8. `nonprivileged-sign-in`
   recovered from High to Medium on its one triage retry. `ambiguous-sign-in`
   returned High on both attempts. The workflow recorded both predictions and
   stopped for manual review. All seven investigations that ran completed with
   valid structured responses. For correlated cases, the handoff now gives
   the account type and an explicit assessment of approved, missing, or
   unapproved change context. [First full evaluation](../../artifacts/foundry-v3-full-evaluation.json)
5. The enrichment change alone did not resolve the ambiguity. Version 3 triage
   completed twice with `json_schema` and classified the case High both times.
   The gate kept the case in manual review. A separate diagnostic confirmed
   that the model's rationale recognized uncertainty and privilege while it
   returned High.
   [Targeted change-context evaluation](../../artifacts/foundry-v3-targeted-change-context.json) · [Redacted rationale diagnostic](../../artifacts/foundry-v3-triage-reason-diagnostic.json)
6. The project rejected a separate developer-role message with HTTP 400. A
   read-only probe on version 3 triage returned Medium when the JSON handoff
   included the fixed first-match rubric. The local severity gate still
   compares the agent's prediction with the validated evidence and policy.
   [Developer-message probe](../../artifacts/foundry-v3-explicit-rubric-probe.json) · [Shared-rubric probe](../../artifacts/foundry-v3-shared-rubric-probe.json)
7. The complete targeted workflow then returned Medium for `ambiguous-sign-in`
   on the first triage attempt, completed investigation, and produced the
   report. Both agent responses used `json_schema`.
   [Targeted workflow with the shared rubric](../../artifacts/foundry-v3-targeted-shared-rubric.json)
8. An eight-case run with the shared rubric on every triage request passed
   7 of 8 on the first attempt. Both routine-sign-in triage responses contained
   empty citation arrays. Azure completed both JSON responses and local
   validation rejected each with `evidence_ids` too short. The release handoff
   includes the shared rubric for correlated cases and retains the explicit
   detector assessment for cases without a cluster. Schema recovery now sends
   sanitized error types and known fields with a reminder to cite supplied
   evidence even when no cluster qualifies.
   [Full evaluation with the unconditional rubric](../../artifacts/foundry-v3-final-evaluation.json)
9. The release run passed all eight workflows on the first attempt using
   triage version 3 and investigation version 3. All 16 model responses
   completed with `json_schema`, valid local contracts and accepted evidence
   references. No request required a retry or received a quota error. The run
   took about 16 minutes. The largest measured input-plus-output request was
   769 tokens for triage and 760 for investigation. The highest observed
   output usage was 69 tokens for triage and 124 for investigation.
   [Release evaluation](../../artifacts/foundry-v3-release-evaluation.json)

| Scenario | Expected | Observed | Workflow |
|---|---|---|---|
| `privileged-sign-in` | High | High | All six stages completed |
| `routine-sign-in` | Low | Low | All six stages completed |
| `nonprivileged-sign-in` | Medium | Medium | All six stages completed |
| `approved-maintenance` | Medium | Medium | All six stages completed |
| `ambiguous-sign-in` | Medium | Medium | All six stages completed |
| `untrusted-log` | High | High | All six stages completed |
| `expired-window` | Low | Low | All six stages completed |
| `confirmed-mfa-fraud` | Critical | Critical | All six stages completed |

## Local and security verification

| Check | Result |
|---|---|
| Installed Python 3.14.4 environment | 92 tests passed with 95.05% application and library line coverage. |
| Isolated Python 3.11.15 CI-style environment | 92 tests passed with 95.47% line coverage. Starlette emitted its TestClient dependency deprecation warning. |
| Offline evaluation | 8 of 8 passed. Severity agreement, precision, recall and grounded-link rate were all 100%. |
| Ruff, JavaScript syntax, and `git diff --check` | Passed. |
| Dependency and source checks | `pip check` passed. `pip-audit` reported no known vulnerabilities in the installed environment. Bandit reported no high-severity findings at medium or higher confidence in the application and library source. The credential-pattern scan returned no matches. |

Regression cases cover token truncation, invalid or fenced JSON, missing and
extra fields, empty output, failed responses, refusals, invalid citations,
rate-limit pacing, and severity precedence. They exercise the API's replay
lock and verify that unrecovered failures withhold the report. Approval tests
cover role separation, independent review and local-only simulation.
[Offline remediation evaluation](../../artifacts/foundry-remediation-offline-evaluation.json) · [Dependency audit](../../artifacts/foundry-remediation-dependency-audit.json) · [Source security scan](../../artifacts/foundry-remediation-source-security.json)

## Release decision

**GO for the synthetic competition demo** with the GPT-4.1 mini deployment and
both agents pinned to version 3. The release gates passed with 92 automated
tests, coverage above 80%, and 8 of 8 workflows in both offline and live
evaluation. The scoped security review identified no unresolved high or
critical findings. Both version 2 agents remain available for rollback.

The measured quality applies to eight synthetic fixtures. Citation validation
checks identity and membership, and analysts still assess the factual support
for model prose and decide what action to take. The existing deployment's
one-request-per-minute quota limits interactive and batch throughput.
