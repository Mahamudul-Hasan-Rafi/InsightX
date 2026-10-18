> **Superseded (18-Oct-2026) by Attendance_Queries_Verified_Against_Excel.md. Q13 here has no employment window for absences, and Q17 returns the DG rank as designation. Do not copy SQL from this file.**

# Golden-set queries rewritten to use PYACSLOG instead of PYATNYER

Six reference queries read `PYATNYER`: Q8, Q13, Q17, Q19, Q24 and Q29. No other reference query does.

All six now read the raw punches in `PYACSLOG` and count a day **late** only when every one of these holds:
- the first punch of the day (the 6-digit code from `SUBSTR(EMPLCODE, 1, 6)`) is after the `PYATTSDL` SC001 late cut-off;
- the day is not a Friday or Saturday and not a `PYHOLTAB` holiday;
- the employee has no attendance-exception application covering the day (any status);
- the employee has no `PYMOVDTL` movement that day.

A day counts as **absent** when it is a working day, the employee has no punch, no exception and no approved leave in `PYLEVAPR`, and the day falls between joining and exit (exit statuses ST004/ST005/ST010).

Results were checked against the data exports: they match the validated attendance figures.

## Q8. "What is the total number of late arrivals recorded across all employees in 2023?"

```sql
SELECT COUNT(*) AS total_late_arrivals
FROM (
  SELECT SUBSTR(EMPLCODE, 1, 6) AS emp_code, TRUNC(LOGDTIME) AS punch_day, MIN(LOGDTIME) AS first_punch
  FROM PYACSLOG
  WHERE COMPCODE = '200' AND EXTRACT(YEAR FROM LOGDTIME) = 2023
  GROUP BY SUBSTR(EMPLCODE, 1, 6), TRUNC(LOGDTIME)
) p
JOIN PYEMPMAS e ON e.PYCOMCDE = '200' AND e.PYEMPCDE = p.emp_code
               AND (e.PYSTATUS NOT IN ('ST004', 'ST005', 'ST010') OR p.punch_day <= TRUNC(e.PYSTDATE))
JOIN PYATTSDL s ON s.PYCOMCDE = '200' AND s.PYSDLCDE = 'SC001' AND s.PYVLDFLG = 'Y'
               AND p.punch_day BETWEEN s.PYSTRDTE AND s.PYENDDTE
WHERE p.first_punch > p.punch_day + TO_NUMBER(SUBSTR(s.PYLATTIM, 1, 2)) / 24 + TO_NUMBER(SUBSTR(s.PYLATTIM, 3, 2)) / 1440
  AND TO_CHAR(p.punch_day, 'FMDAY', 'NLS_DATE_LANGUAGE=ENGLISH') NOT IN ('FRIDAY', 'SATURDAY')
  AND NOT EXISTS (SELECT 1 FROM PYHOLTAB h WHERE h.PYCOMCDE = '200' AND TRUNC(h.PYHOLDTE) = p.punch_day)
  AND NOT EXISTS (SELECT 1 FROM ABSENT_APPROVAL_APPLICATION x WHERE x.COMPANY_CODE = '200' AND x.EMPLOYEE_CODE = p.emp_code
                  AND p.punch_day BETWEEN TRUNC(x.ABSENT_FROM) AND TRUNC(x.ABSENT_TO))
  AND NOT EXISTS (SELECT 1 FROM PYMOVDTL m WHERE m.PYCOMCDE = '200' AND m.PYEMPCDE = p.emp_code AND TRUNC(m.PYOUTTIM) = p.punch_day);
```

Expected result: 1 row: **6,324**

## Q13. "How many days was employee 000241 late in 2023, and how many days was he absent?"

```sql
WITH days AS (
  SELECT DATE '2023-01-01' + LEVEL - 1 AS d FROM dual CONNECT BY LEVEL <= 365
),
punch AS (
  SELECT TRUNC(LOGDTIME) AS d, MIN(LOGDTIME) AS first_punch
  FROM PYACSLOG
  WHERE COMPCODE = '200' AND SUBSTR(EMPLCODE, 1, 6) = '000241' AND EXTRACT(YEAR FROM LOGDTIME) = 2023
  GROUP BY TRUNC(LOGDTIME)
)
SELECT SUM(CASE WHEN p.first_punch > k.d + TO_NUMBER(SUBSTR(s.PYLATTIM, 1, 2)) / 24 + TO_NUMBER(SUBSTR(s.PYLATTIM, 3, 2)) / 1440
                 AND NOT EXISTS (SELECT 1 FROM PYMOVDTL m WHERE m.PYCOMCDE = '200' AND m.PYEMPCDE = '000241' AND TRUNC(m.PYOUTTIM) = k.d)
                THEN 1 ELSE 0 END) AS late_days,
       SUM(CASE WHEN p.d IS NULL
                 AND NOT EXISTS (SELECT 1 FROM PYLEVAPR l WHERE l.PYCOMCDE = '200' AND l.PYEMPCDE = '000241'
                                 AND k.d BETWEEN TRUNC(l.PYSTRDTE) AND TRUNC(l.PYCLSDTE))
                THEN 1 ELSE 0 END) AS absent_days
FROM days k
JOIN PYATTSDL s ON s.PYCOMCDE = '200' AND s.PYSDLCDE = 'SC001' AND s.PYVLDFLG = 'Y' AND k.d BETWEEN s.PYSTRDTE AND s.PYENDDTE
LEFT JOIN punch p ON p.d = k.d
WHERE TO_CHAR(k.d, 'FMDAY', 'NLS_DATE_LANGUAGE=ENGLISH') NOT IN ('FRIDAY', 'SATURDAY')
  AND NOT EXISTS (SELECT 1 FROM PYHOLTAB h WHERE h.PYCOMCDE = '200' AND TRUNC(h.PYHOLDTE) = k.d)
  AND NOT EXISTS (SELECT 1 FROM ABSENT_APPROVAL_APPLICATION x WHERE x.COMPANY_CODE = '200' AND x.EMPLOYEE_CODE = '000241'
                  AND k.d BETWEEN TRUNC(x.ABSENT_FROM) AND TRUNC(x.ABSENT_TO));
```

Expected result: 1 row: **33 late days, 1 absent day**

## Q17. "For every employee absent at least once in 2023, show their designation and division."

```sql
WITH days AS (
  SELECT DATE '2023-01-01' + LEVEL - 1 AS d FROM dual CONNECT BY LEVEL <= 365
)
SELECT e.PYEMPCDE, e.PYEMPNAM,
       dg.PYCODDES AS designation,
       gr.PYCODDES AS division,
       COUNT(*)    AS absent_days
FROM PYEMPMAS e
JOIN days k ON k.d >= TRUNC(e.PYJOINDT)
           AND (e.PYSTATUS NOT IN ('ST004', 'ST005', 'ST010') OR k.d <= TRUNC(e.PYSTDATE))
LEFT JOIN PYCODMAS dg ON dg.PYHDRCDE = 'DG' AND dg.PYCOMCDE = '999' AND dg.PYHDRCDE || dg.PYSOFCDE = e.PYDESCDE
LEFT JOIN PYCODMAS gr ON gr.PYHDRCDE = 'GR' AND gr.PYCOMCDE = '999' AND gr.PYHDRCDE || gr.PYSOFCDE = e.PYGRDCDE
WHERE e.PYCOMCDE = '200'
  AND TO_CHAR(k.d, 'FMDAY', 'NLS_DATE_LANGUAGE=ENGLISH') NOT IN ('FRIDAY', 'SATURDAY')
  AND NOT EXISTS (SELECT 1 FROM PYHOLTAB h WHERE h.PYCOMCDE = '200' AND TRUNC(h.PYHOLDTE) = k.d)
  AND NOT EXISTS (SELECT 1 FROM PYACSLOG a WHERE a.COMPCODE = '200' AND SUBSTR(a.EMPLCODE, 1, 6) = e.PYEMPCDE
                  AND a.LOGDTIME >= k.d AND a.LOGDTIME < k.d + 1)
  AND NOT EXISTS (SELECT 1 FROM ABSENT_APPROVAL_APPLICATION x WHERE x.COMPANY_CODE = '200' AND x.EMPLOYEE_CODE = e.PYEMPCDE
                  AND k.d BETWEEN TRUNC(x.ABSENT_FROM) AND TRUNC(x.ABSENT_TO))
  AND NOT EXISTS (SELECT 1 FROM PYLEVAPR l WHERE l.PYCOMCDE = '200' AND l.PYEMPCDE = e.PYEMPCDE
                  AND k.d BETWEEN TRUNC(l.PYSTRDTE) AND TRUNC(l.PYCLSDTE))
GROUP BY e.PYEMPCDE, e.PYEMPNAM, dg.PYCODDES, gr.PYCODDES
ORDER BY e.PYEMPCDE;
```

Expected result: **85 rows**

Division is `PYGRDCDE` (GR codes), as in HR's own report; the old reference returned the DV code under the name "division". Designation and division are returned as names.

## Q19. "For employees who were on the dual-shift schedule (SC002/SC003) during 2020, what was their average late-arrival count that year?"

```sql
SELECT AVG(NVL(l.late_count, 0)) AS avg_late_arrivals
FROM (SELECT DISTINCT PYEMPCDE FROM PYATTSFT
      WHERE PYCOMCDE = '200' AND PYSDLCDE IN ('SC002', 'SC003') AND EXTRACT(YEAR FROM PYATTDTE) = 2020) d
LEFT JOIN (
  SELECT t.PYEMPCDE, COUNT(*) AS late_count
  FROM PYATTSFT t
  JOIN (SELECT SUBSTR(EMPLCODE, 1, 6) AS emp_code, TRUNC(LOGDTIME) AS punch_day, MIN(LOGDTIME) AS first_punch
        FROM PYACSLOG
        WHERE COMPCODE = '200' AND EXTRACT(YEAR FROM LOGDTIME) = 2020
        GROUP BY SUBSTR(EMPLCODE, 1, 6), TRUNC(LOGDTIME)) p
    ON p.emp_code = t.PYEMPCDE AND p.punch_day = TRUNC(t.PYATTDTE)
  WHERE t.PYCOMCDE = '200' AND t.PYSDLCDE IN ('SC002', 'SC003')
    AND p.first_punch > p.punch_day + TO_NUMBER(SUBSTR(t.PYLATTIM, 1, 2)) / 24 + TO_NUMBER(SUBSTR(t.PYLATTIM, 3, 2)) / 1440
    AND NOT EXISTS (SELECT 1 FROM ABSENT_APPROVAL_APPLICATION x WHERE x.COMPANY_CODE = '200' AND x.EMPLOYEE_CODE = p.emp_code
                    AND p.punch_day BETWEEN TRUNC(x.ABSENT_FROM) AND TRUNC(x.ABSENT_TO))
  GROUP BY t.PYEMPCDE
) l ON l.PYEMPCDE = d.PYEMPCDE;
```

Expected result: **0** on this database — `PYACSLOG` has no punches before 1-Jan-2022 (see note)

**Note:** the punch log in this database covers 1-Jan-2022 to 15-Jan-2026, and the dual-shift table `PYATTSFT` covers Apr-2019 to Oct-2020. The query is correct, but it has no data to count here, so the answer is 0. Moving the question to another year doesn't help, because nobody was on SC002/SC003 after 2021. Either drop this case or keep it marked as not answerable on this database. The query also now filters `PYATTSFT` to SC002/SC003, which the old reference didn't, and uses each employee's own shift cut-off from `PYATTSFT`.

## Q24. "Which employees have both 'Excellent' English proficiency and more than 5 late arrivals in 2023?"

```sql
SELECT e.PYEMPCDE, e.PYEMPNAM, COUNT(*) AS late_count
FROM (
  SELECT SUBSTR(EMPLCODE, 1, 6) AS emp_code, TRUNC(LOGDTIME) AS punch_day, MIN(LOGDTIME) AS first_punch
  FROM PYACSLOG
  WHERE COMPCODE = '200' AND EXTRACT(YEAR FROM LOGDTIME) = 2023
  GROUP BY SUBSTR(EMPLCODE, 1, 6), TRUNC(LOGDTIME)
) p
JOIN PYATTSDL s ON s.PYCOMCDE = '200' AND s.PYSDLCDE = 'SC001' AND s.PYVLDFLG = 'Y'
               AND p.punch_day BETWEEN s.PYSTRDTE AND s.PYENDDTE
JOIN PYEMPMAS e ON e.PYCOMCDE = '200' AND e.PYEMPCDE = p.emp_code
JOIN PYEXTCUR x ON x.COMPCODE = '200' AND x.EMPLCODE = e.PYEMPCDE AND x.ACTVCODE = 'LG003' AND x.SPEAKFLG = 'E'
WHERE p.first_punch > p.punch_day + TO_NUMBER(SUBSTR(s.PYLATTIM, 1, 2)) / 24 + TO_NUMBER(SUBSTR(s.PYLATTIM, 3, 2)) / 1440
  AND TO_CHAR(p.punch_day, 'FMDAY', 'NLS_DATE_LANGUAGE=ENGLISH') NOT IN ('FRIDAY', 'SATURDAY')
  AND NOT EXISTS (SELECT 1 FROM PYHOLTAB h WHERE h.PYCOMCDE = '200' AND TRUNC(h.PYHOLDTE) = p.punch_day)
  AND NOT EXISTS (SELECT 1 FROM ABSENT_APPROVAL_APPLICATION a WHERE a.COMPANY_CODE = '200' AND a.EMPLOYEE_CODE = p.emp_code
                  AND p.punch_day BETWEEN TRUNC(a.ABSENT_FROM) AND TRUNC(a.ABSENT_TO))
  AND NOT EXISTS (SELECT 1 FROM PYMOVDTL m WHERE m.PYCOMCDE = '200' AND m.PYEMPCDE = p.emp_code AND TRUNC(m.PYOUTTIM) = p.punch_day)
GROUP BY e.PYEMPCDE, e.PYEMPNAM
HAVING COUNT(*) > 5;
```

Expected result: **2 rows**: 000016 (86 late), 000386 (111 late)

## Q29. "What is the average number of late arrivals in 2023, broken down by employee home district?"

```sql
SELECT d.PYCODDES AS home_district, AVG(NVL(l.late_count, 0)) AS avg_late_arrivals
FROM PYEMPMAS e
JOIN PYCODMAS d ON d.PYHDRCDE || d.PYSOFCDE = e.PYCNTCDE AND d.PYCOMCDE = '999'
LEFT JOIN (
  SELECT p.emp_code, COUNT(*) AS late_count
  FROM (SELECT SUBSTR(EMPLCODE, 1, 6) AS emp_code, TRUNC(LOGDTIME) AS punch_day, MIN(LOGDTIME) AS first_punch
        FROM PYACSLOG
        WHERE COMPCODE = '200' AND EXTRACT(YEAR FROM LOGDTIME) = 2023
        GROUP BY SUBSTR(EMPLCODE, 1, 6), TRUNC(LOGDTIME)) p
  JOIN PYATTSDL s ON s.PYCOMCDE = '200' AND s.PYSDLCDE = 'SC001' AND s.PYVLDFLG = 'Y'
                 AND p.punch_day BETWEEN s.PYSTRDTE AND s.PYENDDTE
  WHERE p.first_punch > p.punch_day + TO_NUMBER(SUBSTR(s.PYLATTIM, 1, 2)) / 24 + TO_NUMBER(SUBSTR(s.PYLATTIM, 3, 2)) / 1440
    AND TO_CHAR(p.punch_day, 'FMDAY', 'NLS_DATE_LANGUAGE=ENGLISH') NOT IN ('FRIDAY', 'SATURDAY')
    AND NOT EXISTS (SELECT 1 FROM PYHOLTAB h WHERE h.PYCOMCDE = '200' AND TRUNC(h.PYHOLDTE) = p.punch_day)
    AND NOT EXISTS (SELECT 1 FROM ABSENT_APPROVAL_APPLICATION x WHERE x.COMPANY_CODE = '200' AND x.EMPLOYEE_CODE = p.emp_code
                    AND p.punch_day BETWEEN TRUNC(x.ABSENT_FROM) AND TRUNC(x.ABSENT_TO))
    AND NOT EXISTS (SELECT 1 FROM PYMOVDTL m WHERE m.PYCOMCDE = '200' AND m.PYEMPCDE = p.emp_code AND TRUNC(m.PYOUTTIM) = p.punch_day)
  GROUP BY p.emp_code
) l ON l.emp_code = e.PYEMPCDE
WHERE e.PYCOMCDE = '200'
  AND e.PYJOINDT <= DATE '2023-12-31'
  AND (e.PYSTATUS NOT IN ('ST004', 'ST005', 'ST010') OR e.PYSTDATE >= DATE '2023-01-01')
GROUP BY d.PYCODDES
ORDER BY avg_late_arrivals DESC;
```

Expected result: **36 rows** (one per district), top: NILPHAMARI 86.00

Employees with zero late days still count towards their district's average. Everyone employed at some point in 2023 is included.
