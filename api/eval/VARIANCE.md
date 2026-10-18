# Measurement variance — what this harness can and cannot resolve

**Read this before drawing a conclusion from any accuracy delta.**

---

## The finding

Two full `--repeat 3` runs, **identical code**, ninety minutes apart:

| Run | Configuration | Accuracy |
| --- | --- | --- |
| Gate | annotation cap 240 | **75.86%** (22/29) |
| Re-baseline | annotation cap 240 | **68.97%** (20/29) |

**Same commit. Same model (`z-ai/glm-5.2`). Same golden set. Same repeat count.
A 6.9-point spread.**

For scale, that gap is larger than any single change measured in this project.

---

## What it invalidates

Three conclusions were drawn and reported before this replication. None survives:

| Claim | Basis | Status |
| --- | --- | --- |
| "Annotation compaction gained +10 points" | one gate run vs the stored baseline | ❌ unsupported — identical code spans 68.97–75.86% |
| "Cap 240 beats cap 160 by 6.9 points" | 75.86% vs 68.97% | ❌ unsupported — cap 160 also measured 68.97% |
| "The effect reverses between 240 and 160" | the same two runs | ❌ a mechanism story fitted to noise |

The last one is the instructive failure. A plausible causal account was written —
*"trimming verbosity helps, trimming meaning hurts, and the boundary is here"* —
and committed to a source comment as though measured. It may even be true. It
was not established, and it read as established. **A tidy explanation is not
evidence, and attaching one to a noisy result makes the result more persuasive
without making it more true.**

---

## Why `--repeat 3` was not enough

`--repeat 3` scores the **majority outcome** across three trials per case,
which was added precisely because single runs were unreadable. It helps, and it
is not sufficient.

The reason is that a case near 50% stability contributes a near-coin-flip to the
majority vote. Earlier stability sampling measured P10 at **67%** across three
trials, and P16, P17, P23, P24 and P25 have each flipped between runs. With
~29 scored cases, a handful of unstable ones moving together is a multi-point
swing in the headline — exactly what was observed.

Majority-of-3 narrows the distribution; it does not centre it tightly enough to
resolve a 5-point effect.

---

## Where the non-determinism comes from

`temperature=0` does **not** make this pipeline deterministic:

- **Cloud provider routing.** OpenRouter dispatches the same model id to
  different upstream providers, whose sampling, quantisation and tokenisation
  differ. The same question has produced materially different SQL across
  consecutive runs — in one instance a clean minimal query, in another the same
  query with an unrequested `status='A'` filter and an extra lookup join.
- **Retry paths amplify it.** A borderline generation that trips the syntax,
  critic or shape gate takes a different route on each run, and the regenerated
  SQL differs again.
- **Few-shot retrieval shifts.** The example pool is ranked by cosine similarity
  over a store that grows with use, so the injected examples are not fixed
  across time.

---

## Practical rules

1. **Do not report a delta under ~7 points as a result.** That is the observed
   run-to-run spread on identical code. Anything smaller is indistinguishable
   from noise at the current repeat count.
2. **"Zero regressions" remains meaningful.** It is a weaker claim than an
   accuracy gain and survives the variance: no gated change has broken a case
   that previously passed, across every gate run in this project.
3. **Prefer structural verification over the headline number.** Several changes
   here are independently verifiable and do not depend on the accuracy metric at
   all — join-edge dedup visible in logs (`10 edges -> 4 unique`), column types
   visible in the rendered DDL, the semantic critic's caught filter quoted in its
   own verdict, P16 fixed and confirmed in isolation. Those hold regardless of
   what the percentage does on a given afternoon.
4. **Replicate before believing.** The 75.86% would have been reported as a
   headline result had the baseline not been re-stamped afterwards. The
   re-stamp was the accident that caught it.

---

## What would make this harness able to resolve small effects

Roughly in order of cost:

- **More repeats.** 5–10 trials per case instead of 3. Linear cost: a
  `--repeat 3` run over 30 cases already takes ~75 minutes, so this is
  expensive but requires no new work.
- **A larger golden set.** 29 scored cases is a small denominator — one case is
  3.4 points. Adding cases across the other datasources (HR, AI DB) both widens
  coverage and shrinks the per-case impact. The harness is already
  datasource-agnostic.
- **Report a confidence interval, not a point estimate.** The runner has
  per-case trial outcomes and could emit a range instead of a single percentage,
  making the uncertainty visible in the scorecard rather than discovered later.
- **Pin the provider.** If OpenRouter routing is a large share of the variance,
  constraining it (or running a local model) would shrink the spread at the cost
  of flexibility. Note an earlier attempt at provider pinning via
  `require_parameters` 404'd every request — see the comment in
  `app/core/llm_factory.py` before retrying.

---

## Current honest state

**Stored baseline: 68.97% (20/29), `z-ai/glm-5.2`, annotation cap 240,
`--repeat 3`.**

That is the number future gates compare against. It is one sample from a
distribution whose spread is at least ±7 points — treat it as such.

---

## ORBHRM suite (added with the ORBHRM accuracy plan, Phase A)

**There is no valid ORBHRM baseline yet.** 26 of the 31 original runs in
`HR-DB_NL-SQL Test Queries.md` predate relationship population, and seven cases
carried fabricated (copy-pasted) results. The repaired suite lives in
`eval/datasets/orbhrm_golden.py`.

The runner now measures the noise floor directly instead of assuming it: with
`--repeat N` every scorecard reports per-trial accuracy mean / min / max, the
spread between them (`noise_floor_pp`), and per-case flip counts, and
`--compare` prints **NOT MEASURABLE** for any delta inside that spread. The EKYC
"at least ±7 points" figure above is a lower bound for EKYC only — ORBHRM's
spread must be measured on its own:

```bash
.venv/Scripts/python.exe -m eval.verify_golden --suite orbhrm
.venv/Scripts/python.exe -m eval.runner --suite orbhrm --retrieval-only
.venv/Scripts/python.exe -m eval.runner --suite orbhrm --repeat 3 --baseline
```

Record the measured `noise_floor_pp` here once the first baseline exists.

`--retrieval-only` is the tool for changes smaller than the noise floor:
retrieval recall is near-deterministic, so Recall@K / MRR / bridge recall move
cleanly where end-to-end accuracy cannot.
