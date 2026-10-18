# Attendance Queries — Checked Against the HR Attendance Excel

All SQL below runs against `PYACSLOG` (raw punches) plus the schedule tables. Each query was run against my copy of the database and compared with **both sheets** of `Attendance_Details_Jan_2024_to_Dec_2024 - Copy.xlsx`:
- the 2023 sheet: 112 employees;
- the 2024 sheet: 20 Software Engineering employees.

Every row of each sheet was checked, not one sample employee.

**How it was checked:**
- Each query was run on a local copy of your Oracle export.
- The SQL text in this file was translated mechanically, and only for the date functions: `DATE` literals, `TO_CHAR(...,'FMDAY')` and `CONNECT BY LEVEL`.
- It has **not** been run on your Oracle server yet. Please run Q13 and the Q8 per-employee query in Toad first.

**Rules every query uses** (they reproduce the Excel):
- **Day and punches:** day = `TRUNC(LOGDTIME)`; first and last punch of the day across all terminals.
- **Working day:** not Friday or Saturday, and not a `PYHOLTAB` holiday.
- **Employment window:** the employee is counted from `PYJOINDT` until `PYSTDATE` if their status is ST004, ST005, ST006 or ST010 (resigned, terminated, suspended, on hold). No employee has ST006 today, so including it changes nothing now; it keeps these queries consistent with the PYEMPMAS annotation.
- **Late:** a working day where the first punch is after `PYATTSDL.PYLATTIM` (SC001 schedule). Days covered by an `ABSENT_APPROVAL_APPLICATION` (any status) or a `PYMOVDTL` movement don't count as late.
- **Absent:** a working day inside the employment window with no punch, no `ABSENT_APPROVAL_APPLICATION` and no `PYLEVAPR` leave.
- **Present:** a working day with a punch, or covered by an `ABSENT_APPROVAL_APPLICATION`.
- **After 7 PM / after 9 PM:** last punch after 19:00 / 21:00, on **any** day, weekends included. The Excel's "Total Overtime Days (From 6:30 PM)" column also uses 19:00; it always equals "after 7 PM".

**To change the employee or the year:**
- The employee code appears **once**, in `p`.
- The year appears in the `DATE '…'` literals and in `CONNECT BY LEVEL <= 365` (366 for a leap year such as 2024). Most queries below are for 2023. N2, N3 and N6 are for 2024 and show the 2024 form: `DATE '2024-01-01'`, `DATE '2025-01-01'`, `LEVEL <= 366`.

---

# Part 1 — The six reference questions

## Q8. "What is the total number of late arrivals recorded across all employees in 2023?"

```sql
WITH daily_first AS (
  SELECT SUBSTR(EMPLCODE, 1, 6) AS emp, TRUNC(LOGDTIME) AS d, MIN(LOGDTIME) AS first_punch
  FROM PYACSLOG
  WHERE COMPCODE = '200' AND LOGDTIME >= DATE '2023-01-01' AND LOGDTIME < DATE '2024-01-01'
  GROUP BY SUBSTR(EMPLCODE, 1, 6), TRUNC(LOGDTIME)
)
SELECT COUNT(*) AS total_late_arrivals
FROM daily_first f
JOIN PYEMPMAS e ON e.PYCOMCDE = '200' AND e.PYEMPCDE = f.emp
JOIN PYATTSDL s ON s.PYCOMCDE = '200' AND s.PYSDLCDE = 'SC001' AND s.PYVLDFLG = 'Y'
               AND f.d BETWEEN s.PYSTRDTE AND s.PYENDDTE
WHERE f.first_punch > f.d + TO_NUMBER(SUBSTR(s.PYLATTIM, 1, 2)) / 24 + TO_NUMBER(SUBSTR(s.PYLATTIM, 3, 2)) / 1440
  AND f.d >= TRUNC(e.PYJOINDT)
  AND (e.PYSTATUS NOT IN ('ST004', 'ST005', 'ST006', 'ST010') OR f.d <= TRUNC(e.PYSTDATE))
  AND TO_CHAR(f.d, 'FMDAY', 'NLS_DATE_LANGUAGE=ENGLISH') NOT IN ('FRIDAY', 'SATURDAY')
  AND NOT EXISTS (SELECT 1 FROM PYHOLTAB h WHERE h.PYCOMCDE = '200' AND TRUNC(h.PYHOLDTE) = f.d)
  AND NOT EXISTS (SELECT 1 FROM ABSENT_APPROVAL_APPLICATION x WHERE x.COMPANY_CODE = '200'
                  AND x.EMPLOYEE_CODE = f.emp AND f.d BETWEEN TRUNC(x.ABSENT_FROM) AND TRUNC(x.ABSENT_TO))
  AND NOT EXISTS (SELECT 1 FROM PYMOVDTL m WHERE m.PYCOMCDE = '200'
                  AND m.PYEMPCDE = f.emp AND TRUNC(m.PYOUTTIM) = f.d);
```

**Expected result:** 1 row: **6,324**. For 2024: 8,657.

**Checked against the Excel:** 6,324 is correct. It is larger than the sheet's 3,695 because the sheet lists only the 112 employees still on the payroll when the report was made. The per-employee query below gives each sheet employee's late count **exactly** (112 of 112), and those 112 add up to **3,695**. The other 2,629 come from:
- **84 employees who have since left** (57 in 2023, 19 in 2024, 8 in 2025): 2,110 late days. They worked in 2023, so they count toward "all employees in 2023".
- **12 employees still active but not on the sheet:** 519 late days. They are 000128, 000166, 000174, 000203 (154), 000209, 000353, 000384, 000394 (111), 000399, 000429, 000449, 000454. Their divisions include PMO, Technical Dept. and Marketing, so they are probably the sheet's "few exceptions".

## Q8-b. "How many days was each employee late in 2023?" (check for Q8)

```sql
WITH daily_first AS (
  SELECT SUBSTR(EMPLCODE, 1, 6) AS emp, TRUNC(LOGDTIME) AS d, MIN(LOGDTIME) AS first_punch
  FROM PYACSLOG
  WHERE COMPCODE = '200' AND LOGDTIME >= DATE '2023-01-01' AND LOGDTIME < DATE '2024-01-01'
  GROUP BY SUBSTR(EMPLCODE, 1, 6), TRUNC(LOGDTIME)
)
SELECT e.PYEMPCDE, e.PYEMPNAM, COUNT(*) AS late_days
FROM daily_first f
JOIN PYEMPMAS e ON e.PYCOMCDE = '200' AND e.PYEMPCDE = f.emp
JOIN PYATTSDL s ON s.PYCOMCDE = '200' AND s.PYSDLCDE = 'SC001' AND s.PYVLDFLG = 'Y'
               AND f.d BETWEEN s.PYSTRDTE AND s.PYENDDTE
WHERE f.first_punch > f.d + TO_NUMBER(SUBSTR(s.PYLATTIM, 1, 2)) / 24 + TO_NUMBER(SUBSTR(s.PYLATTIM, 3, 2)) / 1440
  AND f.d >= TRUNC(e.PYJOINDT)
  AND (e.PYSTATUS NOT IN ('ST004', 'ST005', 'ST006', 'ST010') OR f.d <= TRUNC(e.PYSTDATE))
  AND TO_CHAR(f.d, 'FMDAY', 'NLS_DATE_LANGUAGE=ENGLISH') NOT IN ('FRIDAY', 'SATURDAY')
  AND NOT EXISTS (SELECT 1 FROM PYHOLTAB h WHERE h.PYCOMCDE = '200' AND TRUNC(h.PYHOLDTE) = f.d)
  AND NOT EXISTS (SELECT 1 FROM ABSENT_APPROVAL_APPLICATION x WHERE x.COMPANY_CODE = '200'
                  AND x.EMPLOYEE_CODE = f.emp AND f.d BETWEEN TRUNC(x.ABSENT_FROM) AND TRUNC(x.ABSENT_TO))
  AND NOT EXISTS (SELECT 1 FROM PYMOVDTL m WHERE m.PYCOMCDE = '200'
                  AND m.PYEMPCDE = f.emp AND TRUNC(m.PYOUTTIM) = f.d)
GROUP BY e.PYEMPCDE, e.PYEMPNAM
ORDER BY late_days DESC;
```

**Expected result:** 200 rows for 2023; top row 000203 Tauhidul Hoque, 154.

**Checked against the Excel:** For every employee on the 2023 sheet the count equals column N (Late Count). 112 of 112 match, totalling 3,695. The same query for 2024 matches all 20 rows of the 2024 sheet.

## Q13. "How many days was employee 000241 late in 2023, and how many days was he absent?"

```sql
WITH p AS (
  SELECT '000241' AS emp FROM dual
),
days AS (
  SELECT DATE '2023-01-01' + LEVEL - 1 AS d FROM dual CONNECT BY LEVEL <= 365
),
work_days AS (
  SELECT k.d, e.PYEMPCDE AS emp, s.PYLATTIM
  FROM days k
  JOIN PYEMPMAS e ON e.PYCOMCDE = '200' AND e.PYEMPCDE = (SELECT emp FROM p)
  JOIN PYATTSDL s ON s.PYCOMCDE = '200' AND s.PYSDLCDE = 'SC001' AND s.PYVLDFLG = 'Y'
                 AND k.d BETWEEN s.PYSTRDTE AND s.PYENDDTE
  WHERE k.d >= TRUNC(e.PYJOINDT)
    AND (e.PYSTATUS NOT IN ('ST004', 'ST005', 'ST006', 'ST010') OR k.d <= TRUNC(e.PYSTDATE))
    AND TO_CHAR(k.d, 'FMDAY', 'NLS_DATE_LANGUAGE=ENGLISH') NOT IN ('FRIDAY', 'SATURDAY')
    AND NOT EXISTS (SELECT 1 FROM PYHOLTAB h WHERE h.PYCOMCDE = '200' AND TRUNC(h.PYHOLDTE) = k.d)
),
punches AS (
  SELECT TRUNC(LOGDTIME) AS d, MIN(LOGDTIME) AS first_punch
  FROM PYACSLOG
  WHERE COMPCODE = '200' AND SUBSTR(EMPLCODE, 1, 6) = (SELECT emp FROM p)
    AND LOGDTIME >= DATE '2023-01-01' AND LOGDTIME < DATE '2024-01-01'
  GROUP BY TRUNC(LOGDTIME)
)
SELECT
  SUM(CASE WHEN pu.first_punch > w.d + TO_NUMBER(SUBSTR(w.PYLATTIM, 1, 2)) / 24 + TO_NUMBER(SUBSTR(w.PYLATTIM, 3, 2)) / 1440
            AND NOT EXISTS (SELECT 1 FROM PYMOVDTL m
                            WHERE m.PYCOMCDE = '200' AND m.PYEMPCDE = w.emp AND TRUNC(m.PYOUTTIM) = w.d)
           THEN 1 ELSE 0 END) AS late_days,
  SUM(CASE WHEN pu.d IS NULL
            AND NOT EXISTS (SELECT 1 FROM PYLEVAPR l
                            WHERE l.PYCOMCDE = '200' AND l.PYEMPCDE = w.emp
                              AND w.d BETWEEN TRUNC(l.PYSTRDTE) AND TRUNC(l.PYCLSDTE))
           THEN 1 ELSE 0 END) AS absent_days
FROM work_days w
LEFT JOIN punches pu ON pu.d = w.d
WHERE NOT EXISTS (SELECT 1 FROM ABSENT_APPROVAL_APPLICATION x
                  WHERE x.COMPANY_CODE = '200' AND x.EMPLOYEE_CODE = w.emp
                    AND w.d BETWEEN TRUNC(x.ABSENT_FROM) AND TRUNC(x.ABSENT_TO));
```

**Expected result:** 000241: **33 late, 1 absent**. With `'000161'` in `p`: 38 late, 0 absent. With `'000030'` and the year changed to 2024: 84 late, 1 absent.

**Checked against the Excel:** Run once for each employee on both sheets: late **and** absent match on **132 of 132** employee-years.

**Note:** **The previous version of this query was wrong**, and that was my mistake. It counted absences from 1 January even for people who joined later (or after they left), so 20 of the 112 employees in 2023 and 7 of the 20 in 2024 got inflated absent counts. This version applies the employment window. The old version also repeated the employee code in four places, so replacing it in only some of them gives a wrong answer; here it appears once, in `p`. This SQL is for 000241; to check 000161, change only the code in `p`.

## Q17. "For every employee absent at least once in 2023, show their designation and division."

```sql
WITH days AS (
  SELECT DATE '2023-01-01' + LEVEL - 1 AS d FROM dual CONNECT BY LEVEL <= 365
),
punch_days AS (
  SELECT DISTINCT SUBSTR(EMPLCODE, 1, 6) AS emp, TRUNC(LOGDTIME) AS d
  FROM PYACSLOG
  WHERE COMPCODE = '200' AND LOGDTIME >= DATE '2023-01-01' AND LOGDTIME < DATE '2024-01-01'
),
absent_days AS (
  SELECT e.PYEMPCDE AS emp, k.d
  FROM PYEMPMAS e
  JOIN days k ON k.d >= TRUNC(e.PYJOINDT)
             AND (e.PYSTATUS NOT IN ('ST004', 'ST005', 'ST006', 'ST010') OR k.d <= TRUNC(e.PYSTDATE))
  WHERE e.PYCOMCDE = '200'
    AND TO_CHAR(k.d, 'FMDAY', 'NLS_DATE_LANGUAGE=ENGLISH') NOT IN ('FRIDAY', 'SATURDAY')
    AND NOT EXISTS (SELECT 1 FROM PYHOLTAB h WHERE h.PYCOMCDE = '200' AND TRUNC(h.PYHOLDTE) = k.d)
    AND NOT EXISTS (SELECT 1 FROM punch_days pd WHERE pd.emp = e.PYEMPCDE AND pd.d = k.d)
    AND NOT EXISTS (SELECT 1 FROM ABSENT_APPROVAL_APPLICATION x WHERE x.COMPANY_CODE = '200'
                    AND x.EMPLOYEE_CODE = e.PYEMPCDE AND k.d BETWEEN TRUNC(x.ABSENT_FROM) AND TRUNC(x.ABSENT_TO))
    AND NOT EXISTS (SELECT 1 FROM PYLEVAPR l WHERE l.PYCOMCDE = '200'
                    AND l.PYEMPCDE = e.PYEMPCDE AND k.d BETWEEN TRUNC(l.PYSTRDTE) AND TRUNC(l.PYCLSDTE))
)
SELECT e.PYEMPCDE, e.PYEMPNAM,
       NVL(e.FUN_DESIG_NAME, dg.PYCODDES) AS designation,
       gr.PYCODDES AS division,
       COUNT(*) AS absent_days
FROM absent_days a
JOIN PYEMPMAS e ON e.PYCOMCDE = '200' AND e.PYEMPCDE = a.emp
LEFT JOIN PYCODMAS dg ON dg.PYCOMCDE = '999' AND dg.PYHDRCDE = 'DG' AND dg.PYHDRCDE || dg.PYSOFCDE = e.PYDESCDE
LEFT JOIN PYCODMAS gr ON gr.PYCOMCDE = '999' AND gr.PYHDRCDE = 'GR' AND gr.PYHDRCDE || gr.PYSOFCDE = e.PYGRDCDE
GROUP BY e.PYEMPCDE, e.PYEMPNAM, NVL(e.FUN_DESIG_NAME, dg.PYCODDES), gr.PYCODDES
ORDER BY e.PYEMPCDE;
```

**Expected result:** **85 rows** for 2023 (52 for 2024).

**Checked against the Excel:** Absent-day counts match the Excel for all 112 employees (2023) and all 20 (2024): every sheet employee with Absent > 0 appears with the same count, and nobody with 0 does. Division names match the 2024 sheet 20 of 20. Every row has a designation (85 of 85). Division and designation are the **current** values from PYEMPMAS. The 2023 sheet shows each person's 2023 division, and 66 of those 112 have moved since, so their names will differ.

**Note:** Designation is the job title, `PYEMPMAS.FUN_DESIG_NAME`, as the Excel shows it ("Senior Engineer, Software Engineering"). That column is filled for every current employee but empty for most former ones, so the query falls back to the `DG` code name (a rank such as "Executive") with `NVL`. The first version of this file used `FUN_DESIG_NAME` alone, which left 38 of the 85 rows blank. The `DG` name alone matched 0 of the 20 people on the 2024 sheet; `FUN_DESIG_NAME` matches 10 of 20. In each of the other 10, the Excel shows the next title up ("Senior Engineer" where the database has "Engineer"). That looks like promotions made after your database copy was taken, not a SQL issue.

## Q19. "For employees who were on the dual-shift schedule (SC002/SC003) during 2020, what was their average late-arrival count that year?"

No change. It can't be answered on this database: `PYACSLOG` starts on 1-Jan-2022, and the dual-shift table `PYATTSFT` ends in Oct-2020. Keep it excluded, or reword it to 2022 or later.

## Q24. "Which employees have both 'Excellent' English proficiency and more than 5 late arrivals in 2023?"

```sql
WITH daily_first AS (
  SELECT SUBSTR(EMPLCODE, 1, 6) AS emp, TRUNC(LOGDTIME) AS d, MIN(LOGDTIME) AS first_punch
  FROM PYACSLOG
  WHERE COMPCODE = '200' AND LOGDTIME >= DATE '2023-01-01' AND LOGDTIME < DATE '2024-01-01'
  GROUP BY SUBSTR(EMPLCODE, 1, 6), TRUNC(LOGDTIME)
)
SELECT e.PYEMPCDE, e.PYEMPNAM, COUNT(*) AS late_days
FROM daily_first f
JOIN PYEMPMAS e ON e.PYCOMCDE = '200' AND e.PYEMPCDE = f.emp
JOIN PYATTSDL s ON s.PYCOMCDE = '200' AND s.PYSDLCDE = 'SC001' AND s.PYVLDFLG = 'Y'
               AND f.d BETWEEN s.PYSTRDTE AND s.PYENDDTE
WHERE f.first_punch > f.d + TO_NUMBER(SUBSTR(s.PYLATTIM, 1, 2)) / 24 + TO_NUMBER(SUBSTR(s.PYLATTIM, 3, 2)) / 1440
  AND f.d >= TRUNC(e.PYJOINDT)
  AND (e.PYSTATUS NOT IN ('ST004', 'ST005', 'ST006', 'ST010') OR f.d <= TRUNC(e.PYSTDATE))
  AND TO_CHAR(f.d, 'FMDAY', 'NLS_DATE_LANGUAGE=ENGLISH') NOT IN ('FRIDAY', 'SATURDAY')
  AND NOT EXISTS (SELECT 1 FROM PYHOLTAB h WHERE h.PYCOMCDE = '200' AND TRUNC(h.PYHOLDTE) = f.d)
  AND NOT EXISTS (SELECT 1 FROM ABSENT_APPROVAL_APPLICATION x WHERE x.COMPANY_CODE = '200'
                  AND x.EMPLOYEE_CODE = f.emp AND f.d BETWEEN TRUNC(x.ABSENT_FROM) AND TRUNC(x.ABSENT_TO))
  AND NOT EXISTS (SELECT 1 FROM PYMOVDTL m WHERE m.PYCOMCDE = '200'
                  AND m.PYEMPCDE = f.emp AND TRUNC(m.PYOUTTIM) = f.d)
  AND EXISTS (SELECT 1 FROM PYEXTCUR x WHERE x.COMPCODE = '200' AND x.EMPLCODE = e.PYEMPCDE
              AND x.ACTVCODE = 'LG003' AND x.SPEAKFLG = 'E')
GROUP BY e.PYEMPCDE, e.PYEMPNAM
HAVING COUNT(*) > 5
ORDER BY late_days DESC;
```

**Expected result:** 2 rows: **000386 Mr. Md. Serajul Islam, 111** and **000016 Md. Tanver Chowdhury, 86**.

**Checked against the Excel:** The late counts come from the same verified rule as Q8-b. 000016's 86 matches the 2023 sheet. 000386 has left and is not on the sheet. The Excel has no language data, so the English part can't be checked.

**Note:** "Excellent English" is taken as `ACTVCODE = 'LG003'` (English) with **speaking** = 'E'. If any skill counts, 000023 and 000088 would also qualify on English; neither has more than 5 late days in 2023, so the answer doesn't change. Please confirm the definition with HR.

## Q29. "What is the average number of late arrivals in 2023, broken down by employee home district?"

```sql
WITH daily_first AS (
  SELECT SUBSTR(EMPLCODE, 1, 6) AS emp, TRUNC(LOGDTIME) AS d, MIN(LOGDTIME) AS first_punch
  FROM PYACSLOG
  WHERE COMPCODE = '200' AND LOGDTIME >= DATE '2023-01-01' AND LOGDTIME < DATE '2024-01-01'
  GROUP BY SUBSTR(EMPLCODE, 1, 6), TRUNC(LOGDTIME)
),
late_counts AS (
  SELECT f.emp, COUNT(*) AS late_days
  FROM daily_first f
  JOIN PYEMPMAS e ON e.PYCOMCDE = '200' AND e.PYEMPCDE = f.emp
  JOIN PYATTSDL s ON s.PYCOMCDE = '200' AND s.PYSDLCDE = 'SC001' AND s.PYVLDFLG = 'Y'
                 AND f.d BETWEEN s.PYSTRDTE AND s.PYENDDTE
  WHERE f.first_punch > f.d + TO_NUMBER(SUBSTR(s.PYLATTIM, 1, 2)) / 24 + TO_NUMBER(SUBSTR(s.PYLATTIM, 3, 2)) / 1440
    AND f.d >= TRUNC(e.PYJOINDT)
    AND (e.PYSTATUS NOT IN ('ST004', 'ST005', 'ST006', 'ST010') OR f.d <= TRUNC(e.PYSTDATE))
    AND TO_CHAR(f.d, 'FMDAY', 'NLS_DATE_LANGUAGE=ENGLISH') NOT IN ('FRIDAY', 'SATURDAY')
    AND NOT EXISTS (SELECT 1 FROM PYHOLTAB h WHERE h.PYCOMCDE = '200' AND TRUNC(h.PYHOLDTE) = f.d)
    AND NOT EXISTS (SELECT 1 FROM ABSENT_APPROVAL_APPLICATION x WHERE x.COMPANY_CODE = '200'
                    AND x.EMPLOYEE_CODE = f.emp AND f.d BETWEEN TRUNC(x.ABSENT_FROM) AND TRUNC(x.ABSENT_TO))
    AND NOT EXISTS (SELECT 1 FROM PYMOVDTL m WHERE m.PYCOMCDE = '200'
                    AND m.PYEMPCDE = f.emp AND TRUNC(m.PYOUTTIM) = f.d)
  GROUP BY f.emp
)
SELECT dc.PYCODDES AS home_district,
       COUNT(*) AS employees,
       ROUND(AVG(NVL(lc.late_days, 0)), 2) AS avg_late_arrivals
FROM PYEMPMAS e
JOIN PYCODMAS dc ON dc.PYCOMCDE = '999' AND dc.PYHDRCDE || dc.PYSOFCDE = e.PYCNTCDE
LEFT JOIN late_counts lc ON lc.emp = e.PYEMPCDE
WHERE e.PYCOMCDE = '200'
  AND e.PYJOINDT < DATE '2024-01-01'
  AND (e.PYSTATUS NOT IN ('ST004', 'ST005', 'ST006', 'ST010') OR e.PYSTDATE >= DATE '2023-01-01')
GROUP BY dc.PYCODDES
ORDER BY avg_late_arrivals DESC;
```

**Expected result:** **36 rows** (212 employees employed at some point in 2023); top: NILPHAMARI, 1 employee, 86.00.

**Checked against the Excel:** The Excel has no district column, so I ran the same query restricted to the 112 sheet employees. I compared it with the average of the sheet's own Late Count column, grouped by each employee's PYEMPMAS district. All 27 districts match exactly, both employee counts and averages.

**Note:** The average covers everyone employed at any point in 2023, counting 0 for those never late. To limit it to people still employed, add `AND e.PYSTATUS NOT IN ('ST004', 'ST005', 'ST010')` to the final WHERE.

# Part 2 — New questions built from the Excel columns

## N1. "How many working days was employee 000161 scheduled for in 2023, how many was she present, and what is her attendance rate?"

```sql
WITH p AS (
  SELECT '000161' AS emp FROM dual
),
days AS (
  SELECT DATE '2023-01-01' + LEVEL - 1 AS d FROM dual CONNECT BY LEVEL <= 365
),
work_days AS (
  SELECT k.d, e.PYEMPCDE AS emp
  FROM days k
  JOIN PYEMPMAS e ON e.PYCOMCDE = '200' AND e.PYEMPCDE = (SELECT emp FROM p)
  WHERE k.d >= TRUNC(e.PYJOINDT)
    AND (e.PYSTATUS NOT IN ('ST004', 'ST005', 'ST006', 'ST010') OR k.d <= TRUNC(e.PYSTDATE))
    AND TO_CHAR(k.d, 'FMDAY', 'NLS_DATE_LANGUAGE=ENGLISH') NOT IN ('FRIDAY', 'SATURDAY')
    AND NOT EXISTS (SELECT 1 FROM PYHOLTAB h WHERE h.PYCOMCDE = '200' AND TRUNC(h.PYHOLDTE) = k.d)
),
punch_days AS (
  SELECT DISTINCT TRUNC(LOGDTIME) AS d
  FROM PYACSLOG
  WHERE COMPCODE = '200' AND SUBSTR(EMPLCODE, 1, 6) = (SELECT emp FROM p)
    AND LOGDTIME >= DATE '2023-01-01' AND LOGDTIME < DATE '2024-01-01'
)
SELECT
  COUNT(*) AS scheduled_days,
  SUM(CASE WHEN w.d IN (SELECT d FROM punch_days)
             OR EXISTS (SELECT 1 FROM ABSENT_APPROVAL_APPLICATION x
                        WHERE x.COMPANY_CODE = '200' AND x.EMPLOYEE_CODE = w.emp
                          AND w.d BETWEEN TRUNC(x.ABSENT_FROM) AND TRUNC(x.ABSENT_TO))
           THEN 1 ELSE 0 END) AS present_days
FROM work_days w;
```

**Expected result:** 000161 (2023): **245 scheduled, 180 present** → 73.47%. 000030 (2024): 237 / 231 → 97.47%.

**Checked against the Excel:** Scheduled Working Days, Present (Days) and Attendance Rate (present ÷ scheduled) match on **132 of 132** employee-years.

## N2. "How many days was employee 000030 late in 2024, and how many late hours did that add up to?"

```sql
WITH p AS (
  SELECT '000030' AS emp FROM dual
),
days AS (
  SELECT DATE '2024-01-01' + LEVEL - 1 AS d FROM dual CONNECT BY LEVEL <= 366
),
work_days AS (
  SELECT k.d, e.PYEMPCDE AS emp, s.PYLATTIM, s.PYSTRTIM
  FROM days k
  JOIN PYEMPMAS e ON e.PYCOMCDE = '200' AND e.PYEMPCDE = (SELECT emp FROM p)
  JOIN PYATTSDL s ON s.PYCOMCDE = '200' AND s.PYSDLCDE = 'SC001' AND s.PYVLDFLG = 'Y'
                 AND k.d BETWEEN s.PYSTRDTE AND s.PYENDDTE
  WHERE k.d >= TRUNC(e.PYJOINDT)
    AND (e.PYSTATUS NOT IN ('ST004', 'ST005', 'ST006', 'ST010') OR k.d <= TRUNC(e.PYSTDATE))
    AND TO_CHAR(k.d, 'FMDAY', 'NLS_DATE_LANGUAGE=ENGLISH') NOT IN ('FRIDAY', 'SATURDAY')
    AND NOT EXISTS (SELECT 1 FROM PYHOLTAB h WHERE h.PYCOMCDE = '200' AND TRUNC(h.PYHOLDTE) = k.d)
),
punches AS (
  SELECT TRUNC(LOGDTIME) AS d, MIN(LOGDTIME) AS first_punch
  FROM PYACSLOG
  WHERE COMPCODE = '200' AND SUBSTR(EMPLCODE, 1, 6) = (SELECT emp FROM p)
    AND LOGDTIME >= DATE '2024-01-01' AND LOGDTIME < DATE '2025-01-01'
  GROUP BY TRUNC(LOGDTIME)
)
SELECT
  COUNT(*) AS late_days,
  ROUND(SUM((pu.first_punch - (w.d + TO_NUMBER(SUBSTR(w.PYSTRTIM, 1, 2)) / 24
                                   + TO_NUMBER(SUBSTR(w.PYSTRTIM, 3, 2)) / 1440)) * 24), 2) AS late_hours
FROM work_days w
JOIN punches pu ON pu.d = w.d
WHERE pu.first_punch > w.d + TO_NUMBER(SUBSTR(w.PYLATTIM, 1, 2)) / 24 + TO_NUMBER(SUBSTR(w.PYLATTIM, 3, 2)) / 1440
  AND NOT EXISTS (SELECT 1 FROM ABSENT_APPROVAL_APPLICATION x
                  WHERE x.COMPANY_CODE = '200' AND x.EMPLOYEE_CODE = w.emp
                    AND w.d BETWEEN TRUNC(x.ABSENT_FROM) AND TRUNC(x.ABSENT_TO))
  AND NOT EXISTS (SELECT 1 FROM PYMOVDTL m
                  WHERE m.PYCOMCDE = '200' AND m.PYEMPCDE = w.emp AND TRUNC(m.PYOUTTIM) = w.d);
```

**Expected result:** 000030 (2024): **84 days, 83.76 hours**. 000161 (2023): 38 days, 80.05 hours.

**Checked against the Excel:** Late Count matches on 132 of 132. Late Hours matches exactly on 127 of 132; the other 5 differ by exactly 0.01 hours (000217, 000319, 000358, 000456 in 2023; 000434 in 2024). That is the report tool rounding a value ending in …5 the other way; the SQL is not different.

**Note:** Late hours are measured from the shift **start** (`PYSTRTIM`, 09:30), not from the late cut-off. That is how the report computes them.

## N3. "On how many days did employee 000030 stay after 7 PM and after 9 PM in 2024, and how many overtime hours did that add up to?"

```sql
WITH p AS (
  SELECT '000030' AS emp FROM dual
),
daily AS (
  SELECT TRUNC(LOGDTIME) AS d, MAX(LOGDTIME) AS last_punch
  FROM PYACSLOG
  WHERE COMPCODE = '200' AND SUBSTR(EMPLCODE, 1, 6) = (SELECT emp FROM p)
    AND LOGDTIME >= DATE '2024-01-01' AND LOGDTIME < DATE '2025-01-01'
  GROUP BY TRUNC(LOGDTIME)
)
SELECT
  SUM(CASE WHEN dl.last_punch > dl.d + 19 / 24 THEN 1 ELSE 0 END) AS days_after_7pm,
  SUM(CASE WHEN dl.last_punch > dl.d + 21 / 24 THEN 1 ELSE 0 END) AS days_after_9pm,
  ROUND(SUM(CASE WHEN dl.last_punch > dl.d + 19 / 24
                 THEN (dl.last_punch - (dl.d + TO_NUMBER(SUBSTR(s.PYENDTIM, 1, 2)) / 24
                                             + TO_NUMBER(SUBSTR(s.PYENDTIM, 3, 2)) / 1440)) * 24
                 ELSE 0 END)) AS overtime_hours
FROM daily dl
JOIN PYATTSDL s ON s.PYCOMCDE = '200' AND s.PYSDLCDE = 'SC001' AND s.PYVLDFLG = 'Y'
               AND dl.d BETWEEN s.PYSTRDTE AND s.PYENDDTE;
```

**Expected result:** 000030 (2024): **154 days after 7 PM, 18 after 9 PM, 323 overtime hours**. 000161 (2023): 4, 0, 5.

**Checked against the Excel:** Days after 7 PM, Days after 9 PM, Total Overtime Days and Total Overtime Hours match on **132 of 132** employee-years. Overtime hours are rounded to whole hours, as in the Excel.

**Note:** Overtime hours = last punch − shift end (`PYENDTIM`), on the after-7 PM days only. Weekends count.

## N4. "List all employees who stayed after 9 PM on more than 5 days in 2023."

```sql
WITH daily_last AS (
  SELECT SUBSTR(EMPLCODE, 1, 6) AS emp, TRUNC(LOGDTIME) AS d, MAX(LOGDTIME) AS last_punch
  FROM PYACSLOG
  WHERE COMPCODE = '200' AND LOGDTIME >= DATE '2023-01-01' AND LOGDTIME < DATE '2024-01-01'
  GROUP BY SUBSTR(EMPLCODE, 1, 6), TRUNC(LOGDTIME)
)
SELECT e.PYEMPCDE, e.PYEMPNAM, COUNT(*) AS days_after_9pm
FROM daily_last lp
JOIN PYEMPMAS e ON e.PYCOMCDE = '200' AND e.PYEMPCDE = lp.emp
WHERE lp.last_punch > lp.d + 21 / 24
GROUP BY e.PYEMPCDE, e.PYEMPNAM
HAVING COUNT(*) > 5
ORDER BY days_after_9pm DESC;
```

**Expected result:** **22 rows** for 2023 (54 for 2024).

**Checked against the Excel:** Of the employees on the 2023 sheet, exactly the 16 whose "Days stayed after 9:00 PM" is above 5 appear, with the same counts. For 2024, the 6 such Software Engineering employees appear, with the same counts. The remaining rows are employees not on the sheets.

## N5. "Who were the 10 employees most often late in 2023?"

```sql
WITH daily_first AS (
  SELECT SUBSTR(EMPLCODE, 1, 6) AS emp, TRUNC(LOGDTIME) AS d, MIN(LOGDTIME) AS first_punch
  FROM PYACSLOG
  WHERE COMPCODE = '200' AND LOGDTIME >= DATE '2023-01-01' AND LOGDTIME < DATE '2024-01-01'
  GROUP BY SUBSTR(EMPLCODE, 1, 6), TRUNC(LOGDTIME)
)
SELECT e.PYEMPCDE, e.PYEMPNAM, COUNT(*) AS late_days
FROM daily_first f
JOIN PYEMPMAS e ON e.PYCOMCDE = '200' AND e.PYEMPCDE = f.emp
JOIN PYATTSDL s ON s.PYCOMCDE = '200' AND s.PYSDLCDE = 'SC001' AND s.PYVLDFLG = 'Y'
               AND f.d BETWEEN s.PYSTRDTE AND s.PYENDDTE
WHERE f.first_punch > f.d + TO_NUMBER(SUBSTR(s.PYLATTIM, 1, 2)) / 24 + TO_NUMBER(SUBSTR(s.PYLATTIM, 3, 2)) / 1440
  AND f.d >= TRUNC(e.PYJOINDT)
  AND (e.PYSTATUS NOT IN ('ST004', 'ST005', 'ST006', 'ST010') OR f.d <= TRUNC(e.PYSTDATE))
  AND TO_CHAR(f.d, 'FMDAY', 'NLS_DATE_LANGUAGE=ENGLISH') NOT IN ('FRIDAY', 'SATURDAY')
  AND NOT EXISTS (SELECT 1 FROM PYHOLTAB h WHERE h.PYCOMCDE = '200' AND TRUNC(h.PYHOLDTE) = f.d)
  AND NOT EXISTS (SELECT 1 FROM ABSENT_APPROVAL_APPLICATION x WHERE x.COMPANY_CODE = '200'
                  AND x.EMPLOYEE_CODE = f.emp AND f.d BETWEEN TRUNC(x.ABSENT_FROM) AND TRUNC(x.ABSENT_TO))
  AND NOT EXISTS (SELECT 1 FROM PYMOVDTL m WHERE m.PYCOMCDE = '200'
                  AND m.PYEMPCDE = f.emp AND TRUNC(m.PYOUTTIM) = f.d)
GROUP BY e.PYEMPCDE, e.PYEMPNAM
ORDER BY late_days DESC, e.PYEMPCDE
FETCH FIRST 10 ROWS ONLY;
```

**Expected result:** 000203 Tauhidul Hoque 154; 000149 Nadia Rashid 115; then three tied at 111 (000235, 000386, 000394); 000362 110; 000269 93; 000342 91; 000016 86; 000328 85.

**Checked against the Excel:** Built on the Q8-b counts, which match all 112 sheet rows. The 7 who are on the sheet (000149, 000235, 000362, 000269, 000342, 000016, 000328) have exactly these counts there. 000203 and 000394 are active but not on the sheet; 000386 has left.

## N6. "How many employees had at least one absence in 2024?"

```sql
WITH days AS (
  SELECT DATE '2024-01-01' + LEVEL - 1 AS d FROM dual CONNECT BY LEVEL <= 366
),
punch_days AS (
  SELECT DISTINCT SUBSTR(EMPLCODE, 1, 6) AS emp, TRUNC(LOGDTIME) AS d
  FROM PYACSLOG
  WHERE COMPCODE = '200' AND LOGDTIME >= DATE '2024-01-01' AND LOGDTIME < DATE '2025-01-01'
),
absent_days AS (
  SELECT e.PYEMPCDE AS emp, k.d
  FROM PYEMPMAS e
  JOIN days k ON k.d >= TRUNC(e.PYJOINDT)
             AND (e.PYSTATUS NOT IN ('ST004', 'ST005', 'ST006', 'ST010') OR k.d <= TRUNC(e.PYSTDATE))
  WHERE e.PYCOMCDE = '200'
    AND TO_CHAR(k.d, 'FMDAY', 'NLS_DATE_LANGUAGE=ENGLISH') NOT IN ('FRIDAY', 'SATURDAY')
    AND NOT EXISTS (SELECT 1 FROM PYHOLTAB h WHERE h.PYCOMCDE = '200' AND TRUNC(h.PYHOLDTE) = k.d)
    AND NOT EXISTS (SELECT 1 FROM punch_days pd WHERE pd.emp = e.PYEMPCDE AND pd.d = k.d)
    AND NOT EXISTS (SELECT 1 FROM ABSENT_APPROVAL_APPLICATION x WHERE x.COMPANY_CODE = '200'
                    AND x.EMPLOYEE_CODE = e.PYEMPCDE AND k.d BETWEEN TRUNC(x.ABSENT_FROM) AND TRUNC(x.ABSENT_TO))
    AND NOT EXISTS (SELECT 1 FROM PYLEVAPR l WHERE l.PYCOMCDE = '200'
                    AND l.PYEMPCDE = e.PYEMPCDE AND k.d BETWEEN TRUNC(l.PYSTRDTE) AND TRUNC(l.PYCLSDTE))
)
SELECT COUNT(DISTINCT emp) AS employees_with_absence
FROM absent_days;
```

**Expected result:** **52** (2023: 85).

**Checked against the Excel:** Uses the same absent-day rule as Q13 and Q17, which matches all 132 employee-years. For the 20 Software Engineering employees on the 2024 sheet, exactly the 3 with Absent > 0 (000030, 000385, 000434) are counted.

## N7. "How many days was employee 000161 on leave in 2023 (any leave type)?"

```sql
WITH p AS (
  SELECT '000161' AS emp FROM dual
),
days AS (
  SELECT DATE '2023-01-01' + LEVEL - 1 AS d FROM dual CONNECT BY LEVEL <= 365
)
SELECT
  NVL(SUM(CASE WHEN TO_CHAR(k.d, 'FMDAY', 'NLS_DATE_LANGUAGE=ENGLISH') NOT IN ('FRIDAY', 'SATURDAY')
            AND NOT EXISTS (SELECT 1 FROM PYHOLTAB h WHERE h.PYCOMCDE = '200' AND TRUNC(h.PYHOLDTE) = k.d)
           THEN 1 ELSE 0 END), 0) AS leave_working_days,
  COUNT(*) AS leave_calendar_days
FROM days k
WHERE EXISTS (SELECT 1 FROM PYLEVAPR l
              WHERE l.PYCOMCDE = '200' AND l.PYEMPCDE = (SELECT emp FROM p)
                AND k.d BETWEEN TRUNC(l.PYSTRDTE) AND TRUNC(l.PYCLSDTE));
```

**Expected result:** 000161 (2023): **65 working days** (87 calendar days). 000030 (2024): 8 and 8.

**Checked against the Excel:** This is the Excel's **On Leave (Days)** column. It counts every leave type, maternity and unpaid leave included, so it is larger than **Total Leave** (see N8). The two sheets count leave differently, and this query returns both:
- **2023 sheet:** working days (Fri/Sat and holidays excluded). `leave_working_days` matches 112 of 112.
- **2024 sheet:** calendar days. `leave_calendar_days` matches 20 of 20.

**Note:** Which one is HR policy? Pick one and drop the other column. Until then, use `leave_working_days` for 2023 and `leave_calendar_days` for 2024 if you want to match the reports.

## N8. "How many days of annual, medical, casual and special leave did employee 000161 take in 2023, and what is her leave utilisation?"

```sql
WITH p AS (
  SELECT '000161' AS emp FROM dual
),
days AS (
  SELECT DATE '2023-01-01' + LEVEL - 1 AS d FROM dual CONNECT BY LEVEL <= 365
),
leave_days AS (
  SELECT DISTINCT l.PYLEVCDE AS leave_type, k.d
  FROM days k
  JOIN PYLEVAPR l ON l.PYCOMCDE = '200' AND l.PYEMPCDE = (SELECT emp FROM p)
                 AND k.d BETWEEN TRUNC(l.PYSTRDTE) AND TRUNC(l.PYCLSDTE)
  -- working days only (2023 report). Delete these two lines to count calendar days (2024 report):
  WHERE TO_CHAR(k.d, 'FMDAY', 'NLS_DATE_LANGUAGE=ENGLISH') NOT IN ('FRIDAY', 'SATURDAY')
    AND NOT EXISTS (SELECT 1 FROM PYHOLTAB h WHERE h.PYCOMCDE = '200' AND TRUNC(h.PYHOLDTE) = k.d)
)
SELECT
  SUM(CASE WHEN leave_type = 'LV001' THEN 1 ELSE 0 END) AS annual_leave,
  SUM(CASE WHEN leave_type = 'LV003' THEN 1 ELSE 0 END) AS medical_leave,
  SUM(CASE WHEN leave_type = 'LV013' THEN 1 ELSE 0 END) AS casual_leave,
  SUM(CASE WHEN leave_type = 'LV002' THEN 1 ELSE 0 END) AS special_leave,
  SUM(CASE WHEN leave_type IN ('LV001', 'LV003', 'LV013', 'LV002') THEN 1 ELSE 0 END) AS total_leave,
  ROUND(SUM(CASE WHEN leave_type IN ('LV001', 'LV003', 'LV013', 'LV002') THEN 1 ELSE 0 END) / 44 * 100, 2) AS leave_utilization_pct
FROM leave_days;
```

**Expected result:** 000161 (2023): **annual 7, medical 0, casual 14, special 0, total 21, utilisation 47.73%**.

**Checked against the Excel:** Annual, Medical, Casual, Special, Total Leave and Leave Utilization match on **112 of 112** for 2023 (working-day basis). With the two marked lines deleted (calendar-day basis), all six match on **20 of 20** for 2024.

**Note:** **Total Leave** in the Excel is annual (LV001) + medical (LV003) + casual (LV013) + special *with pay* (LV002) only. Maternity, special without pay (LV014) and the other leave codes are left out. Utilisation = total ÷ 44 (the yearly entitlement: 20 + 14 + 10). For 000161, N7 says 65 days on leave and this says 21. Both are right: the other 44 working days were maternity (LV006) and special leave without pay (LV014).

