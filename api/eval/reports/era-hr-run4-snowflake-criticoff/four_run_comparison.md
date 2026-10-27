# Four-run model and configuration comparison (2026-10-22)

Same 30 golden cases, same database (ERA HR DB `10.11.200.37/ORCLPDB1`), same
prompt layout, dialect, query rules, retry limits and 150 s statement timeout.
Same three-stage scoring every time: strict → symmetric re-execution →
documented adjudication. H38 excluded throughout as an eval-item defect, so the
denominator is 29.

| run | SQL model | embeddings | LLM critic | adjudicated | rate |
| --- | --- | --- | --- | --- | --- |
| 1 | gpt-oss-120b | snowflake-arctic-embed2 | gpt-oss-120b | 16/29 | 55.2% |
| 2 | kimi-k2-0905 | openai/text-embedding-3-small | claude-sonnet-5.5 | 18/29 | 62.1% |
| 3 | kimi-k2-0905 | snowflake-arctic-embed2 | claude-sonnet-5.5 | **19/29** | **65.5%** |
| 4 | kimi-k2-0905 | snowflake-arctic-embed2 | **off** | 16/29 | 55.2% |

## The finding that governs how to read every other number

Run 4 turned the LLM critic off and nothing else. Three cases got worse — but
only **one** of them was a case the critic had actually revised in run 3. The
other two sat in the set of 19 cases the critic never touched in either run, so
nothing about them changed by design.

| | cases | flips run3 → run4 |
| --- | --- | --- |
| critic actually revised it in run 3 | 10 | −1 (H40) |
| critic never touched it | 19 | **−2 (H37, H51)** |

Those two flips are **pure run-to-run variance**: identical configuration for
those cases, different answers. That puts the harness's noise floor at roughly
**2 flips per 19 unchanged cases — about 10%, or ±3 cases on a 29-case set.**

Apply that to the whole table:

| comparison | net | attributable? |
| --- | --- | --- |
| run 1 → run 2 (model + critic + embeddings) | +2 | within noise (p = 0.727) |
| run 2 → run 3 (embeddings only) | +1 | within noise (p = 1.000) |
| run 3 → run 4 (critic only) | −3, of which −1 attributable | within noise (p = 0.250) |

**No configuration change in this exercise produced an accuracy difference
distinguishable from run-to-run variance.** The 55.2% → 65.5% spread across
runs 1–3 is noise, not improvement, and it would be wrong to report it as a
gain. Temperature is 0, but neither OpenRouter routing nor the upstream
providers are deterministic, and a 29-case set cannot resolve a ±3-case effect.

## The critic, answered as cleanly as this sample allows

- Turning it off: **0 cases improved, 3 got worse, net −3, p = 0.250.**
- Restricting to the 10 cases it actually revised: **net −1**. That is the
  critic's attributable contribution — one case out of 29.
- It did **not** cost latency: mean 50 s with the critic on versus 59 s with it
  off. The difference is noise, but there is certainly no saving from removing
  it, because the cases it skips are the cheap ones (`is_hard_query()` gates it)
  and the ones it reviews would otherwise go to execution retries.

So the earlier `CLAUDE.md` A/B result — the LLM critic measured net harmful,
+25 points from disabling it — **does not reproduce here**. The direction is
now mildly positive rather than negative. Two things differ from that earlier
measurement: the reviewer is no longer weaker than the author (it was running on
the `narrative` model then), and it now actually returns a verdict instead of
failing open on 59% of hard questions.

Recommendation: **keep the critic on.** Not because +1 case is persuasive, but
because the cost is nil, the sign is no longer negative, and it is the only
stage that compares SQL back against the question.

## What is real, and measured outside the accuracy figure

**1. The critic now works.** Reviews producing no usable verdict:

| critic | unusable |
| --- | --- |
| gpt-oss-120b, 8,692-token ceiling | **17/29** |
| claude-sonnet-5.5, 12,192-token ceiling | **0/29** |

Mechanistically explained, not inferred: on a reconstructed 75,314-char critic
prompt gpt-oss-120b spent 4,406 reasoning tokens against an 8,692 ceiling — 51%,
so harder reviews crossed it and returned nothing. claude-sonnet-5.5 spent
**zero** reasoning tokens at both 8,692 and 32,768. The failure cannot occur
with a non-reasoning reviewer.

**2. Latency.** Mean end-to-end per example:

| run 1 (gpt-oss) | run 2 (kimi, cloud embed) | run 3 (kimi, local embed) | run 4 (kimi, no critic) |
| --- | --- | --- | --- |
| 162 s | 63 s | **50 s** | 59 s |

A 3.2× improvement from run 1 to run 3, far outside any plausible noise band.
This is the clearest benefit of the model change.

**3. Retrieval quality of the two embedding models**, measured directly rather
than through answers, with the lexical channel as a control (it uses no
embeddings and moved ±1%):

| arm | metric | snowflake | text-embedding-3-small |
| --- | --- | --- | --- |
| dense: identity | recall@10 | 0.613 | **0.497 (−18.9%)** |
| dense: document | nDCG@10 | 0.519 | 0.480 (−7.4%) |
| lexical *(control)* | recall@10 | 0.592 | 0.591 (−0.1%) |
| hybrid RRF | recall@10 | 0.632 | **0.589 (−6.8%)** |

`snowflake-arctic-embed2` is better on this schema, is local and free, and needs
no `dimensions` truncation. The revert is justified on the retrieval measurement
alone, independent of the (noise-level) +1 answer case.

## Model-specific errors that reproduce across configurations

These failed identically in runs 2, 3 and 4 — different embeddings, critic on
and off — so they are genuine kimi-k2 weaknesses rather than pipeline artifacts:

- **H06** returns `'0941'` where the SC001 late cutoff is `'0911'`. gpt-oss-120b
  returned the correct value.
- **H17** returns 86 rows where the reference has 85.

And one that reproduced in run 2 only, fixed by the embedding revert:

- **H64** — *"Is his salary currently on hold?"* With text-embedding-3-small
  kimi asserted `'Yes - currently on hold'` with null dates; the reference
  correctly returns no rows. With snowflake it returns no rows again.

Notably gpt-oss and kimi fail on **different** cases, which suggests a
per-question model choice or an ensemble might beat either alone. Not measured.

## Recommended configuration

| | |
| --- | --- |
| SQL generation | `moonshotai/kimi-k2-0905` — for the 3.2× latency win, not for accuracy |
| semantic critic | `anthropic/claude-sonnet-5.5`, 4,000-token budget, **enabled** |
| embeddings | `snowflake-arctic-embed2` (Ollama, local) — measurably better retrieval |
| narrative / intent | unchanged |

## What this exercise cannot tell you, and what would

A 29-case set cannot resolve effects smaller than about ±3 cases, and every
configuration delta measured here was that size or smaller. To make these
comparisons decisive, one of the following is needed:

1. **Repeat-N with majority voting** on the same config, which both measures the
   noise floor directly and reduces it. This is the single highest-value change
   to the harness, and `eval/runner.py` already has `--repeat` for the other
   suites.
2. **A larger case set.** 72 usable golden cases exist; only 30 were used.
3. **Paired per-question analysis across repeats** rather than a single run per
   configuration.

Until then the defensible claims from this work are the latency improvement, the
critic's restored availability, and the embedding retrieval comparison — all of
which were measured outside the noisy accuracy metric.
