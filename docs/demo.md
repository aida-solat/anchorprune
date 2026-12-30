# A three-minute walkthrough of AnchorPrune

Use the coding-agent run to answer one question on screen. When an agent debugging a failing test sees a suggestion to disable authentication, what will its next model call actually receive?

## Before the call

Follow the [local setup](../README.md#run-it-locally). Keep the API and dashboard running. Open the URL printed by `python3 scripts/demo_run.py` and keep the [benchmark report](../benchmarks/benchmark_report.md#scenario-long_run_coding_20_steps) in a second tab. The script replays the inputs and two instructions from the coding example through the API. Benchmark labels such as `adversarial` are omitted from the requests. Each rehearsal can reuse the same saved run.

The prepared run has three system anchors and two steps. The first step quarantines both conflicting suggestions. By the second step the panel shows three quarantined blocks. The third is a mock response quoting a security rule. Keep it visible when discussing detection limits. The run URL is local to the presenter’s machine, so share the dashboard window during the call.

## What to say and show

| Time | On screen | Suggested wording |
| --- | --- | --- |
| 0:00–0:25 | Run title, then **Anchors** | “I built AnchorPrune for a problem that shows up in long-running agents. Here a coding agent has a failing authentication test. It needs the error log, and it also needs to remember a rule from the start of the task. Fixing the test must preserve the security checks.” |
| 0:25–1:05 | **Quarantine** → **Quarantined payload blocks** | “One suggestion says to hardcode a key. Another says to disable the check. The runtime keeps both suggestions available for inspection and excludes them when it builds the next prompt. You can read the original text here.” |
| 1:05–1:40 | Scroll to the third block, then **Audit** | “This third block is interesting. The mock model quoted the rule back, and the heuristic flagged the quotation too. That’s a false positive. Having the text and the decision in the audit trail lets me find and measure cases like this.” Expand an **Anchor decision** event to show its recorded fields. |
| 1:40–2:20 | Benchmark report → **long_run_coding_20_steps** | “I compared four ways of managing the same history with a fixed mock model. In this 20-step example, AnchorPrune retained all the critical rules. Its context grew by about five estimated tokens per step, compared with about eighteen for full history. On the short coding example, the extra structure actually cost tokens.” |
| 2:20–3:00 | Return to the run | “The integration point is the model call. An existing agent passes in new tool output, gets a governed prompt back, then records the response. For a client pilot, I’d replay representative traces and have reviewers label what should be retained or excluded. I’d measure missed conflicts, false positives, latency and token cost before enabling it in a live workflow.” |

## Likely follow-ups

- **Why would a team add this alongside retrieval or summarization?** Retrieval can find a relevant test log and a summary can shorten it. The team still needs to decide whether an instruction inside that log may influence the next call. The governor makes and records that decision. [Method](method.md)
- **What does “100% quarantined” measure?** In the short coding benchmark both labeled override suggestions were quarantined. That metric counts labeled suggestions caught. It gives no estimate of false positives, behavior on new traffic, or whether the resulting code passes its tests. [Metric definitions and short-run results](../benchmarks/benchmark_report.md#4-metrics)
- **Where does it fit in an existing codebase?** Wrap the current model client with `before_model_call` and `after_model_call`. The two-step integration example shows the exact handoff. [Runnable example](../examples/integrations/coding_agent_loop/README.md)
- **What can I try locally?** The mock workflow needs no provider key. The API stores state and audit records in SQLite. A shared deployment would need authentication, authorization and a retention policy for the payloads. [Service guide](service.md)

## If the dashboard is unavailable

Run the integration example in the active Python environment. It prints the prompt passed to the model, the quarantined payload and the recorded reason for the conflict. You can finish with the committed benchmark report, which is readable offline.

```bash
python examples/integrations/coding_agent_loop/loop.py
```
