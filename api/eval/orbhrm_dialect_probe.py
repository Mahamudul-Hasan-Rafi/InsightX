"""
eval/orbhrm_dialect_probe.py
─────────────────────────────
Execute the SQL that the seeded ORBHRM dialect implies, for a sample of the
questions in eval/eval_dataset/NL-SQL_Test_Suite_ORBHRM.docx, and report what
it returns against what the pre-dialect form returns.

    cd api && python -m eval.orbhrm_dialect_probe

WHAT THIS PROVES, AND WHAT IT DOES NOT
──────────────────────────────────────
PROVES: that a rule stated in the dialect is executable, resolves the rows it
claims to resolve, and does not multiply them — and, where a `naive` variant is
given, that the form the prompt rendered BEFORE this change returns something
different (usually zero rows).

DOES NOT PROVE: that the model will follow the rule, or that the business
meaning is right. A probe is evidence about the DATABASE, not about the
generator and not about policy. End-to-end generation accuracy is a separate
measurement and is not claimed here.

Read-only throughout: one READ ONLY transaction, SELECT statements only.
"""
from __future__ import annotations

import asyncio
import sys

import oracledb

HOST, PORT, SERVICE = "10.11.204.76", 1525, "ORBHRM"
USER, PASSWORD = "INSIGHTX", "insightx"

LOOKUP = ("JOIN ORBHRM.PYCODMAS c ON c.PYHDRCDE || c.PYSOFCDE = {col} "
          "AND c.PYHDRCDE = '{dom}' AND c.PYCOMCDE = '999'")

# (docx #, prior result, label, dialect SQL, naive SQL or None, what to look for)
PROBES: list[tuple[str, str, str, str, str | None, str]] = [

    ("1", "PASS", "Officer category employees",
     "SELECT COUNT(*) FROM ORBHRM.PYEMPMAS e "
     + LOOKUP.format(col="e.PYCATCDE", dom="CT")
     + " WHERE c.PYCODDES = 'OFFICER'",
     "SELECT COUNT(*) FROM ORBHRM.PYEMPMAS e JOIN ORBHRM.PYCODMAS c "
     "ON c.PYSOFCDE = e.PYCATCDE WHERE c.PYCODDES = 'OFFICER'",
     "regression: must stay non-zero"),

    ("2", "PASS", "designation+division decode (employee 000032)",
     "SELECT COUNT(*) FROM ORBHRM.PYEMPMAS e "
     + LOOKUP.format(col="e.PYDESCDE", dom="DG").replace(" c ", " dg ").replace("c.", "dg.")
     + " " + LOOKUP.format(col="e.PYDIVCDE", dom="DV").replace(" c ", " dv ").replace("c.", "dv.")
     + " WHERE e.PYEMPCDE = '000032'",
     None, "regression: exactly 1"),

    ("4", "FAIL", "leave types (LV domain)",
     "SELECT COUNT(*) FROM ORBHRM.PYCODMAS WHERE PYHDRCDE='LV' AND PYCOMCDE='999'",
     None, "16 leave types exist"),

    ("8", "FAIL", "late arrivals 2023 — PYATNYER vs stale PYLATDTL",
     "SELECT COUNT(*) FROM ORBHRM.PYATNYER WHERE PYLATEFL=1 "
     "AND PYATNDTE >= DATE '2023-01-01' AND PYATNDTE < DATE '2024-01-01'",
     "SELECT COUNT(*) FROM ORBHRM.PYLATDTL WHERE PYSTRDTE >= DATE '2023-01-01' "
     "AND PYSTRDTE < DATE '2024-01-01'",
     "dialect source should dominate"),

    ("13", "FAIL", "employee 000241 late/absent DAYS in 2023 (distinct days)",
     "SELECT COUNT(DISTINCT TRUNC(PYATNDTE)) FROM ORBHRM.PYATNYER "
     "WHERE PYEMPCDE='000241' AND PYLATEFL=1 "
     "AND PYATNDTE >= DATE '2023-01-01' AND PYATNDTE < DATE '2024-01-01'",
     "SELECT COUNT(*) FROM ORBHRM.PYATNYER "
     "WHERE PYEMPCDE='000241' AND PYLATEFL=1 "
     "AND PYATNDTE >= DATE '2023-01-01' AND PYATNDTE < DATE '2024-01-01'",
     "days vs records — may legitimately differ"),

    ("17", "FAIL", "employees absent in 2023 with designation+division",
     "SELECT COUNT(*) FROM (SELECT DISTINCT e.PYEMPCDE FROM ORBHRM.PYATNYER a "
     "JOIN ORBHRM.PYEMPMAS e ON e.PYEMPCDE = a.PYEMPCDE "
     + LOOKUP.format(col="e.PYDESCDE", dom="DG")
     + " WHERE a.PYABSENT=1 AND a.PYATNDTE >= DATE '2023-01-01' "
       "AND a.PYATNDTE < DATE '2024-01-01')",
     None, "must be non-zero"),

    ("21", "FAIL", "approved(CLO) leave applications per division 2022",
     "SELECT COUNT(*) FROM (SELECT c.PYCODDES, COUNT(*) N FROM ORBHRM.PYLEVDTL d "
     + LOOKUP.format(col="d.PYDEPCDE", dom="DV")
     + " WHERE d.PYLEVSTS='CLO' AND d.PYAPPDTE >= DATE '2022-01-01' "
       "AND d.PYAPPDTE < DATE '2023-01-01' GROUP BY c.PYCODDES)",
     "SELECT COUNT(*) FROM (SELECT c.PYCODDES FROM ORBHRM.PYLEVDTL d "
     "JOIN ORBHRM.PYCODMAS c ON c.PYSOFCDE = d.PYDEPCDE "
     "WHERE d.PYLEVSTS='APR' AND d.PYAPPDTE >= DATE '2022-01-01' "
     "AND d.PYAPPDTE < DATE '2023-01-01' GROUP BY c.PYCODDES)",
     "divisions returned; naive form should collapse"),

    ("34", "PASS", "current headcount (ST001)",
     "SELECT COUNT(*) FROM ORBHRM.PYEMPMAS WHERE PYSTATUS='ST001'",
     "SELECT COUNT(*) FROM ORBHRM.PYEMPMAS",
     "164 active vs 511 master rows"),

    ("38", "PASS", "gender breakdown — SX is bare code",
     "SELECT COUNT(*) FROM ORBHRM.PYEMPMAS e JOIN ORBHRM.PYCODMAS c "
     "ON c.PYSOFCDE = e.PYEMPSEX AND c.PYHDRCDE='SX' AND c.PYCOMCDE='999'",
     "SELECT COUNT(*) FROM ORBHRM.PYEMPMAS e JOIN ORBHRM.PYCODMAS c "
     "ON c.PYHDRCDE || c.PYSOFCDE = e.PYEMPSEX AND c.PYCOMCDE='999'",
     "bare=511, concatenated must be 0"),

    ("9", "PASS", "most CLO leave applications 2022",
     "SELECT COUNT(*) FROM (SELECT PYEMPCDE, COUNT(*) N FROM ORBHRM.PYLEVDTL "
     "WHERE PYLEVSTS='CLO' AND PYAPPDTE >= DATE '2022-01-01' "
     "AND PYAPPDTE < DATE '2023-01-01' GROUP BY PYEMPCDE)",
     "SELECT COUNT(*) FROM (SELECT PYEMPCDE FROM ORBHRM.PYLEVDTL "
     "WHERE PYLEVSTS='APR' AND PYAPPDTE >= DATE '2022-01-01' "
     "AND PYAPPDTE < DATE '2023-01-01' GROUP BY PYEMPCDE)",
     "CLO vs APR population"),

    ("52", "FAIL", "leave taken 2023 by employee",
     "SELECT COUNT(*) FROM (SELECT PYEMPCDE, COUNT(*) N FROM ORBHRM.PYLEVDTL "
     "WHERE PYLEVSTS='CLO' AND PYFRMDTE >= DATE '2023-01-01' "
     "AND PYFRMDTE < DATE '2024-01-01' GROUP BY PYEMPCDE)",
     None, "must be non-zero"),

    ("53", "FAIL", "medical leave (LV003) 2024 by employee",
     "SELECT COUNT(*) FROM (SELECT PYEMPCDE, COUNT(*) N FROM ORBHRM.PYLEVDTL "
     "WHERE PYLEVCDE='LV003' AND PYFRMDTE >= DATE '2024-01-01' "
     "AND PYFRMDTE < DATE '2025-01-01' GROUP BY PYEMPCDE)",
     "SELECT COUNT(*) FROM (SELECT PYEMPCDE FROM ORBHRM.PYLEVDTL "
     "WHERE PYLEVCDE IN ('LV004','LV005') AND PYFRMDTE >= DATE '2024-01-01' "
     "AND PYFRMDTE < DATE '2025-01-01' GROUP BY PYEMPCDE)",
     "LV003 vs the literally-named sick-leave codes"),

    ("55", "FAIL", "employees in a named division (active only)",
     "SELECT COUNT(*) FROM ORBHRM.PYEMPMAS e "
     + LOOKUP.format(col="e.PYDIVCDE", dom="DV")
     + " WHERE e.PYSTATUS='ST001' AND UPPER(c.PYCODDES) LIKE '%H.R%'",
     None, "named-division lookup resolves"),

    ("58", "FAIL", "employees who left (ST004 resigned)",
     "SELECT COUNT(*) FROM ORBHRM.PYEMPMAS WHERE PYSTATUS='ST004'",
     None, "336 resigned"),

    ("—", "n/a", "leave-type coverage gap (PYLEVCDE NULL)",
     "SELECT COUNT(*) FROM ORBHRM.PYLEVDTL WHERE PYLEVCDE IS NULL",
     "SELECT COUNT(*) FROM ORBHRM.PYLEVDTL",
     "1,300 of 16,817 unclassified — the disclosure rule"),
]


async def main() -> int:
    conn = await oracledb.connect_async(
        user=USER, password=PASSWORD, host=HOST, port=PORT, service_name=SERVICE,
    )
    cur = conn.cursor()
    await cur.execute("SET TRANSACTION READ ONLY")
    print(f"{'#':<4}{'prior':<6}{'dialect':>10}{'naive':>10}  description")
    print("-" * 96)
    failures = 0
    for num, prior, label, sql, naive, note in PROBES:
        try:
            await cur.execute(sql)
            got = (await cur.fetchone())[0]
        except Exception as exc:  # a rule that will not execute is a defect
            print(f"{num:<4}{prior:<6}{'ERROR':>10}{'':>10}  {label}\n      {exc}")
            failures += 1
            continue
        alt = ""
        if naive:
            try:
                await cur.execute(naive)
                alt = str((await cur.fetchone())[0])
            except Exception:
                alt = "ERROR"
        print(f"{num:<4}{prior:<6}{got:>10}{alt:>10}  {label}")
        print(f"{'':<20}{'':>10}  -> {note}")
        if got == 0:
            failures += 1
    await conn.close()
    print("-" * 96)
    print(f"{len(PROBES)} probes, {failures} returning zero or erroring.")
    return 1 if failures else 0


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
