"""
eval/build_splits.py
────────────────────
Build `eval/splits.jsonl`: one role per case, with a hash of the held-out test
module and an automated check that no case holds two roles.

    cd api
    python -m eval.build_splits --out eval/splits.jsonl

ROLES
─────
  dev            the 30 cases already benchmarked four times. Kept intact so
                 every earlier measurement stays comparable. Tuning happens here.
  few_shot       30 cases curated as prompt examples (see eval/curation/).
  test           35 NEW questions from eval/datasets/orbhrm_heldout_test.py.
                 Never tuned on; `used_in` records every run that reads them.
  spare          usable golden cases held in reserve, deliberately unused.

WHY `reference-questionable` CASES ARE EXCLUDED FROM few_shot
─────────────────────────────────────────────────────────────
A few-shot example teaches a pattern. An example whose own reference SQL is
disputed teaches a disputed pattern, and the model cannot tell the difference.
Those cases stay in `spare` rather than becoming examples. Same reasoning
excludes `question-parameterised` cases, whose SQL carries bind placeholders
that are not executable as written.

THE ONE AUTHORISED OVERLAP
──────────────────────────
Known-failure records are derived from observed failures, and the only cases
this pipeline has been observed failing are the `dev` 30 (four runs on disk).
Rather than silently assign those cases a second role — which the
no-two-roles check would then have to ignore — the known-failure RECORDS live
in `eval/curation/known_failures.jsonl` and REFERENCE dev case ids. `splits.jsonl`
stays strictly one-role-per-case, and `known_failure_source` on each dev entry
marks which ones a record was written from. Authorised by the owner, 2026-10-22.
"""
from __future__ import annotations

import argparse
import hashlib
import importlib
import json
from pathlib import Path

# The 30 curated few-shot cases. Chosen for domain coverage (attendance, leave,
# present/absent, late, out-of-station, approval/cancel, employee, designation,
# division, annual/medical/casual leave), a spread of easy→hard, and — for the
# attendance cases — SQL that demonstrates day-level ledger reasoning.
FEW_SHOT_IDS = [
    # employee / organisation / designation / division
    "H01", "H02", "H22", "H25", "H27", "H33", "H34", "H57", "H59", "H65",
    # leave, including approval/cancel and per-category
    "H11", "H15", "H16", "H21", "H32", "H75", "H53", "H28",
    # present / absent
    "H18", "H74",
    # late / punctuality (day-level ledger, plus a padded-code join)
    "H70", "H20", "H24",
    # out-of-station duty
    "H05", "H30",
    # attendance calendar + scheduled days + overtime (day-level ledger)
    "H39", "H69", "H71",
    # payroll-error and data-quality shaped questions
    "H07", "H12",
]
# H48/H49/H50 (punctuality snapshots) and H54/H58 were the first picks for the
# day-level attendance slots and are deliberately NOT here: the no-two-roles
# build check rejected them because they carry `reference-questionable` or
# `question-parameterised`. H20/H24/H28/H07 replaced them, which also traded
# three 13k-character ledger monoliths for compact patterns that teach the same
# day-level reasoning without consuming the example budget.

EXCLUDE_FROM_FEW_SHOT_TAGS = {"reference-questionable", "question-parameterised"}


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--out", default="eval/splits.jsonl")
    ap.add_argument("--dev-ids",
                    default="eval/reports/era-hr-benchmark-2026-10-22/selected_30.json")
    args = ap.parse_args()

    golden = importlib.import_module("eval.datasets.orbhrm_golden")
    held = importlib.import_module("eval.datasets.orbhrm_heldout_test")

    usable = {c["id"]: c for c in golden.cases_for()}
    dev_ids = json.load(open(args.dev_ids, encoding="utf-8"))

    # Integrity of the selection itself, before anything is written.
    missing = [i for i in dev_ids if i not in usable]
    assert not missing, f"dev ids not in the usable golden set: {missing}"
    bad = [i for i in FEW_SHOT_IDS if i not in usable]
    assert not bad, f"few_shot ids not in the usable golden set: {bad}"
    clash = sorted(set(dev_ids) & set(FEW_SHOT_IDS))
    assert not clash, f"few_shot overlaps dev: {clash}"
    tainted = [i for i in FEW_SHOT_IDS
               if set(usable[i]["tags"]) & EXCLUDE_FROM_FEW_SHOT_TAGS]
    assert not tainted, (
        f"few_shot must not contain disputed or bind-parameterised references: {tainted}")
    assert len(FEW_SHOT_IDS) == len(set(FEW_SHOT_IDS)), "duplicate few_shot id"

    test_path = Path("eval/datasets/orbhrm_heldout_test.py")
    test_sha = hashlib.sha256(test_path.read_bytes()).hexdigest()

    rows: list[dict] = []
    for cid in sorted(dev_ids):
        c = usable[cid]
        rows.append(dict(case_id=cid, role="dev", source="orbhrm_golden",
                         question=c["question"], category=c["category"],
                         tags=c["tags"], ambiguous=False, used_in=[]))
    for cid in FEW_SHOT_IDS:
        c = usable[cid]
        rows.append(dict(case_id=cid, role="few_shot", source="orbhrm_golden",
                         question=c["question"], category=c["category"],
                         tags=c["tags"], ambiguous=False, used_in=[]))
    for c in held.cases_for():
        rows.append(dict(case_id=c["id"], role="test", source="orbhrm_heldout_test",
                         question=c["question"], category=c["difficulty"],
                         domain=c["domain"], tags=c["tags"],
                         ambiguous=bool(c["ambiguous"]), note=c["note"],
                         test_module_sha256=test_sha, used_in=[]))
    spare = sorted(set(usable) - set(dev_ids) - set(FEW_SHOT_IDS))
    for cid in spare:
        c = usable[cid]
        rows.append(dict(case_id=cid, role="spare", source="orbhrm_golden",
                         question=c["question"], category=c["category"],
                         tags=c["tags"], ambiguous=False, used_in=[]))

    # ── the automated no-two-roles check ────────────────────────────────────
    seen: dict[str, str] = {}
    conflicts = []
    for r in rows:
        prev = seen.get(r["case_id"])
        if prev and prev != r["role"]:
            conflicts.append((r["case_id"], prev, r["role"]))
        elif prev:
            conflicts.append((r["case_id"], prev, "DUPLICATE"))
        seen[r["case_id"]] = r["role"]
    if conflicts:
        raise SystemExit(f"ROLE CONFLICT: {conflicts}")

    out = Path(args.out)
    out.write_text("\n".join(json.dumps(r) for r in rows) + "\n", encoding="utf-8")

    counts: dict[str, int] = {}
    for r in rows:
        counts[r["role"]] = counts.get(r["role"], 0) + 1
    print(f"wrote {out}  ({len(rows)} cases, 0 role conflicts)")
    for k in ("dev", "few_shot", "test", "spare"):
        print(f"   {k:10} {counts.get(k,0)}")
    print(f"   test module sha256 {test_sha}")
    print(f"   spare: {' '.join(spare)}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
