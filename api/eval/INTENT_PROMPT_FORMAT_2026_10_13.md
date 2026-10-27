# Live intent prompt-format probe — 2026-10-13

## Question and method

Would Markdown section headings, JSON context, or YAML context improve the
current intent classifier over its plain-rule prompt and XML-escaped context?
The paired runner in `intent_prompt_ab.py` replayed the same cases through four
formats in rotating order. The route taxonomy, field definitions, examples,
clipping limits, JSON output schema, normalization, escalation and verifier were
held constant. JSON/YAML contexts were decoded from the existing clipped XML
projection, then serialized with standard libraries; a round-trip test verifies
the values. The candidate prompts existed only inside the evaluation process.
No production prompt or route was changed.

The main run selected 20 reviewed cases from `intent_gold.jsonl` to cover data,
schema, follow-up, correction and saved-result actions. These were live model
calls through tenant `InsightX`, with **only the lightweight intent model**
overridden to OpenRouter `ibm-granite/granite-4.2-8b` for the experiment. The
tenant verifier and real classifier orchestration remained in use. The same
baseline and Markdown/XML pair was repeated with reverse starting order.
Eight separately designed cases in `intent_format_challenges.jsonl` exercised
introductions, filter widening and clarification answers. Their labels are
designed expectations, not reviewed production gold. The benchmark invokes the
classifier and its deterministic frontend, **not** the upper reaction/domain
gates, SQL generator, datasource or chat UI.

## Results

| Run and format | Route correct | Relation correct | Valid lightweight output | Verifier calls |
| --- | ---: | ---: | ---: | ---: |
| Reviewed 20, current | 20/20 | 19/20 | 20/20 | 6 |
| Reviewed 20, Markdown + tagged context | 20/20 | 20/20 | 20/20 | 6 |
| Reviewed 20, Markdown + JSON context | 20/20 | 18/20 | 20/20 | 7 |
| Reviewed 20, Markdown + YAML context | 20/20 | 20/20 | 20/20 | 6 |
| Repeat 20, current | 20/20 | 19/20 | 20/20 | 6 |
| Repeat 20, Markdown + tagged context | 20/20 | 20/20 | 20/20 | 6 |
| Designed 8, each of four formats | 8/8 | 7/8 | 8/8 | 0 |

The recurring difference was C022, “do the same for 2022”: both current-prompt
passes chose `new_topic`; both Markdown/tagged passes chose the expected
`follow_up`. On the first 20-case pass, JSON context also missed C036 (“now by
division”): its lightweight decision was correct, but a route escalation's
verifier changed the relation to `new_topic`. This is an orchestration effect,
not proof that JSON itself caused the error. The first pass's p50 end-to-end
latencies were 1,313 ms (current), 1,311 ms (Markdown/tagged), 1,485 ms
(Markdown/JSON) and 1,379 ms (Markdown/YAML); p90 ranged from 9.3 to 12.8
seconds. On the repeat, Markdown/tagged p90 rose to 39 seconds from a small
number of slow verifier calls. These timings do not establish a format speed
ranking.

The designed widening case P005, “Show the same count for all employees,”
failed relation in **every** format: `new_topic/drop` instead of
`follow_up/drop`. The earlier measure is needed, but the employee restriction
must be removed. This is an architectural limit, not a serialization problem:
`classifier._rule_filters_dropped` forces a dependent relation with `drop` to
`new_topic`, while `context_policy.sql_history_for` exposes either no history
for `new_topic` or the current topic's history for `follow_up`. That safety
choice prevents a known employee-filter leak. A future fix needs a selective
projection of the earlier measure without its restriction, with a test through
question resolution and SQL generation; changing only the prompt would not
make that case safe.

## Configured local-model pilot

The actual configured lightweight model is local `granite4.1:3b` with a
30-second inference budget. On two cases × four formats, **all eight
lightweight calls timed out**; the tenant verifier supplied final routes.
Therefore those final labels cannot measure how format affects the local model.
The tenant's Ollama host was reachable and listed `granite4.1:3b`. Its model
load/queue state during each call was not measured. The process-level default
Ollama URL points to a different host, so checking only the local CLI or that
default would misdiagnose model availability. An attempted q4-tag control
was unavailable on the tenant host and is excluded from the comparison.

## Interpretation and next decision

Markdown headings with the existing escaped context are the most promising
candidate in this **small selected set**, but a one-case gain is not enough to
ship a production prompt change. JSON did not outperform the current context;
YAML tied Markdown/tagged on the 20 selected cases but shares the P005 failure.
The 65-case reviewed dataset was not completed as a four-format scorecard, and
upper-gate recall was not tested. A preliminary larger replay was stopped after
detecting a candidate-template conversion bug; its output is excluded. The
corrected prompt conversion is covered by `test_intent_prompt_ab.py`.

Before a production decision, run the full reviewed set on the actual target
model when it is responding within budget, repeat it, and examine route,
relation, filter retention, escalation, latency and per-case regressions. A
format change cannot repair the local timeouts or the `follow_up/drop` context
gap. Raw per-case files (ignored by Git) are
`eval/results/intent_prompt_ab_cloud_20_20261013.json`,
`intent_prompt_ab_cloud_20_repeat_20261013.json`,
`intent_prompt_ab_challenges_20261013.json`, and
`intent_prompt_ab_pilot_20261013.json`.
