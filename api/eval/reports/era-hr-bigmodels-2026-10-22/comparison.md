# Model comparison — gpt-oss-120b vs the "big shot" stack (2026-10-22)

Same 30 golden cases, same database (ERA HR DB `10.11.200.37/ORCLPDB1`), same
prompt layout, same dialect and query rules, same retry limits, same 150 s
statement timeout, same three-stage scoring (strict → symmetric re-execution →
documented adjudication). H38 excluded from both as an eval-item defect, so the
denominator is 29.

| | baseline | new |
| --- | --- | --- |
| SQL generation | `openai/gpt-oss-120b` | `moonshotai/kimi-k2-0905` |
| semantic critic | `openai/gpt-oss-120b` (purpose `sql`) | `anthropic/claude-sonnet-5.5` (pinned override) |
| critic output budget | 500 (+8192 headroom = 8,692) | 4,000 (+8192 = 12,192) |
| embeddings | `snowflake-arctic-embed2` (Ollama, 1024) | `openai/text-embedding-3-small` (OpenRouter, 1536→1024) |
| narrative / intent | gpt-oss-120b / gemini-2.5-flash | unchanged |

## Headline

| Scoring stage | gpt-oss-120b | kimi + sonnet | delta |
| --- | --- | --- | --- |
| strict automatic | 7/29 — 24.1% | 10/29 — 34.5% | +3 |
| symmetric re-execution | 10/29 — 34.5% | 11/29 — 37.9% | +1 |
| **adjudicated** | **16/29 — 55.2%** | **18/29 — 62.1%** | **+2** |

## The flip table, which is what actually matters

| | n | cases |
| --- | --- | --- |
| wrong → right | 5 | H04, H40, H44, H51, H73 |
| right → wrong | 3 | H06, H17, H64 |
| net | **+2** | |

**McNemar exact two-sided p = 0.727.** The accuracy difference is **not
statistically significant** on this sample. Eight cases changed outcome out of
29, five one way and three the other — that is the signature of noise around a
small net movement, not of a better generator. A +6.9 percentage-point headline
on 29 items should not be read as "kimi-k2 is more accurate"; the defensible
statement is that the two models are indistinguishable in accuracy here, and the
run moved two cases.

## What IS unambiguous

| | gpt-oss-120b | new stack | change |
| --- | --- | --- | --- |
| critic reviews with no usable verdict | **17/29** | **0/29** | eliminated |
| mean end-to-end latency | 162 s | **63 s** | **2.6× faster** |

The critic result is a clean, mechanistically-explained win. Probed on a
reconstructed 75,314-char critic prompt, gpt-oss-120b spent 4,406 reasoning
tokens against an 8,692 ceiling — roughly 51%, so harder reviews crossed it and
returned nothing. claude-sonnet-5.5 spent **zero** reasoning tokens at both
8,692 and 32,768 ceilings. The failure mode cannot occur with a non-reasoning
reviewer. Verdict mix is now meaningful: `pass` 13, `verified_fix` 4,
`fail_final` 3, `skipped_simple` 3, `skipped_budget` 1.

## By domain (adjudicated)

| Domain | gpt-oss | kimi | change |
| --- | --- | --- | --- |
| leave | 3/8 | **6/8** | **+3** |
| attendance | 4/8 | 5/8 | +1 |
| absent | 4/6 | 3/6 | −1 |
| employee | 5/7 | 4/7 | −1 |

Leave was the baseline's worst domain and is where almost all the gain sits.

## The embedding change made retrieval worse

Measured on the same proxy gold set, before the re-ranker. The **lexical channel
is the control** — it uses no embeddings, and it moved ±1%, which is what
validates the rest of the table.

| arm | metric | snowflake | text-embedding-3-small | delta |
| --- | --- | --- | --- | --- |
| dense: document | nDCG@10 | 0.519 | 0.480 | **−7.4%** |
| dense: document | MRR | 0.559 | 0.518 | −7.3% |
| dense: identity | recall@10 | 0.613 | 0.497 | **−18.9%** |
| dense: identity | nDCG@10 | 0.569 | 0.480 | −15.8% |
| lexical *(control)* | recall@10 | 0.592 | 0.591 | −0.1% |
| hybrid RRF | recall@10 | 0.632 | 0.589 | **−6.8%** |
| pipeline final set | recall@10 | 0.613 | 0.613 | 0.0% |

The regression concentrates in the **identity/heading** channel, i.e. short
text, which is consistent with Matryoshka truncation from 1536 to 1024 losing
information where `snowflake-arctic-embed2` is natively trained at 1024 for
retrieval. The final table set is unchanged at 0.613 because the re-ranker and
appends absorbed the difference — which is also further evidence that stage is
doing little useful work.

**Recommendation: revert the embedding model to `snowflake-arctic-embed2`.** It
is free, local, and measurably better on this schema. Keep the `dimensions`
plumbing, which is correct and now lets any Matryoshka model be selected safely.

## The three regressions, by character

These matter more than their count, because two are confident-wrong rather than
merely incomplete:

- **H64** — *"Is Mohammad Nazim Ullah's salary currently on hold, and since
  when?"* The reference returns **no rows** (he is not on hold). kimi returned
  one row asserting `current_hold_status = 'Yes - currently on hold'` with null
  start and end dates. gpt-oss correctly returned nothing. A fabricated
  affirmative is the worst failure shape in this whole set.
- **H06** — the SC001 late-arrival cutoff is `0911`. kimi returned **`0941`**.
  gpt-oss returned the right value (formatted `09:11`). A wrong number on an
  "easy" case.
- **H17** — 86 rows where the reference has 85: one employee too many.

Against those, the five gains are solid: **H44** now returns `late_days=84,
late_hours=83.76` exactly (gpt-oss had both wrong), and **H73** returns the
identical top-10 with identical counts (gpt-oss returned a different ten).

## Verdict

Taken together: the model swap bought a **large latency win (2.6×)** and, via
the critic change, **restored a semantic defence that was silently absent on 59%
of hard questions**. It did **not** buy a demonstrable accuracy improvement
(p = 0.727), and the embedding half of the change was actively harmful to
retrieval and should be reverted. "Bigger model" did not mean "more accurate"
here; it meant faster, and — for the reviewer specifically — reliable.
