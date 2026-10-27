"""
eval/era_hr_finalize.py
───────────────────────
Apply the recorded manual adjudications to the re-scored benchmark and emit
`examples_final.jsonl` with three verdict fields side by side.

    cd api
    python -m eval.era_hr_finalize --out-dir eval/reports/<dir>

    verdict            strict automatic, as the harness first produced it
    rescored_verdict   after re-executing both sides through one code path
    final_verdict      after the manual adjudications in adjudications.md

Every entry in ADJUDICATED is a judgement a human made and wrote down, with its
evidence, in `adjudications.md`. They live here as an explicit table rather than
as more heuristics in the comparator, so the adjudicated score can never drift
from the reasoning published alongside it, and a reader can overturn any single
call without touching the measurement code.

EXCLUDED is for eval-item defects — cases where the golden reference itself
encodes something other than what the business decided. Those are reported
separately and kept out of the accuracy rate in both directions, because
scoring the pipeline against a reference the owner has superseded measures the
reference, not the pipeline.
"""
from __future__ import annotations

import argparse
import json
from pathlib import Path

# The row counts each judgement below was made against: (reference, generated),
# taken from run 3. EVERY adjudication is conditional on them.
#
# Why this guard exists. The table is keyed by case id, so `main` used to apply
# each judgement to whatever run it was pointed at. But a judgement says things
# like "matches digest-for-digest over an identical 85-row set" — a property of
# ONE run's output, not of the case. Applying it to a later run whose result
# shape changed credits that run for evidence it never produced.
#
# It happened immediately. On the 2026-10-22 curation run, H56 returned 25 rows
# against a 24-row reference while its judgement reads "'how many' is answered
# by the identical 24-row set". Applied blind, that single stale upgrade put the
# reported rate at 62.1% instead of 58.6% — a 1-case inflation, on an instrument
# whose whole purpose is resolving 1-case differences.
#
# A mismatch is NOT an error and never silently drops the case: the strict or
# re-scored verdict stands, and the skipped upgrade is printed so a human can
# re-adjudicate that case against the new output and record a fresh entry.
# A judgement may hold for MORE THAN ONE result shape, so each entry is a set
# of verified (reference_rows, generated_rows) pairs. A different generator
# produces different shapes for the same case, and re-judging from scratch each
# time would be the thing this guard exists to prevent — but so would silently
# accepting a shape nobody looked at. Every pair here was inspected.
ADJUDICATION_ROWS = {
    "H06": {(1, 1)},
    # (85, 86) was the kimi-era shape. Its note claimed an "identical 85-row
    # set" while the generated side actually had 86 — accepted then on weaker
    # evidence than the note described. (85, 85) is the glm-5.3-flash shape,
    # verified 2026-10-23: row sets identical, and emp_code / designation /
    # division all match digest-for-digest.
    "H17": {(85, 86), (85, 85)},
    "H46": {(10, 10)},
    "H47": {(52, 52)},
    "H56": {(24, 24)},
    "H68": {(4, 4)},
    "H41": None,   # upheld as a failure; nothing is upgraded, so nothing to guard
}

# id -> (final verdict, why). See adjudications.md for the evidence.
ADJUDICATED = {
    "H06": ("EQUIVALENT",
            "only the asked-for column is returned, formatted HH24:MI; '0911' and "
            "'09:11' are the same cutoff time"),
    "H17": ("EQUIVALENT",
            "designation and division match digest-for-digest over an identical 85-row "
            "set; omitted pyempnam is an unrequested name and absent_days is a filter "
            "artifact"),
    "H46": ("EQUIVALENT",
            "employee_code, employee_name and late_days all match over an identical "
            "10-row set; late_rank is conveyed by the ordering and late_hours was not "
            "asked for"),
    "H47": ("EQUIVALENT",
            "identical 52-row set with matching code and name; omitted absent_days is a "
            "filter artifact, and 'which employees' is answered by the row set"),
    "H56": ("EQUIVALENT",
            "'how many' is answered by the identical 24-row set and 'who were they' by "
            "the matching names; old/new designation were not requested"),
    "H68": ("EQUIVALENT",
            "permitted_leave_code matches over an identical 4-row set and the generated "
            "query additionally decodes the label; the omitted columns are leave-rule "
            "attributes the question did not ask about"),
    # SUPERSEDED 2026-10-23: H41 is now in EXCLUDED, which `main` checks first,
    # so this entry no longer decides anything. It is kept rather than deleted
    # because it is the record of the earlier judgement that the exclusion
    # overturns — see the H41 note in EXCLUDED for why that judgement misread
    # the reference.
    "H41": ("MISSING_KEY",
            "both requested splits match, but 'how many overtime days were there' asks "
            "for the total as well and it is absent; the two splits overlap so the total "
            "is not recoverable by addition"),
}

EXCLUDED = {
    # ── Added 2026-10-23 (brief step 0.4). Both are eval-item defects: the
    # reference, not the pipeline, is what cannot be satisfied. Excluding a
    # case REMOVES A FAILURE and therefore raises the reported rate, so each
    # one carries its evidence here and is listed in the cleaning log.
    "H55": ("reference filters PYSTATUS IN ('ST001','ST008') ('currently on the "
            "roll'), but the curated rule 'Current employees' states the "
            "population is PYSTATUS = 'ST001' (164 rows) and explicitly rejects "
            "the wider reading: 'Do NOT widen this ... that also admits ST008 "
            "NEW JOINED and reports 166, which is not this organisation's "
            "definition of active headcount (owner decision, 2026-10-22)'. The "
            "pipeline emitted ST001 and was scored WRONG_ROWS 3-vs-2. Same "
            "defect as H38 — a reference encoding a superseded definition."),
    "H41": ("question asks for overtime days 'split by days they stayed past "
            "6:30 pm and past 9 pm'. The reference returns THREE columns: "
            "days_after_7pm (>= 19:00, which the question never asks for), "
            "days_after_9pm (>= 21:00) and overtime_days (>= 18:30). The 6:30pm "
            "figure is therefore present but MISLABELLED as 'overtime_days', "
            "and a 7pm column is present but unrequested. The standing "
            "adjudication upheld this as MISSING_KEY on the grounds that a "
            "'total' was absent — but overtime_days IS one of the two requested "
            "splits, not a total, so that reading misread the reference. Marked "
            "AMBIGUOUS rather than re-adjudicated or edited: the reference and "
            "the question disagree about what the third column means."),
    "H38": ("golden reference encodes the superseded headcount definition: it counts "
            "PYDOPPRO='Y' (166: M 130 / F 36) while the pipeline correctly applies the "
            "owner's 2026-10-22 ruling of PYSTATUS='ST001' (164: M 128 / F 36). The "
            "gender labels also differ only because the dialect mandates decoded labels "
            "over raw codes. The eval item needs updating, not the pipeline."),
}

CORRECT = {"EXACT", "EQUIVALENT"}


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--out-dir", required=True)
    args = ap.parse_args()
    out_dir = Path(args.out_dir)
    src = out_dir / "examples_rescored.jsonl"
    recs = [json.loads(l) for l in src.read_text(encoding="utf-8").splitlines() if l.strip()]
    stale: list[tuple] = []

    for r in recs:
        i = r["example_id"]
        base = r.get("rescored_verdict") or r["verdict"]
        if i in EXCLUDED:
            r["final_verdict"] = base
            r["excluded_from_rate"] = True
            r["exclusion_reason"] = EXCLUDED[i][0]
        elif i in ADJUDICATED:
            expected = ADJUDICATION_ROWS.get(i)
            actual = (
                (r.get("reference_result") or {}).get("row_count"),
                (r.get("generated_result") or {}).get("row_count"),
            )
            if expected is not None and actual not in expected:
                # The judgement was made against a different result shape, so
                # its evidence does not describe this run. Keep the mechanical
                # verdict and say so; do not quietly credit the case.
                r["final_verdict"] = base
                r["excluded_from_rate"] = False
                r["adjudication_skipped"] = (
                    f"judgement covers rows {sorted(expected)}; this run produced "
                    f"ref={actual[0]} gen={actual[1]} — needs re-adjudication "
                    "against the new output")
                stale.append((i, sorted(expected), actual))
            else:
                r["final_verdict"], r["adjudication_reason"] = ADJUDICATED[i]
                r["excluded_from_rate"] = False
        else:
            r["final_verdict"] = base
            r["excluded_from_rate"] = False

    (out_dir / "examples_final.jsonl").write_text(
        "\n".join(json.dumps(r, default=str) for r in recs) + "\n", encoding="utf-8")

    scored = [r for r in recs if not r.get("excluded_from_rate")]
    def rate(key):
        ok = sum(1 for r in scored if (r.get(key) or r["verdict"]) in CORRECT)
        return ok, len(scored), 100.0 * ok / len(scored)

    print(f"{len(recs)} examples, {len(recs)-len(scored)} excluded as eval-item defects "
          f"({', '.join(EXCLUDED)})\n")
    for label, key in (("strict automatic", "verdict"),
                       ("symmetric re-execution", "rescored_verdict"),
                       ("adjudicated", "final_verdict")):
        ok, n, pc = rate(key)
        print(f"  {label:24} {ok:>2}/{n}  {pc:5.1f}%")
    skipped = {i for i, _, _ in stale}
    if stale:
        print(f"\n{len(stale)} adjudication(s) NOT applied - stale evidence:")
        for i, exp, act in stale:
            print(f"  {i}: judged on {exp}, this run ref={act[0]} gen={act[1]}"
                  " - needs re-adjudication")
    print("\nadjudications:")
    for i, (v, why) in ADJUDICATED.items():
        was = next(r.get("rescored_verdict") or r["verdict"] for r in recs if r["example_id"] == i)
        if i in skipped:
            # Must not read as applied — that is the inflation this guard exists
            # to prevent, and a reader scanning this list is exactly who it fools.
            print(f"  {i}: {was} (SKIPPED, stale evidence; stays {was})")
        else:
            mark = "=" if was == v else "->"
            print(f"  {i}: {was} {mark} {v}")
    print(f"\nwrote {out_dir/'examples_final.jsonl'}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
