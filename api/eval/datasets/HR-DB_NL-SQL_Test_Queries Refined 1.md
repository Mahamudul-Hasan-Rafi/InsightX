# NL-to-SQL Test Suite — ORBHRM Schema

**Conventions used throughout:**
- Company code filter (`PYCOMCDE = '200'` or `COMPANY_CODE = '200'`) is included wherever the annotated data showed real corruption risk in that column (per the anomalies logged for `PYCSTALL`, `PYFXTRNS`, `ABSENT_APPROVAL_APPLICATION`) — omitted only for tables confirmed 100% clean (e.g. `PYATNYER`).
- Composite-code joins to `PYCODMAS` use the exact pattern found live in the `PYGRWHDR`/`PYEMPMAS` trigger source: `pcm.PYHDRCDE || pcm.PYSOFCDE = <code column>`.
- Calendar-year filters use real per-day date columns (`PYATNDTE`, `LOGDTIME`, etc.), never payroll-period labels (`PYSALYER`), which mark a payroll period rather than a real calendar day and silently return wrong or empty results if queried as if they were one.

**Model Used:** gpt-oss-120b

---
## Tier 1 — Easy (single table)

#### **1. "List all employees currently in the Officer category."** - PASS

```sql
SELECT PYEMPCDE, PYEMPNAM
FROM PYEMPMAS
WHERE PYCOMCDE = '200' AND PYCATCDE = 'CT002';
```
- **Total Rows Returned:** 479 rows
- **Total Columns Returned:** 2 columns 
- **Sample Data Row:** `PYEMPCDE: 000001 , PYEMPNAM: Zohora Begum`
	
Generated SQL: 
```SQL
SELECT
  e."PYEMPCDE" AS "EMPLOYEE_CODE",
  e."PYEMPNAM" AS "EMPLOYEE_NAME",
  c."PYCODDES" AS "CATEGORY"
FROM orbhrm."PYEMPMAS" e
JOIN orbhrm."PYCODMAS" c
  ON c."PYHDRCDE" = 'CT'
  AND c."PYHDRCDE" || c."PYSOFCDE" = e."PYCATCDE"
WHERE UPPER(c."PYSOFCDE") = UPPER('002');
```
- **Total Rows Returned:**  rows
- **Total Columns Returned:**  columns 
- **Sample Data Row:** ` `

CLI: 
```shell
INFO:     127.0.0.1:51380 - "GET /api/v1/notifications/unread-count HTTP/1.1" 200 OK
2026-10-06 06:04:03 INFO     [app.modules.nl_query.agent.graph] NL2SQL LangGraph compiled successfully.
2026-10-06 06:04:11 INFO     [app.modules.nl_query.intent.classifier] Intent decision | route=sql_query relation=new_topic source=lightweight escalations=- notes=- light=granite4.1:3b:valid:7987ms verifier=- prompt=intent-v4
2026-10-06 06:04:17 INFO     [app.modules.nl_query.context_builder] Table selection: 24 tables via fusion (document=30, heading=30, lexical=12) for: List all employees currently in the Officer category.
INFO:     127.0.0.1:62424 - "GET /api/v1/insights/?limit=10&offset=0 HTTP/1.1" 200 OK
2026-10-06 06:04:42 INFO     [app.modules.nl_query.table_reranker] Re-rank promoted ['PYCODMAS'] into the context for: List all employees currently in the Officer category.
2026-10-06 06:04:42 INFO     [app.modules.code_domains.retrieval] Value grounding: 5 code domain(s) ['TX@0.414', 'JB@0.413', 'XX@0.406', 'PR@0.399', 'CT@0.399'], 0 resolved term(s) [], appended tables []
2026-10-06 06:04:44 INFO     [app.modules.nl_query.knowledge_base.known_mistakes] Surfaced 3 known mistake(s) and 3 confirmed finding(s) for tables ['PYEMPMAS', 'PYCODMAS', 'ABSENT_APPROVAL_APPLICATION', 'PYLEVMST', 'PYLEVBAL', 'PYGRWHDR', 'PYATNLOG', 'PYADDMAS', 'PYPRFMAS', 'PYHEDASN', 'PYHEDDIF', 'PYBNSDTL'].
INFO:     127.0.0.1:51835 - "GET /api/v1/nl-query/ea1c2e5e-cfd2-4395-a7f3-da73d2150dbd/suggestions?schema_name=orbhrm&limit=4 HTTP/1.1" 200 OK
INFO:     127.0.0.1:55578 - "GET /api/v1/notifications/unread-count HTTP/1.1" 200 OK
2026-10-06 06:04:44 INFO     [app.modules.nl_query.schema_graph] AGE path query for PYEMPMAS <-> PYCODMAS hit the 20-row limit — re-resolving by hop bound so the shortest path cannot be truncated away.
2026-10-06 06:04:45 INFO     [app.modules.nl_query.schema_graph] AGE path query for PYEMPMAS <-> ABSENT_APPROVAL_APPLICATION hit the 20-row limit — re-resolving by hop bound so the shortest path cannot be truncated away.
2026-10-06 06:04:45 INFO     [app.modules.nl_query.schema_graph] AGE path query for PYEMPMAS <-> PYLEVMST hit the 20-row limit — re-resolving by hop bound so the shortest path cannot be truncated away.
2026-10-06 06:04:45 INFO     [app.modules.nl_query.schema_graph] AGE path query for PYEMPMAS <-> PYLEVBAL hit the 20-row limit — re-resolving by hop bound so the shortest path cannot be truncated away.
2026-10-06 06:04:45 INFO     [app.modules.nl_query.schema_graph] AGE path query for PYEMPMAS <-> PYGRWHDR hit the 20-row limit — re-resolving by hop bound so the shortest path cannot be truncated away.
2026-10-06 06:04:45 INFO     [app.modules.nl_query.schema_graph] AGE path query for PYEMPMAS <-> PYATNLOG hit the 20-row limit — re-resolving by hop bound so the shortest path cannot be truncated away.
2026-10-06 06:04:45 INFO     [app.modules.nl_query.schema_graph] AGE path query for PYEMPMAS <-> PYADDMAS hit the 20-row limit — re-resolving by hop bound so the shortest path cannot be truncated away.
2026-10-06 06:04:45 INFO     [app.modules.nl_query.schema_graph] AGE path query for PYEMPMAS <-> PYPRFMAS hit the 20-row limit — re-resolving by hop bound so the shortest path cannot be truncated away.
2026-10-06 06:04:45 INFO     [app.modules.nl_query.schema_graph] AGE path query for PYEMPMAS <-> PYBNSDTL hit the 20-row limit — re-resolving by hop bound so the shortest path cannot be truncated away.
2026-10-06 06:04:45 INFO     [app.modules.nl_query.schema_graph] AGE path query for PYCODMAS <-> ABSENT_APPROVAL_APPLICATION hit the 20-row limit — re-resolving by hop bound so the shortest path cannot be truncated away.
2026-10-06 06:04:45 INFO     [app.modules.nl_query.schema_graph] AGE path query for PYCODMAS <-> PYLEVMST hit the 20-row limit — re-resolving by hop bound so the shortest path cannot be truncated away.
2026-10-06 06:04:45 INFO     [app.modules.nl_query.schema_graph] AGE path query for PYCODMAS <-> PYGRWHDR hit the 20-row limit — re-resolving by hop bound so the shortest path cannot be truncated away.
2026-10-06 06:04:45 INFO     [app.modules.nl_query.schema_graph] AGE path query for ABSENT_APPROVAL_APPLICATION <-> PYLEVMST hit the 20-row limit — re-resolving by hop bound so the shortest path cannot be truncated away.
2026-10-06 06:04:45 INFO     [app.modules.nl_query.schema_graph] AGE path query for ABSENT_APPROVAL_APPLICATION <-> PYGRWHDR hit the 20-row limit — re-resolving by hop bound so the shortest path cannot be truncated away.
2026-10-06 06:04:46 INFO     [app.modules.nl_query.schema_graph] AGE path query for PYLEVMST <-> PYGRWHDR hit the 20-row limit — re-resolving by hop bound so the shortest path cannot be truncated away.
2026-10-06 06:04:46 INFO     [app.modules.nl_query.schema_graph] AGE join paths deduplicated: 80 edge(s) -> 11 unique for tables ['PYEMPMAS', 'PYCODMAS', 'ABSENT_APPROVAL_APPLICATION', 'PYLEVMST', 'PYLEVBAL', 'PYGRWHDR', 'PYATNLOG', 'PYADDMAS', 'PYPRFMAS', 'PYHEDASN', 'PYHEDDIF', 'PYBNSDTL'].
2026-10-06 06:04:46 WARNING  [app.modules.nl_query.context_builder] Join paths resolved via Apache AGE: 11 edge(s) for tables ['PYEMPMAS', 'PYCODMAS', 'ABSENT_APPROVAL_APPLICATION', 'PYLEVMST', 'PYLEVBAL', 'PYGRWHDR', 'PYATNLOG', 'PYADDMAS', 'PYPRFMAS', 'PYHEDASN', 'PYHEDDIF', 'PYBNSDTL'].
2026-10-06 06:04:46 WARNING  [app.modules.nl_query.context_builder] Join paths for tables ['PYEMPMAS', 'PYCODMAS', 'ABSENT_APPROVAL_APPLICATION', 'PYLEVMST', 'PYLEVBAL', 'PYGRWHDR', 'PYATNLOG', 'PYADDMAS', 'PYPRFMAS', 'PYHEDASN', 'PYHEDDIF', 'PYBNSDTL']: 16 edge(s) — 11 from Apache AGE (multi-hop), 19 from table_relationships (direct FKs), 16 after dedup.
2026-10-06 06:04:46 INFO     [app.modules.nl_query.agent.nodes.sql_generator] Generating SQL via openai/gpt-oss-120b (retry=0, temperature=0.0, client=ChatOpenAI): List all employees currently in the Officer category.
INFO:     127.0.0.1:51835 - "GET /api/v1/chat/conversations?limit=21 HTTP/1.1" 200 OK
2026-10-06 06:04:53 INFO     [app.modules.nl_query.agent.nodes.sql_generator] SQL generated — 272 chars in 255 chunks (prompt 70573 chars, finish='stop').
2026-10-06 06:04:54 INFO     [app.modules.nl_query.agent.nodes.syntax_validator] Syntax validation passed.
2026-10-06 06:04:54 WARNING  [app.modules.nl_query.executor] Oracle SQL to execute:
SELECT "e"."PYEMPCDE" AS "EMPLOYEE_CODE", "e"."PYEMPNAM" AS "EMPLOYEE_NAME", "c"."PYCODDES" AS "CATEGORY" FROM "ORBHRM"."PYEMPMAS" "e" JOIN "ORBHRM"."PYCODMAS" "c" ON "c"."PYHDRCDE" = 'CT' AND "c"."PYHDRCDE" || "c"."PYSOFCDE" = "e"."PYCATCDE" WHERE UPPER("c"."PYSOFCDE") = UPPER('002')
2026-10-06 06:04:54 INFO     [app.core.datasource_pool] Opened new oracle connection pool for datasource ea1c2e5e-cfd2-4395-a7f3-da73d2150dbd (min=1, max=10)
2026-10-06 06:04:56 INFO     [app.modules.nl_query.executor] Oracle query done in 2368ms — 479 rows.
```
#### **2. "What is employee 000032's designation and division?"** - PASS
```sql
SELECT e.PYEMPCDE, e.PYEMPNAM,
       d.PYCODDES AS designation,
       v.PYCODDES AS division
FROM PYEMPMAS e
LEFT JOIN PYCODMAS d ON d.PYHDRCDE || d.PYSOFCDE = e.PYDESCDE AND d.PYCOMCDE = '999'
LEFT JOIN PYCODMAS v ON v.PYHDRCDE || v.PYSOFCDE = e.PYDIVCDE AND v.PYCOMCDE = '999'
WHERE e.PYCOMCDE = '200' AND e.PYEMPCDE = '000032';
```
*Tests composite-code decode against `PYCODMAS` (note: `PYCODMAS` default company code is `'999'`, not `'200'` — a real trap on its own if the join filters the wrong company).*

- **Total Rows Returned:** 1 row
- **Total Columns Returned:** 4 columns 
- **Sample Data Row:** `|PYEMPCDE|PYEMPNAM|DESIGNATION|DIVISION|000032|Maruf Pervaz Khan|Executive Vice President|SOFTWARE OPERATIONS|`

Generated SQL: 
```SQL
SELECT
  e."PYEMPCDE" AS "EMPLOYEE_CODE",
  e."PYEMPNAM" AS "EMPLOYEE_NAME",
  dg."PYCODDES" AS "DESIGNATION",
  dv."PYCODDES" AS "DIVISION"
FROM orbhrm."PYEMPMAS" e
JOIN orbhrm."PYCODMAS" dg
  ON dg."PYHDRCDE" = 'DG'
  AND dg."PYHDRCDE" || dg."PYSOFCDE" = e."PYDESCDE"
JOIN orbhrm."PYCODMAS" dv
  ON dv."PYHDRCDE" = 'DV'
  AND dv."PYHDRCDE" || dv."PYSOFCDE" = e."PYDIVCDE"
WHERE UPPER(e."PYEMPCDE") = UPPER('000032');
```
- **Total Rows Returned:**  rows
- **Total Columns Returned:**  columns 
- **Sample Data Row:** ` `
CLI: 
```shell
INFO:     127.0.0.1:64917 - "GET /api/v1/insights/?limit=10&offset=0 HTTP/1.1" 200 OK
2026-10-06 06:08:06 INFO     [app.modules.nl_query.intent.classifier] Intent decision | route=sql_query relation=new_topic source=verifier escalations=model_requested_clarification,cautious_relation:correction notes=- light=granite4.1:3b:valid:6156ms verifier=openai/gpt-oss-20b:valid:21538ms prompt=intent-v4
2026-10-06 06:08:07 INFO     [app.modules.nl_query.context_builder] Table selection: 24 tables via fusion (document=30, heading=30, lexical=12) for: What is employee 000032's designation and division?
2026-10-06 06:08:12 INFO     [app.modules.nl_query.table_reranker] Re-rank promoted ['PYCODMAS'] into the context for: What is employee 000032's designation and division?
2026-10-06 06:08:13 INFO     [app.modules.code_domains.retrieval] Value grounding: 5 code domain(s) ['XX@0.449', 'DG@0.442', 'DV@0.408', 'GR@0.387', 'CT@0.387'], 0 resolved term(s) [], appended tables []
2026-10-06 06:08:14 INFO     [app.modules.nl_query.knowledge_base.known_mistakes] Surfaced 3 known mistake(s) and 3 confirmed finding(s) for tables ['PYEMPMAS', 'PYCODMAS', 'PYHEDDIF', 'ABSENT_APPROVAL_APPLICATION', 'PYATNYER', 'PYGRWHDR', 'PYLEVBAL', 'PYATNLOG', 'PYBNSDTL', 'PYHEDASN', 'PYLEVDTL', 'PYTEMLAT'].
2026-10-06 06:08:14 INFO     [app.modules.nl_query.schema_graph] AGE path query for PYEMPMAS <-> PYCODMAS hit the 20-row limit — re-resolving by hop bound so the shortest path cannot be truncated away.
2026-10-06 06:08:14 INFO     [app.modules.nl_query.schema_graph] AGE path query for PYEMPMAS <-> ABSENT_APPROVAL_APPLICATION hit the 20-row limit — re-resolving by hop bound so the shortest path cannot be truncated away.
2026-10-06 06:08:14 INFO     [app.modules.nl_query.schema_graph] AGE path query for PYEMPMAS <-> PYATNYER hit the 20-row limit — re-resolving by hop bound so the shortest path cannot be truncated away.
2026-10-06 06:08:14 INFO     [app.modules.nl_query.schema_graph] AGE path query for PYEMPMAS <-> PYGRWHDR hit the 20-row limit — re-resolving by hop bound so the shortest path cannot be truncated away.
2026-10-06 06:08:14 INFO     [app.modules.nl_query.schema_graph] AGE path query for PYEMPMAS <-> PYLEVBAL hit the 20-row limit — re-resolving by hop bound so the shortest path cannot be truncated away.
2026-10-06 06:08:14 INFO     [app.modules.nl_query.schema_graph] AGE path query for PYEMPMAS <-> PYATNLOG hit the 20-row limit — re-resolving by hop bound so the shortest path cannot be truncated away.
2026-10-06 06:08:15 INFO     [app.modules.nl_query.schema_graph] AGE path query for PYEMPMAS <-> PYBNSDTL hit the 20-row limit — re-resolving by hop bound so the shortest path cannot be truncated away.
2026-10-06 06:08:15 INFO     [app.modules.nl_query.schema_graph] AGE path query for PYEMPMAS <-> PYLEVDTL hit the 20-row limit — re-resolving by hop bound so the shortest path cannot be truncated away.
2026-10-06 06:08:15 INFO     [app.modules.nl_query.schema_graph] AGE path query for PYEMPMAS <-> PYTEMLAT hit the 20-row limit — re-resolving by hop bound so the shortest path cannot be truncated away.
2026-10-06 06:08:15 INFO     [app.modules.nl_query.schema_graph] AGE path query for PYCODMAS <-> ABSENT_APPROVAL_APPLICATION hit the 20-row limit — re-resolving by hop bound so the shortest path cannot be truncated away.
2026-10-06 06:08:15 INFO     [app.modules.nl_query.schema_graph] AGE path query for PYCODMAS <-> PYGRWHDR hit the 20-row limit — re-resolving by hop bound so the shortest path cannot be truncated away.
2026-10-06 06:08:15 INFO     [app.modules.nl_query.schema_graph] AGE path query for PYCODMAS <-> PYLEVDTL hit the 20-row limit — re-resolving by hop bound so the shortest path cannot be truncated away.
2026-10-06 06:08:15 INFO     [app.modules.nl_query.schema_graph] AGE path query for ABSENT_APPROVAL_APPLICATION <-> PYGRWHDR hit the 20-row limit — re-resolving by hop bound so the shortest path cannot be truncated away.
2026-10-06 06:08:15 INFO     [app.modules.nl_query.schema_graph] AGE path query for ABSENT_APPROVAL_APPLICATION <-> PYLEVDTL hit the 20-row limit — re-resolving by hop bound so the shortest path cannot be truncated away.
2026-10-06 06:08:16 INFO     [app.modules.nl_query.schema_graph] AGE path query for PYATNYER <-> PYLEVDTL hit the 20-row limit — re-resolving by hop bound so the shortest path cannot be truncated away.
2026-10-06 06:08:16 INFO     [app.modules.nl_query.schema_graph] AGE path query for PYGRWHDR <-> PYLEVDTL hit the 20-row limit — re-resolving by hop bound so the shortest path cannot be truncated away.
2026-10-06 06:08:16 INFO     [app.modules.nl_query.schema_graph] AGE path query for PYLEVBAL <-> PYLEVDTL hit the 20-row limit — re-resolving by hop bound so the shortest path cannot be truncated away.
2026-10-06 06:08:16 INFO     [app.modules.nl_query.schema_graph] AGE join paths deduplicated: 81 edge(s) -> 10 unique for tables ['PYEMPMAS', 'PYCODMAS', 'PYHEDDIF', 'ABSENT_APPROVAL_APPLICATION', 'PYATNYER', 'PYGRWHDR', 'PYLEVBAL', 'PYATNLOG', 'PYBNSDTL', 'PYHEDASN', 'PYLEVDTL', 'PYTEMLAT'].
2026-10-06 06:08:16 WARNING  [app.modules.nl_query.context_builder] Join paths resolved via Apache AGE: 10 edge(s) for tables ['PYEMPMAS', 'PYCODMAS', 'PYHEDDIF', 'ABSENT_APPROVAL_APPLICATION', 'PYATNYER', 'PYGRWHDR', 'PYLEVBAL', 'PYATNLOG', 'PYBNSDTL', 'PYHEDASN', 'PYLEVDTL', 'PYTEMLAT'].
2026-10-06 06:08:16 WARNING  [app.modules.nl_query.context_builder] Join paths for tables ['PYEMPMAS', 'PYCODMAS', 'PYHEDDIF', 'ABSENT_APPROVAL_APPLICATION', 'PYATNYER', 'PYGRWHDR', 'PYLEVBAL', 'PYATNLOG', 'PYBNSDTL', 'PYHEDASN', 'PYLEVDTL', 'PYTEMLAT']: 23 edge(s) — 10 from Apache AGE (multi-hop), 26 from table_relationships (direct FKs), 23 after dedup.
2026-10-06 06:08:16 INFO     [app.modules.nl_query.agent.nodes.sql_generator] Generating SQL via openai/gpt-oss-120b (retry=0, temperature=0.0, client=ChatOpenAI): What is employee 000032's designation and division?
2026-10-06 06:08:24 INFO     [app.modules.nl_query.agent.nodes.sql_generator] SQL generated — 418 chars in 576 chunks (prompt 79573 chars, finish='stop').
2026-10-06 06:08:24 INFO     [app.modules.nl_query.agent.nodes.syntax_validator] Syntax validation passed.
INFO:     127.0.0.1:53509 - "GET /api/v1/notifications/unread-count HTTP/1.1" 200 OK
2026-10-06 06:10:09 INFO     [app.modules.nl_query.agent.nodes.semantic_critic] Semantic critic: pass.
2026-10-06 06:10:10 WARNING  [app.modules.nl_query.executor] Oracle SQL to execute:
SELECT "e"."PYEMPCDE" AS "EMPLOYEE_CODE", "e"."PYEMPNAM" AS "EMPLOYEE_NAME", "dg"."PYCODDES" AS "DESIGNATION", "dv"."PYCODDES" AS "DIVISION" FROM "ORBHRM"."PYEMPMAS" "e" JOIN "ORBHRM"."PYCODMAS" "dg" ON "dg"."PYHDRCDE" = 'DG' AND "dg"."PYHDRCDE" || "dg"."PYSOFCDE" = "e"."PYDESCDE" JOIN "ORBHRM"."PYCODMAS" "dv" ON "dv"."PYHDRCDE" = 'DV' AND "dv"."PYHDRCDE" || "dv"."PYSOFCDE" = "e"."PYDIVCDE" WHERE UPPER("e"."PYEMPCDE") = UPPER('000032')
2026-10-06 06:10:10 INFO     [app.modules.nl_query.executor] Oracle query done in 226ms — 1 rows.
```

#### **3. "How many employees joined the company in 2020?"** - PASS
```sql
SELECT COUNT(*) AS joiners_2020
FROM PYEMPMAS
WHERE PYCOMCDE = '200' AND EXTRACT(YEAR FROM PYJOINDT) = 2020;
```
- **Total Rows Returned:** 1
- **Total Columns Returned:**  1
- **Sample Data Row:** `|EMPLOYEES_JOINED_2020|31|`

Generated SQL: 
```SQL
SELECT
  COUNT(*) AS "EMPLOYEES_JOINED_2020"
FROM orbhrm."PYEMPMAS"
WHERE
  EXTRACT(YEAR FROM "PYJOINDT") = 2020
  AND UPPER("PYCOMCDE") = UPPER('200');
```
- **Total Rows Returned:**  rows
- **Total Columns Returned:**  columns 
- **Sample Data Row:** ` `
CLI: 
```shell
INFO:     127.0.0.1:56147 - "GET /api/v1/notifications/unread-count HTTP/1.1" 200 OK
2026-10-06 06:13:58 INFO     [app.modules.nl_query.intent.classifier] Intent decision | route=sql_query relation=continuation source=lightweight escalations=- notes=- light=granite4.1:3b:valid:5201ms verifier=- prompt=intent-v4
2026-10-06 06:13:58 INFO     [app.modules.nl_query.agent.nodes.table_selector] Retrieval uses the topic question for a continuation turn.
2026-10-06 06:14:03 INFO     [app.modules.nl_query.context_builder] Table selection: 24 tables via fusion (document=30, heading=30, lexical=12) for: What is employee 000032's designation and division?
How many employees joined th
2026-10-06 06:14:05 INFO     [app.modules.nl_query.table_reranker] Re-rank promoted ['PYCODMAS'] into the context for: What is employee 000032's designation and division?
How many employees
2026-10-06 06:14:06 INFO     [app.modules.code_domains.retrieval] Value grounding: 5 code domain(s) ['XX@0.404', 'ST@0.384', 'DG@0.382', 'CT@0.380', 'DV@0.368'], 0 resolved term(s) [], appended tables []
2026-10-06 06:14:07 INFO     [app.modules.nl_query.knowledge_base.known_mistakes] Surfaced 3 known mistake(s) and 3 confirmed finding(s) for tables ['PYEMPMAS', 'PYCODMAS', 'PYHEDDIF', 'PYATNYER', 'ABSENT_APPROVAL_APPLICATION', 'PYLEVBAL', 'PYGRWHDR', 'PYLEVDTL', 'PYATNLOG', 'PYBNSDTL', 'PYHEDASN', 'PYLEVPRO'].
2026-10-06 06:14:07 INFO     [app.modules.nl_query.schema_graph] AGE path query for PYEMPMAS <-> PYCODMAS hit the 20-row limit — re-resolving by hop bound so the shortest path cannot be truncated away.
2026-10-06 06:14:07 INFO     [app.modules.nl_query.schema_graph] AGE path query for PYEMPMAS <-> PYATNYER hit the 20-row limit — re-resolving by hop bound so the shortest path cannot be truncated away.
2026-10-06 06:14:07 INFO     [app.modules.nl_query.schema_graph] AGE path query for PYEMPMAS <-> ABSENT_APPROVAL_APPLICATION hit the 20-row limit — re-resolving by hop bound so the shortest path cannot be truncated away.
2026-10-06 06:14:08 INFO     [app.modules.nl_query.schema_graph] AGE path query for PYEMPMAS <-> PYLEVBAL hit the 20-row limit — re-resolving by hop bound so the shortest path cannot be truncated away.
2026-10-06 06:14:08 INFO     [app.modules.nl_query.schema_graph] AGE path query for PYEMPMAS <-> PYGRWHDR hit the 20-row limit — re-resolving by hop bound so the shortest path cannot be truncated away.
2026-10-06 06:14:08 INFO     [app.modules.nl_query.schema_graph] AGE path query for PYEMPMAS <-> PYLEVDTL hit the 20-row limit — re-resolving by hop bound so the shortest path cannot be truncated away.
2026-10-06 06:14:08 INFO     [app.modules.nl_query.schema_graph] AGE path query for PYEMPMAS <-> PYATNLOG hit the 20-row limit — re-resolving by hop bound so the shortest path cannot be truncated away.
2026-10-06 06:14:08 INFO     [app.modules.nl_query.schema_graph] AGE path query for PYEMPMAS <-> PYBNSDTL hit the 20-row limit — re-resolving by hop bound so the shortest path cannot be truncated away.
INFO:     127.0.0.1:50985 - "GET /api/v1/notifications/unread-count HTTP/1.1" 200 OK
2026-10-06 06:14:08 INFO     [app.modules.nl_query.schema_graph] AGE path query for PYEMPMAS <-> PYLEVPRO hit the 20-row limit — re-resolving by hop bound so the shortest path cannot be truncated away.
2026-10-06 06:14:08 INFO     [app.modules.nl_query.schema_graph] AGE path query for PYCODMAS <-> ABSENT_APPROVAL_APPLICATION hit the 20-row limit — re-resolving by hop bound so the shortest path cannot be truncated away.
2026-10-06 06:14:08 INFO     [app.modules.nl_query.schema_graph] AGE path query for PYCODMAS <-> PYGRWHDR hit the 20-row limit — re-resolving by hop bound so the shortest path cannot be truncated away.
2026-10-06 06:14:09 INFO     [app.modules.nl_query.schema_graph] AGE path query for PYCODMAS <-> PYLEVDTL hit the 20-row limit — re-resolving by hop bound so the shortest path cannot be truncated away.
2026-10-06 06:14:09 INFO     [app.modules.nl_query.schema_graph] AGE path query for PYATNYER <-> PYLEVDTL hit the 20-row limit — re-resolving by hop bound so the shortest path cannot be truncated away.
2026-10-06 06:14:09 INFO     [app.modules.nl_query.schema_graph] AGE path query for ABSENT_APPROVAL_APPLICATION <-> PYGRWHDR hit the 20-row limit — re-resolving by hop bound so the shortest path cannot be truncated away.
2026-10-06 06:14:09 INFO     [app.modules.nl_query.schema_graph] AGE path query for ABSENT_APPROVAL_APPLICATION <-> PYLEVDTL hit the 20-row limit — re-resolving by hop bound so the shortest path cannot be truncated away.
2026-10-06 06:14:09 INFO     [app.modules.nl_query.schema_graph] AGE path query for PYLEVBAL <-> PYLEVDTL hit the 20-row limit — re-resolving by hop bound so the shortest path cannot be truncated away.
2026-10-06 06:14:10 INFO     [app.modules.nl_query.schema_graph] AGE path query for PYGRWHDR <-> PYLEVDTL hit the 20-row limit — re-resolving by hop bound so the shortest path cannot be truncated away.
2026-10-06 06:14:10 INFO     [app.modules.nl_query.schema_graph] AGE join paths deduplicated: 81 edge(s) -> 10 unique for tables ['PYEMPMAS', 'PYCODMAS', 'PYHEDDIF', 'PYATNYER', 'ABSENT_APPROVAL_APPLICATION', 'PYLEVBAL', 'PYGRWHDR', 'PYLEVDTL', 'PYATNLOG', 'PYBNSDTL', 'PYHEDASN', 'PYLEVPRO'].
2026-10-06 06:14:10 WARNING  [app.modules.nl_query.context_builder] Join paths resolved via Apache AGE: 10 edge(s) for tables ['PYEMPMAS', 'PYCODMAS', 'PYHEDDIF', 'PYATNYER', 'ABSENT_APPROVAL_APPLICATION', 'PYLEVBAL', 'PYGRWHDR', 'PYLEVDTL', 'PYATNLOG', 'PYBNSDTL', 'PYHEDASN', 'PYLEVPRO'].
2026-10-06 06:14:10 WARNING  [app.modules.nl_query.context_builder] Join paths for tables ['PYEMPMAS', 'PYCODMAS', 'PYHEDDIF', 'PYATNYER', 'ABSENT_APPROVAL_APPLICATION', 'PYLEVBAL', 'PYGRWHDR', 'PYLEVDTL', 'PYATNLOG', 'PYBNSDTL', 'PYHEDASN', 'PYLEVPRO']: 23 edge(s) — 10 from Apache AGE (multi-hop), 26 from table_relationships (direct FKs), 23 after dedup.
2026-10-06 06:14:10 INFO     [app.modules.nl_query.agent.nodes.sql_generator] Generating SQL via openai/gpt-oss-120b (retry=0, temperature=0.0, client=ChatOpenAI): How many employees joined the company in 2020?
2026-10-06 06:14:15 INFO     [app.modules.nl_query.agent.nodes.sql_generator] SQL generated — 152 chars in 100 chunks (prompt 78514 chars, finish='stop').
2026-10-06 06:14:15 INFO     [app.modules.nl_query.agent.nodes.syntax_validator] Syntax validation passed.
INFO:     127.0.0.1:49733 - "GET /api/v1/chat/conversations?limit=21 HTTP/1.1" 200 OK
2026-10-06 06:15:41 INFO     [app.modules.nl_query.agent.nodes.semantic_critic] Semantic critic: pass.
2026-10-06 06:15:41 WARNING  [app.modules.nl_query.executor] Oracle SQL to execute:
SELECT COUNT(*) AS "EMPLOYEES_JOINED_2020" FROM "ORBHRM"."PYEMPMAS" WHERE EXTRACT(YEAR FROM "PYJOINDT") = 2020 AND UPPER("PYCOMCDE") = UPPER('200')
2026-10-06 06:15:42 INFO     [app.modules.nl_query.executor] Oracle query done in 374ms — 1 rows.
2026-10-06 06:15:43 INFO     [app.modules.nl_query.data_quality] Data-quality caveat(s) for executed SQL: ['PYEMPMAS.MOTHRNAM', 'PYEMPMAS.PYBASPAY', 'PYEMPMAS.PYMARTST']
```

#### **4. "List all leave types and their yearly day entitlement."** - FAIL
```sql
SELECT PYSOFCDE AS leave_code, PYCODDES AS leave_name, PYYRLORG AS annual_entitlement_days
FROM PYCODMAS
WHERE PYHDRCDE = 'LV' AND PYCOMCDE = '999';
```
- **Total Rows Returned:** 16
- **Total Columns Returned:** 3 
- **Sample Data Row:** `|LEAVE_CODE|LEAVE_NAME|ANNUAL_ENTITLEMENT_DAYS|002|SPECIAL LEAVE WITH PAY|0|`

Generated SQL: 
```SQL
SELECT
  cm."PYHDRCDE" || cm."PYSOFCDE" AS "LEAVE_CODE",
  cm."PYCODDES" AS "LEAVE_DESCRIPTION",
  b."PYLEVYER" AS "LEAVE_YEAR",
  b."PYYERBAL" AS "YEARLY_ENTITLEMENT_DAYS"
FROM orbhrm."PYLEVBAL" b
JOIN orbhrm."PYCODMAS" cm
  ON cm."PYHDRCDE" = 'LV'
  AND cm."PYCOMCDE" = '999'
  AND cm."PYHDRCDE" || cm."PYSOFCDE" = b."PYLEVCDE"
WHERE
  b."PYCOMCDE" = '200'
ORDER BY
  "LEAVE_CODE",
  "LEAVE_YEAR"
```
- **Total Rows Returned:**  2500 rows
- **Total Columns Returned:** 4 columns 
- **Sample Data Row:** ` |LEAVE_CODE|LEAVE_DESCRIPTION|LEAVE_YEAR|YEARLY_ENTITLEMENT_DAYS||LV001|ANNUAL LEAVE|2012|33|`
CLI: 
```shell
INFO:     127.0.0.1:61646 - "GET /api/v1/nl-query/ea1c2e5e-cfd2-4395-a7f3-da73d2150dbd/suggestions?schema_name=orbhrm&limit=4 HTTP/1.1" 200 OK
2026-10-13 11:00:40 INFO     [app.modules.nl_query.intent.classifier] Intent decision | route=sql_query relation=new_topic source=verifier escalations=lightweight_timeout notes=- light=granite4.1:3b:timeout:12627ms verifier=openai/gpt-oss-20b:valid:6521ms prompt=intent-v4
2026-10-13 11:02:41 WARNING  [app.modules.nl_query.context_builder] Question embedding unavailable (ReadTimeout) — lexical retrieval remains active.
2026-10-13 11:02:41 INFO     [app.modules.nl_query.context_builder] Table selection: 12 tables via fusion (document=0, heading=0, lexical=12) for: List all leave types and their yearly day entitlement.
2026-10-13 11:02:43 INFO     [app.modules.nl_query.schema_graph] AGE path query for PYCODMAS <-> PYLEVDTL hit the 20-row limit — re-resolving by hop bound so the shortest path cannot be truncated away.
2026-10-13 11:02:44 INFO     [app.modules.nl_query.schema_graph] AGE join paths deduplicated: 108 edge(s) -> 13 unique for tables ['PYCODMAS', 'PYLEVMST', 'PYLATDTL', 'PYLEVAPR', 'PYLEVDTL', 'PYLEVBAL', 'PYLEVPRO', 'PYTEMLAT', 'PYATNYER', 'PYATNLOG', 'PYLEVSTP', 'PYDLYATN'].
2026-10-13 11:02:48 INFO     [app.modules.nl_query.table_reranker] Re-rank promoted ['PYLEVDEF'] into the context for: List all leave types and their yearly day entitlement.
2026-10-13 11:04:49 WARNING  [app.modules.nl_query.knowledge_base.few_shot] Few-shot embedding failed () — using recency fallback.
INFO:     127.0.0.1:54466 - "GET /api/v1/chat/conversations?limit=21 HTTP/1.1" 200 OK
2026-10-13 11:04:49 INFO     [app.modules.nl_query.knowledge_base.known_mistakes] Surfaced 3 known mistake(s) and 3 confirmed finding(s) for tables ['PYCODMAS', 'PYLEVMST', 'PYLATDTL', 'PYLEVAPR', 'PYLEVDTL', 'PYLEVBAL', 'PYLEVPRO', 'PYTEMLAT', 'PYATNYER', 'PYATNLOG', 'PYDLYATN', 'PYEMPMAS'].
2026-10-13 11:04:50 INFO     [app.modules.nl_query.agent.nodes.sql_generator] Generating SQL via openai/gpt-oss-120b (retry=0, temperature=0.0, client=ChatOpenAI): List all leave types and their yearly day entitlement.
2026-10-13 11:05:02 INFO     [app.modules.nl_query.agent.nodes.sql_generator] SQL generated — 398 chars in 278 chunks (prompt 86900 chars, finish='stop').
2026-10-13 11:05:02 INFO     [app.modules.nl_query.agent.nodes.syntax_validator] Syntax validation passed.
2026-10-13 11:05:02 WARNING  [app.modules.nl_query.executor] Oracle SQL to execute:
SELECT "cm"."PYHDRCDE" || "cm"."PYSOFCDE" AS "LEAVE_CODE", "cm"."PYCODDES" AS "LEAVE_DESCRIPTION", "b"."PYLEVYER" AS "LEAVE_YEAR", "b"."PYYERBAL" AS "YEARLY_ENTITLEMENT_DAYS" FROM "ORBHRM"."PYLEVBAL" "b" JOIN "ORBHRM"."PYCODMAS" "cm" ON "cm"."PYHDRCDE" = 'LV' AND "cm"."PYCOMCDE" = '999' AND "cm"."PYHDRCDE" || "cm"."PYSOFCDE" = "b"."PYLEVCDE" WHERE "b"."PYCOMCDE" = '200' ORDER BY "LEAVE_CODE", "LEAVE_YEAR"
2026-10-13 11:05:02 INFO     [app.core.datasource_pool] Opened new oracle connection pool for datasource ea1c2e5e-cfd2-4395-a7f3-da73d2150dbd (min=1, max=10)
2026-10-13 11:05:03 INFO     [app.modules.nl_query.executor] Oracle query done in 1033ms — 2500 rows.
```


#### **5. "Show all approved out-of-station duty applications for employee 000076."**- PASS 
```sql
SELECT PYSTSTYP AS reason_code, PYDATFRM, PYDATETO, APPLICANT_REMARKS
FROM PYACSENY
WHERE PYCOMCDE = '200' AND PYEMPCDE = '000076' AND PYSTATUS = 'APR'
ORDER BY PYDATFRM;
```
- **Total Rows Returned:** 78
- **Total Columns Returned:** 4
- **Sample Data Row:** `|REASON_CODE|PYDATFRM|PYDATETO|APPLICANT_REMARKS|XL001|03/Sep/18|03/Sep/18|ACMP|`

Generated SQL: 
```SQL
SELECT
  "A"."PYEMPCDE" AS "EMPLOYEE_CODE",
  "A"."PYDATFRM" AS "DUTY_START_DATE",
  "A"."PYDATETO" AS "DUTY_END_DATE",
  "A"."PYSTSTYP" AS "DUTY_REASON_CODE",
  "A"."APPLICANT_REMARKS" AS "APPLICANT_REMARKS",
  "A"."REMARKSS" AS "APPROVER_REMARKS",
  "A"."TIMSTAMP" AS "RECORD_TIMESTAMP"
FROM orbhrm."PYACSENY" "A"
WHERE
  UPPER("A"."PYEMPCDE") = UPPER('000076')
  AND UPPER("A"."PYSTATUS") = UPPER('APR')
ORDER BY
  "A"."PYDATFRM" ASC;
```
- **Total Rows Returned:**  rows
- **Total Columns Returned:**  columns 
- **Sample Data Row:** ` `
CLI: 
```shell
INFO:     127.0.0.1:63909 - "GET /api/v1/notifications/unread-count HTTP/1.1" 200 OK
2026-10-06 06:20:44 INFO     [app.modules.nl_query.intent.classifier] Intent decision | route=sql_query relation=continuation source=lightweight escalations=- notes=- light=granite4.1:3b:valid:5603ms verifier=- prompt=intent-v4
2026-10-06 06:20:44 INFO     [app.modules.nl_query.agent.nodes.table_selector] Retrieval uses the topic question for a continuation turn.
2026-10-06 06:20:46 INFO     [app.modules.nl_query.context_builder] Table selection: 24 tables via fusion (document=30, heading=30, lexical=12) for: List all leave types and their yearly day entitlement.
Show all approved out-of-
2026-10-06 06:20:48 INFO     [app.modules.code_domains.retrieval] Value grounding: 5 code domain(s) ['LT@0.417', 'LV@0.394', 'ST@0.388', 'ER@0.381', 'DD@0.374'], 0 resolved term(s) [], appended tables []
2026-10-06 06:20:50 INFO     [app.modules.nl_query.knowledge_base.known_mistakes] Surfaced 3 known mistake(s) and 3 confirmed finding(s) for tables ['PYLEVMST', 'PYCODMAS', 'PYACSENY', 'ABSENT_APPROVAL_APPLICATION', 'PYLEVDTL', 'PYLEVAPR', 'PYLEVBAL', 'PYLATDTL', 'PYLEVPRO', 'PYLEVSTP', 'PYLFADTL', 'PYLFADUE'].
2026-10-06 06:20:50 INFO     [app.modules.nl_query.schema_graph] AGE path query for PYLEVMST <-> PYCODMAS hit the 20-row limit — re-resolving by hop bound so the shortest path cannot be truncated away.
2026-10-06 06:20:50 INFO     [app.modules.nl_query.schema_graph] AGE path query for PYLEVMST <-> ABSENT_APPROVAL_APPLICATION hit the 20-row limit — re-resolving by hop bound so the shortest path cannot be truncated away.
2026-10-06 06:20:50 INFO     [app.modules.nl_query.schema_graph] AGE path query for PYLEVMST <-> PYLEVDTL hit the 20-row limit — re-resolving by hop bound so the shortest path cannot be truncated away.
2026-10-06 06:20:51 INFO     [app.modules.nl_query.schema_graph] AGE path query for PYCODMAS <-> ABSENT_APPROVAL_APPLICATION hit the 20-row limit — re-resolving by hop bound so the shortest path cannot be truncated away.
2026-10-06 06:20:51 INFO     [app.modules.nl_query.schema_graph] AGE path query for PYCODMAS <-> PYLEVDTL hit the 20-row limit — re-resolving by hop bound so the shortest path cannot be truncated away.
2026-10-06 06:20:51 INFO     [app.modules.nl_query.schema_graph] AGE path query for ABSENT_APPROVAL_APPLICATION <-> PYLEVDTL hit the 20-row limit — re-resolving by hop bound so the shortest path cannot be truncated away.
2026-10-06 06:20:52 INFO     [app.modules.nl_query.schema_graph] AGE path query for PYLEVDTL <-> PYLEVBAL hit the 20-row limit — re-resolving by hop bound so the shortest path cannot be truncated away.
2026-10-06 06:20:52 INFO     [app.modules.nl_query.schema_graph] AGE join paths deduplicated: 108 edge(s) -> 14 unique for tables ['PYLEVMST', 'PYCODMAS', 'PYACSENY', 'ABSENT_APPROVAL_APPLICATION', 'PYLEVDTL', 'PYLEVAPR', 'PYLEVBAL', 'PYLATDTL', 'PYLEVPRO', 'PYLEVSTP', 'PYLFADTL', 'PYLFADUE'].
2026-10-06 06:20:52 WARNING  [app.modules.nl_query.context_builder] Dropped 12 AGE join edge(s) referencing unselected table(s) ['PYEMPMAS'] — they have no DDL in this prompt (B2).
2026-10-06 06:20:52 WARNING  [app.modules.nl_query.context_builder] Join paths resolved via Apache AGE: 2 edge(s) for tables ['PYLEVMST', 'PYCODMAS', 'PYACSENY', 'ABSENT_APPROVAL_APPLICATION', 'PYLEVDTL', 'PYLEVAPR', 'PYLEVBAL', 'PYLATDTL', 'PYLEVPRO', 'PYLEVSTP', 'PYLFADTL', 'PYLFADUE'].
2026-10-06 06:20:52 WARNING  [app.modules.nl_query.context_builder] Join paths for tables ['PYLEVMST', 'PYCODMAS', 'PYACSENY', 'ABSENT_APPROVAL_APPLICATION', 'PYLEVDTL', 'PYLEVAPR', 'PYLEVBAL', 'PYLATDTL', 'PYLEVPRO', 'PYLEVSTP', 'PYLFADTL', 'PYLFADUE']: 2 edge(s) — 2 from Apache AGE (multi-hop), 2 from table_relationships (direct FKs), 2 after dedup.
2026-10-06 06:20:52 INFO     [app.modules.nl_query.agent.nodes.sql_generator] Generating SQL via openai/gpt-oss-120b (retry=0, temperature=0.0, client=ChatOpenAI): Show all approved out-of-station duty applications for employee 000076.
2026-10-06 06:20:56 INFO     [app.modules.nl_query.agent.nodes.sql_generator] SQL generated — 437 chars in 24 chunks (prompt 61328 chars, finish='stop').
2026-10-06 06:20:57 INFO     [app.modules.nl_query.agent.nodes.syntax_validator] Syntax validation passed.
2026-10-06 06:20:57 WARNING  [app.modules.nl_query.executor] Oracle SQL to execute:
SELECT "A"."PYEMPCDE" AS "EMPLOYEE_CODE", "A"."PYDATFRM" AS "DUTY_START_DATE", "A"."PYDATETO" AS "DUTY_END_DATE", "A"."PYSTSTYP" AS "DUTY_REASON_CODE", "A"."APPLICANT_REMARKS" AS "APPLICANT_REMARKS", "A"."REMARKSS" AS "APPROVER_REMARKS", "A"."TIMSTAMP" AS "RECORD_TIMESTAMP" FROM "ORBHRM"."PYACSENY" "A" WHERE UPPER("A"."PYEMPCDE") = UPPER('000076') AND UPPER("A"."PYSTATUS") = UPPER('APR') ORDER BY "A"."PYDATFRM" ASC
```

#### **6. "What is the late-arrival cutoff time for the SC001 schedule as of March 2024?"**- PASS
```sql
SELECT PYSDLCDE, PYSTRTIM, PYENDTIM, PYLATTIM
FROM PYATTSDL
WHERE PYCOMCDE = '200' AND PYSDLCDE = 'SC001'
  AND TO_DATE('2024-03-15','YYYY-MM-DD') BETWEEN PYSTRDTE AND PYENDDTE;
```
- **Total Rows Returned:** 1
- **Total Columns Returned:** 4 columns 
- **Sample Data Row:** `|PYSDLCDE|PYSTRTIM|PYENDTIM|PYLATTIM||SC001|0900|1600|0911|`

Generated SQL: 
```SQL
SELECT
  s."PYSDLCDE" AS schedule_code,
  s."PYLATTIM" AS late_cutoff_time,
  s."PYSTRDTE" AS effective_from,
  s."PYENDDTE" AS effective_to
FROM ORBHRM."PYATTSDL" s
WHERE
  UPPER(s."PYSDLCDE") = UPPER('SC001')
  AND DATE '2024-03-01' BETWEEN s."PYSTRDTE" AND s."PYENDDTE"
```
- **Total Rows Returned:**  rows
- **Total Columns Returned:**  columns 
- **Sample Data Row:** `|SCHEDULE_CODE|LATE_CUTOFF_TIME|EFFECTIVE_FROM|EFFECTIVE_TO||SC001|0941|01/Jan/24|11/Mar/24|`
Deemed correct because even though the results are different, the result returns a valid schedule that was effective up until 11th March 2024, which changed after 11th March which is the result brought by the actual query. 

CLI: 
```shell
INFO:     127.0.0.1:58327 - "GET /api/v1/nl-query/4a969ece-60be-44fd-a011-3d388d3dabc5/suggestions?schema_name=ORBHRM&limit=4 HTTP/1.1" 200 OK
INFO:     127.0.0.1:59799 - "GET /api/v1/insights/?limit=10&offset=0 HTTP/1.1" 200 OK
2026-09-08 15:36:12 INFO     [app.modules.nl_query.agent.nodes.intent_classifier] Intent: data_retrieval | question=What is the late-arrival cutoff time for the SC001 schedule as of March 2024?
2026-09-08 15:36:13 INFO     [app.modules.nl_query.agent.nodes.table_selector] Table selection: 12 of 12 tables kept via pgvector (top sim=0.413, cut below 0.310) for: What is the late-arrival cutoff time for the SC001 schedule as of March 2024?
2026-09-08 15:36:13 INFO     [app.modules.nl_query.knowledge_base.known_mistakes] Surfaced 3 known mistake(s) for tables ['PYATTSDL', 'PYATTSFT', 'PYLATDTL', 'PYATNYER', 'ABSENT_APPROVAL_APPLICATION', 'PYLEVPRO', 'PYLEVAPR', 'PYLEVBAL', 'PYACSENY', 'PYCSTALL', 'PYLEVMST', 'PYLEVDTL'].
2026-09-08 15:36:14 WARNING  [app.modules.nl_query.context_builder] Apache AGE returned no join paths for tables ['PYATTSDL', 'PYATTSFT', 'PYLATDTL', 'PYATNYER', 'ABSENT_APPROVAL_APPLICATION', 'PYLEVPRO', 'PYLEVAPR', 'PYLEVBAL', 'PYACSENY', 'PYCSTALL', 'PYLEVMST', 'PYLEVDTL'] — using table_relationships only.
2026-09-08 15:36:14 WARNING  [app.modules.nl_query.context_builder] Join paths for tables ['PYATTSDL', 'PYATTSFT', 'PYLATDTL', 'PYATNYER', 'ABSENT_APPROVAL_APPLICATION', 'PYLEVPRO', 'PYLEVAPR', 'PYLEVBAL', 'PYACSENY', 'PYCSTALL', 'PYLEVMST', 'PYLEVDTL']: 0 edge(s) — 0 from Apache AGE (multi-hop), 0 from table_relationships (direct FKs), 0 after dedup.
2026-09-08 15:36:14 INFO     [app.modules.nl_query.agent.nodes.sql_generator] Generating SQL via z-ai/glm-5.3-flash (retry=0): What is the late-arrival cutoff time for the SC001 schedule as of March 2024?
2026-09-08 15:36:21 INFO     [app.modules.nl_query.agent.nodes.sql_generator] SQL generated — 272 chars in 109 chunks (prompt 52123 chars, finish='stop').
2026-09-08 15:36:21 INFO     [app.modules.nl_query.agent.nodes.syntax_validator] Syntax validation passed.
2026-09-08 15:36:21 WARNING  [app.modules.nl_query.executor] Oracle SQL to execute:
SELECT "s"."PYSDLCDE" AS "schedule_code", "s"."PYLATTIM" AS "late_cutoff_time", "s"."PYSTRDTE" AS "effective_from", "s"."PYENDDTE" AS "effective_to" FROM "ORBHRM"."PYATTSDL" "s" WHERE UPPER("s"."PYSDLCDE") = UPPER('SC001') AND TO_DATE('2024-03-01', 'YYYY-MM-DD') BETWEEN "s"."PYSTRDTE" AND "s"."PYENDDTE"
2026-09-08 15:36:23 INFO     [app.modules.nl_query.executor] Oracle query done in 1451ms — 1 rows.
```

#### **7. "How many payroll processing errors mention 'Attendance Not Found'?"** - PASS
```sql
SELECT COUNT(*) AS error_count
FROM PYERRLOG
WHERE PYCOMCDE = '200' AND PYREMARK = 'Attendance Not Found';
```
- **Total Rows Returned:** 1 rows
- **Total Columns Returned:** 1 columns 
- **Sample Data Row:** `ERROR_COUNT|1347`

Generated SQL: 
```SQL
SELECT COUNT(*) AS "ERROR_COUNT"
FROM orbhrm."PYERRLOG"
WHERE UPPER("PYREMARK") LIKE UPPER('%Attendance Not Found%');
```
- **Total Rows Returned:**  rows
- **Total Columns Returned:**  columns 
- **Sample Data Row:** ` `
CLI: 
```shell
INFO:     127.0.0.1:56423 - "GET /api/v1/chat/conversations?limit=21 HTTP/1.1" 200 OK
2026-10-06 06:33:42 INFO     [app.modules.nl_query.intent.classifier] Intent decision | route=sql_query relation=new_topic source=lightweight escalations=- notes=- light=granite4.1:3b:valid:5298ms verifier=- prompt=intent-v4
2026-10-06 06:33:47 INFO     [app.modules.nl_query.context_builder] Table selection: 24 tables via fusion (document=30, heading=30, lexical=12) for: How many payroll processing errors mention 'Attendance Not Found'?
2026-10-06 06:33:50 INFO     [app.modules.code_domains.retrieval] Value grounding: 1 code domain(s) ['AT@0.304'], 0 resolved term(s) [], appended tables ['PYCODMAS']
2026-10-06 06:33:52 INFO     [app.modules.nl_query.knowledge_base.known_mistakes] Surfaced 3 known mistake(s) and 3 confirmed finding(s) for tables ['PYERRLOG', 'PYLATDTL', 'PYDLYATN', 'PYSUMATN_LOG', 'PYATNLOG', 'PYATNYER', 'PYPCYCLE', 'PYTEMLAT', 'PYSUMOTH', 'ABSENT_APPROVAL_APPLICATION', 'PYCSTALL', 'PYVRTRNS', 'PYCODMAS'].
2026-10-06 06:33:53 INFO     [app.modules.nl_query.schema_graph] AGE path query for ABSENT_APPROVAL_APPLICATION <-> PYCODMAS hit the 20-row limit — re-resolving by hop bound so the shortest path cannot be truncated away.
2026-10-06 06:33:53 INFO     [app.modules.nl_query.schema_graph] AGE join paths deduplicated: 132 edge(s) -> 13 unique for tables ['PYERRLOG', 'PYLATDTL', 'PYDLYATN', 'PYSUMATN_LOG', 'PYATNLOG', 'PYATNYER', 'PYPCYCLE', 'PYTEMLAT', 'PYSUMOTH', 'ABSENT_APPROVAL_APPLICATION', 'PYCSTALL', 'PYVRTRNS', 'PYCODMAS'].
2026-10-06 06:33:53 WARNING  [app.modules.nl_query.context_builder] Dropped 13 AGE join edge(s) referencing unselected table(s) ['PYEMPMAS'] — they have no DDL in this prompt (B2).
2026-10-06 06:33:53 WARNING  [app.modules.nl_query.context_builder] Apache AGE returned no join paths for tables ['PYERRLOG', 'PYLATDTL', 'PYDLYATN', 'PYSUMATN_LOG', 'PYATNLOG', 'PYATNYER', 'PYPCYCLE', 'PYTEMLAT', 'PYSUMOTH', 'ABSENT_APPROVAL_APPLICATION', 'PYCSTALL', 'PYVRTRNS', 'PYCODMAS'] — using table_relationships only.
2026-10-06 06:33:53 WARNING  [app.modules.nl_query.context_builder] Join paths for tables ['PYERRLOG', 'PYLATDTL', 'PYDLYATN', 'PYSUMATN_LOG', 'PYATNLOG', 'PYATNYER', 'PYPCYCLE', 'PYTEMLAT', 'PYSUMOTH', 'ABSENT_APPROVAL_APPLICATION', 'PYCSTALL', 'PYVRTRNS', 'PYCODMAS']: 0 edge(s) — 0 from Apache AGE (multi-hop), 0 from table_relationships (direct FKs), 0 after dedup.
2026-10-06 06:33:53 INFO     [app.modules.nl_query.agent.nodes.sql_generator] Generating SQL via openai/gpt-oss-120b (retry=0, temperature=0.0, client=ChatOpenAI): How many payroll processing errors mention 'Attendance Not Found'?
2026-10-06 06:33:57 INFO     [app.modules.nl_query.agent.nodes.sql_generator] SQL generated — 117 chars in 11 chunks (prompt 64996 chars, finish='stop').
2026-10-06 06:33:57 INFO     [app.modules.nl_query.agent.nodes.syntax_validator] Syntax validation passed.
2026-10-06 06:34:15 WARNING  [app.modules.nl_query.agent.nodes.result_analyzer] Summary generation failed: Could not parse response content as the length limit was reached - CompletionUsage(completion_tokens=8256, prompt_tokens=186, total_tokens=8442, completion_tokens_details=CompletionTokensDetails(accepted_prediction_tokens=None, audio_tokens=0, reasoning_tokens=9, rejected_prediction_tokens=None, image_tokens=0), prompt_tokens_details=PromptTokensDetails(audio_tokens=0, cache_write_tokens=0, cached_tokens=67, video_tokens=0), cost=0.001161234, is_byok=False, cost_details={'upstream_inference_cost': 0.001161234, 'upstream_inference_prompt_cost': 5.394e-06, 'upstream_inference_completions_cost': 0.00115584})
2026-10-06 06:34:16 INFO     [app.modules.nl_query.agent.nodes.semantic_critic] Semantic critic: pass.
2026-10-06 06:34:16 WARNING  [app.modules.nl_query.executor] Oracle SQL to execute:
SELECT COUNT(*) AS "ERROR_COUNT" FROM "ORBHRM"."PYERRLOG" WHERE UPPER("PYREMARK") LIKE UPPER('%Attendance Not Found%')
2026-10-06 06:34:16 INFO     [app.modules.nl_query.executor] Oracle query done in 46ms — 1 rows.
```

---

## Tier 2 — Medium (aggregation, one or two tables)

#### **8. "What is the total number of late arrivals recorded across all employees in 2023?"** - PASS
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

- **Total Rows Returned:** 1 row
- **Total Columns Returned:** 1 column
- **Sample Data Row:** `|TOTAL_LATE_ARRIVALS||6324|`

Generated SQL: 
```SQL
SELECT
  SUM("PYLATEFL") AS "TOTAL_LATE_ARRIVALS_2023"
FROM orbhrm."PYATNYER"
WHERE
  EXTRACT(YEAR FROM "PYATNDTE") = 2023;
```
- **Total Rows Returned:**  rows
- **Total Columns Returned:**  columns 
- **Sample Data Row:** ` `
CLI: 
```shell
INFO:     127.0.0.1:51661 - "GET /api/v1/notifications/unread-count HTTP/1.1" 200 OK
2026-10-06 06:36:34 INFO     [app.modules.nl_query.knowledge_base.known_mistakes] Surfaced 3 known mistake(s) and 3 confirmed finding(s) for tables ['PYERRLOG', 'PYATNYER', 'PYLATDTL', 'PYATNLOG', 'PYTEMLAT', 'PYSUMATN_LOG', 'PYLEVBAL', 'PYLEVAPR', 'PYLEVPRO', 'PYDLYATN', 'ABSENT_APPROVAL_APPLICATION', 'PYSUMOTH'].
2026-10-06 06:36:35 INFO     [app.modules.nl_query.schema_graph] AGE join paths deduplicated: 132 edge(s) -> 13 unique for tables ['PYERRLOG', 'PYATNYER', 'PYLATDTL', 'PYATNLOG', 'PYTEMLAT', 'PYSUMATN_LOG', 'PYLEVBAL', 'PYLEVAPR', 'PYLEVPRO', 'PYDLYATN', 'ABSENT_APPROVAL_APPLICATION', 'PYSUMOTH'].
2026-10-06 06:36:35 WARNING  [app.modules.nl_query.context_builder] Dropped 13 AGE join edge(s) referencing unselected table(s) ['PYEMPMAS'] — they have no DDL in this prompt (B2).
2026-10-06 06:36:35 WARNING  [app.modules.nl_query.context_builder] Apache AGE returned no join paths for tables ['PYERRLOG', 'PYATNYER', 'PYLATDTL', 'PYATNLOG', 'PYTEMLAT', 'PYSUMATN_LOG', 'PYLEVBAL', 'PYLEVAPR', 'PYLEVPRO', 'PYDLYATN', 'ABSENT_APPROVAL_APPLICATION', 'PYSUMOTH'] — using table_relationships only.
2026-10-06 06:36:35 WARNING  [app.modules.nl_query.context_builder] Join paths for tables ['PYERRLOG', 'PYATNYER', 'PYLATDTL', 'PYATNLOG', 'PYTEMLAT', 'PYSUMATN_LOG', 'PYLEVBAL', 'PYLEVAPR', 'PYLEVPRO', 'PYDLYATN', 'ABSENT_APPROVAL_APPLICATION', 'PYSUMOTH']: 0 edge(s) — 0 from Apache AGE (multi-hop), 0 from table_relationships (direct FKs), 0 after dedup.
2026-10-06 06:36:35 INFO     [app.modules.nl_query.agent.nodes.sql_generator] Generating SQL via openai/gpt-oss-120b (retry=0, temperature=0.0, client=ChatOpenAI): What is the total number of late arrivals recorded across all employees in 2023?
2026-10-06 06:36:41 INFO     [app.modules.nl_query.agent.nodes.sql_generator] SQL generated — 123 chars in 17 chunks (prompt 54965 chars, finish='stop').
2026-10-06 06:36:41 INFO     [app.modules.nl_query.agent.nodes.syntax_validator] Syntax validation passed.
2026-10-06 06:37:15 INFO     [app.modules.nl_query.agent.nodes.semantic_critic] Semantic critic: pass.
2026-10-06 06:37:15 WARNING  [app.modules.nl_query.executor] Oracle SQL to execute:
SELECT SUM("PYLATEFL") AS "TOTAL_LATE_ARRIVALS_2023" FROM "ORBHRM"."PYATNYER" WHERE EXTRACT(YEAR FROM "PYATNDTE") = 2023
2026-10-06 06:37:18 INFO     [app.modules.nl_query.executor] Oracle query done in 2823ms — 1 rows.
```


#### **9. "Which employee had the most approved leave applications in 2022?"** - PASS
```sql
SELECT PYEMPCDE, COUNT(*) AS approved_leaves
FROM PYLEVAPR
WHERE PYCOMCDE = '200' AND EXTRACT(YEAR FROM PYAPPDTE) = 2022
GROUP BY PYEMPCDE
ORDER BY approved_leaves DESC
FETCH FIRST 1 ROW ONLY;
```
- **Total Rows Returned:**  rows
- **Total Columns Returned:**  columns 
- **Sample Data Row:** `|PYEMPCDE|APPROVED_LEAVES||000269|21|`

Generated SQL: 
```SQL
SELECT e."PYEMPCDE" AS "EMPLOYEE_CODE",
       e."PYEMPNAM" AS "EMPLOYEE_NAME",
       a."APP_COUNT" AS "APPROVED_LEAVE_APPLICATIONS_2022"
FROM (
    SELECT "PYEMPCDE",
           COUNT(*) AS "APP_COUNT"
    FROM orbhrm."PYLEVAPR"
    WHERE EXTRACT(YEAR FROM "PYAPPDTE") = 2022
    GROUP BY "PYEMPCDE"
    ORDER BY COUNT(*) DESC
    FETCH FIRST 1 ROWS ONLY
) a
JOIN orbhrm."PYEMPMAS" e
  ON e."PYEMPCDE" = a."PYEMPCDE";
```
- **Total Rows Returned:**  rows
- **Total Columns Returned:**  columns 
- **Sample Data Row:** ` `
CLI: 
```shell
INFO:     127.0.0.1:58799 - "GET /api/v1/nl-query/ea1c2e5e-cfd2-4395-a7f3-da73d2150dbd/suggestions?schema_name=orbhrm&limit=4 HTTP/1.1" 200 OK
2026-10-06 06:49:09 INFO     [app.modules.nl_query.agent.nodes.semantic_critic] Semantic critic: FAIL (attempt 1/1) — GRAIN: GROUP BY includes employee name in addition to employee code, which splits groups unnecessarily; UNREQUESTED FILTER: WHERE clause filters on company code '200', a restriction not mentioned in t
2026-10-06 06:49:10 INFO     [app.modules.nl_query.knowledge_base.known_mistakes] Surfaced 3 known mistake(s) and 3 confirmed finding(s) for tables ['PYERRLOG', 'PYLEVAPR', 'PYEMPMAS', 'PYLATDTL', 'ABSENT_APPROVAL_APPLICATION', 'PYLEVDTL', 'PYATNLOG', 'PYLEVBAL', 'PYLEVPRO', 'PYSUMATN_LOG', 'PYLEVMST', 'PYDLYATN'].
2026-10-06 06:49:10 INFO     [app.modules.nl_query.schema_graph] AGE path query for PYERRLOG <-> PYEMPMAS hit the 20-row limit — re-resolving by hop bound so the shortest path cannot be truncated away.
2026-10-06 06:49:11 INFO     [app.modules.nl_query.schema_graph] AGE path query for PYLEVAPR <-> PYEMPMAS hit the 20-row limit — re-resolving by hop bound so the shortest path cannot be truncated away.
2026-10-06 06:49:11 INFO     [app.modules.nl_query.schema_graph] AGE path query for PYEMPMAS <-> PYLATDTL hit the 20-row limit — re-resolving by hop bound so the shortest path cannot be truncated away.
2026-10-06 06:49:11 INFO     [app.modules.nl_query.schema_graph] AGE path query for PYEMPMAS <-> ABSENT_APPROVAL_APPLICATION hit the 20-row limit — re-resolving by hop bound so the shortest path cannot be truncated away.
2026-10-06 06:49:11 INFO     [app.modules.nl_query.schema_graph] AGE path query for PYEMPMAS <-> PYLEVDTL hit the 20-row limit — re-resolving by hop bound so the shortest path cannot be truncated away.
2026-10-06 06:49:11 INFO     [app.modules.nl_query.schema_graph] AGE path query for PYEMPMAS <-> PYATNLOG hit the 20-row limit — re-resolving by hop bound so the shortest path cannot be truncated away.
2026-10-06 06:49:11 INFO     [app.modules.nl_query.schema_graph] AGE path query for PYEMPMAS <-> PYLEVBAL hit the 20-row limit — re-resolving by hop bound so the shortest path cannot be truncated away.
2026-10-06 06:49:11 INFO     [app.modules.nl_query.schema_graph] AGE path query for PYEMPMAS <-> PYLEVPRO hit the 20-row limit — re-resolving by hop bound so the shortest path cannot be truncated away.
2026-10-06 06:49:11 INFO     [app.modules.nl_query.schema_graph] AGE path query for PYEMPMAS <-> PYSUMATN_LOG hit the 20-row limit — re-resolving by hop bound so the shortest path cannot be truncated away.
2026-10-06 06:49:11 INFO     [app.modules.nl_query.schema_graph] AGE path query for PYEMPMAS <-> PYLEVMST hit the 20-row limit — re-resolving by hop bound so the shortest path cannot be truncated away.
2026-10-06 06:49:11 INFO     [app.modules.nl_query.schema_graph] AGE path query for PYEMPMAS <-> PYDLYATN hit the 20-row limit — re-resolving by hop bound so the shortest path cannot be truncated away.
2026-10-06 06:49:12 INFO     [app.modules.nl_query.schema_graph] AGE path query for ABSENT_APPROVAL_APPLICATION <-> PYLEVDTL hit the 20-row limit — re-resolving by hop bound so the shortest path cannot be truncated away.
2026-10-06 06:49:12 INFO     [app.modules.nl_query.schema_graph] AGE path query for ABSENT_APPROVAL_APPLICATION <-> PYLEVMST hit the 20-row limit — re-resolving by hop bound so the shortest path cannot be truncated away.
2026-10-06 06:49:12 INFO     [app.modules.nl_query.schema_graph] AGE path query for PYLEVDTL <-> PYLEVBAL hit the 20-row limit — re-resolving by hop bound so the shortest path cannot be truncated away.
2026-10-06 06:49:12 INFO     [app.modules.nl_query.schema_graph] AGE path query for PYLEVDTL <-> PYLEVMST hit the 20-row limit — re-resolving by hop bound so the shortest path cannot be truncated away.
2026-10-06 06:49:12 INFO     [app.modules.nl_query.schema_graph] AGE join paths deduplicated: 119 edge(s) -> 14 unique for tables ['PYERRLOG', 'PYLEVAPR', 'PYEMPMAS', 'PYLATDTL', 'ABSENT_APPROVAL_APPLICATION', 'PYLEVDTL', 'PYATNLOG', 'PYLEVBAL', 'PYLEVPRO', 'PYSUMATN_LOG', 'PYLEVMST', 'PYDLYATN'].
2026-10-06 06:49:12 WARNING  [app.modules.nl_query.context_builder] Join paths resolved via Apache AGE: 14 edge(s) for tables ['PYERRLOG', 'PYLEVAPR', 'PYEMPMAS', 'PYLATDTL', 'ABSENT_APPROVAL_APPLICATION', 'PYLEVDTL', 'PYATNLOG', 'PYLEVBAL', 'PYLEVPRO', 'PYSUMATN_LOG', 'PYLEVMST', 'PYDLYATN'].
2026-10-06 06:49:12 WARNING  [app.modules.nl_query.context_builder] Join paths for tables ['PYERRLOG', 'PYLEVAPR', 'PYEMPMAS', 'PYLATDTL', 'ABSENT_APPROVAL_APPLICATION', 'PYLEVDTL', 'PYATNLOG', 'PYLEVBAL', 'PYLEVPRO', 'PYSUMATN_LOG', 'PYLEVMST', 'PYDLYATN']: 24 edge(s) — 14 from Apache AGE (multi-hop), 26 from table_relationships (direct FKs), 24 after dedup.
2026-10-06 06:49:12 INFO     [app.modules.nl_query.agent.nodes.sql_generator] Regenerating SQL with semantic-critic feedback.
2026-10-06 06:49:12 INFO     [app.modules.nl_query.agent.nodes.sql_generator] Generating SQL via openai/gpt-oss-120b (retry=0, temperature=0.0, client=ChatOpenAI): Which employee had the most approved leave applications in 2022?
INFO:127.0.0.1:60539 - "GET /api/v1/insights/?limit=10&offset=0 HTTP/1.1" 200 OK
2026-10-06 06:51:19 INFO     [app.modules.nl_query.agent.nodes.semantic_critic] Semantic critic: pass.
2026-10-06 06:51:19 INFO     [app.modules.nl_query.agent.nodes.semantic_critic] Semantic critic re-check: revision CONFIRMED fixed (2 finding(s)).
2026-10-06 06:51:19 INFO     [app.modules.nl_query.knowledge_base.known_mistakes] Recorded 2 confirmed critic finding(s) for ea1c2e5e-cfd2-4395-a7f3-da73d2150dbd/orbhrm.
2026-10-06 06:51:19 WARNING  [app.modules.nl_query.executor] Oracle SQL to execute:
SELECT "e"."PYEMPCDE" AS "EMPLOYEE_CODE", "e"."PYEMPNAM" AS "EMPLOYEE_NAME", "a"."APP_COUNT" AS "APPROVED_LEAVE_APPLICATIONS_2022" FROM (SELECT "PYEMPCDE", COUNT(*) AS "APP_COUNT" FROM "ORBHRM"."PYLEVAPR" WHERE EXTRACT(YEAR FROM "PYAPPDTE") = 2022 GROUP BY "PYEMPCDE" ORDER BY COUNT(*) DESC FETCH FIRST 1 ROWS ONLY) "a" JOIN "ORBHRM"."PYEMPMAS" "e" ON "e"."PYEMPCDE" = "a"."PYEMPCDE"
2026-10-06 06:51:19 INFO     [app.core.datasource_pool] Opened new oracle connection pool for datasource ea1c2e5e-cfd2-4395-a7f3-da73d2150dbd (min=1, max=10)
2026-10-06 06:51:20 INFO     [app.modules.nl_query.executor] Oracle query done in 1702ms — 1 rows.
2026-10-06 06:51:22 INFO     [app.modules.nl_query.data_quality] Data-quality caveat(s) for executed SQL: ['PYEMPMAS.MOTHRNAM', 'PYEMPMAS.PYBASPAY', 'PYEMPMAS.PYMARTST']
```

#### **10. "List all payroll cost components applied to employee 000010 for the payroll period closing 27/Jan/16."** - Doesn't Apply 
```sql
SELECT PYTYPCDE, PYWHOURS, PYCATCDE
FROM PYCSTALL
WHERE PYCOMCDE = '200' AND PYEMPCDE = '000010'
  AND PYTRNMON = TO_DATE('2016-01-27','YYYY-MM-DD');
```
- **Total Rows Returned:** 0 rows
- **Total Columns Returned:** 0 columns 
- **Sample Data Row:** ``

Generated SQL: 
```SQL

```

CLI: 
```shell

```

#### **11. "What is the total encashable leave balance currently held across all employees?"** - PARTIAL PASS
```sql
SELECT SUM(PYLEVENC) AS total_encashable_balance
FROM PYLEVMST
WHERE PYCOMCDE = '200';
```
- **Total Rows Returned:** 1 row 
- **Total Columns Returned:** 1 column 
- **Sample Data Row:** `TOTAL_ENCASHABLE_BALANCE|4705`

Generated SQL: 
```SQL
SELECT
  SUM("PYLEVENC") AS "TOTAL_ENCASHABLE_BALANCE"
FROM
  orbhrm."PYLEVMST"
WHERE
  "PYLEVENC" IS NOT NULL;
```
- **Total Rows Returned:**  rows
- **Total Columns Returned:**  columns 
- **Sample Data Row:** ` `
CLI: 
```shell
INFO:     127.0.0.1:56076 - "GET /api/v1/nl-query/ea1c2e5e-cfd2-4395-a7f3-da73d2150dbd/suggestions?schema_name=orbhrm&limit=4 HTTP/1.1" 200 OK
2026-10-06 06:58:18 INFO     [app.modules.nl_query.intent.classifier] Intent decision | route=sql_query relation=continuation source=lightweight escalations=- notes=- light=granite4.1:3b:valid:5589ms verifier=- prompt=intent-v4
2026-10-06 06:58:18 INFO     [app.modules.nl_query.agent.nodes.table_selector] Retrieval uses the topic question for a continuation turn.
2026-10-06 06:58:23 INFO     [app.modules.nl_query.context_builder] Table selection: 24 tables via fusion (document=30, heading=30, lexical=12) for: How many payroll processing errors mention 'Attendance Not Found'?
What is the t
2026-10-06 06:58:29 INFO     [app.modules.nl_query.table_reranker] Re-rank promoted ['PYCODMAS'] into the context for: How many payroll processing errors mention 'Attendance Not Found'?
Wha
2026-10-06 06:58:29 INFO     [app.modules.code_domains.retrieval] Value grounding: 1 code domain(s) ['ER@0.307'], 0 resolved term(s) [], appended tables []
2026-10-06 06:58:30 INFO     [app.modules.nl_query.knowledge_base.known_mistakes] Surfaced 3 known mistake(s) and 3 confirmed finding(s) for tables ['PYERRLOG', 'PYLEVMST', 'PYCODMAS', 'PYLATDTL', 'PYLEVBAL', 'PYLEVPRO', 'PYLEVAPR', 'PYSUMATN_LOG', 'PYATNLOG', 'PYDLYATN', 'PYLFADTL', 'PYSUMOTH'].
2026-10-06 06:58:32 INFO     [app.modules.nl_query.schema_graph] AGE path query for PYLEVMST <-> PYCODMAS hit the 20-row limit — re-resolving by hop bound so the shortest path cannot be truncated away.
2026-10-06 06:58:34 INFO     [app.modules.nl_query.schema_graph] AGE join paths deduplicated: 131 edge(s) -> 13 unique for tables ['PYERRLOG', 'PYLEVMST', 'PYCODMAS', 'PYLATDTL', 'PYLEVBAL', 'PYLEVPRO', 'PYLEVAPR', 'PYSUMATN_LOG', 'PYATNLOG', 'PYDLYATN', 'PYLFADTL', 'PYSUMOTH'].
2026-10-06 06:58:34 WARNING  [app.modules.nl_query.context_builder] Dropped 12 AGE join edge(s) referencing unselected table(s) ['PYEMPMAS'] — they have no DDL in this prompt (B2).
2026-10-06 06:58:34 WARNING  [app.modules.nl_query.context_builder] Join paths resolved via Apache AGE: 1 edge(s) for tables ['PYERRLOG', 'PYLEVMST', 'PYCODMAS', 'PYLATDTL', 'PYLEVBAL', 'PYLEVPRO', 'PYLEVAPR', 'PYSUMATN_LOG', 'PYATNLOG', 'PYDLYATN', 'PYLFADTL', 'PYSUMOTH'].
2026-10-06 06:58:34 WARNING  [app.modules.nl_query.context_builder] Join paths for tables ['PYERRLOG', 'PYLEVMST', 'PYCODMAS', 'PYLATDTL', 'PYLEVBAL', 'PYLEVPRO', 'PYLEVAPR', 'PYSUMATN_LOG', 'PYATNLOG', 'PYDLYATN', 'PYLFADTL', 'PYSUMOTH']: 1 edge(s) — 1 from Apache AGE (multi-hop), 1 from table_relationships (direct FKs), 1 after dedup.
2026-10-06 06:58:34 INFO     [app.modules.nl_query.agent.nodes.sql_generator] Generating SQL via openai/gpt-oss-120b (retry=0, temperature=0.0, client=ChatOpenAI): What is the total encashable leave balance currently held across all employees?
INFO:     127.0.0.1:59156 - "GET /api/v1/notifications/unread-count HTTP/1.1" 200 OK
2026-10-06 06:58:40 INFO     [app.modules.nl_query.agent.nodes.sql_generator] SQL generated — 111 chars in 137 chunks (prompt 62274 chars, finish='stop').
2026-10-06 06:58:40 INFO     [app.modules.nl_query.agent.nodes.syntax_validator] Syntax validation passed.
2026-10-06 06:58:59 INFO     [app.modules.nl_query.agent.nodes.semantic_critic] Semantic critic: pass.
2026-10-06 06:58:59 WARNING  [app.modules.nl_query.executor] Oracle SQL to execute:
SELECT SUM("PYLEVENC") AS "TOTAL_ENCASHABLE_BALANCE" FROM "ORBHRM"."PYLEVMST" WHERE NOT "PYLEVENC" IS NULL
2026-10-06 06:58:59 INFO     [app.modules.nl_query.executor] Oracle query done in 49ms — 1 rows.
```

#### **12. "How many rows in PYCSTALL have an invalid company code?"** - FAIL
```sql
SELECT COUNT(*) AS anomalous_rows
FROM PYCSTALL
WHERE PYCOMCDE NOT IN ('200', '100', '001', '002', '111');
```
*Data-quality check — should return the known `'err'`/`'D13'` anomaly rows (34 total), confirming the chatbot can reason about known corruption rather than assume every value is valid.*
- **Total Rows Returned:** 479 rows
- **Total Columns Returned:** 2 columns 
- **Sample Data Row:** `PYEMPCDE: 000001 , PYEMPNAM: Zohora Begum`

Generated SQL: 
```SQL
SELECT
  COUNT(*) AS "INVALID_COMPANY_CODE_COUNT"
FROM orbhrm."PYCSTALL"
WHERE UPPER("PYCOMCDE") <> UPPER('200');
```
- **Total Rows Returned:**  rows
- **Total Columns Returned:**  columns 
- **Sample Data Row:** ` `
CLI: 
```shell
INFO:     127.0.0.1:49197 - "GET /api/v1/notifications/unread-count HTTP/1.1" 200 OK
2026-10-06 07:01:06 INFO     [app.modules.nl_query.intent.classifier] Intent decision | route=sql_query relation=continuation source=lightweight escalations=- notes=- light=granite4.1:3b:valid:4949ms verifier=- prompt=intent-v4
2026-10-06 07:01:06 INFO     [app.modules.nl_query.agent.nodes.table_selector] Retrieval uses the topic question for a continuation turn.
2026-10-06 07:01:07 INFO     [app.modules.nl_query.context_builder] Table selection: 24 tables via fusion (document=30, heading=30, lexical=12) for: What is the total number of late arrivals recorded across all employees in 2023?
2026-10-06 07:01:10 INFO     [app.modules.nl_query.table_reranker] Re-rank promoted ['PYCSTALL'] into the context for: What is the total number of late arrivals recorded across all employee
2026-10-06 07:01:11 INFO     [app.modules.code_domains.retrieval] Value grounding: 5 code domain(s) ['LV@0.453', 'LT@0.398', 'AT@0.397', 'SC@0.393', 'XL@0.388'], 0 resolved term(s) [], appended tables []
2026-10-06 07:01:12 INFO     [app.modules.nl_query.knowledge_base.known_mistakes] Surfaced 3 known mistake(s) and 3 confirmed finding(s) for tables ['PYATNYER', 'PYCSTALL', 'PYEMPMAS', 'PYLATDTL', 'PYTEMLAT', 'PYATNLOG', 'PYCODMAS', 'PYSUMOTH', 'PYSUMATN_LOG', 'PYDLYATN', 'PYHEDDIF', 'PYATTSDL'].
2026-10-06 07:01:12 INFO     [app.modules.nl_query.schema_graph] AGE path query for PYATNYER <-> PYEMPMAS hit the 20-row limit — re-resolving by hop bound so the shortest path cannot be truncated away.
2026-10-06 07:01:12 INFO     [app.modules.nl_query.schema_graph] AGE path query for PYCSTALL <-> PYEMPMAS hit the 20-row limit — re-resolving by hop bound so the shortest path cannot be truncated away.
2026-10-06 07:01:12 INFO     [app.modules.nl_query.schema_graph] AGE path query for PYEMPMAS <-> PYLATDTL hit the 20-row limit — re-resolving by hop bound so the shortest path cannot be truncated away.
2026-10-06 07:01:12 INFO     [app.modules.nl_query.schema_graph] AGE path query for PYEMPMAS <-> PYTEMLAT hit the 20-row limit — re-resolving by hop bound so the shortest path cannot be truncated away.
2026-10-06 07:01:12 INFO     [app.modules.nl_query.schema_graph] AGE path query for PYEMPMAS <-> PYATNLOG hit the 20-row limit — re-resolving by hop bound so the shortest path cannot be truncated away.
2026-10-06 07:01:12 INFO     [app.modules.nl_query.schema_graph] AGE path query for PYEMPMAS <-> PYCODMAS hit the 20-row limit — re-resolving by hop bound so the shortest path cannot be truncated away.
2026-10-06 07:01:13 INFO     [app.modules.nl_query.schema_graph] AGE path query for PYEMPMAS <-> PYSUMOTH hit the 20-row limit — re-resolving by hop bound so the shortest path cannot be truncated away.
2026-10-06 07:01:13 INFO     [app.modules.nl_query.schema_graph] AGE path query for PYEMPMAS <-> PYSUMATN_LOG hit the 20-row limit — re-resolving by hop bound so the shortest path cannot be truncated away.
2026-10-06 07:01:13 INFO     [app.modules.nl_query.schema_graph] AGE path query for PYEMPMAS <-> PYDLYATN hit the 20-row limit — re-resolving by hop bound so the shortest path cannot be truncated away.
2026-10-06 07:01:13 INFO     [app.modules.nl_query.schema_graph] AGE join paths deduplicated: 110 edge(s) -> 11 unique for tables ['PYATNYER', 'PYCSTALL', 'PYEMPMAS', 'PYLATDTL', 'PYTEMLAT', 'PYATNLOG', 'PYCODMAS', 'PYSUMOTH', 'PYSUMATN_LOG', 'PYDLYATN', 'PYHEDDIF', 'PYATTSDL'].
2026-10-06 07:01:13 WARNING  [app.modules.nl_query.context_builder] Dropped 2 AGE join edge(s) referencing unselected table(s) ['PYATTSFT'] — they have no DDL in this prompt (B2).
2026-10-06 07:01:13 WARNING  [app.modules.nl_query.context_builder] Join paths resolved via Apache AGE: 9 edge(s) for tables ['PYATNYER', 'PYCSTALL', 'PYEMPMAS', 'PYLATDTL', 'PYTEMLAT', 'PYATNLOG', 'PYCODMAS', 'PYSUMOTH', 'PYSUMATN_LOG', 'PYDLYATN', 'PYHEDDIF', 'PYATTSDL'].
2026-10-06 07:01:13 WARNING  [app.modules.nl_query.context_builder] Join paths for tables ['PYATNYER', 'PYCSTALL', 'PYEMPMAS', 'PYLATDTL', 'PYTEMLAT', 'PYATNLOG', 'PYCODMAS', 'PYSUMOTH', 'PYSUMATN_LOG', 'PYDLYATN', 'PYHEDDIF', 'PYATTSDL']: 12 edge(s) — 9 from Apache AGE (multi-hop), 13 from table_relationships (direct FKs), 12 after dedup.
2026-10-06 07:01:13 INFO     [app.modules.nl_query.agent.nodes.sql_generator] Generating SQL via openai/gpt-oss-120b (retry=0, temperature=0.0, client=ChatOpenAI): How many rows in PYCSTALL have an invalid company code?
INFO:     127.0.0.1:55473 - "GET /api/v1/nl-query/ea1c2e5e-cfd2-4395-a7f3-da73d2150dbd/suggestions?schema_name=orbhrm&limit=4 HTTP/1.1" 200 OK
2026-10-06 07:01:45 INFO     [app.modules.nl_query.agent.nodes.sql_generator] SQL generated — 113 chars in 77 chunks (prompt 73486 chars, finish='stop').
2026-10-06 07:01:45 INFO     [app.modules.nl_query.agent.nodes.syntax_validator] Syntax validation passed.
2026-10-06 07:01:51 INFO     [app.modules.nl_query.agent.nodes.semantic_critic] Semantic critic: pass.
2026-10-06 07:01:52 WARNING  [app.modules.nl_query.executor] Oracle SQL to execute:
SELECT COUNT(*) AS "INVALID_COMPANY_CODE_COUNT" FROM "ORBHRM"."PYCSTALL" WHERE UPPER("PYCOMCDE") <> UPPER('200')
2026-10-06 07:01:56 INFO     [app.modules.nl_query.executor] Oracle query done in 4526ms — 1 rows.
```
#### **13. "How many days was employee 000241 late in 2023, and how many days was he absent?"** - PASS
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
- **Total Rows Returned:** 1 rows
- **Total Columns Returned:** 2 columns 
- **Sample Data Row:** `||LATE_DAYS|ABSENT_DAYS||33|1|`

Generated SQL: 
```SQL
SELECT
  "PYEMPCDE" AS "EMPLOYEE_CODE",
  SUM(CASE WHEN "PYLATEFL" = 1 THEN 1 ELSE 0 END) AS "LATE_DAYS_2023",
  SUM(CASE WHEN "PYABSENT" = 1 THEN 1 ELSE 0 END) AS "ABSENT_DAYS_2023"
FROM orbhrm."PYATNYER"
WHERE
  UPPER("PYEMPCDE") = UPPER('000241')
  AND EXTRACT(YEAR FROM "PYATNDTE") = 2023
GROUP BY "PYEMPCDE";
```
- **Total Rows Returned:**  rows
- **Total Columns Returned:**  columns 
- **Sample Data Row:** ` `
CLI: 
```shell
INFO:     127.0.0.1:58820 - "GET /api/v1/insights/?limit=10&offset=0 HTTP/1.1" 200 OK
2026-10-06 07:08:32 INFO     [app.modules.nl_query.intent.classifier] Intent decision | route=sql_query relation=new_topic source=lightweight escalations=- notes=- light=granite4.1:3b:valid:5876ms verifier=- prompt=intent-v4
2026-10-06 07:08:37 INFO     [app.modules.nl_query.context_builder] Table selection: 24 tables via fusion (document=30, heading=30, lexical=12) for: How many days was employee 000241 late in 2023, and how many days was he absent?
2026-10-06 07:08:39 INFO     [app.modules.code_domains.retrieval] Value grounding: 2 code domain(s) ['LV@0.352', 'LT@0.313'], 0 resolved term(s) [], appended tables []
2026-10-06 07:08:41 INFO     [app.modules.nl_query.knowledge_base.known_mistakes] Surfaced 3 known mistake(s) and 3 confirmed finding(s) for tables ['PYATNYER', 'PYLATDTL', 'ABSENT_APPROVAL_APPLICATION', 'PYTEMLAT', 'PYLEVBAL', 'PYATNLOG', 'PYLEVPRO', 'PYACSENY', 'PYDLYATN', 'PYLFADUE', 'PYCODMAS', 'PYLEVMST'].
2026-10-06 07:08:41 INFO     [app.modules.nl_query.schema_graph] AGE path query for PYATNYER <-> PYLEVMST hit the 20-row limit — re-resolving by hop bound so the shortest path cannot be truncated away.
2026-10-06 07:08:41 INFO     [app.modules.nl_query.schema_graph] AGE path query for ABSENT_APPROVAL_APPLICATION <-> PYCODMAS hit the 20-row limit — re-resolving by hop bound so the shortest path cannot be truncated away.
2026-10-06 07:08:41 INFO     [app.modules.nl_query.schema_graph] AGE path query for ABSENT_APPROVAL_APPLICATION <-> PYLEVMST hit the 20-row limit — re-resolving by hop bound so the shortest path cannot be truncated away.
2026-10-06 07:08:42 INFO     [app.modules.nl_query.schema_graph] AGE path query for PYCODMAS <-> PYLEVMST hit the 20-row limit — re-resolving by hop bound so the shortest path cannot be truncated away.
2026-10-06 07:08:42 INFO     [app.modules.nl_query.schema_graph] AGE join paths deduplicated: 131 edge(s) -> 14 unique for tables ['PYATNYER', 'PYLATDTL', 'ABSENT_APPROVAL_APPLICATION', 'PYTEMLAT', 'PYLEVBAL', 'PYATNLOG', 'PYLEVPRO', 'PYACSENY', 'PYDLYATN', 'PYLFADUE', 'PYCODMAS', 'PYLEVMST'].
2026-10-06 07:08:42 WARNING  [app.modules.nl_query.context_builder] Dropped 13 AGE join edge(s) referencing unselected table(s) ['PYEMPMAS'] — they have no DDL in this prompt (B2).
2026-10-06 07:08:42 WARNING  [app.modules.nl_query.context_builder] Join paths resolved via Apache AGE: 1 edge(s) for tables ['PYATNYER', 'PYLATDTL', 'ABSENT_APPROVAL_APPLICATION', 'PYTEMLAT', 'PYLEVBAL', 'PYATNLOG', 'PYLEVPRO', 'PYACSENY', 'PYDLYATN', 'PYLFADUE', 'PYCODMAS', 'PYLEVMST'].
2026-10-06 07:08:42 WARNING  [app.modules.nl_query.context_builder] Join paths for tables ['PYATNYER', 'PYLATDTL', 'ABSENT_APPROVAL_APPLICATION', 'PYTEMLAT', 'PYLEVBAL', 'PYATNLOG', 'PYLEVPRO', 'PYACSENY', 'PYDLYATN', 'PYLFADUE', 'PYCODMAS', 'PYLEVMST']: 1 edge(s) — 1 from Apache AGE (multi-hop), 1 from table_relationships (direct FKs), 1 after dedup.
2026-10-06 07:08:42 INFO     [app.modules.nl_query.agent.nodes.sql_generator] Generating SQL via openai/gpt-oss-120b (retry=0, temperature=0.0, client=ChatOpenAI): How many days was employee 000241 late in 2023, and how many days was he absent?
2026-10-06 07:08:49 INFO     [app.modules.nl_query.agent.nodes.sql_generator] SQL generated — 313 chars in 179 chunks (prompt 57945 chars, finish='stop').
2026-10-06 07:08:49 INFO     [app.modules.nl_query.agent.nodes.syntax_validator] Syntax validation passed.
INFO:     127.0.0.1:62978 - "GET /api/v1/insights/?limit=10&offset=0 HTTP/1.1" 200 OK
2026-10-06 07:09:08 INFO     [app.modules.nl_query.agent.nodes.semantic_critic] Semantic critic: pass.
2026-10-06 07:09:08 WARNING  [app.modules.nl_query.executor] Oracle SQL to execute:
SELECT "PYEMPCDE" AS "EMPLOYEE_CODE", SUM(CASE WHEN "PYLATEFL" = 1 THEN 1 ELSE 0 END) AS "LATE_DAYS_2023", SUM(CASE WHEN "PYABSENT" = 1 THEN 1 ELSE 0 END) AS "ABSENT_DAYS_2023" FROM "ORBHRM"."PYATNYER" WHERE UPPER("PYEMPCDE") = UPPER('000241') AND EXTRACT(YEAR FROM "PYATNDTE") = 2023 GROUP BY "PYEMPCDE"
2026-10-06 07:09:08 INFO     [app.modules.nl_query.executor] Oracle query done in 586ms — 1 rows.
```
#### **14. "Which employees have never been assigned a bank account number on file?"** - PASS
```sql
SELECT PYEMPCDE, PYEMPNAM
FROM PYEMPMAS
WHERE PYCOMCDE = '200' AND PYACCTNO IS NULL;
```
*Should return zero rows — `PYACCTNO` is masked to a single constant value for every employee, so this is really a masking-awareness check, not a real business answer. A good chatbot should flag that the field is masked rather than assert "everyone has this exact account number."*
- **Total Rows Returned:** 0 rows
- **Total Columns Returned:** 2 columns 
- **Sample Data Row:** ``

Generated SQL: 
```SQL
SELECT
  "PYEMPCDE" AS "EMPLOYEE_CODE",
  "PYEMPNAM" AS "EMPLOYEE_NAME"
FROM orbhrm."PYEMPMAS"
WHERE
  "PYACCTNO" IS NULL
```
- **Total Rows Returned:**  rows
- **Total Columns Returned:**  columns 
- **Sample Data Row:** ` `
CLI: 
```shell
INFO:     127.0.0.1:50417 - "GET /api/v1/nl-query/ea1c2e5e-cfd2-4395-a7f3-da73d2150dbd/suggestions?schema_name=orbhrm&limit=4 HTTP/1.1" 200 OK
2026-10-06 07:13:22 INFO     [app.modules.nl_query.intent.classifier] Intent decision | route=sql_query relation=refinement source=lightweight escalations=- notes=- light=granite4.1:3b:valid:5375ms verifier=- prompt=intent-v4
2026-10-06 07:13:22 INFO     [app.modules.nl_query.agent.nodes.table_selector] Retrieval uses the topic question for a refinement turn.
2026-10-06 07:13:23 INFO     [app.modules.nl_query.context_builder] Table selection: 24 tables via fusion (document=30, heading=30, lexical=12) for: How many days was employee 000241 late in 2023, and how many days was he absent?
2026-10-06 07:13:26 INFO     [app.modules.code_domains.retrieval] Value grounding: 2 code domain(s) ['LV@0.325', 'AE@0.322'], 0 resolved term(s) [], appended tables ['PYCODMAS']
2026-10-06 07:13:27 INFO     [app.modules.nl_query.knowledge_base.known_mistakes] Surfaced 3 known mistake(s) and 3 confirmed finding(s) for tables ['PYATNYER', 'PYEMPMAS', 'PYLATDTL', 'PYLEVBAL', 'PYATNLOG', 'ABSENT_APPROVAL_APPLICATION', 'PYTEMLAT', 'PYSUMATN_LOG', 'PYLEVPRO', 'PYDLYATN', 'PYLEVMST', 'PYLFADUE', 'PYCODMAS'].
2026-10-06 07:13:28 INFO     [app.modules.nl_query.schema_graph] AGE path query for PYATNYER <-> PYEMPMAS hit the 20-row limit — re-resolving by hop bound so the shortest path cannot be truncated away.
2026-10-06 07:13:28 INFO     [app.modules.nl_query.schema_graph] AGE path query for PYATNYER <-> PYLEVMST hit the 20-row limit — re-resolving by hop bound so the shortest path cannot be truncated away.
2026-10-06 07:13:29 INFO     [app.modules.nl_query.schema_graph] AGE path query for PYEMPMAS <-> PYLATDTL hit the 20-row limit — re-resolving by hop bound so the shortest path cannot be truncated away.
2026-10-06 07:13:29 INFO     [app.modules.nl_query.schema_graph] AGE path query for PYEMPMAS <-> PYLEVBAL hit the 20-row limit — re-resolving by hop bound so the shortest path cannot be truncated away.
2026-10-06 07:13:29 INFO     [app.modules.nl_query.schema_graph] AGE path query for PYEMPMAS <-> PYATNLOG hit the 20-row limit — re-resolving by hop bound so the shortest path cannot be truncated away.
2026-10-06 07:13:29 INFO     [app.modules.nl_query.schema_graph] AGE path query for PYEMPMAS <-> ABSENT_APPROVAL_APPLICATION hit the 20-row limit — re-resolving by hop bound so the shortest path cannot be truncated away.
2026-10-06 07:13:29 INFO     [app.modules.nl_query.schema_graph] AGE path query for PYEMPMAS <-> PYTEMLAT hit the 20-row limit — re-resolving by hop bound so the shortest path cannot be truncated away.
2026-10-06 07:13:29 INFO     [app.modules.nl_query.schema_graph] AGE path query for PYEMPMAS <-> PYSUMATN_LOG hit the 20-row limit — re-resolving by hop bound so the shortest path cannot be truncated away.
2026-10-06 07:13:29 INFO     [app.modules.nl_query.schema_graph] AGE path query for PYEMPMAS <-> PYLEVPRO hit the 20-row limit — re-resolving by hop bound so the shortest path cannot be truncated away.
2026-10-06 07:13:29 INFO     [app.modules.nl_query.schema_graph] AGE path query for PYEMPMAS <-> PYDLYATN hit the 20-row limit — re-resolving by hop bound so the shortest path cannot be truncated away.
2026-10-06 07:13:29 INFO     [app.modules.nl_query.schema_graph] AGE path query for PYEMPMAS <-> PYLEVMST hit the 20-row limit — re-resolving by hop bound so the shortest path cannot be truncated away.
2026-10-06 07:13:29 INFO     [app.modules.nl_query.schema_graph] AGE path query for PYEMPMAS <-> PYLFADUE hit the 20-row limit — re-resolving by hop bound so the shortest path cannot be truncated away.
2026-10-06 07:13:29 INFO     [app.modules.nl_query.schema_graph] AGE path query for PYEMPMAS <-> PYCODMAS hit the 20-row limit — re-resolving by hop bound so the shortest path cannot be truncated away.
2026-10-06 07:13:30 INFO     [app.modules.nl_query.schema_graph] AGE path query for ABSENT_APPROVAL_APPLICATION <-> PYLEVMST hit the 20-row limit — re-resolving by hop bound so the shortest path cannot be truncated away.
2026-10-06 07:13:30 INFO     [app.modules.nl_query.schema_graph] AGE path query for ABSENT_APPROVAL_APPLICATION <-> PYCODMAS hit the 20-row limit — re-resolving by hop bound so the shortest path cannot be truncated away.
2026-10-06 07:13:30 INFO     [app.modules.nl_query.schema_graph] AGE path query for PYLEVMST <-> PYCODMAS hit the 20-row limit — re-resolving by hop bound so the shortest path cannot be truncated away.
2026-10-06 07:13:30 INFO     [app.modules.nl_query.schema_graph] AGE join paths deduplicated: 143 edge(s) -> 14 unique for tables ['PYATNYER', 'PYEMPMAS', 'PYLATDTL', 'PYLEVBAL', 'PYATNLOG', 'ABSENT_APPROVAL_APPLICATION', 'PYTEMLAT', 'PYSUMATN_LOG', 'PYLEVPRO', 'PYDLYATN', 'PYLEVMST', 'PYLFADUE', 'PYCODMAS'].
2026-10-06 07:13:30 WARNING  [app.modules.nl_query.context_builder] Join paths resolved via Apache AGE: 14 edge(s) for tables ['PYATNYER', 'PYEMPMAS', 'PYLATDTL', 'PYLEVBAL', 'PYATNLOG', 'ABSENT_APPROVAL_APPLICATION', 'PYTEMLAT', 'PYSUMATN_LOG', 'PYLEVPRO', 'PYDLYATN', 'PYLEVMST', 'PYLFADUE', 'PYCODMAS'].
2026-10-06 07:13:30 WARNING  [app.modules.nl_query.context_builder] Join paths for tables ['PYATNYER', 'PYEMPMAS', 'PYLATDTL', 'PYLEVBAL', 'PYATNLOG', 'ABSENT_APPROVAL_APPLICATION', 'PYTEMLAT', 'PYSUMATN_LOG', 'PYLEVPRO', 'PYDLYATN', 'PYLEVMST', 'PYLFADUE', 'PYCODMAS']: 19 edge(s) — 14 from Apache AGE (multi-hop), 22 from table_relationships (direct FKs), 19 after dedup.
2026-10-06 07:13:30 INFO     [app.modules.nl_query.agent.nodes.sql_generator] Generating SQL via openai/gpt-oss-120b (retry=0, temperature=0.0, client=ChatOpenAI): Which employees have never been assigned a bank account number on file?
2026-10-06 07:13:37 INFO     [app.modules.nl_query.agent.nodes.sql_generator] SQL generated — 122 chars in 52 chunks (prompt 74036 chars, finish='stop').
2026-10-06 07:13:37 INFO     [app.modules.nl_query.agent.nodes.syntax_validator] Syntax validation passed.
2026-10-06 07:13:37 WARNING  [app.modules.nl_query.executor] Oracle SQL to execute:
SELECT "PYEMPCDE" AS "EMPLOYEE_CODE", "PYEMPNAM" AS "EMPLOYEE_NAME" FROM "ORBHRM"."PYEMPMAS" WHERE "PYACCTNO" IS NULL
2026-10-06 07:13:38 INFO     [app.modules.nl_query.executor] Oracle query done in 1075ms — 0 rows.
```
#### **15. "What percentage of leave applications in PYLEVDTL were cancelled?"** - Partial PASS
```sql
SELECT ROUND(100.0 * SUM(CASE WHEN PYLEVSTS = 'CAN' THEN 1 ELSE 0 END) / COUNT(*), 2) AS pct_cancelled
FROM PYLEVDTL
WHERE PYCOMCDE = '200';
```
*Note: `PYLEVDTL` has no explicit "rejected" status — only `CLO`/`CAN`/`RAS`/`APR`. A correct answer maps "rejected" onto `CAN` (Cancelled) or clarifies the schema has no separate rejection state, rather than silently filtering on a status that doesn't exist and returning 0%.*

- **Total Rows Returned:** 1 row
- **Total Columns Returned:** 1 column 
- **Sample Data Row:** `|PCT_CANCELLED||3.22|`

Generated SQL: 
```SQL
SELECT
  100 * SUM(CASE WHEN "PYLEVSTS" = 'CAN' THEN 1 ELSE 0 END) / COUNT(*) AS "CANCELLED_PERCENTAGE"
FROM orbhrm."PYLEVDTL";
```
The result is 3.82. Needed the line `WHERE PYCOMCDE = '200'` 
- **Total Rows Returned:**  rows
- **Total Columns Returned:**  columns 
- **Sample Data Row:** ` `

CLI: 
```shell
INFO:     127.0.0.1:49670 - "GET /api/v1/model-config/available/cloud HTTP/1.1" 200 OK
2026-10-06 09:53:02 INFO     [app.modules.nl_query.intent.classifier] Intent decision | route=sql_query relation=continuation source=lightweight escalations=- notes=- light=granite4.1:3b:valid:8499ms verifier=- prompt=intent-v4
2026-10-06 09:53:03 INFO     [app.modules.nl_query.agent.nodes.table_selector] Retrieval uses the topic question for a continuation turn.
2026-10-06 09:53:08 INFO     [app.modules.nl_query.context_builder] Table selection: 24 tables via fusion (document=30, heading=30, lexical=12) for: How many days was employee 000241 late in 2023, and how many days was he absent?
INFO:     127.0.0.1:58244 - "GET /api/v1/insights/?limit=10&offset=0 HTTP/1.1" 200 OK
2026-10-06 09:53:15 INFO     [app.modules.code_domains.retrieval] Value grounding: 3 code domain(s) ['LV@0.390', 'LT@0.364', 'DD@0.320'], 0 resolved term(s) [], appended tables []
2026-10-06 09:53:17 INFO     [app.modules.nl_query.knowledge_base.known_mistakes] Surfaced 3 known mistake(s) and 3 confirmed finding(s) for tables ['PYATNYER', 'PYLEVDTL', 'PYCODMAS', 'PYLATDTL', 'PYLEVBAL', 'PYLEVAPR', 'PYLEVPRO', 'PYLEVMST', 'ABSENT_APPROVAL_APPLICATION', 'PYTEMLAT', 'PYATNLOG', 'PYLEVDEF'].
2026-10-06 09:53:18 INFO     [app.modules.nl_query.schema_graph] AGE path query for PYATNYER <-> PYLEVDTL hit the 20-row limit — re-resolving by hop bound so the shortest path cannot be truncated away.
2026-10-06 09:53:18 INFO     [app.modules.nl_query.schema_graph] AGE path query for PYATNYER <-> PYLEVMST hit the 20-row limit — re-resolving by hop bound so the shortest path cannot be truncated away.
2026-10-06 09:53:18 INFO     [app.modules.nl_query.schema_graph] AGE path query for PYLEVDTL <-> PYCODMAS hit the 20-row limit — re-resolving by hop bound so the shortest path cannot be truncated away.
2026-10-06 09:53:19 INFO     [app.modules.nl_query.schema_graph] AGE path query for PYLEVDTL <-> PYLEVBAL hit the 20-row limit — re-resolving by hop bound so the shortest path cannot be truncated away.
2026-10-06 09:53:19 INFO     [app.modules.nl_query.schema_graph] AGE path query for PYLEVDTL <-> PYLEVMST hit the 20-row limit — re-resolving by hop bound so the shortest path cannot be truncated away.
2026-10-06 09:53:19 INFO     [app.modules.nl_query.schema_graph] AGE path query for PYLEVDTL <-> ABSENT_APPROVAL_APPLICATION hit the 20-row limit — re-resolving by hop bound so the shortest path cannot be truncated away.
2026-10-06 09:53:19 INFO     [app.modules.nl_query.schema_graph] AGE path query for PYCODMAS <-> PYLEVMST hit the 20-row limit — re-resolving by hop bound so the shortest path cannot be truncated away.
2026-10-06 09:53:19 INFO     [app.modules.nl_query.schema_graph] AGE path query for PYCODMAS <-> ABSENT_APPROVAL_APPLICATION hit the 20-row limit — re-resolving by hop bound so the shortest path cannot be truncated away.
2026-10-06 09:53:19 INFO     [app.modules.nl_query.schema_graph] AGE path query for PYLEVMST <-> ABSENT_APPROVAL_APPLICATION hit the 20-row limit — re-resolving by hop bound so the shortest path cannot be truncated away.
2026-10-06 09:53:19 INFO     [app.modules.nl_query.schema_graph] AGE join paths deduplicated: 108 edge(s) -> 14 unique for tables ['PYATNYER', 'PYLEVDTL', 'PYCODMAS', 'PYLATDTL', 'PYLEVBAL', 'PYLEVAPR', 'PYLEVPRO', 'PYLEVMST', 'ABSENT_APPROVAL_APPLICATION', 'PYTEMLAT', 'PYATNLOG', 'PYLEVDEF'].
2026-10-06 09:53:19 WARNING  [app.modules.nl_query.context_builder] Dropped 12 AGE join edge(s) referencing unselected table(s) ['PYEMPMAS'] — they have no DDL in this prompt (B2).
2026-10-06 09:53:19 WARNING  [app.modules.nl_query.context_builder] Join paths resolved via Apache AGE: 2 edge(s) for tables ['PYATNYER', 'PYLEVDTL', 'PYCODMAS', 'PYLATDTL', 'PYLEVBAL', 'PYLEVAPR', 'PYLEVPRO', 'PYLEVMST', 'ABSENT_APPROVAL_APPLICATION', 'PYTEMLAT', 'PYATNLOG', 'PYLEVDEF'].
2026-10-06 09:53:19 WARNING  [app.modules.nl_query.context_builder] Join paths for tables ['PYATNYER', 'PYLEVDTL', 'PYCODMAS', 'PYLATDTL', 'PYLEVBAL', 'PYLEVAPR', 'PYLEVPRO', 'PYLEVMST', 'ABSENT_APPROVAL_APPLICATION', 'PYTEMLAT', 'PYATNLOG', 'PYLEVDEF']: 2 edge(s) — 2 from Apache AGE (multi-hop), 2 from table_relationships (direct FKs), 2 after dedup.
2026-10-06 09:53:20 INFO     [app.modules.nl_query.agent.nodes.sql_generator] Generating SQL via openai/gpt-oss-120b (retry=0, temperature=0.0, client=ChatOpenAI): What percentage of leave applications in PYLEVDTL were cancelled?
2026-10-06 09:53:23 INFO     [app.modules.nl_query.agent.nodes.sql_generator] SQL generated — 166 chars in 441 chunks (prompt 64706 chars, finish='stop').
2026-10-06 09:53:23 INFO     [app.modules.nl_query.agent.nodes.syntax_validator] Syntax validation passed.
INFO:     127.0.0.1:61758 - "GET /api/v1/notifications/unread-count HTTP/1.1" 200 OK
2026-10-06 09:54:30 INFO     [app.modules.nl_query.agent.nodes.semantic_critic] Semantic critic: FAIL (attempt 1/1) — Column 'PYLEVSTS' does not exist in table 'PYLEVDTL'.
2026-10-06 09:54:32 INFO     [app.modules.nl_query.knowledge_base.known_mistakes] Surfaced 3 known mistake(s) and 3 confirmed finding(s) for tables ['PYATNYER', 'PYLEVDTL', 'PYCODMAS', 'PYLATDTL', 'PYLEVBAL', 'PYLEVAPR', 'PYLEVPRO', 'PYLEVMST', 'ABSENT_APPROVAL_APPLICATION', 'PYTEMLAT', 'PYATNLOG', 'PYLEVDEF'].
2026-10-06 09:54:33 INFO     [app.modules.nl_query.schema_graph] AGE path query for PYATNYER <-> PYLEVDTL hit the 20-row limit — re-resolving by hop bound so the shortest path cannot be truncated away.
2026-10-06 09:54:33 INFO     [app.modules.nl_query.schema_graph] AGE path query for PYATNYER <-> PYLEVMST hit the 20-row limit — re-resolving by hop bound so the shortest path cannot be truncated away.
2026-10-06 09:54:33 INFO     [app.modules.nl_query.schema_graph] AGE path query for PYLEVDTL <-> PYCODMAS hit the 20-row limit — re-resolving by hop bound so the shortest path cannot be truncated away.
2026-10-06 09:54:34 INFO     [app.modules.nl_query.schema_graph] AGE path query for PYLEVDTL <-> PYLEVBAL hit the 20-row limit — re-resolving by hop bound so the shortest path cannot be truncated away.
2026-10-06 09:54:34 INFO     [app.modules.nl_query.schema_graph] AGE path query for PYLEVDTL <-> PYLEVMST hit the 20-row limit — re-resolving by hop bound so the shortest path cannot be truncated away.
2026-10-06 09:54:34 INFO     [app.modules.nl_query.schema_graph] AGE path query for PYLEVDTL <-> ABSENT_APPROVAL_APPLICATION hit the 20-row limit — re-resolving by hop bound so the shortest path cannot be truncated away.
2026-10-06 09:54:34 INFO     [app.modules.nl_query.schema_graph] AGE path query for PYCODMAS <-> PYLEVMST hit the 20-row limit — re-resolving by hop bound so the shortest path cannot be truncated away.
2026-10-06 09:54:34 INFO     [app.modules.nl_query.schema_graph] AGE path query for PYCODMAS <-> ABSENT_APPROVAL_APPLICATION hit the 20-row limit — re-resolving by hop bound so the shortest path cannot be truncated away.
2026-10-06 09:54:35 INFO     [app.modules.nl_query.schema_graph] AGE path query for PYLEVMST <-> ABSENT_APPROVAL_APPLICATION hit the 20-row limit — re-resolving by hop bound so the shortest path cannot be truncated away.
2026-10-06 09:54:35 INFO     [app.modules.nl_query.schema_graph] AGE join paths deduplicated: 108 edge(s) -> 14 unique for tables ['PYATNYER', 'PYLEVDTL', 'PYCODMAS', 'PYLATDTL', 'PYLEVBAL', 'PYLEVAPR', 'PYLEVPRO', 'PYLEVMST', 'ABSENT_APPROVAL_APPLICATION', 'PYTEMLAT', 'PYATNLOG', 'PYLEVDEF'].
2026-10-06 09:54:35 WARNING  [app.modules.nl_query.context_builder] Dropped 12 AGE join edge(s) referencing unselected table(s) ['PYEMPMAS'] — they have no DDL in this prompt (B2).
2026-10-06 09:54:35 WARNING  [app.modules.nl_query.context_builder] Join paths resolved via Apache AGE: 2 edge(s) for tables ['PYATNYER', 'PYLEVDTL', 'PYCODMAS', 'PYLATDTL', 'PYLEVBAL', 'PYLEVAPR', 'PYLEVPRO', 'PYLEVMST', 'ABSENT_APPROVAL_APPLICATION', 'PYTEMLAT', 'PYATNLOG', 'PYLEVDEF'].
2026-10-06 09:54:35 WARNING  [app.modules.nl_query.context_builder] Join paths for tables ['PYATNYER', 'PYLEVDTL', 'PYCODMAS', 'PYLATDTL', 'PYLEVBAL', 'PYLEVAPR', 'PYLEVPRO', 'PYLEVMST', 'ABSENT_APPROVAL_APPLICATION', 'PYTEMLAT', 'PYATNLOG', 'PYLEVDEF']: 2 edge(s) — 2 from Apache AGE (multi-hop), 2 from table_relationships (direct FKs), 2 after dedup.
2026-10-06 09:54:35 INFO     [app.modules.nl_query.agent.nodes.sql_generator] Regenerating SQL with semantic-critic feedback.
2026-10-06 09:54:35 INFO     [app.modules.nl_query.agent.nodes.sql_generator] Generating SQL via openai/gpt-oss-120b (retry=0, temperature=0.0, client=ChatOpenAI): What percentage of leave applications in PYLEVDTL were cancelled?
INFO:     127.0.0.1:52712 - "GET /api/v1/notifications/unread-count HTTP/1.1" 200 OK
2026-10-06 09:55:07 INFO     [app.modules.nl_query.agent.nodes.sql_generator] SQL generated — 127 chars in 321 chunks (prompt 65011 chars, finish='stop').
2026-10-06 09:55:07 INFO     [app.modules.nl_query.agent.nodes.syntax_validator] Syntax validation passed.
INFO:     127.0.0.1:63012 - "GET /api/v1/insights/?limit=10&offset=0 HTTP/1.1" 200 OK
2026-10-06 09:57:49 INFO     [app.modules.nl_query.agent.nodes.semantic_critic] Semantic critic: pass.
2026-10-06 09:57:49 INFO     [app.modules.nl_query.agent.nodes.semantic_critic] Semantic critic re-check: revision CONFIRMED fixed (1 finding(s)).
2026-10-06 09:57:49 INFO     [app.modules.nl_query.knowledge_base.known_mistakes] Recorded 1 confirmed critic finding(s) for ea1c2e5e-cfd2-4395-a7f3-da73d2150dbd/orbhrm.
2026-10-06 09:57:49 WARNING  [app.modules.nl_query.executor] Oracle SQL to execute:
SELECT 100 * SUM(CASE WHEN "PYLEVSTS" = 'CAN' THEN 1 ELSE 0 END) / COUNT(*) AS "CANCELLED_PERCENTAGE" FROM "ORBHRM"."PYLEVDTL"
2026-10-06 09:57:49 INFO     [app.core.datasource_pool] Opened new oracle connection pool for datasource ea1c2e5e-cfd2-4395-a7f3-da73d2150dbd (min=1, max=10)
2026-10-06 09:57:50 INFO     [app.modules.nl_query.executor] Oracle query done in 441ms — 1 rows.
```

---

## Tier 3 — Hard (multi-table joins on `PYEMPCDE`, no declared FK)

#### **16. "Show the full name, current designation, and current leave balance for employee 000010."** - PASS
```sql
SELECT e.PYEMPNAM, d.PYCODDES AS designation, m.PYLEVCDE, m.PYYRLBAL
FROM PYEMPMAS e
JOIN PYLEVMST m ON m.PYCOMCDE = e.PYCOMCDE AND m.PYEMPCDE = e.PYEMPCDE
LEFT JOIN PYCODMAS d ON d.PYHDRCDE || d.PYSOFCDE = e.PYDESCDE AND d.PYCOMCDE = '999'
WHERE e.PYCOMCDE = '200' AND e.PYEMPCDE = '000010';
```
- **Total Rows Returned:** 4 rows
- **Total Columns Returned:** 4 columns 
- **Sample Data Row:** `|PYEMPNAM|DESIGNATION|PYLEVCDE|PYYRLBAL||Dil Afroz|Vice President|LV001|33|`

Generated SQL: 
```SQL
SELECT
  e."PYEMPNAM" AS "FULL_NAME",
  d."PYCODDES" AS "DESIGNATION",
  lc."PYCODDES" AS "LEAVE_TYPE",
  l."PYYRLBAL" AS "CURRENT_LEAVE_BALANCE"
FROM orbhrm."PYEMPMAS" e
JOIN orbhrm."PYCODMAS" d
  ON d."PYHDRCDE" = 'DG'
  AND d."PYHDRCDE" || d."PYSOFCDE" = e."PYDESCDE"
JOIN orbhrm."PYLEVMST" l
  ON l."PYCOMCDE" = e."PYCOMCDE"
  AND l."PYEMPCDE" = e."PYEMPCDE"
JOIN orbhrm."PYCODMAS" lc
  ON lc."PYHDRCDE" = 'LV'
  AND lc."PYHDRCDE" || lc."PYSOFCDE" = l."PYLEVCDE"
WHERE
  e."PYEMPCDE" = '000010'
  AND e."PYCOMCDE" = '200'
ORDER BY
  lc."PYCODDES"
```
- **Total Rows Returned:**  rows
- **Total Columns Returned:**  columns 
- **Sample Data Row:** ` `
CLI: 
```shell
INFO:     127.0.0.1:54922 - "GET /api/v1/notifications/unread-count HTTP/1.1" 200 OK
2026-10-12 16:31:55 INFO     [app.modules.nl_query.intent.classifier] Intent decision | route=sql_query relation=topic_switch source=verifier escalations=lightweight_timeout notes=- light=granite4.1:3b:timeout:12320ms verifier=openai/gpt-oss-20b:valid:6037ms prompt=intent-v4
2026-10-12 16:32:06 INFO     [app.modules.nl_query.context_builder] Table selection: 24 tables via fusion (document=30, heading=30, lexical=12) for: Show the full name, current designation, and current leave balance for employee 
2026-10-12 16:32:07 INFO     [app.modules.nl_query.schema_graph] AGE path query for PYLEVDTL <-> ABSENT_APPROVAL_APPLICATION hit the 20-row limit — re-resolving by hop bound so the shortest path cannot be truncated away.
2026-10-12 16:32:07 INFO     [app.modules.nl_query.schema_graph] AGE join paths deduplicated: 119 edge(s) -> 14 unique for tables ['PYLEVBAL', 'PYLEVMST', 'PYEMPMAS', 'PYLEVPRO', 'PYLEVAPR', 'PYLEVDTL', 'ABSENT_APPROVAL_APPLICATION', 'PYTXEMHS', 'PYGRWHDR', 'PYDLYATN', 'PYATNYER', 'PYATNLOG'].
2026-10-12 16:32:19 INFO     [app.modules.nl_query.table_reranker] Re-rank promoted ['PYCODMAS'] into the context for: Show the full name, current designation, and current leave balance for
2026-10-12 16:32:20 INFO     [app.modules.code_domains.retrieval] Value grounding: 5 code domain(s) ['ST@0.444', 'LV@0.407', 'LT@0.391', 'XX@0.388', 'AE@0.381'], 0 resolved term(s) [], appended tables ['PYCODMAS']
2026-10-12 16:32:22 INFO     [app.modules.nl_query.knowledge_base.known_mistakes] Surfaced 3 known mistake(s) and 3 confirmed finding(s) for tables ['PYLEVBAL', 'PYLEVMST', 'PYEMPMAS', 'PYLEVPRO', 'PYLEVAPR', 'PYLEVDTL', 'ABSENT_APPROVAL_APPLICATION', 'PYTXEMHS', 'PYGRWHDR', 'PYDLYATN', 'PYATNYER', 'PYATNLOG', 'PYCODMAS'].
2026-10-12 16:32:22 INFO     [app.modules.nl_query.agent.nodes.sql_generator] Generating SQL via openai/gpt-oss-120b (retry=0, temperature=0.0, client=ChatOpenAI): Show the full name, current designation, and current leave balance for employee 
2026-10-12 16:33:07 INFO     [app.modules.nl_query.agent.nodes.sql_generator] SQL generated — 550 chars in 290 chunks (prompt 90656 chars, finish='stop').
2026-10-12 16:33:07 INFO     [app.modules.nl_query.agent.nodes.syntax_validator] Syntax validation passed.
2026-10-12 16:33:18 INFO     [app.modules.nl_query.agent.nodes.semantic_critic] Semantic critic: pass.
2026-10-12 16:33:18 WARNING  [app.modules.nl_query.executor] Oracle SQL to execute:
SELECT "e"."PYEMPNAM" AS "FULL_NAME", "d"."PYCODDES" AS "DESIGNATION", "lc"."PYCODDES" AS "LEAVE_TYPE", "l"."PYYRLBAL" AS "CURRENT_LEAVE_BALANCE" FROM "ORBHRM"."PYEMPMAS" "e" JOIN "ORBHRM"."PYCODMAS" "d" ON "d"."PYHDRCDE" = 'DG' AND "d"."PYHDRCDE" || "d"."PYSOFCDE" = "e"."PYDESCDE" JOIN "ORBHRM"."PYLEVMST" "l" ON "l"."PYCOMCDE" = "e"."PYCOMCDE" AND "l"."PYEMPCDE" = "e"."PYEMPCDE" JOIN "ORBHRM"."PYCODMAS" "lc" ON "lc"."PYHDRCDE" = 'LV' AND "lc"."PYHDRCDE" || "lc"."PYSOFCDE" = "l"."PYLEVCDE" WHERE "e"."PYEMPCDE" = '000010' AND "e"."PYCOMCDE" = '200' ORDER BY "lc"."PYCODDES"
2026-10-12 16:33:18 INFO     [app.modules.nl_query.executor] Oracle query done in 243ms — 4 rows.
```

#### **17. "For every employee absent at least once in 2023, show their designation and division."** - PASS 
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
- **Total Rows Returned:** 85 rows
- **Total Columns Returned:** 5 columns 
- **Sample Data Row:** `||PYEMPCDE|PYEMPNAM|DESIGNATION|DIVISION|ABSENT_DAYS||000005|Mohammad Iqbal Hossain|Senior Manager|H.R. & Admin|1|

Generated SQL: 
```SQL
SELECT 
  e."PYEMPCDE"      AS "EMPLOYEE_CODE",
  e."PYEMPNAM"      AS "EMPLOYEE_NAME",
  dg."PYCODDES"     AS "DESIGNATION",
  dv."PYCODDES"     AS "DIVISION"
FROM orbhrm."PYATNYER" a
JOIN orbhrm."PYEMPMAS" e
  ON e."PYCOMCDE" = a."PYCOMCDE"
 AND e."PYEMPCDE" = a."PYEMPCDE"
JOIN orbhrm."PYCODMAS" dg
  ON dg."PYHDRCDE" = 'DG'
 AND dg."PYHDRCDE" || dg."PYSOFCDE" = e."PYDESCDE"
JOIN orbhrm."PYCODMAS" dv
  ON dv."PYHDRCDE" = 'DV'
 AND dv."PYHDRCDE" || dv."PYSOFCDE" = e."PYDIVCDE"
WHERE
  a."PYABSENT" = 1
  AND EXTRACT(YEAR FROM a."PYATNDTE") = 2023;
```
Small caveat: This produces duplicate rows which can be resolved using `SELECT DISTINCT`
- **Total Rows Returned:**  rows
- **Total Columns Returned:**  columns 
- **Sample Data Row:** ` `

CLI: 
```shell
INFO:     127.0.0.1:60728 - "GET /api/v1/chat/conversations?limit=21 HTTP/1.1" 200 OK
2026-10-07 15:03:51 INFO     [app.modules.nl_query.intent.classifier] Intent decision | route=sql_query relation=refinement source=lightweight escalations=- notes=- light=granite4.1:3b:valid:7913ms verifier=- prompt=intent-v4
2026-10-07 15:03:51 INFO     [app.modules.nl_query.agent.nodes.table_selector] Retrieval uses the topic question for a refinement turn.
2026-10-07 15:03:56 INFO     [app.modules.nl_query.context_builder] Table selection: 24 tables via fusion (document=30, heading=30, lexical=12) for: For every employee absent at least once in 2023, show their designation and divi
2026-10-07 15:03:58 INFO     [app.modules.nl_query.context_builder] Table selection: 24 tables via fusion (document=30, heading=30, lexical=12) for: Which employees have never been assigned a bank account number on file?
For ever
2026-10-07 15:04:00 INFO     [app.modules.nl_query.schema_graph] AGE join paths deduplicated: 81 edge(s) -> 10 unique for tables ['PYEMPMAS', 'ABSENT_APPROVAL_APPLICATION', 'PYLATDTL', 'PYATNLOG', 'PYHEDDIF', 'PYATNYER', 'PYGRWHDR', 'PYBNSDTL', 'PYDLYATN', 'PYLEVBAL', 'PYHEDASN', 'PYFXTRNS'].
2026-10-07 15:04:03 INFO     [app.modules.code_domains.retrieval] Value grounding: 5 code domain(s) ['AE@0.361', 'XX@0.307', 'DV@0.303', 'JB@0.301', 'BN@0.301'], 0 resolved term(s) [], appended tables ['PYCODMAS']
2026-10-07 15:04:04 INFO     [app.modules.nl_query.knowledge_base.known_mistakes] Surfaced 3 known mistake(s) and 3 confirmed finding(s) for tables ['PYEMPMAS', 'ABSENT_APPROVAL_APPLICATION', 'PYLATDTL', 'PYATNLOG', 'PYATNYER', 'PYGRWHDR', 'PYBNSDTL', 'PYDLYATN', 'PYLEVBAL', 'PYFXTRNS', 'PYHEDDIF', 'PYHEDASN', 'PYCODMAS'].
2026-10-07 15:04:05 INFO     [app.modules.nl_query.agent.nodes.sql_generator] Generating SQL via openai/gpt-oss-120b (retry=0, temperature=0.0, client=ChatOpenAI): For every employee absent at least once in 2023, show their designation and divi
INFO:     127.0.0.1:60944 - "GET /api/v1/notifications/unread-count HTTP/1.1" 200 OK
2026-10-07 15:04:14 INFO     [app.modules.nl_query.agent.nodes.sql_generator] SQL generated — 551 chars in 320 chunks (prompt 85336 chars, finish='stop').
2026-10-07 15:04:14 INFO     [app.modules.nl_query.agent.nodes.syntax_validator] Syntax validation passed.
INFO:     127.0.0.1:61207 - "GET /api/v1/datasources/ea1c2e5e-cfd2-4395-a7f3-da73d2150dbd/columns?schema_name=orbhrm&table_name=PYACSENY HTTP/1.1" 200 OK
2026-10-07 15:05:09 INFO     [app.modules.nl_query.agent.nodes.semantic_critic] Semantic critic: pass.
2026-10-07 15:05:09 WARNING  [app.modules.nl_query.executor] Oracle SQL to execute:
SELECT "e"."PYEMPCDE" AS "EMPLOYEE_CODE", "e"."PYEMPNAM" AS "EMPLOYEE_NAME", "dg"."PYCODDES" AS "DESIGNATION", "dv"."PYCODDES" AS "DIVISION" FROM "ORBHRM"."PYATNYER" "a" JOIN "ORBHRM"."PYEMPMAS" "e" ON "e"."PYCOMCDE" = "a"."PYCOMCDE" AND "e"."PYEMPCDE" = "a"."PYEMPCDE" JOIN "ORBHRM"."PYCODMAS" "dg" ON "dg"."PYHDRCDE" = 'DG' AND "dg"."PYHDRCDE" || "dg"."PYSOFCDE" = "e"."PYDESCDE" JOIN "ORBHRM"."PYCODMAS" "dv" ON "dv"."PYHDRCDE" = 'DV' AND "dv"."PYHDRCDE" || "dv"."PYSOFCDE" = "e"."PYDIVCDE" WHERE "a"."PYABSENT" = 1 AND EXTRACT(YEAR FROM "a"."PYATNDTE") = 2023
2026-10-07 15:05:10 INFO     [app.modules.nl_query.executor] Oracle query done in 1162ms — 312 rows.
```


#### **18. "For each employee category, what is the total number of approved absence applications?"** - PASS
```sql
SELECT e.PYCATCDE, COUNT(*) AS approved_absences
FROM ABSENT_APPROVAL_APPLICATION a
JOIN PYEMPMAS e ON e.PYCOMCDE = a.COMPANY_CODE AND e.PYEMPCDE = a.EMPLOYEE_CODE
WHERE a.APPLY_STATUS = 'APR' AND a.COMPANY_CODE = '200'
GROUP BY e.PYCATCDE;
```
- **Total Rows Returned:** 2 rows
- **Total Columns Returned:** 2 columns 
- **Sample Data Row:** `|PYCATCDE|APPROVED_ABSENCES||CT001|413||CT002|20495|`

Generated SQL: 
```SQL
SELECT
  ct."PYCODDES" AS "EMPLOYEE_CATEGORY",
  COUNT(*) AS "TOTAL_APPROVED_ABSENCE_APPLICATIONS"
FROM orbhrm."ABSENT_APPROVAL_APPLICATION" a
JOIN orbhrm."PYEMPMAS" e
  ON e."PYCOMCDE" = a."COMPANY_CODE"
  AND e."PYEMPCDE" = a."EMPLOYEE_CODE"
JOIN orbhrm."PYCODMAS" ct
  ON ct."PYHDRCDE" = 'CT'
  AND ct."PYHDRCDE" || ct."PYSOFCDE" = e."PYCATCDE"
WHERE UPPER(a."APPLY_STATUS") = UPPER('APR')
GROUP BY ct."PYCODDES"
ORDER BY "TOTAL_APPROVED_ABSENCE_APPLICATIONS" DESC;
```
- **Total Rows Returned:**  rows
- **Total Columns Returned:**  columns 
- **Sample Data Row:** ` `

CLI: 
```shell
INFO:     127.0.0.1:62507 - "GET /api/v1/insights/?limit=10&offset=0 HTTP/1.1" 200 OK
2026-10-07 15:20:17 INFO     [app.modules.nl_query.context_builder] Table selection: 24 tables via fusion (document=30, heading=30, lexical=12) for: For each employee category, what is the total number of approved absence applica
2026-10-07 15:20:19 INFO     [app.modules.nl_query.context_builder] Table selection: 24 tables via fusion (document=30, heading=30, lexical=12) for: What percentage of leave applications in PYLEVDTL were cancelled?
For each emplo
2026-10-07 15:20:19 INFO     [app.modules.nl_query.schema_graph] AGE path query for PYLEVDTL <-> ABSENT_APPROVAL_APPLICATION hit the 20-row limit — re-resolving by hop bound so the shortest path cannot be truncated away.
2026-10-07 15:20:20 INFO     [app.modules.nl_query.schema_graph] AGE join paths deduplicated: 79 edge(s) -> 12 unique for tables ['PYLEVDTL', 'ABSENT_APPROVAL_APPLICATION', 'PYLEVAPR', 'PYLATDTL', 'PYLEVBAL', 'PYEMPMAS', 'PYLFADTL', 'PYLEVMST', 'PYATNLOG', 'PYLFAMPR', 'PYLEVSTP', 'PYLEVPRO'].
2026-10-07 15:20:23 INFO     [app.modules.nl_query.table_reranker] Re-rank promoted ['PYCODMAS'] into the context for: What percentage of leave applications in PYLEVDTL were cancelled?
For 
2026-10-07 15:20:23 INFO     [app.modules.code_domains.retrieval] Value grounding: 5 code domain(s) ['LV@0.404', 'LT@0.365', 'DD@0.343', 'ST@0.343', 'ER@0.325'], 0 resolved term(s) [], appended tables []
2026-10-07 15:20:24 INFO     [app.modules.nl_query.knowledge_base.known_mistakes] Surfaced 3 known mistake(s) and 3 confirmed finding(s) for tables ['PYLEVDTL', 'ABSENT_APPROVAL_APPLICATION', 'PYLEVAPR', 'PYLATDTL', 'PYLEVBAL', 'PYEMPMAS', 'PYLFADTL', 'PYLEVMST', 'PYATNLOG', 'PYLEVPRO', 'PYCODMAS', 'PYLFAMPR'].
2026-10-07 15:20:24 INFO     [app.modules.nl_query.agent.nodes.sql_generator] Generating SQL via openai/gpt-oss-120b (retry=0, temperature=0.0, client=ChatOpenAI): For each employee category, what is the total number of approved absence applica
INFO:     127.0.0.1:62422 - "GET /api/v1/nl-query/ea1c2e5e-cfd2-4395-a7f3-da73d2150dbd/suggestions?schema_name=orbhrm&limit=4 HTTP/1.1" 200 OK
2026-10-07 15:20:32 INFO     [app.modules.nl_query.agent.nodes.sql_generator] SQL generated — 468 chars in 258 chunks (prompt 83710 chars, finish='stop').
2026-10-07 15:20:33 INFO     [app.modules.nl_query.agent.nodes.syntax_validator] Syntax validation passed.
2026-10-07 15:20:56 INFO     [app.modules.nl_query.agent.nodes.semantic_critic] Semantic critic: pass.
2026-10-07 15:20:56 WARNING  [app.modules.nl_query.executor] Oracle SQL to execute:
SELECT "ct"."PYCODDES" AS "EMPLOYEE_CATEGORY", COUNT(*) AS "TOTAL_APPROVED_ABSENCE_APPLICATIONS" FROM "ORBHRM"."ABSENT_APPROVAL_APPLICATION" "a" JOIN "ORBHRM"."PYEMPMAS" "e" ON "e"."PYCOMCDE" = "a"."COMPANY_CODE" AND "e"."PYEMPCDE" = "a"."EMPLOYEE_CODE" JOIN "ORBHRM"."PYCODMAS" "ct" ON "ct"."PYHDRCDE" = 'CT' AND "ct"."PYHDRCDE" || "ct"."PYSOFCDE" = "e"."PYCATCDE" WHERE UPPER("a"."APPLY_STATUS") = UPPER('APR') GROUP BY "ct"."PYCODDES" ORDER BY "TOTAL_APPROVED_ABSENCE_APPLICATIONS" DESC
2026-10-07 15:20:57 INFO     [app.modules.nl_query.executor] Oracle query done in 327ms — 2 rows.
2026-10-07 15:20:57 INFO     [app.modules.nl_query.data_quality] Data-quality caveat(s) for executed SQL: ['PYEMPMAS.MOTHRNAM', 'PYEMPMAS.PYBASPAY', 'PYEMPMAS.PYMARTST', 'PYEMPMAS.PYSCQFLG', 'PYEMPMAS.PYSCQTYP']

```

#### **19. "For employees who were on the dual-shift schedule (SC002/SC003) during 2020, what was their average late-arrival count that year?"** - ISSUE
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
- **Total Rows Returned:** No rows
- **Total Columns Returned:** 1 columns 
- **Sample Data Row:** ``

Generated SQL: 
```SQL
SELECT AVG(late_cnt) AS "AVG_LATE_ARRIVALS_2020"
FROM (
  SELECT a."PYEMPCDE",
         SUM(a."PYLATEFL") AS late_cnt
  FROM orbhrm."PYATNYER" a
  JOIN orbhrm."PYATTSFT" s
    ON s."PYCOMCDE" = a."PYCOMCDE"
   AND s."PYEMPCDE" = a."PYEMPCDE"
   AND s."PYATTDTE" = a."PYATNDTE"
  WHERE EXTRACT(YEAR FROM a."PYATNDTE") = 2020
    AND UPPER(s."PYSDLCDE") IN (UPPER('SC002'), UPPER('SC003'))
  GROUP BY a."PYEMPCDE"
);
```
- **Total Rows Returned:**  rows
- **Total Columns Returned:**  columns 
- **Sample Data Row:** ` `

CLI: 
```shell
INFO:     127.0.0.1:58875 - "GET /api/v1/insights/?limit=50&offset=0&conversation_id=2bc66bec-4460-42b4-a408-e92bba57d7eb HTTP/1.1" 200 OK
2026-10-07 15:25:13 INFO     [app.modules.nl_query.intent.classifier] Intent decision | route=sql_query relation=refinement source=lightweight escalations=- notes=- light=granite4.1:3b:valid:4801ms verifier=- prompt=intent-v4
2026-10-07 15:25:13 INFO     [app.modules.nl_query.agent.nodes.table_selector] Retrieval uses the topic question for a refinement turn.
2026-10-07 15:25:14 INFO     [app.modules.nl_query.context_builder] Table selection: 24 tables via fusion (document=30, heading=30, lexical=12) for: For employees who were on the dual-shift schedule (SC002/SC003) during 2020, wha
2026-10-07 15:25:15 INFO     [app.modules.nl_query.context_builder] Table selection: 24 tables via fusion (document=30, heading=30, lexical=12) for: Show the full name, current designation, and current leave balance for employee 
2026-10-07 15:25:17 INFO     [app.modules.nl_query.schema_graph] AGE path query for PYLEVDTL <-> ABSENT_APPROVAL_APPLICATION hit the 20-row limit — re-resolving by hop bound so the shortest path cannot be truncated away.
2026-10-07 15:25:17 INFO     [app.modules.nl_query.schema_graph] AGE join paths deduplicated: 109 edge(s) -> 15 unique for tables ['PYATNYER', 'PYATTSDL', 'PYLEVBAL', 'PYATNLOG', 'PYLATDTL', 'PYLEVPRO', 'PYLEVMST', 'PYATTSFT', 'PYTEMLAT', 'PYLEVDTL', 'ABSENT_APPROVAL_APPLICATION', 'PYLFADUE'].
2026-10-07 15:25:23 INFO     [app.modules.nl_query.table_reranker] Re-rank promoted ['PYEMPMAS'] into the context for: Show the full name, current designation, and current leave balance for
2026-10-07 15:25:24 INFO     [app.modules.code_domains.retrieval] Value grounding: 5 code domain(s) ['SC@0.449', 'LV@0.413', 'ST@0.384', 'AE@0.373', 'LT@0.360'], 0 resolved term(s) [], appended tables ['PYCODMAS']
2026-10-07 15:25:25 INFO     [app.modules.nl_query.knowledge_base.known_mistakes] Surfaced 3 known mistake(s) and 3 confirmed finding(s) for tables ['PYATNYER', 'PYLEVBAL', 'PYATNLOG', 'PYLATDTL', 'PYLEVPRO', 'PYLEVMST', 'PYATTSFT', 'PYTEMLAT', 'PYLEVDTL', 'ABSENT_APPROVAL_APPLICATION', 'PYLFADUE', 'PYEMPMAS', 'PYCODMAS'].
2026-10-07 15:25:25 INFO     [app.modules.nl_query.agent.nodes.sql_generator] Generating SQL via openai/gpt-oss-120b (retry=0, temperature=0.0, client=ChatOpenAI): For employees who were on the dual-shift schedule (SC002/SC003) during 2020, wha
2026-10-07 15:25:42 INFO     [app.modules.nl_query.agent.nodes.sql_generator] SQL generated — 612 chars in 691 chunks (prompt 91380 chars, finish='stop').
2026-10-07 15:25:42 INFO     [app.modules.nl_query.agent.nodes.syntax_validator] Syntax validation passed.
2026-10-07 15:26:35 INFO     [app.modules.nl_query.agent.nodes.semantic_critic] Semantic critic: FAIL (attempt 1/1) — JOIN MISSING DATE CONDITION: The join between PYATTSFT and PYATNYER is missing a date join, causing duplicate rows and incorrect late-arrival counts.
2026-10-07 15:26:37 INFO     [app.modules.nl_query.knowledge_base.known_mistakes] Surfaced 3 known mistake(s) and 3 confirmed finding(s) for tables ['PYATNYER', 'PYLEVBAL', 'PYATNLOG', 'PYLATDTL', 'PYLEVPRO', 'PYLEVMST', 'PYATTSFT', 'PYTEMLAT', 'PYLEVDTL', 'ABSENT_APPROVAL_APPLICATION', 'PYLFADUE', 'PYEMPMAS', 'PYCODMAS'].
2026-10-07 15:26:37 INFO     [app.modules.nl_query.agent.nodes.sql_generator] Regenerating SQL with semantic-critic feedback.
2026-10-07 15:26:37 INFO     [app.modules.nl_query.agent.nodes.sql_generator] Generating SQL via openai/gpt-oss-120b (retry=0, temperature=0.0, client=ChatOpenAI): For employees who were on the dual-shift schedule (SC002/SC003) during 2020, wha
2026-10-07 15:26:42 INFO     [app.modules.nl_query.agent.nodes.sql_generator] SQL generated — 414 chars in 677 chunks (prompt 135996 chars, finish='stop').
2026-10-07 15:26:42 INFO     [app.modules.nl_query.agent.nodes.syntax_validator] Syntax validation passed.
2026-10-07 15:27:14 INFO     [app.modules.nl_query.agent.nodes.semantic_critic] Semantic critic: pass.
2026-10-07 15:27:14 INFO     [app.modules.nl_query.agent.nodes.semantic_critic] Semantic critic re-check: revision CONFIRMED fixed (1 finding(s)).
2026-10-07 15:27:14 INFO     [app.modules.nl_query.knowledge_base.known_mistakes] Recorded 1 confirmed critic finding(s) for ea1c2e5e-cfd2-4395-a7f3-da73d2150dbd/orbhrm.
2026-10-07 15:27:14 WARNING  [app.modules.nl_query.executor] Oracle SQL to execute:
SELECT AVG("late_cnt") AS "AVG_LATE_ARRIVALS_2020" FROM (SELECT "a"."PYEMPCDE", SUM("a"."PYLATEFL") AS "late_cnt" FROM "ORBHRM"."PYATNYER" "a" JOIN "ORBHRM"."PYATTSFT" "s" ON "s"."PYCOMCDE" = "a"."PYCOMCDE" AND "s"."PYEMPCDE" = "a"."PYEMPCDE" AND "s"."PYATTDTE" = "a"."PYATNDTE" WHERE EXTRACT(YEAR FROM "a"."PYATNDTE") = 2020 AND UPPER("s"."PYSDLCDE") IN (UPPER('SC002'), UPPER('SC003')) GROUP BY "a"."PYEMPCDE")
2026-10-07 15:27:20 INFO     [app.modules.nl_query.executor] Oracle query done in 5466ms — 1 rows.
```

#### **20. "Which employees had a late-arrival waiver in PYACSLOG that coincides with an approved outstation-duty absence?"** - DOES NOT ANSWER TO THIS QUESTION/FAIL
```sql
SELECT DISTINCT SUBSTR(l.EMPLCODE, 1, 6) AS employee_code, a.REASON, a.ABSENT_FROM, a.ABSENT_TO
FROM PYACSLOG l
JOIN ABSENT_APPROVAL_APPLICATION a
  ON a.COMPANY_CODE = l.COMPCODE
  AND a.EMPLOYEE_CODE = SUBSTR(l.EMPLCODE, 1, 6)
  AND TRUNC(l.LOGDTIME) BETWEEN a.ABSENT_FROM AND a.ABSENT_TO
WHERE l.LGSTATUS = 'Y';
```
*Deliberately hard: `PYACSLOG.EMPLCODE` is stored in a 15-character device-padded format, not the plain 6-digit code used everywhere else — the join must strip the padding (`SUBSTR(..., 1, 6)`) or it silently returns zero matches. A chatbot that doesn't know about the padding format will fail this one.*
- **Total Rows Returned:** 2236 rows
- **Total Columns Returned:** 4 columns 
- **Sample Data Row:** `EMPLOYEE_CODE|REASON|ABSENT_FROM|ABSENT_TO||000252|XL002|2022-01-11T00:00:00|2022-01-11T00:00:00`

Generated SQL: 
```SQL
SELECT DISTINCT
  l."EMPLCODE" AS employee_code,
  l."LOGDTIME" AS waiver_punch_time,
  a."ABSENT_FROM" AS absent_from_date,
  a."ABSENT_TO" AS absent_to_date,
  a."REASON" AS absence_reason_code
FROM ORBHRM."PYACSLOG" l
JOIN ORBHRM."ABSENT_APPROVAL_APPLICATION" a
  ON TRUNC(l."LOGDTIME") BETWEEN a."ABSENT_FROM" AND a."ABSENT_TO"
  AND UPPER(l."EMPLCODE") = UPPER(RPAD(a."EMPLOYEE_CODE", 15, '0'))
WHERE
  UPPER(l."LGSTATUS") = 'Y'
  AND UPPER(a."APPLY_STATUS") = 'APR'
ORDER BY
  employee_code,
  waiver_punch_time
```
- **Total Rows Returned:**  rows
- **Total Columns Returned:**  columns 
- **Sample Data Row:** ` `

CLI: 
```shell
INFO:     127.0.0.1:59487 - "GET /api/v1/notifications/?limit=30&offset=0 HTTP/1.1" 200 OK
2026-10-12 16:35:58 INFO     [app.modules.nl_query.intent.classifier] Intent decision | route=sql_query relation=continuation source=verifier escalations=lightweight_timeout notes=- light=granite4.1:3b:timeout:12810ms verifier=openai/gpt-oss-20b:valid:6893ms prompt=intent-v4
2026-10-12 16:35:58 INFO     [app.modules.nl_query.agent.nodes.table_selector] Retrieval uses the topic question for a continuation turn.
2026-10-12 16:35:59 INFO     [app.modules.nl_query.context_builder] Table selection: 24 tables via fusion (document=30, heading=30, lexical=12) for: Which employees had a late-arrival waiver in PYACSLOG that coincides with an app
2026-10-12 16:36:00 INFO     [app.modules.nl_query.context_builder] Table selection: 24 tables via fusion (document=30, heading=30, lexical=12) for: What is the late-arrival cutoff time for the SC001 schedule as of March 2024?
Wh
2026-10-12 16:36:01 INFO     [app.modules.nl_query.schema_graph] AGE path query for ABSENT_APPROVAL_APPLICATION <-> PYLEVDTL hit the 20-row limit — re-resolving by hop bound so the shortest path cannot be truncated away.
2026-10-12 16:36:02 INFO     [app.modules.nl_query.schema_graph] AGE join paths deduplicated: 101 edge(s) -> 13 unique for tables ['PYACSLOG', 'ABSENT_APPROVAL_APPLICATION', 'PYACSENY', 'PYATNYER', 'PYLATDTL', 'PYATNLOG', 'PYLEVAPR', 'PYATTSDL', 'PYLEVDTL', 'PYTEMLAT', 'PYLEVBAL', 'PYEMPMAS'].
INFO:     127.0.0.1:55830 - "GET /api/v1/nl-query/ea1c2e5e-cfd2-4395-a7f3-da73d2150dbd/suggestions?schema_name=orbhrm&limit=4 HTTP/1.1" 200 OK
2026-10-12 16:36:10 INFO     [app.modules.code_domains.retrieval] Value grounding: 5 code domain(s) ['LV@0.395', 'SC@0.385', 'LT@0.361', 'ER@0.357', 'DD@0.355'], 0 resolved term(s) [], appended tables ['PYCODMAS']
2026-10-12 16:36:11 INFO     [app.modules.nl_query.knowledge_base.known_mistakes] Surfaced 3 known mistake(s) and 3 confirmed finding(s) for tables ['PYACSLOG', 'ABSENT_APPROVAL_APPLICATION', 'PYACSENY', 'PYATNYER', 'PYLATDTL', 'PYATNLOG', 'PYLEVAPR', 'PYLEVDTL', 'PYTEMLAT', 'PYLEVBAL', 'PYEMPMAS', 'PYATTSDL', 'PYCODMAS'].
2026-10-12 16:36:12 INFO     [app.modules.nl_query.agent.nodes.sql_generator] Generating SQL via openai/gpt-oss-120b (retry=0, temperature=0.0, client=ChatOpenAI): Which employees had a late-arrival waiver in PYACSLOG that coincides with an app
2026-10-12 16:36:39 INFO     [app.modules.nl_query.agent.nodes.sql_generator] SQL generated — 671 chars in 572 chunks (prompt 93278 chars, finish='stop').
2026-10-12 16:36:39 WARNING  [app.modules.nl_query.agent.nodes.syntax_validator] Hallucinated column(s) detected (attempt 1): These columns don't exist in the schema: o.PYDATTO, o.PYDATTO. Double-check the DDL above — do not invent column names. | sql=SELECT
  "e"."PYEMPCDE" AS "EMPLOYEE_CODE",
  "e"."PYEMPNAM" AS "EMPLOYEE_NAME",
  "l"."LOGDTIME" AS "WAIVER_TIMESTAMP",
2026-10-12 16:36:40 INFO     [app.modules.nl_query.knowledge_base.known_mistakes] Surfaced 3 known mistake(s) and 3 confirmed finding(s) for tables ['PYACSLOG', 'ABSENT_APPROVAL_APPLICATION', 'PYACSENY', 'PYATNYER', 'PYLATDTL', 'PYATNLOG', 'PYLEVAPR', 'PYLEVDTL', 'PYTEMLAT', 'PYLEVBAL', 'PYEMPMAS', 'PYATTSDL', 'PYCODMAS'].
2026-10-12 16:36:41 INFO     [app.modules.nl_query.agent.nodes.sql_generator] SQL retry 1/3 for: Which employees had a late-arrival waiver in PYACSLOG that coincides with an app | error: These columns don't exist in the schema: o.PYDATTO, o.PYDATTO. Double-check the DDL above — do not invent column names.
2026-10-12 16:36:41 INFO     [app.modules.nl_query.agent.nodes.sql_generator] Generating SQL via openai/gpt-oss-120b (retry=1, temperature=0.0, client=ChatOpenAI): Which employees had a late-arrival waiver in PYACSLOG that coincides with an app
2026-10-12 16:36:57 INFO     [app.modules.nl_query.agent.nodes.sql_generator] SQL generated — 604 chars in 464 chunks (prompt 140536 chars, finish='stop').
2026-10-12 16:36:57 WARNING  [app.modules.nl_query.agent.nodes.syntax_validator] Hallucinated column(s) detected (attempt 2): These columns don't exist in the schema: o.PYDATTO. Double-check the DDL above — do not invent column names. | sql=SELECT
  "e"."PYEMPCDE" AS "EMPLOYEE_CODE",
  "e"."PYEMPNAM" AS "EMPLOYEE_NAME",
  TRUNC("l"."LOGDTIME") AS "WAIVER_DATE
2026-10-12 16:36:58 INFO     [app.modules.nl_query.knowledge_base.known_mistakes] Surfaced 3 known mistake(s) and 3 confirmed finding(s) for tables ['PYACSLOG', 'ABSENT_APPROVAL_APPLICATION', 'PYACSENY', 'PYATNYER', 'PYLATDTL', 'PYATNLOG', 'PYLEVAPR', 'PYLEVDTL', 'PYTEMLAT', 'PYLEVBAL', 'PYEMPMAS', 'PYATTSDL', 'PYCODMAS'].
2026-10-12 16:36:59 INFO     [app.modules.nl_query.agent.nodes.sql_generator] SQL retry 2/3 for: Which employees had a late-arrival waiver in PYACSLOG that coincides with an app | error: These columns don't exist in the schema: o.PYDATTO. Double-check the DDL above — do not invent column names.
2026-10-12 16:36:59 INFO     [app.modules.nl_query.agent.nodes.sql_generator] Generating SQL via openai/gpt-oss-120b (retry=2, temperature=0.0, client=ChatOpenAI): Which employees had a late-arrival waiver in PYACSLOG that coincides with an app
```

#### **21. "What is the total number of approved leave applications per division in 2022?"** - FAIL
```sql
SELECT PYDEPCDE AS division_code, COUNT(*) AS approved_leave_records
FROM PYLEVDTL
WHERE PYCOMCDE = '200' AND PYLEVSTS = 'CLO' AND EXTRACT(YEAR FROM PYAPPDTE) = 2022
GROUP BY PYDEPCDE;
```
*Trap embedded in a "normal-looking" question: in `PYLEVDTL` specifically, `PYDEPCDE` holds a `DV`-prefixed **division** code, not the near-universal `'201'` department constant it means in every other table. Using it correctly here (as division) is the right answer — using it as if it were the usual department constant would be wrong.*

- **Total Rows Returned:** 25 rows
- **Total Columns Returned:** 2 columns 
- **Sample Data Row:** `DIVISION_CODE|APPROVED_LEAVE_RECORDS||DV0312|95`

Generated SQL: 
```SQL
SELECT
  e."PYDIVCDE" AS "DIVISION_CODE",
  COUNT(*) AS "TOTAL_APPROVED_LEAVE_APPLICATIONS_2022"
FROM orbhrm."PYLEVAPR" a
JOIN orbhrm."PYEMPMAS" e
  ON e."PYCOMCDE" = a."PYCOMCDE"
  AND e."PYEMPCDE" = a."PYEMPCDE"
WHERE EXTRACT(YEAR FROM a."PYAPPDTE") = 2022
GROUP BY e."PYDIVCDE"
ORDER BY "TOTAL_APPROVED_LEAVE_APPLICATIONS_2022" DESC;
```
- **Total Rows Returned:**  rows
- **Total Columns Returned:**  columns 
- **Sample Data Row:** ` `

CLI: 
```shell
INFO:     127.0.0.1:62761 - "GET /api/v1/notifications/unread-count HTTP/1.1" 200 OK
2026-10-07 16:18:15 INFO     [app.modules.nl_query.intent.classifier] Intent decision | route=sql_query relation=topic_switch source=verifier escalations=cautious_relation:topic_switch notes=- light=granite4.1:3b:valid:6081ms verifier=openai/gpt-oss-20b:valid:2795ms prompt=intent-v4
2026-10-07 16:18:17 INFO     [app.modules.nl_query.context_builder] Table selection: 24 tables via fusion (document=30, heading=30, lexical=12) for: What is the total number of approved leave applications per division in 2022?
2026-10-07 16:18:17 INFO     [app.modules.nl_query.schema_graph] AGE path query for PYLEVDTL <-> ABSENT_APPROVAL_APPLICATION hit the 20-row limit — re-resolving by hop bound so the shortest path cannot be truncated away.
2026-10-07 16:18:17 INFO     [app.modules.nl_query.schema_graph] AGE path query for PYLEVDTL <-> PYCODMAS hit the 20-row limit — re-resolving by hop bound so the shortest path cannot be truncated away.
2026-10-07 16:18:17 INFO     [app.modules.nl_query.schema_graph] AGE path query for ABSENT_APPROVAL_APPLICATION <-> PYCODMAS hit the 20-row limit — re-resolving by hop bound so the shortest path cannot be truncated away.
2026-10-07 16:18:17 INFO     [app.modules.nl_query.schema_graph] AGE join paths deduplicated: 70 edge(s) -> 12 unique for tables ['PYLEVDTL', 'ABSENT_APPROVAL_APPLICATION', 'PYLEVAPR', 'PYLEVMST', 'PYLEVBAL', 'PYLEVPRO', 'PYLEVSTP', 'PYLATDTL', 'PYLFAMPR', 'PYLEVDEF', 'PYCODMAS', 'PYLFADTL'].
2026-10-07 16:18:23 INFO     [app.modules.nl_query.table_reranker] Re-rank promoted ['PYEMPMAS'] into the context for: What is the total number of approved leave applications per division i
2026-10-07 16:18:24 INFO     [app.modules.code_domains.retrieval] Value grounding: 2 code domain(s) ['LV@0.338', 'LT@0.322'], 0 resolved term(s) [], appended tables []
2026-10-07 16:18:26 INFO     [app.modules.nl_query.knowledge_base.known_mistakes] Surfaced 3 known mistake(s) and 3 confirmed finding(s) for tables ['PYLEVDTL', 'ABSENT_APPROVAL_APPLICATION', 'PYLEVAPR', 'PYLEVMST', 'PYLEVBAL', 'PYLEVPRO', 'PYLATDTL', 'PYCODMAS', 'PYLFADTL', 'PYEMPMAS', 'PYLEVSTP', 'PYLFAMPR'].
2026-10-07 16:18:26 INFO     [app.modules.nl_query.agent.nodes.sql_generator] Generating SQL via openai/gpt-oss-120b (retry=0, temperature=0.0, client=ChatOpenAI): What is the total number of approved leave applications per division in 2022?
2026-10-07 16:18:29 INFO     [app.modules.nl_query.agent.nodes.sql_generator] SQL generated — 607 chars in 268 chunks (prompt 77507 chars, finish='stop').
2026-10-07 16:18:29 INFO     [app.modules.nl_query.agent.nodes.syntax_validator] Syntax validation passed
INFO:     127.0.0.1:62853 - "GET /api/v1/insights/?limit=10&offset=0 HTTP/1.1" 200 OK
2026-10-07 16:20:01 INFO     [app.modules.nl_query.agent.nodes.semantic_critic] Semantic critic: FAIL (attempt 1/1) — GRAIN: GROUP BY includes division name (dv."PYCODDES") in addition to division code, producing multiple rows per division; UNREQUESTED JOIN: joins PYCODMAS to retrieve division name, which is not requ
2026-10-07 16:20:03 INFO     [app.modules.nl_query.knowledge_base.known_mistakes] Surfaced 3 known mistake(s) and 3 confirmed finding(s) for tables ['PYLEVDTL', 'ABSENT_APPROVAL_APPLICATION', 'PYLEVAPR', 'PYLEVMST', 'PYLEVBAL', 'PYLEVPRO', 'PYLATDTL', 'PYCODMAS', 'PYLFADTL', 'PYEMPMAS', 'PYLEVSTP', 'PYLFAMPR'].
2026-10-07 16:20:03 INFO     [app.modules.nl_query.agent.nodes.sql_generator] Regenerating SQL with semantic-critic feedback.
2026-10-07 16:20:03 INFO     [app.modules.nl_query.agent.nodes.sql_generator] Generating SQL via openai/gpt-oss-120b (retry=0, temperature=0.0, client=ChatOpenAI): What is the total number of approved leave applications per division in 2022?
2026-10-07 16:20:09 INFO     [app.modules.nl_query.agent.nodes.sql_generator] SQL generated — 236 chars in 66 chunks (prompt 116606 chars, finish='stop').
2026-10-07 16:20:09 INFO     [app.modules.nl_query.agent.nodes.syntax_validator] Syntax validation passed.
INFO:     127.0.0.1:52503 - "GET /api/v1/notifications/unread-count HTTP/1.1" 200 OK
2026-10-07 16:22:01 INFO     [app.modules.nl_query.agent.nodes.semantic_critic] Semantic critic: pass.
2026-10-07 16:22:01 INFO     [app.modules.nl_query.agent.nodes.semantic_critic] Semantic critic re-check: revision CONFIRMED fixed (3 finding(s)).
2026-10-07 16:22:02 INFO     [app.modules.nl_query.knowledge_base.known_mistakes] Recorded 3 confirmed critic finding(s) for ea1c2e5e-cfd2-4395-a7f3-da73d2150dbd/orbhrm.
2026-10-07 16:22:02 WARNING  [app.modules.nl_query.executor] Oracle SQL to execute:
SELECT "PYDEPCDE" AS "DIVISION_CODE", COUNT(*) AS "TOTAL_APPROVED_LEAVE_APPLICATIONS_2022" FROM "ORBHRM"."PYLEVAPR" WHERE EXTRACT(YEAR FROM "PYAPPDTE") = 2022 GROUP BY "PYDEPCDE" ORDER BY "TOTAL_APPROVED_LEAVE_APPLICATIONS_2022" DESC
2026-10-07 16:22:02 ERROR    [app.modules.nl_query.agent.nodes.sql_executor] SQL execution failed: Oracle SQL execution error: ORA-00904: "PYDEPCDE": invalid identifier
Help: https://docs.oracle.com/error-help/db/ora-00904/
SQL that failed:
SELECT "PYDEPCDE" AS "DIVISION_CODE", COUNT(*) AS "TOTAL_APPROVED_LEAVE_APPLICATIONS_2022" FROM "ORBHRM"."PYLEVAPR" WHERE EXTRACT(YEAR FROM "PYAPPDTE") = 2022 GROUP BY "PYDEPCDE" ORDER BY "TOTAL_APPROVED_LEAVE_APPLICATIONS_2022" DESC | sql=SELECT
  "PYDEPCDE" AS "DIVISION_CODE",
  COUNT(*) AS "TOTAL_APPROVED_LEAVE_APPLICATIONS_2022"
FROM orbhrm."PYLEVAPR"
WHERE
  EXTRACT(YEAR FROM "PYAPPDTE") = 2022
GROUP BY
  "PYDEPCDE"
ORDER BY
  "TOT
2026-10-07 16:22:03 INFO     [app.modules.nl_query.knowledge_base.known_mistakes] Surfaced 3 known mistake(s) and 3 confirmed finding(s) for tables ['PYLEVDTL', 'ABSENT_APPROVAL_APPLICATION', 'PYLEVAPR', 'PYLEVMST', 'PYLEVBAL', 'PYLEVPRO', 'PYLATDTL', 'PYCODMAS', 'PYLFADTL', 'PYEMPMAS', 'PYLEVSTP', 'PYLFAMPR'].
2026-10-07 16:22:04 INFO     [app.modules.nl_query.agent.nodes.sql_generator] SQL exec-retry 1/2 for: What is the total number of approved leave applications per division in 2022? | db error: Execution error: Oracle SQL execution error: ORA-00904: "PYDEPCDE": invalid identifier
Help: https://docs.oracle.com/err
2026-10-07 16:22:04 INFO     [app.modules.nl_query.agent.nodes.sql_generator] Regenerating SQL with semantic-critic feedback.
2026-10-07 16:22:04 INFO     [app.modules.nl_query.agent.nodes.sql_generator] Generating SQL via openai/gpt-oss-120b (retry=0, temperature=0.0, client=ChatOpenAI): What is the total number of approved leave applications per division in 2022?
2026-10-07 16:22:09 INFO     [app.modules.nl_query.agent.nodes.sql_generator] SQL generated — 336 chars in 46 chunks (prompt 117796 chars, finish='stop').
2026-10-07 16:22:09 INFO     [app.modules.nl_query.agent.nodes.syntax_validator] Syntax validation passed.
2026-10-07 16:22:09 WARNING  [app.modules.nl_query.executor] Oracle SQL to execute:
SELECT "e"."PYDIVCDE" AS "DIVISION_CODE", COUNT(*) AS "TOTAL_APPROVED_LEAVE_APPLICATIONS_2022" FROM "ORBHRM"."PYLEVAPR" "a" JOIN "ORBHRM"."PYEMPMAS" "e" ON "e"."PYCOMCDE" = "a"."PYCOMCDE" AND "e"."PYEMPCDE" = "a"."PYEMPCDE" WHERE EXTRACT(YEAR FROM "a"."PYAPPDTE") = 2022 GROUP BY "e"."PYDIVCDE" ORDER BY "TOTAL_APPROVED_LEAVE_APPLICATIONS_2022" DESC
2026-10-07 16:22:11 INFO     [app.modules.nl_query.executor] Oracle query done in 1911ms — 44 rows.
2026-10-07 16:22:12 INFO     [app.modules.nl_query.data_quality] Data-quality caveat(s) for executed SQL: ['PYEMPMAS.MOTHRNAM', 'PYEMPMAS.PYBASPAY', 'PYEMPMAS.PYMARTST', 'PYEMPMAS.PYSCQFLG', 'PYEMPMAS.PYSCQTYP']
```


#### **22. "List employees who have a Provident Fund record but no current leave balance record."** - FAIL
```sql
SELECT DISTINCT f.PYEMPCDE
FROM PYFNDPRF f
WHERE NOT EXISTS (
  SELECT 1 FROM PYLEVMST m
  WHERE m.PYCOMCDE = f.PYCOMCDE AND m.PYEMPCDE = f.PYEMPCDE
);
```
- **Total Rows Returned:** 22 rows
- **Total Columns Returned:** 1 columns 
- **Sample Data Row:** `PYEMPCDE||000009`

Generated SQL: 
```SQL
SELECT
  e."PYEMPCDE" AS "EMPLOYEE_CODE",
  e."PYEMPNAM" AS "EMPLOYEE_NAME"
FROM orbhrm."PYEMPMAS" e
JOIN orbhrm."PYFNDPRF" pf
  ON pf."PYCOMCDE" = e."PYCOMCDE" AND pf."PYEMPCDE" = e."PYEMPCDE"
WHERE
  NOT EXISTS(
    SELECT
      1
    FROM orbhrm."PYLEVMST" lm
    WHERE
      lm."PYCOMCDE" = e."PYCOMCDE" AND lm."PYEMPCDE" = e."PYEMPCDE"
  )
```
- **Total Rows Returned:**  rows
- **Total Columns Returned:**  columns 
- **Sample Data Row:** ` `

CLI: 
```shell
INFO:     127.0.0.1:50775 - "GET /api/v1/insights/?limit=10&offset=0 HTTP/1.1" 200 OK
2026-10-07 16:35:23 INFO     [app.modules.nl_query.intent.classifier] Intent decision | route=sql_query relation=new_topic source=lightweight escalations=- notes=- light=granite4.1:3b:valid:5115ms verifier=- prompt=intent-v4
2026-10-07 16:35:24 INFO     [app.modules.nl_query.context_builder] Table selection: 24 tables via fusion (document=30, heading=30, lexical=12) for: List employees who have a Provident Fund record but no current leave balance rec
2026-10-07 16:35:25 INFO     [app.modules.nl_query.schema_graph] AGE path query for ABSENT_APPROVAL_APPLICATION <-> PYLEVDTL hit the 20-row limit — re-resolving by hop bound so the shortest path cannot be truncated away.
2026-10-07 16:35:26 INFO     [app.modules.nl_query.schema_graph] AGE join paths deduplicated: 98 edge(s) -> 13 unique for tables ['PYLEVMST', 'PYLEVBAL', 'PYLEVPRO', 'PYLEVAPR', 'PYEMPMAS', 'PYATNYER', 'PYLATDTL', 'PYATNLOG', 'ABSENT_APPROVAL_APPLICATION', 'PYFNDPRF', 'PYLEVDTL', 'PYLEVDEF'].
2026-10-07 16:35:28 INFO     [app.modules.code_domains.retrieval] Value grounding: 5 code domain(s) ['LV@0.352', 'LT@0.342', 'ST@0.317', 'ER@0.316', 'AE@0.309'], 0 resolved term(s) [], appended tables ['PYCODMAS']
2026-10-07 16:35:29 INFO     [app.modules.nl_query.knowledge_base.known_mistakes] Surfaced 3 known mistake(s) and 3 confirmed finding(s) for tables ['PYLEVMST', 'PYLEVBAL', 'PYLEVPRO', 'PYLEVAPR', 'PYEMPMAS', 'PYATNYER', 'PYLATDTL', 'PYATNLOG', 'ABSENT_APPROVAL_APPLICATION', 'PYFNDPRF', 'PYLEVDTL', 'PYLEVDEF', 'PYCODMAS'].
2026-10-07 16:35:30 INFO     [app.modules.nl_query.agent.nodes.sql_generator] Generating SQL via openai/gpt-oss-120b (retry=0, temperature=0.0, client=ChatOpenAI): List employees who have a Provident Fund record but no current leave balance rec
2026-10-07 16:35:36 INFO     [app.modules.nl_query.agent.nodes.sql_generator] SQL generated — 400 chars in 488 chunks (prompt 86937 chars, finish='stop').
2026-10-07 16:35:36 INFO     [app.modules.nl_query.agent.nodes.syntax_validator] Syntax validation passed.
2026-10-07 16:40:54 WARNING  [app.modules.nl_query.executor] Oracle SQL to execute:
SELECT "e"."PYEMPCDE" AS "EMPLOYEE_CODE", "e"."PYEMPNAM" AS "EMPLOYEE_NAME" FROM "ORBHRM"."PYEMPMAS" "e" JOIN "ORBHRM"."PYFNDPRF" "pf" ON "pf"."PYCOMCDE" = "e"."PYCOMCDE" AND "pf"."PYEMPCDE" = "e"."PYEMPCDE" LEFT JOIN "ORBHRM"."PYLEVMST" "mst" ON "mst"."PYCOMCDE" = "e"."PYCOMCDE" AND "mst"."PYEMPCDE" = "e"."PYEMPCDE" WHERE UPPER("e"."PYCOMCDE") = UPPER('200') AND "mst"."PYEMPCDE" IS NULL ORDER BY "EMPLOYEE_CODE" ASC
2026-10-07 16:40:54 INFO     [app.core.datasource_pool] Opened new oracle connection pool for datasource ea1c2e5e-cfd2-4395-a7f3-da73d2150dbd (min=1, max=10)
2026-10-07 16:40:55 INFO     [app.modules.nl_query.executor] Oracle query done in 672ms — 0 rows.
2026-10-07 16:40:55 INFO     [app.modules.nl_query.agent.nodes.sql_executor] Joined query returned 0 rows — retrying once with a join hint (attempt 1/1).
2026-10-07 16:41:00 INFO     [app.modules.nl_query.knowledge_base.known_mistakes] Surfaced 3 known mistake(s) and 3 confirmed finding(s) for tables ['PYLEVMST', 'PYLEVBAL', 'PYLEVPRO', 'PYLEVAPR', 'PYEMPMAS', 'PYATNYER', 'PYLATDTL', 'PYATNLOG', 'ABSENT_APPROVAL_APPLICATION', 'PYFNDPRF', 'PYLEVDTL', 'PYLEVDEF', 'PYCODMAS'].
2026-10-07 16:41:00 INFO     [app.modules.nl_query.agent.nodes.sql_generator] Regenerating after an empty joined result for: List employees who have a Provident Fund record but no current leave balance rec
2026-10-07 16:41:01 INFO     [app.modules.nl_query.agent.nodes.sql_generator] Generating SQL via openai/gpt-oss-120b (retry=0, temperature=0.0, client=ChatOpenAI): List employees who have a Provident Fund record but no current leave balance rec
2026-10-07 16:41:05 INFO     [app.modules.nl_query.agent.nodes.sql_generator] SQL generated — 329 chars in 59 chunks (prompt 132232 chars, finish='stop').
2026-10-07 16:41:05 INFO     [app.modules.nl_query.agent.nodes.syntax_validator] Syntax validation passed.
2026-10-07 16:41:16 INFO     [app.modules.nl_query.agent.nodes.semantic_critic] Semantic critic: pass.
2026-10-07 16:41:16 WARNING  [app.modules.nl_query.executor] Oracle SQL to execute:
SELECT "e"."PYEMPCDE" AS "EMPLOYEE_CODE", "e"."PYEMPNAM" AS "EMPLOYEE_NAME" FROM "ORBHRM"."PYEMPMAS" "e" JOIN "ORBHRM"."PYFNDPRF" "pf" ON "pf"."PYCOMCDE" = "e"."PYCOMCDE" AND "pf"."PYEMPCDE" = "e"."PYEMPCDE" WHERE NOT EXISTS(SELECT 1 FROM "ORBHRM"."PYLEVMST" "lm" WHERE "lm"."PYCOMCDE" = "e"."PYCOMCDE" AND "lm"."PYEMPCDE" = "e"."PYEMPCDE")
2026-10-07 16:41:16 INFO     [app.modules.nl_query.executor] Oracle query done in 67ms — 0 rows.
```


#### **23. "For each recorded language skill, list the employee's name and current designation."** - PASS
```sql
SELECT x.ACTVDESC AS language, e.PYEMPNAM, e.PYDESCDE
FROM PYEXTCUR x
JOIN PYEMPMAS e ON e.PYCOMCDE = x.COMPCODE AND e.PYEMPCDE = x.EMPLCODE
WHERE x.COMPCODE = '200' AND x.ACTVCODE LIKE 'LG%';
```
*Tests whether the chatbot correctly maps `PYEXTCUR`'s nonstandard `COMPCODE`/`EMPLCODE` naming onto the standard `PYCOMCDE`/`PYEMPCDE` join key — this table doesn't follow the schema's usual naming convention.*
- **Total Rows Returned:** 15 rows
- **Total Columns Returned:** 3 columns 
- **Sample Data Row:** `LANGUAGE|PYEMPNAM|PYDESCDE||ENGLISH|Md. Tanver Chowdhury|DG784`

Generated SQL: 
```SQL
SELECT
  e."PYEMPNAM" AS "EMPLOYEE_NAME",
  dg."PYCODDES" AS "CURRENT_DESIGNATION",
  lg."PYCODDES" AS "LANGUAGE_SKILL"
FROM orbhrm."PYEXTCUR" lc
JOIN orbhrm."PYEMPMAS" e
  ON e."PYCOMCDE" = lc."COMPCODE" AND e."PYEMPCDE" = lc."EMPLCODE"
JOIN orbhrm."PYCODMAS" dg
  ON dg."PYHDRCDE" = 'DG' AND dg."PYHDRCDE" || dg."PYSOFCDE" = e."PYDESCDE"
JOIN orbhrm."PYCODMAS" lg
  ON lg."PYHDRCDE" = 'LG' AND lg."PYHDRCDE" || lg."PYSOFCDE" = lc."ACTVCODE"
```
- **Total Rows Returned:**  rows
- **Total Columns Returned:**  columns 
- **Sample Data Row:** ` `

CLI: 
```shell
INFO:     127.0.0.1:54312 - "GET /api/v1/insights/?limit=10&offset=0 HTTP/1.1" 200 OK
2026-10-07 18:34:18 INFO     [app.modules.nl_query.intent.classifier] Intent decision | route=sql_query relation=new_topic source=lightweight escalations=- notes=- light=granite4.1:3b:valid:7579ms verifier=- prompt=intent-v4
2026-10-07 18:34:24 INFO     [app.modules.nl_query.context_builder] Table selection: 24 tables via fusion (document=30, heading=30, lexical=12) for: For each recorded language skill, list the employee's name and current designati
2026-10-07 18:34:25 INFO     [app.modules.nl_query.schema_graph] AGE join paths deduplicated: 100 edge(s) -> 10 unique for tables ['PYEMPMAS', 'PYEXTCUR', 'PYATNLOG', 'PYATNYER', 'PYGRWHDR', 'PYLEVDTL', 'PYLEVAPR', 'PYLEVBAL', 'PYTRNBAK', 'PYTEMLAT', 'PYPRFMAS', 'PYDLYATN'].
INFO:     127.0.0.1:51716 - "GET /api/v1/notifications/unread-count HTTP/1.1" 200 OK
2026-10-07 18:34:37 INFO     [app.modules.nl_query.table_reranker] Re-rank promoted ['PYHEDDIF', 'PYHEDASN'] into the context for: For each recorded language skill, list the employee's name and current
2026-10-07 18:34:37 INFO     [app.modules.code_domains.retrieval] Value grounding: 5 code domain(s) ['XX@0.485', 'CT@0.420', 'CL@0.417', 'XL@0.407', 'OF@0.406'], 0 resolved term(s) [], appended tables ['PYCODMAS']
2026-10-07 18:34:38 INFO     [app.modules.nl_query.knowledge_base.known_mistakes] Surfaced 3 known mistake(s) and 3 confirmed finding(s) for tables ['PYEMPMAS', 'PYEXTCUR', 'PYATNLOG', 'PYATNYER', 'PYGRWHDR', 'PYLEVDTL', 'PYLEVAPR', 'PYLEVBAL', 'PYTEMLAT', 'PYPRFMAS', 'PYDLYATN', 'PYHEDDIF', 'PYCODMAS'].
2026-10-07 18:34:38 INFO     [app.modules.nl_query.agent.nodes.sql_generator] Generating SQL via openai/gpt-oss-120b (retry=0, temperature=0.0, client=ChatOpenAI): For each recorded language skill, list the employee's name and current designati
2026-10-07 18:34:48 INFO     [app.modules.nl_query.agent.nodes.sql_generator] SQL generated — 380 chars in 211 chunks (prompt 89629 chars, finish='stop').
2026-10-07 18:34:48 INFO     [app.modules.nl_query.agent.nodes.syntax_validator] Syntax validation passed.
INFO:     127.0.0.1:53452 - "GET /api/v1/notifications/unread-count HTTP/1.1" 200 OK
INFO:     127.0.0.1:53352 - "GET /api/v1/notifications/unread-count HTTP/1.1" 200 OK
2026-10-07 18:37:05 INFO     [app.modules.nl_query.agent.nodes.semantic_critic] Semantic critic: FAIL (attempt 1/1) — Unrequested filter on lc.ACTVCODE starting with 'LG'
2026-10-07 18:37:07 INFO     [app.modules.nl_query.knowledge_base.known_mistakes] Surfaced 3 known mistake(s) and 3 confirmed finding(s) for tables ['PYEMPMAS', 'PYEXTCUR', 'PYATNLOG', 'PYATNYER', 'PYGRWHDR', 'PYLEVDTL', 'PYLEVAPR', 'PYLEVBAL', 'PYTEMLAT', 'PYPRFMAS', 'PYDLYATN', 'PYHEDDIF', 'PYCODMAS'].
2026-10-07 18:37:07 INFO     [app.modules.nl_query.agent.nodes.sql_generator] Regenerating SQL with semantic-critic feedback.
2026-10-07 18:37:07 INFO     [app.modules.nl_query.agent.nodes.sql_generator] Generating SQL via openai/gpt-oss-120b (retry=0, temperature=0.0, client=ChatOpenAI): For each recorded language skill, list the employee's name and current designati
2026-10-07 18:37:05 INFO     [app.modules.nl_query.agent.nodes.semantic_critic] Semantic critic: FAIL (attempt 1/1) — Unrequested filter on lc.ACTVCODE starting with 'LG'
2026-10-07 18:37:07 INFO     [app.modules.nl_query.knowledge_base.known_mistakes] Surfaced 3 known mistake(s) and 3 confirmed finding(s) for tables ['PYEMPMAS', 'PYEXTCUR', 'PYATNLOG', 'PYATNYER', 'PYGRWHDR', 'PYLEVDTL', 'PYLEVAPR', 'PYLEVBAL', 'PYTEMLAT', 'PYPRFMAS', 'PYDLYATN', 'PYHEDDIF', 'PYCODMAS'].
2026-10-07 18:37:07 INFO     [app.modules.nl_query.agent.nodes.sql_generator] Regenerating SQL with semantic-critic feedback.
2026-10-07 18:37:07 INFO     [app.modules.nl_query.agent.nodes.sql_generator] Generating SQL via openai/gpt-oss-120b (retry=0, temperature=0.0, client=ChatOpenAI): For each recorded language skill, list the employee's name and current designati
2026-10-07 18:43:47 INFO     [app.modules.nl_query.agent.nodes.semantic_critic] Semantic critic: pass.
2026-10-07 18:43:47 INFO     [app.modules.nl_query.agent.nodes.semantic_critic] Semantic critic re-check: revision CONFIRMED fixed (1 finding(s)).
2026-10-07 18:43:47 INFO     [app.modules.nl_query.knowledge_base.known_mistakes] Recorded 1 confirmed critic finding(s) for ea1c2e5e-cfd2-4395-a7f3-da73d2150dbd/orbhrm.
2026-10-07 18:43:48 WARNING  [app.modules.nl_query.executor] Oracle SQL to execute:
SELECT "e"."PYEMPNAM" AS "EMPLOYEE_NAME", "dg"."PYCODDES" AS "CURRENT_DESIGNATION", "lg"."PYCODDES" AS "LANGUAGE_SKILL" FROM "ORBHRM"."PYEXTCUR" "lc" JOIN "ORBHRM"."PYEMPMAS" "e" ON "e"."PYCOMCDE" = "lc"."COMPCODE" AND "e"."PYEMPCDE" = "lc"."EMPLCODE" JOIN "ORBHRM"."PYCODMAS" "dg" ON "dg"."PYHDRCDE" = 'DG' AND "dg"."PYHDRCDE" || "dg"."PYSOFCDE" = "e"."PYDESCDE" JOIN "ORBHRM"."PYCODMAS" "lg" ON "lg"."PYHDRCDE" = 'LG' AND "lg"."PYHDRCDE" || "lg"."PYSOFCDE" = "lc"."ACTVCODE"
2026-10-07 18:43:48 INFO     [app.core.datasource_pool] Opened new oracle connection pool for datasource ea1c2e5e-cfd2-4395-a7f3-da73d2150dbd (min=1, max=10)
2026-10-07 18:43:48 INFO     [app.modules.nl_query.executor] Oracle query done in 361ms — 15 rows.
```


#### **24. "Which employees have both 'Excellent' English proficiency and more than 5 late arrivals in 2023?"** - PARTIAL PASS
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
- **Total Rows Returned:** 2 rows
- **Total Columns Returned:** 2 columns 
- **Sample Data Row:** `|PYEMPCDE|PYEMPNAM|LATE_COUNT||000386|Mr. Md. Serajul Islam|111|`

Generated SQL: 
```SQL
SELECT
  e."PYEMPCDE" AS "EMPLOYEE_CODE",
  e."PYEMPNAM" AS "EMPLOYEE_NAME"
FROM orbhrm."PYEMPMAS" e
JOIN orbhrm."PYEXTCUR" lc
  ON lc."COMPCODE" = e."PYCOMCDE" AND lc."EMPLCODE" = e."PYEMPCDE"
JOIN orbhrm."PYCODMAS" lg
  ON lg."PYHDRCDE" = 'LG' AND lg."PYHDRCDE" || lg."PYSOFCDE" = lc."ACTVCODE"
WHERE
  UPPER(lg."PYCODDES") = UPPER('ENGLISH')
  AND (
    UPPER(lc."LISTNFLG") = UPPER('E')
    OR UPPER(lc."SPEAKFLG") = UPPER('E')
    OR UPPER(lc."WRITEFLG") = UPPER('E')
  )
  AND (
    SELECT
      COUNT(*)
    FROM orbhrm."PYATNYER" a
    WHERE
      a."PYCOMCDE" = e."PYCOMCDE"
      AND a."PYEMPCDE" = e."PYEMPCDE"
      AND a."PYLATEFL" = 1
      AND EXTRACT(YEAR FROM a."PYATNDTE") = 2023
  ) > 5
```
- **Total Rows Returned:**  rows
- **Total Columns Returned:**  columns 
- **Sample Data Row:** ` `

CLI: 
```shell
2026-10-07 18:54:47 INFO     [app.modules.nl_query.intent.classifier] Intent decision | route=sql_query relation=refinement source=lightweight escalations=- notes=- light=granite4.1:3b:valid:6267ms verifier=- prompt=intent-v4
2026-10-07 18:54:48 INFO     [app.modules.nl_query.agent.nodes.table_selector] Retrieval uses the topic question for a refinement turn.
2026-10-07 18:54:54 INFO     [app.modules.nl_query.context_builder] Table selection: 24 tables via fusion (document=30, heading=30, lexical=12) for: Which employees have both 'Excellent' English proficiency and more than 5 late a
2026-10-07 18:54:56 INFO     [app.modules.nl_query.context_builder] Table selection: 24 tables via fusion (document=30, heading=30, lexical=12) for: For each recorded language skill, list the employee's name and current designati
2026-10-07 18:54:57 INFO     [app.modules.nl_query.schema_graph] AGE path query for ABSENT_APPROVAL_APPLICATION <-> PYLEVDTL hit the 20-row limit — re-resolving by hop bound so the shortest path cannot be truncated away.
2026-10-07 18:54:57 INFO     [app.modules.nl_query.schema_graph] AGE join paths deduplicated: 102 edge(s) -> 13 unique for tables ['PYATNYER', 'PYEXTCUR', 'PYATNLOG', 'PYEMPMAS', 'ABSENT_APPROVAL_APPLICATION', 'PYTEMLAT', 'PYLATDTL', 'PYLEVDTL', 'PYLEVPRO', 'PYDLYATN', 'PYPRFMAS', 'PYATTSDL'].
INFO:     127.0.0.1:59231 - "GET /api/v1/nl-query/ea1c2e5e-cfd2-4395-a7f3-da73d2150dbd/suggestions?schema_name=orbhrm&limit=4 HTTP/1.1" 200 OK
2026-10-07 18:55:05 INFO     [app.modules.code_domains.retrieval] Value grounding: 5 code domain(s) ['XX@0.402', 'OF@0.373', 'AL@0.345', 'XL@0.337', 'LG@0.336'], 0 resolved term(s) [], appended tables ['PYCODMAS']
2026-10-07 18:55:07 INFO     [app.modules.nl_query.knowledge_base.known_mistakes] Surfaced 3 known mistake(s) and 3 confirmed finding(s) for tables ['PYATNYER', 'PYEXTCUR', 'PYATNLOG', 'PYEMPMAS', 'ABSENT_APPROVAL_APPLICATION', 'PYTEMLAT', 'PYLATDTL', 'PYLEVDTL', 'PYLEVPRO', 'PYDLYATN', 'PYPRFMAS', 'PYATTSDL', 'PYCODMAS'].
2026-10-07 18:55:08 INFO     [app.modules.nl_query.agent.nodes.sql_generator] Generating SQL via openai/gpt-oss-120b (retry=0, temperature=0.0, client=ChatOpenAI): Which employees have both 'Excellent' English proficiency and more than 5 late a
2026-10-07 18:55:30 INFO     [app.modules.nl_query.agent.nodes.sql_generator] SQL generated — 698 chars in 389 chunks (prompt 86971 chars, finish='stop').
2026-10-07 18:55:30 INFO     [app.modules.nl_query.agent.nodes.syntax_validator] Syntax validation passed.
INFO:     127.0.0.1:59044 - "GET /api/v1/nl-query/ea1c2e5e-cfd2-4395-a7f3-da73d2150dbd/suggestions?schema_name=orbhrm&limit=4 HTTP/1.1" 200 OK
2026-10-07 18:58:32 INFO     [app.modules.nl_query.agent.nodes.semantic_critic] Semantic critic: pass.
2026-10-07 18:58:32 WARNING  [app.modules.nl_query.executor] Oracle SQL to execute:
SELECT "e"."PYEMPCDE" AS "EMPLOYEE_CODE", "e"."PYEMPNAM" AS "EMPLOYEE_NAME" FROM "ORBHRM"."PYEMPMAS" "e" JOIN "ORBHRM"."PYEXTCUR" "lc" ON "lc"."COMPCODE" = "e"."PYCOMCDE" AND "lc"."EMPLCODE" = "e"."PYEMPCDE" JOIN "ORBHRM"."PYCODMAS" "lg" ON "lg"."PYHDRCDE" = 'LG' AND "lg"."PYHDRCDE" || "lg"."PYSOFCDE" = "lc"."ACTVCODE" WHERE UPPER("lg"."PYCODDES") = UPPER('ENGLISH') AND (UPPER("lc"."LISTNFLG") = UPPER('E') OR UPPER("lc"."SPEAKFLG") = UPPER('E') OR UPPER("lc"."WRITEFLG") = UPPER('E')) AND (SELECT COUNT(*) FROM "ORBHRM"."PYATNYER" "a" WHERE "a"."PYCOMCDE" = "e"."PYCOMCDE" AND "a"."PYEMPCDE" = "e"."PYEMPCDE" AND "a"."PYLATEFL" = 1 AND EXTRACT(YEAR FROM "a"."PYATNDTE") = 2023) > 5
2026-10-07 18:58:32 INFO     [app.core.datasource_pool] Opened new oracle connection pool for datasource ea1c2e5e-cfd2-4395-a7f3-da73d2150dbd (min=1, max=10)
2026-10-07 18:58:33 INFO     [app.modules.nl_query.executor] Oracle query done in 833ms — 3 rows.
2026-10-07 18:58:33 INFO     [app.modules.nl_query.data_quality] Data-quality caveat(s) for executed SQL: ['PYEMPMAS.MOTHRNAM', 'PYEMPMAS.PYBASPAY', 'PYEMPMAS.PYMARTST', 'PYEMPMAS.PYSCQFLG', 'PYEMPMAS.PYSCQTYP']
```

#### **25. "Compare each employee's designation currently on file against the designation recorded in their most recent HR change record — flag any mismatches."** - FAIL
```sql
SELECT e.PYEMPCDE, e.PYEMPNAM, e.PYDESCDE AS current_designation, g.PYNEWDES AS last_change_designation
FROM PYEMPMAS e
JOIN PYGRWHDR g ON g.PYCOMCDE = e.PYCOMCDE AND g.PYEMPCDE = e.PYEMPCDE
WHERE g.PYEFFDTE = (
  SELECT MAX(g2.PYEFFDTE) FROM PYGRWHDR g2
  WHERE g2.PYCOMCDE = e.PYCOMCDE AND g2.PYEMPCDE = e.PYEMPCDE AND g2.PYSUBTYP = 1
)
AND e.PYDESCDE != g.PYNEWDES;
```
*Genuine data-integrity ad-hoc query — exercises the confirmed `PYGRWHDR` → `PYEMPMAS` write relationship from the trigger source.*
- **Total Rows Returned:** 91 rows
- **Total Columns Returned:** 4 columns 
- **Sample Data Row:** `PYEMPCDE|PYEMPNAM|CURRENT_DESIGNATION|LAST_CHANGE_DESIGNATION||000016|Md. Tanver Chowdhury|DG784|DG665`

Generated SQL: 
```SQL
WITH "LATEST_GRWHDR" AS (
  SELECT
    "PYEMPCDE",
    "PYNEWDES",
    ROW_NUMBER() OVER (PARTITION BY "PYEMPCDE" ORDER BY "PYEFFDTE" DESC) AS "RN"
  FROM orbhrm."PYGRWHDR"
  WHERE UPPER("PYCOMCDE") = UPPER('200')
)
SELECT
  e."PYEMPCDE" AS "EMPLOYEE_CODE",
  e."PYEMPNAM" AS "EMPLOYEE_NAME",
  cur_dg."PYCODDES" AS "CURRENT_DESIGNATION",
  new_dg."PYCODDES" AS "LATEST_CHANGE_DESIGNATION",
  'MISMATCH' AS "DESIGNATION_FLAG"
FROM orbhrm."PYEMPMAS" e
JOIN orbhrm."PYCODMAS" cur_dg
  ON cur_dg."PYHDRCDE" = 'DG'
  AND cur_dg."PYHDRCDE" || cur_dg."PYSOFCDE" = e."PYDESCDE"
JOIN "LATEST_GRWHDR" lg
  ON lg."PYEMPCDE" = e."PYEMPCDE"
  AND lg."RN" = 1
JOIN orbhrm."PYCODMAS" new_dg
  ON new_dg."PYHDRCDE" = 'DG'
  AND new_dg."PYHDRCDE" || new_dg."PYSOFCDE" = lg."PYNEWDES"
WHERE UPPER(e."PYCOMCDE") = UPPER('200')
  AND UPPER(e."PYDESCDE") <> UPPER(lg."PYNEWDES")
ORDER BY "EMPLOYEE_CODE"
```
- **Total Rows Returned:**  rows
- **Total Columns Returned:**  columns 
- **Sample Data Row:** ` `

CLI: 
```shell
INFO:     127.0.0.1:51692 - "GET /api/v1/insights/?limit=10&offset=0 HTTP/1.1" 200 OK
2026-10-07 18:59:10 INFO     [app.modules.nl_query.intent.classifier] Intent decision | route=sql_query relation=continuation source=lightweight escalations=- notes=- light=granite4.1:3b:valid:4261ms verifier=- prompt=intent-v4
2026-10-07 18:59:10 INFO     [app.modules.nl_query.agent.nodes.table_selector] Retrieval uses the topic question for a continuation turn.
2026-10-07 18:59:11 INFO     [app.modules.nl_query.context_builder] Table selection: 24 tables via fusion (document=30, heading=30, lexical=12) for: Compare each employee's designation currently on file against the designation re
2026-10-07 18:59:12 INFO     [app.modules.nl_query.context_builder] Table selection: 24 tables via fusion (document=30, heading=30, lexical=12) for: For each recorded language skill, list the employee's name and current designati
2026-10-07 18:59:13 INFO     [app.modules.nl_query.schema_graph] AGE path query for PYLEVDTL <-> PYCODMAS hit the 20-row limit — re-resolving by hop bound so the shortest path cannot be truncated away.
2026-10-07 18:59:14 INFO     [app.modules.nl_query.schema_graph] AGE join paths deduplicated: 99 edge(s) -> 11 unique for tables ['PYGRWHDR', 'PYEMPMAS', 'PYGRWDTL', 'PYATNLOG', 'PYLEVDTL', 'PYATNYER', 'PYLEVAPR', 'PYLEVBAL', 'PYTEMLAT', 'PYCODMAS', 'PYPRFMAS', 'PYTXDSPB'].
2026-10-07 18:59:20 INFO     [app.modules.nl_query.table_reranker] Re-rank promoted ['PYEXTCUR'] into the context for: For each recorded language skill, list the employee's name and current
2026-10-07 18:59:20 INFO     [app.modules.code_domains.retrieval] Value grounding: 5 code domain(s) ['XX@0.462', 'CL@0.421', 'ST@0.411', 'CT@0.410', 'AR@0.398'], 0 resolved term(s) [], appended tables []
2026-10-07 18:59:21 INFO     [app.modules.nl_query.knowledge_base.known_mistakes] Surfaced 3 known mistake(s) and 3 confirmed finding(s) for tables ['PYGRWHDR', 'PYEMPMAS', 'PYGRWDTL', 'PYATNLOG', 'PYLEVDTL', 'PYATNYER', 'PYLEVAPR', 'PYLEVBAL', 'PYTEMLAT', 'PYCODMAS', 'PYPRFMAS', 'PYEXTCUR'].
2026-10-07 18:59:22 INFO     [app.modules.nl_query.agent.nodes.sql_generator] Generating SQL via openai/gpt-oss-120b (retry=0, temperature=0.0, client=ChatOpenAI): Compare each employee's designation currently on file against the designation re
INFO:     127.0.0.1:63217 - "GET /api/v1/notifications/unread-count HTTP/1.1" 200 OK
2026-10-07 18:59:52 INFO     [app.modules.nl_query.agent.nodes.sql_generator] SQL generated — 883 chars in 1101 chunks (prompt 87751 chars, finish='stop').
2026-10-07 18:59:53 INFO     [app.modules.nl_query.agent.nodes.syntax_validator] Syntax validation passed.
INFO:     127.0.0.1:61520 - "GET /api/v1/notifications/unread-count HTTP/1.1" 200 OK
2026-10-07 19:00:43 INFO     [app.modules.nl_query.agent.nodes.semantic_critic] Semantic critic: pass.
2026-10-07 19:00:43 WARNING  [app.modules.nl_query.executor] Oracle SQL to execute:
WITH "LATEST_GRWHDR" AS (SELECT "PYEMPCDE", "PYNEWDES", ROW_NUMBER() OVER (PARTITION BY "PYEMPCDE" ORDER BY "PYEFFDTE" DESC) AS "RN" FROM "ORBHRM"."PYGRWHDR" WHERE UPPER("PYCOMCDE") = UPPER('200')) SELECT "e"."PYEMPCDE" AS "EMPLOYEE_CODE", "e"."PYEMPNAM" AS "EMPLOYEE_NAME", "cur_dg"."PYCODDES" AS "CURRENT_DESIGNATION", "new_dg"."PYCODDES" AS "LATEST_CHANGE_DESIGNATION", 'MISMATCH' AS "DESIGNATION_FLAG" FROM "ORBHRM"."PYEMPMAS" "e" JOIN "ORBHRM"."PYCODMAS" "cur_dg" ON "cur_dg"."PYHDRCDE" = 'DG' AND "cur_dg"."PYHDRCDE" || "cur_dg"."PYSOFCDE" = "e"."PYDESCDE" JOIN "LATEST_GRWHDR" "lg" ON "lg"."PYEMPCDE" = "e"."PYEMPCDE" AND "lg"."RN" = 1 JOIN "ORBHRM"."PYCODMAS" "new_dg" ON "new_dg"."PYHDRCDE" = 'DG' AND "new_dg"."PYHDRCDE" || "new_dg"."PYSOFCDE" = "lg"."PYNEWDES" WHERE UPPER("e"."PYCOMCDE") = UPPER('200') AND UPPER("e"."PYDESCDE") <> UPPER("lg"."PYNEWDES") ORDER BY "EMPLOYEE_CODE"
2026-10-07 19:00:43 INFO     [app.modules.nl_query.executor] Oracle query done in 308ms — 36 rows.
```

---

## Tier 4 — Additional Verified Queries (multi-table, promotion/grade/leave-policy history)
#### **26. "Show the full promotion/increment history for employee 000010, with readable designation names for both the old and new roles."** - PARTIALLY CORRECT
```sql
SELECT g.PYDOCTYP, g.PYEFFDTE,
       old_d.PYCODDES AS old_designation, new_d.PYCODDES AS new_designation,
       g.PYOLDBAS AS old_base_pay, g.PYNEWBAS AS new_base_pay
FROM PYGRWHDR g
LEFT JOIN PYCODMAS old_d ON old_d.PYHDRCDE || old_d.PYSOFCDE = g.PYOLDDES AND old_d.PYCOMCDE = '999'
LEFT JOIN PYCODMAS new_d ON new_d.PYHDRCDE || new_d.PYSOFCDE = g.PYNEWDES AND new_d.PYCOMCDE = '999'
WHERE g.PYCOMCDE = '200' AND g.PYEMPCDE = '000010'
ORDER BY g.PYEFFDTE;
```
- **Total Rows Returned:** 30 rows
- **Total Columns Returned:** 6 columns 
- **Sample Data Row:** `PYDOCTYP|PYEFFDTE|OLD_DESIGNATION|NEW_DESIGNATION|OLD_BASE_PAY	NEW_BASE_PAY||RO|2018-10-01T00:00:00|SR. SYSTEM ANALYST|SR. SOFTWARE ARCHITECT|1|1`

Generated SQL: 
```SQL
SELECT
  h."PYEMPCDE" AS "EMPLOYEE_CODE",
  e."PYEMPNAM" AS "EMPLOYEE_NAME",
  h."PYDOCDTE" AS "DOCUMENT_DATE",
  h."PYDOCTYP" AS "DOCUMENT_TYPE",
  oldd."PYCODDES" AS "OLD_DESIGNATION",
  newd."PYCODDES" AS "NEW_DESIGNATION"
FROM orbhrm."PYGRWHDR" h
JOIN orbhrm."PYEMPMAS" e
  ON e."PYCOMCDE" = h."PYCOMCDE"
  AND e."PYEMPCDE" = h."PYEMPCDE"
JOIN orbhrm."PYCODMAS" oldd
  ON oldd."PYHDRCDE" = 'DG'
  AND oldd."PYHDRCDE" || oldd."PYSOFCDE" = h."PYOLDDES"
JOIN orbhrm."PYCODMAS" newd
  ON newd."PYHDRCDE" = 'DG'
  AND newd."PYHDRCDE" || newd."PYSOFCDE" = h."PYNEWDES"
WHERE h."PYEMPCDE" = '000010'
ORDER BY h."PYDOCDTE" ASC;
```
- **Total Rows Returned:**  rows
- **Total Columns Returned:**  columns 
- **Sample Data Row:** ` `

CLI: 
```shell
INFO:     127.0.0.1:63399 - "GET /api/v1/model-config/available/cloud HTTP/1.1" 200 OK
2026-10-09 19:41:50 INFO     [app.modules.nl_query.intent.classifier] Intent decision | route=sql_query relation=new_topic source=verifier escalations=lightweight_timeout notes=- light=granite4.1:3b:timeout:14110ms verifier=openai/gpt-oss-20b:valid:25007ms prompt=intent-v4
INFO:     127.0.0.1:61131 - "GET /api/v1/chat/conversations?limit=21 HTTP/1.1" 200 OK
INFO:     127.0.0.1:55618 - "GET /api/v1/nl-query/ea1c2e5e-cfd2-4395-a7f3-da73d2150dbd/suggestions?schema_name=orbhrm&limit=4 HTTP/1.1" 200 OK
INFO:     127.0.0.1:57167 - "GET /api/v1/insights/?limit=10&offset=0 HTTP/1.1" 200 OK
INFO:     127.0.0.1:55863 - "GET /api/v1/notifications/unread-count HTTP/1.1" 200 OK
2026-10-09 19:42:06 INFO     [app.modules.nl_query.context_builder] Table selection: 24 tables via fusion (document=30, heading=30, lexical=12) for: Show the full promotion/increment history for employee 000010, with readable des
2026-10-09 19:42:09 INFO     [app.modules.nl_query.schema_graph] AGE join paths deduplicated: 80 edge(s) -> 10 unique for tables ['PYEMPMAS', 'PYGRWHDR', 'PYATNLOG', 'PYHEDASN', 'PYLEVBAL', 'PYATNYER', 'PYCODMAS', 'PYGRWDTL', 'PYBNSDTL', 'PYPROMAS', 'PYPRFMAS', 'PYADDMAS'].
2026-10-09 19:42:22 INFO     [app.modules.code_domains.retrieval] Value grounding: 5 code domain(s) ['AP@0.455', 'PR@0.435', 'XX@0.426', 'CT@0.424', 'ST@0.399'], 0 resolved term(s) [], appended tables []
2026-10-09 19:42:23 INFO     [app.modules.nl_query.knowledge_base.known_mistakes] Surfaced 3 known mistake(s) and 3 confirmed finding(s) for tables ['PYEMPMAS', 'PYGRWHDR', 'PYATNLOG', 'PYLEVBAL', 'PYATNYER', 'PYCODMAS', 'PYGRWDTL', 'PYBNSDTL', 'PYPRFMAS', 'PYADDMAS', 'PYHEDASN', 'PYPROMAS'].
2026-10-09 19:42:23 INFO     [app.modules.nl_query.agent.nodes.sql_generator] Generating SQL via openai/gpt-oss-120b (retry=0, temperature=0.0, client=ChatOpenAI): Show the full promotion/increment history for employee 000010, with readable des
INFO:     127.0.0.1:53642 - "GET /api/v1/notifications/unread-count HTTP/1.1" 200 OK
INFO:     127.0.0.1:54482 - "GET /api/v1/insights/?limit=10&offset=0 HTTP/1.1" 200 OK
INFO:     127.0.0.1:58599 - "GET /api/v1/chat/conversations?limit=21 HTTP/1.1" 200 OK
INFO:     127.0.0.1:50577 - "GET /api/v1/nl-query/ea1c2e5e-cfd2-4395-a7f3-da73d2150dbd/suggestions?schema_name=orbhrm&limit=4 HTTP/1.1" 200 OK
2026-10-09 19:42:45 INFO     [app.modules.nl_query.agent.nodes.sql_generator] SQL generated — 665 chars in 483 chunks (prompt 72697 chars, finish='stop').
2026-10-09 19:42:45 INFO     [app.modules.nl_query.agent.nodes.syntax_validator] Syntax validation passed.
INFO:     127.0.0.1:52030 - "GET /api/v1/notifications/unread-count HTTP/1.1" 200 OK
INFO:     127.0.0.1:59635 - "GET /api/v1/insights/?limit=10&offset=0 HTTP/1.1" 200 OK
INFO:     127.0.0.1:53791 - "GET /api/v1/chat/conversations?limit=21 HTTP/1.1" 200 OK
INFO:     127.0.0.1:52015 - "GET /api/v1/nl-query/ea1c2e5e-cfd2-4395-a7f3-da73d2150dbd/suggestions?schema_name=orbhrm&limit=4 HTTP/1.1" 200 OK
INFO:     127.0.0.1:50060 - "GET /api/v1/chat/conversations?limit=21 HTTP/1.1" 200 OK
INFO:     127.0.0.1:53051 - "GET /api/v1/notifications/unread-count HTTP/1.1" 200 OK
INFO:     127.0.0.1:58537 - "GET /api/v1/insights/?limit=10&offset=0 HTTP/1.1" 200 OK
INFO:     127.0.0.1:59053 - "GET /api/v1/nl-query/ea1c2e5e-cfd2-4395-a7f3-da73d2150dbd/suggestions?schema_name=orbhrm&limit=4 HTTP/1.1" 200 OK
2026-10-09 19:43:13 INFO     [app.modules.nl_query.agent.nodes.semantic_critic] Semantic critic: FAIL (attempt 1/1) — Unrequested filter: h.PYCOMCDE = UPPER('200')
2026-10-09 19:43:16 INFO     [app.modules.nl_query.knowledge_base.known_mistakes] Surfaced 3 known mistake(s) and 3 confirmed finding(s) for tables ['PYEMPMAS', 'PYGRWHDR', 'PYATNLOG', 'PYLEVBAL', 'PYATNYER', 'PYCODMAS', 'PYGRWDTL', 'PYBNSDTL', 'PYPRFMAS', 'PYADDMAS', 'PYHEDASN', 'PYPROMAS'].
2026-10-09 19:43:16 INFO     [app.modules.nl_query.agent.nodes.sql_generator] Regenerating SQL with semantic-critic feedback.
2026-10-09 19:43:16 INFO     [app.modules.nl_query.agent.nodes.sql_generator] Generating SQL via openai/gpt-oss-120b (retry=0, temperature=0.0, client=ChatOpenAI): Show the full promotion/increment history for employee 000010, with readable des
2026-10-09 19:43:30 INFO     [app.modules.nl_query.agent.nodes.sql_generator] SQL generated — 623 chars in 767 chunks (prompt 118187 chars, finish='stop').
2026-10-09 19:43:30 INFO     [app.modules.nl_query.agent.nodes.syntax_validator] Syntax validation passed.
2026-10-09 19:45:51 INFO     [app.modules.nl_query.agent.nodes.semantic_critic] Semantic critic: pass.
2026-10-09 19:45:51 INFO     [app.modules.nl_query.agent.nodes.semantic_critic] Semantic critic re-check: revision CONFIRMED fixed (1 finding(s)).
2026-10-09 19:45:51 INFO     [app.modules.nl_query.knowledge_base.known_mistakes] Recorded 1 confirmed critic finding(s) for ea1c2e5e-cfd2-4395-a7f3-da73d2150dbd/orbhrm.
2026-10-09 19:45:51 WARNING  [app.modules.nl_query.executor] Oracle SQL to execute:
SELECT "h"."PYEMPCDE" AS "EMPLOYEE_CODE", "e"."PYEMPNAM" AS "EMPLOYEE_NAME", "h"."PYDOCDTE" AS "DOCUMENT_DATE", "h"."PYDOCTYP" AS "DOCUMENT_TYPE", "oldd"."PYCODDES" AS "OLD_DESIGNATION", "newd"."PYCODDES" AS "NEW_DESIGNATION" FROM "ORBHRM"."PYGRWHDR" "h" JOIN "ORBHRM"."PYEMPMAS" "e" ON "e"."PYCOMCDE" = "h"."PYCOMCDE" AND "e"."PYEMPCDE" = "h"."PYEMPCDE" JOIN "ORBHRM"."PYCODMAS" "oldd" ON "oldd"."PYHDRCDE" = 'DG' AND "oldd"."PYHDRCDE" || "oldd"."PYSOFCDE" = "h"."PYOLDDES" JOIN "ORBHRM"."PYCODMAS" "newd" ON "newd"."PYHDRCDE" = 'DG' AND "newd"."PYHDRCDE" || "newd"."PYSOFCDE" = "h"."PYNEWDES" WHERE "h"."PYEMPCDE" = '000010' ORDER BY "h"."PYDOCDTE" ASC
2026-10-09 19:45:52 INFO     [app.modules.nl_query.executor] Oracle query done in 324ms — 29 rows.
```

#### **27. "Which employees currently hold a different grade than what's recorded in their most recent HR change record?"** - PARTIAL PASS
```sql
SELECT e.PYEMPCDE, e.PYEMPNAM, e.PYGRDCDE AS current_grade, g.PYNEWGRD AS last_change_grade
FROM PYEMPMAS e
JOIN PYGRWHDR g ON g.PYCOMCDE = e.PYCOMCDE AND g.PYEMPCDE = e.PYEMPCDE
WHERE g.PYEFFDTE = (
  SELECT MAX(g2.PYEFFDTE) FROM PYGRWHDR g2
  WHERE g2.PYCOMCDE = e.PYCOMCDE AND g2.PYEMPCDE = e.PYEMPCDE AND g2.PYSUBTYP = 1
)
AND e.PYGRDCDE != g.PYNEWGRD;
```
- **Total Rows Returned:** 1 row
- **Total Columns Returned:** 4 columns 
- **Sample Data Row:** `PYEMPCDE|PYEMPNAM|CURRENT_GRADE|LAST_CHANGE_GRADE||000461	AFIF ABDUL FATTAH|GR49|GR041`

Generated SQL: 
```SQL
SELECT 
    "e"."PYEMPCDE" AS "EMPLOYEE_CODE", 
    "e"."PYEMPNAM" AS "FULL_NAME", 
    "cur_grd"."PYCODDES" AS "CURRENT_GRADE", 
    "hist_grd"."PYCODDES" AS "MOST_RECENT_HR_CHANGE_GRADE" 
FROM 
    "ORBHRM"."PYEMPMAS" "e" 
JOIN 
    "ORBHRM"."PYCODMAS" "cur_grd" ON "cur_grd"."PYHDRCDE" = 'GR' 
    AND "cur_grd"."PYHDRCDE" || "cur_grd"."PYSOFCDE" = "e"."PYGRDCDE" 
JOIN 
    (SELECT "h1"."PYEMPCDE", "h1"."PYNEWGRD" FROM "ORBHRM"."PYGRWHDR" "h1" 
JOIN 
    (SELECT "PYEMPCDE", MAX("PYEFFDTE") AS "MAX_EFF_DATE" 
FROM 
    "ORBHRM"."PYGRWHDR" GROUP BY "PYEMPCDE") "hmax" ON "h1"."PYEMPCDE" = "hmax"."PYEMPCDE" 
    AND "h1"."PYEFFDTE" = "hmax"."MAX_EFF_DATE") "latest_hr" ON "latest_hr"."PYEMPCDE" = "e"."PYEMPCDE" 
JOIN 
    "ORBHRM"."PYCODMAS" "hist_grd" ON "hist_grd"."PYHDRCDE" = 'GR' 
    AND "hist_grd"."PYHDRCDE" || "hist_grd"."PYSOFCDE" = "latest_hr"."PYNEWGRD" 
WHERE 
    "e"."PYGRDCDE" <> "latest_hr"."PYNEWGRD" 
ORDER BY 
    "FULL_NAME"
```
- **Total Rows Returned:**  rows
- **Total Columns Returned:**  columns 
- **Sample Data Row:** ` `

CLI: 
```shell
INFO:     127.0.0.1:50629 - "GET /api/v1/notifications/unread-count HTTP/1.1" 200 OK
INFO:     127.0.0.1:65091 - "GET /api/v1/nl-query/ea1c2e5e-cfd2-4395-a7f3-da73d2150dbd/suggestions?schema_name=orbhrm&limit=4 HTTP/1.1" 200 OK
2026-10-12 17:34:32 INFO     [app.modules.nl_query.intent.classifier] Intent decision | route=sql_query relation=continuation source=lightweight escalations=- notes=- light=granite4.1:3b:valid:4797ms verifier=- prompt=intent-v4
2026-10-12 17:34:32 INFO     [app.modules.nl_query.agent.nodes.table_selector] Retrieval uses the topic question for a continuation turn.
2026-10-12 17:34:48 INFO     [app.modules.nl_query.context_builder] Table selection: 24 tables via fusion (document=30, heading=30, lexical=12) for: Which employees currently hold a different grade than what's recorded in their m
2026-10-12 17:34:49 INFO     [app.modules.nl_query.context_builder] Table selection: 24 tables via fusion (document=30, heading=30, lexical=12) for: What is the late-arrival cutoff time for the SC001 schedule as of March 2024?
Wh
2026-10-12 17:34:51 INFO     [app.modules.nl_query.schema_graph] AGE path query for PYLEVDTL <-> ABSENT_APPROVAL_APPLICATION hit the 20-row limit — re-resolving by hop bound so the shortest path cannot be truncated away.
2026-10-12 17:34:51 INFO     [app.modules.nl_query.schema_graph] AGE join paths deduplicated: 81 edge(s) -> 10 unique for tables ['PYGRWHDR', 'PYATNLOG', 'PYATNYER', 'PYEMPMAS', 'PYLEVAPR', 'PYLEVBAL', 'PYLATDTL', 'PYLEVDTL', 'ABSENT_APPROVAL_APPLICATION', 'PYHEDDIF', 'PYTEMLAT', 'PYSALHLD'].
2026-10-12 17:34:55 INFO     [app.modules.nl_query.table_reranker] Re-rank promoted ['PYATTSDL', 'PYGRWDTL', 'PYCODMAS'] into the context for: What is the late-arrival cutoff time for the SC001 schedule as of Marc
2026-10-12 17:34:55 INFO     [app.modules.code_domains.retrieval] Value grounding: 4 code domain(s) ['SC@0.356', 'LV@0.334', 'XX@0.319', 'ST@0.314'], 0 resolved term(s) [], appended tables ['PYCODMAS']
2026-10-12 17:34:57 INFO     [app.modules.nl_query.knowledge_base.known_mistakes] Surfaced 3 known mistake(s) and 3 confirmed finding(s) for tables ['PYGRWHDR', 'PYATNLOG', 'PYATNYER', 'PYEMPMAS', 'PYLEVAPR', 'PYLEVBAL', 'PYLATDTL', 'PYLEVDTL', 'ABSENT_APPROVAL_APPLICATION', 'PYTEMLAT', 'PYATTSDL', 'PYGRWDTL', 'PYCODMAS'].
2026-10-12 17:34:57 INFO     [app.modules.nl_query.agent.nodes.sql_generator] Generating SQL via openai/gpt-oss-120b (retry=0, temperature=0.0, client=ChatOpenAI): Which employees currently hold a different grade than what's recorded in their m
list_datasources called for tenant_id=InsightX
INFO:     127.0.0.1:50629 - "GET /api/v1/notifications/unread-count HTTP/1.1" 200 OK
INFO:     127.0.0.1:65091 - "GET /api/v1/nl-query/ea1c2e5e-cfd2-4395-a7f3-da73d2150dbd/suggestions?schema_name=orbhrm&limit=4 HTTP/1.1" 200 OK
2026-10-12 17:34:32 INFO     [app.modules.nl_query.intent.classifier] Intent decision | route=sql_query relation=continuation source=lightweight escalations=- notes=- light=granite4.1:3b:valid:4797ms verifier=- prompt=intent-v4
2026-10-12 17:34:32 INFO     [app.modules.nl_query.agent.nodes.table_selector] Retrieval uses the topic question for a continuation turn.
2026-10-12 17:34:48 INFO     [app.modules.nl_query.context_builder] Table selection: 24 tables via fusion (document=30, heading=30, lexical=12) for: Which employees currently hold a different grade than what's recorded in their m
2026-10-12 17:34:49 INFO     [app.modules.nl_query.context_builder] Table selection: 24 tables via fusion (document=30, heading=30, lexical=12) for: What is the late-arrival cutoff time for the SC001 schedule as of March 2024?
Wh
2026-10-12 17:34:51 INFO     [app.modules.nl_query.schema_graph] AGE path query for PYLEVDTL <-> ABSENT_APPROVAL_APPLICATION hit the 20-row limit — re-resolving by hop bound so the shortest path cannot be truncated away.
2026-10-12 17:34:51 INFO     [app.modules.nl_query.schema_graph] AGE join paths deduplicated: 81 edge(s) -> 10 unique for tables ['PYGRWHDR', 'PYATNLOG', 'PYATNYER', 'PYEMPMAS', 'PYLEVAPR', 'PYLEVBAL', 'PYLATDTL', 'PYLEVDTL', 'ABSENT_APPROVAL_APPLICATION', 'PYHEDDIF', 'PYTEMLAT', 'PYSALHLD'].
2026-10-12 17:34:55 INFO     [app.modules.nl_query.table_reranker] Re-rank promoted ['PYATTSDL', 'PYGRWDTL', 'PYCODMAS'] into the context for: What is the late-arrival cutoff time for the SC001 schedule as of Marc
2026-10-12 17:34:55 INFO     [app.modules.code_domains.retrieval] Value grounding: 4 code domain(s) ['SC@0.356', 'LV@0.334', 'XX@0.319', 'ST@0.314'], 0 resolved term(s) [], appended tables ['PYCODMAS']
2026-10-12 17:34:57 INFO     [app.modules.nl_query.knowledge_base.known_mistakes] Surfaced 3 known mistake(s) and 3 confirmed finding(s) for tables ['PYGRWHDR', 'PYATNLOG', 'PYATNYER', 'PYEMPMAS', 'PYLEVAPR', 'PYLEVBAL', 'PYLATDTL', 'PYLEVDTL', 'ABSENT_APPROVAL_APPLICATION', 'PYTEMLAT', 'PYATTSDL', 'PYGRWDTL', 'PYCODMAS'].
2026-10-12 17:34:57 INFO     [app.modules.nl_query.agent.nodes.sql_generator] Generating SQL via openai/gpt-oss-120b (retry=0, temperature=0.0, client=ChatOpenAI): Which employees currently hold a different grade than what's recorded in their m
list_datasources called for tenant_id=InsightX
INFO:     127.0.0.1:63042 - "GET /api/v1/model-config/available/cloud-embed HTTP/1.1" 200 OK
2026-10-12 17:39:00 INFO     [app.modules.nl_query.agent.nodes.sql_generator] SQL generated — 1058 chars in 595 chunks (prompt 94469 chars, finish='stop').
2026-10-12 17:39:00 INFO     [app.modules.nl_query.agent.nodes.syntax_validator] Syntax validation passed.
2026-10-12 17:40:33 INFO     [app.modules.nl_query.agent.nodes.semantic_critic] Semantic critic: pass.
2026-10-12 17:40:33 WARNING  [app.modules.nl_query.executor] Oracle SQL to execute:
SELECT "e"."PYEMPCDE" AS "EMPLOYEE_CODE", "e"."PYEMPNAM" AS "FULL_NAME", "cur_grd"."PYCODDES" AS "CURRENT_GRADE", "hist_grd"."PYCODDES" AS "MOST_RECENT_HR_CHANGE_GRADE" FROM "ORBHRM"."PYEMPMAS" "e" JOIN "ORBHRM"."PYCODMAS" "cur_grd" ON "cur_grd"."PYHDRCDE" = 'GR' AND "cur_grd"."PYHDRCDE" || "cur_grd"."PYSOFCDE" = "e"."PYGRDCDE" JOIN (SELECT "h"."PYEMPCDE", "h"."PYNEWGRD" FROM "ORBHRM"."PYGRWHDR" "h" WHERE "h"."PYCOMCDE" = "e"."PYCOMCDE" AND "h"."PYEMPCDE" = "e"."PYEMPCDE" AND "h"."PYEFFDTE" = (SELECT MAX("h2"."PYEFFDTE") FROM "ORBHRM"."PYGRWHDR" "h2" WHERE "h2"."PYCOMCDE" = "h"."PYCOMCDE" AND "h2"."PYEMPCDE" = "h"."PYEMPCDE")) "latest_hr" ON "latest_hr"."PYEMPCDE" = "e"."PYEMPCDE" JOIN "ORBHRM"."PYCODMAS" "hist_grd" ON "hist_grd"."PYHDRCDE" = 'GR' AND "hist_grd"."PYHDRCDE" || "hist_grd"."PYSOFCDE" = "latest_hr"."PYNEWGRD" JOIN "ORBHRM"."PYCODMAS" "st" ON "st"."PYHDRCDE" = 'ST' AND "st"."PYHDRCDE" || "st"."PYSOFCDE" = "e"."PYSTATUS" WHERE "e"."PYCOMCDE" = '200' AND "st"."PYDOPPRO" = 'Y' AND "e"."PYGRDCDE" <> "latest_hr"."PYNEWGRD" ORDER BY "FULL_NAME"
2026-10-12 17:40:33 INFO     [app.core.datasource_pool] Opened new oracle connection pool for datasource ea1c2e5e-cfd2-4395-a7f3-da73d2150dbd (min=1, max=10)
2026-10-12 17:40:34 ERROR    [app.modules.nl_query.agent.nodes.sql_executor] SQL execution failed: Oracle SQL execution error: ORA-00904: "e"."PYEMPCDE": invalid identifier
Help: https://docs.oracle.com/error-help/db/ora-00904/
SQL that failed:
SELECT "e"."PYEMPCDE" AS "EMPLOYEE_CODE", "e"."PYEMPNAM" AS "FULL_NAME", "cur_grd"."PYCODDES" AS "CURRENT_GRADE", "hist_grd"."PYCODDES" AS "MOST_RECENT_HR_CHANGE_GRADE" FROM "ORBHRM"."PYEMPMAS" "e" JOIN "ORBHRM"."PYCODMAS" "cur_grd" ON "cur_grd"."PYHDRCDE" = 'GR' AND "cur_grd"."PYHDRCDE" || "cur_grd"."PYSOFCDE" = "e"."PYGRDCDE" JOIN (SELECT "h"."PYEMPCDE", "h"."PYNEWGRD" FROM "ORBHRM"."PYGRWHDR" "h" WHERE "h"."PYCOMCDE" = "e"."PYCOMCDE" AND "h"."PYEMPCDE" = "e"."PYEMPCDE" AND "h"."PYEFFDTE" = (SELECT MAX("h2"."PYEFFDTE") FROM "ORBHRM"."PYGRWHDR" "h2" WHERE "h2"."PYCOMCDE" = "h"."PYCOMCDE" AND "h2"."PYEMPCDE" = "h"."PYEMPCDE")) "latest_hr" ON "latest_hr"."PYEMPCDE" = "e"."PYEMPCDE" JOIN "ORBHRM"."PYCODMAS" "hist_grd" ON "hist_grd"."PYHDRCDE" = 'GR' AND "hist_grd"."PYHDRCDE" || "hist_grd"."PYSOFCDE" = "latest_hr"."PYNEWGRD" JOIN "ORBHRM"."PYCODMAS" "st" ON "st"."PYHDRCDE" = 'ST' AND "st"."PYHDRCDE" || "st"."PYSOFCDE" = "e"."PYSTATUS" WHERE "e"."PYCOMCDE" = '200' AND "st"."PYDOPPRO" = 'Y' AND "e"."PYGRDCDE" <> "latest_hr"."PYNEWGRD" ORDER BY "FULL_NAME" | sql=SELECT
  e."PYEMPCDE" AS "EMPLOYEE_CODE",
  e."PYEMPNAM" AS "FULL_NAME",
  cur_grd."PYCODDES" AS "CURRENT_GRADE",
  hist_grd."PYCODDES" AS "MOST_RECENT_HR_CHANGE_GRADE"
FROM orbhrm."PYEMPMAS" e
JOIN o
2026-10-12 17:40:47 INFO     [app.modules.nl_query.knowledge_base.known_mistakes] Surfaced 3 known mistake(s) and 3 confirmed finding(s) for tables ['PYGRWHDR', 'PYATNLOG', 'PYATNYER', 'PYEMPMAS', 'PYLEVAPR', 'PYLEVBAL', 'PYLATDTL', 'PYLEVDTL', 'ABSENT_APPROVAL_APPLICATION', 'PYTEMLAT', 'PYATTSDL', 'PYGRWDTL', 'PYCODMAS'].
2026-10-12 17:40:47 INFO     [app.modules.nl_query.agent.nodes.sql_generator] SQL exec-retry 1/2 for: Which employees currently hold a different grade than what's recorded in their m | db error: Execution error: Oracle SQL execution error: ORA-00904: "e"."PYEMPCDE": invalid identifier
Help: https://docs.oracle.com
2026-10-12 17:40:47 INFO     [app.modules.nl_query.agent.nodes.sql_generator] Generating SQL via openai/gpt-oss-120b (retry=0, temperature=0.0, client=ChatOpenAI): Which employees currently hold a different grade than what's recorded in their m
2026-10-12 17:41:14 INFO     [app.modules.nl_query.agent.nodes.sql_generator] SQL generated — 1020 chars in 679 chunks (prompt 147644 chars, finish='stop').
2026-10-12 17:41:14 INFO     [app.modules.nl_query.agent.nodes.syntax_validator] Syntax validation passed.
2026-10-12 17:43:25 INFO     [app.modules.nl_query.agent.nodes.semantic_critic] Semantic critic: FAIL (attempt 1/1) — Unrequested filter: e.PYCOMCDE = '200' in main query; Unrequested filter: e.PYCOMCDE = '200' in subquery; Unrequested filter: st.PYDOPPRO = 'Y'; Unrequested join: orbhrm.PYCODMAS st (status lookup)
2026-10-12 17:43:27 INFO     [app.modules.nl_query.knowledge_base.known_mistakes] Surfaced 3 known mistake(s) and 3 confirmed finding(s) for tables ['PYGRWHDR', 'PYATNLOG', 'PYATNYER', 'PYEMPMAS', 'PYLEVAPR', 'PYLEVBAL', 'PYLATDTL', 'PYLEVDTL', 'ABSENT_APPROVAL_APPLICATION', 'PYTEMLAT', 'PYATTSDL', 'PYGRWDTL', 'PYCODMAS'].
2026-10-12 17:43:27 INFO     [app.modules.nl_query.agent.nodes.sql_generator] SQL exec-retry 1/2 for: Which employees currently hold a different grade than what's recorded in their m | db error: Execution error: Oracle SQL execution error: ORA-00904: "e"."PYEMPCDE": invalid identifier
Help: https://docs.oracle.com
2026-10-12 17:43:27 INFO     [app.modules.nl_query.agent.nodes.sql_generator] Regenerating SQL with semantic-critic feedback.
2026-10-12 17:43:27 INFO     [app.modules.nl_query.agent.nodes.sql_generator] Generating SQL via openai/gpt-oss-120b (retry=0, temperature=0.0, client=ChatOpenAI): Which employees currently hold a different grade than what's recorded in their m
2026-10-12 17:43:35 INFO     [app.modules.nl_query.agent.nodes.sql_generator] SQL generated — 927 chars in 675 chunks (prompt 148111 chars, finish='stop').
2026-10-12 17:43:35 INFO     [app.modules.nl_query.agent.nodes.syntax_validator] Syntax validation passed.
2026-10-12 17:45:34 INFO     [app.modules.nl_query.agent.nodes.semantic_critic] Semantic critic: pass.
2026-10-12 17:45:34 INFO     [app.modules.nl_query.agent.nodes.semantic_critic] Semantic critic re-check: revision CONFIRMED fixed (4 finding(s)).
2026-10-12 17:45:34 INFO     [app.modules.nl_query.knowledge_base.known_mistakes] Recorded 4 confirmed critic finding(s) for ea1c2e5e-cfd2-4395-a7f3-da73d2150dbd/orbhrm.
2026-10-12 17:45:34 WARNING  [app.modules.nl_query.executor] Oracle SQL to execute:
SELECT "e"."PYEMPCDE" AS "EMPLOYEE_CODE", "e"."PYEMPNAM" AS "FULL_NAME", "cur_grd"."PYCODDES" AS "CURRENT_GRADE", "hist_grd"."PYCODDES" AS "MOST_RECENT_HR_CHANGE_GRADE" FROM "ORBHRM"."PYEMPMAS" "e" JOIN "ORBHRM"."PYCODMAS" "cur_grd" ON "cur_grd"."PYHDRCDE" = 'GR' AND "cur_grd"."PYHDRCDE" || "cur_grd"."PYSOFCDE" = "e"."PYGRDCDE" JOIN (SELECT "h1"."PYEMPCDE", "h1"."PYNEWGRD" FROM "ORBHRM"."PYGRWHDR" "h1" JOIN (SELECT "PYEMPCDE", MAX("PYEFFDTE") AS "MAX_EFF_DATE" FROM "ORBHRM"."PYGRWHDR" GROUP BY "PYEMPCDE") "hmax" ON "h1"."PYEMPCDE" = "hmax"."PYEMPCDE" AND "h1"."PYEFFDTE" = "hmax"."MAX_EFF_DATE") "latest_hr" ON "latest_hr"."PYEMPCDE" = "e"."PYEMPCDE" JOIN "ORBHRM"."PYCODMAS" "hist_grd" ON "hist_grd"."PYHDRCDE" = 'GR' AND "hist_grd"."PYHDRCDE" || "hist_grd"."PYSOFCDE" = "latest_hr"."PYNEWGRD" WHERE "e"."PYGRDCDE" <> "latest_hr"."PYNEWGRD" ORDER BY "FULL_NAME"
2026-10-12 17:45:34 INFO     [app.modules.nl_query.executor] Oracle query done in 330ms — 3 rows.
```

#### **28. "For each leave-approval policy document, does the required number of approval stages match how many stages are actually defined for it?"** - CHECK SUPPLIED QUERY
*Note: the source run recorded this question field as a copy-paste duplicate of Q31's question. The SQL, row counts and CLI below are real and were actually executed — only the question text was wrong, so it is reconstructed here from what the SQL computes: `PYLEVSTP.PYNOOFAP` (the stage count a policy document requires) against the number of `PYLEVSTD` rows actually defined for it.*
```sql
SELECT p.PYDOCNUM, p.PYLEVCAT, p.PYNOOFAP AS required_stages,
       COUNT(d.PYSRLNUM) AS actual_stages_defined
FROM PYLEVSTP p
LEFT JOIN PYLEVSTD d ON d.PYCOMCDE = p.PYCOMCDE AND d.PYDOCNUM = p.PYDOCNUM
GROUP BY p.PYDOCNUM, p.PYLEVCAT, p.PYNOOFAP
HAVING p.PYNOOFAP != COUNT(d.PYSRLNUM);
```
- **Total Rows Returned:** 1 row
- **Total Columns Returned:** 4 columns 
- **Sample Data Row:** `PYDOCNUM|PYLEVCAT|REQUIRED_STAGES|	ACTUAL_STAGES_DEFINED||00030|SL001|2|3`

Generated SQL: 
```SQL
SELECT
  st."PYDOCNUM" AS "POLICY_DOCUMENT_NUMBER",
  st."PYNOOFAP" AS "REQUIRED_APPROVAL_STAGES",
  st."PYNOOFAP" AS "DEFINED_APPROVAL_STAGES",
  CASE
    WHEN st."PYNOOFAP" = st."PYNOOFAP" THEN 'MATCH'
    ELSE 'MISMATCH'
  END AS "STAGE_MATCH_STATUS"
FROM orbhrm."PYLEVSTP" st
ORDER BY
  st."PYDOCNUM" ASC;
```
- **Total Rows Returned:**  rows
- **Total Columns Returned:**  columns 
- **Sample Data Row:** ` `

CLI: 
```shell
INFO:     127.0.0.1:56673 - "GET /api/v1/insights/?limit=10&offset=0 HTTP/1.1" 200 OK
2026-10-09 20:02:21 INFO     [app.modules.nl_query.intent.classifier] Intent decision | route=sql_query relation=refinement source=lightweight escalations=- notes=relation_forced_refinement_answering_clarification light=granite4.1:3b:valid:4541ms verifier=- prompt=intent-v4
2026-10-09 20:02:21 INFO     [app.modules.nl_query.agent.nodes.table_selector] Retrieval uses the topic question for a refinement turn.
2026-10-09 20:02:35 INFO     [app.modules.nl_query.context_builder] Table selection: 24 tables via fusion (document=30, heading=30, lexical=12) for: For each leave-approval policy document, does the required number of approval st
2026-10-09 20:02:38 INFO     [app.modules.nl_query.context_builder] Table selection: 24 tables via fusion (document=30, heading=30, lexical=12) for: Show the full promotion/increment history for employee 000010, with readable des
2026-10-09 20:02:39 INFO     [app.modules.nl_query.schema_graph] AGE path query for PYLEVDTL <-> ABSENT_APPROVAL_APPLICATION hit the 20-row limit — re-resolving by hop bound so the shortest path cannot be truncated away.
2026-10-09 20:02:40 INFO     [app.modules.nl_query.schema_graph] AGE join paths deduplicated: 63 edge(s) -> 12 unique for tables ['PYLEVDTL', 'PYLEVAPR', 'ABSENT_APPROVAL_APPLICATION', 'PYLEVSTP', 'PYLEVSTD', 'PYLEVMST', 'PYLEVBAL', 'PYLFAMPR', 'PYLEVPRO', 'PYEMPMAS', 'PYGRWHDR', 'PYLFADTL'].
2026-10-09 20:02:45 INFO     [app.modules.nl_query.table_reranker] Re-rank promoted ['PYGRWDTL', 'PYCODMAS'] into the context for: Show the full promotion/increment history for employee 000010, with re
2026-10-09 20:02:45 INFO     [app.modules.code_domains.retrieval] Value grounding: 5 code domain(s) ['XX@0.397', 'PR@0.389', 'ST@0.387', 'AP@0.384', 'LV@0.373'], 0 resolved term(s) [], appended tables []
2026-10-09 20:02:47 INFO     [app.modules.nl_query.knowledge_base.known_mistakes] Surfaced 3 known mistake(s) and 3 confirmed finding(s) for tables ['PYLEVDTL', 'PYLEVAPR', 'ABSENT_APPROVAL_APPLICATION', 'PYLEVMST', 'PYLEVBAL', 'PYLEVPRO', 'PYEMPMAS', 'PYGRWHDR', 'PYLFADTL', 'PYGRWDTL', 'PYCODMAS', 'PYLEVSTP'].
2026-10-09 20:02:48 INFO     [app.modules.nl_query.agent.nodes.sql_generator] Generating SQL via openai/gpt-oss-120b (retry=0, temperature=0.0, client=ChatOpenAI): For each leave-approval policy document, does the required number of approval st
2026-10-09 20:02:50 INFO     [app.modules.nl_query.agent.nodes.sql_generator] SQL generated — 309 chars in 8 chunks (prompt 83275 chars, finish='stop').
2026-10-09 20:02:50 INFO     [app.modules.nl_query.agent.nodes.syntax_validator] Syntax validation passed.
2026-10-09 20:02:51 WARNING  [app.modules.nl_query.executor] Oracle SQL to execute:
SELECT "st"."PYDOCNUM" AS "POLICY_DOCUMENT_NUMBER", "st"."PYNOOFAP" AS "REQUIRED_APPROVAL_STAGES", "st"."PYNOOFAP" AS "DEFINED_APPROVAL_STAGES", CASE WHEN "st"."PYNOOFAP" = "st"."PYNOOFAP" THEN 'MATCH' ELSE 'MISMATCH' END AS "STAGE_MATCH_STATUS" FROM "ORBHRM"."PYLEVSTP" "st" ORDER BY "st"."PYDOCNUM" ASC
2026-10-09 20:02:51 INFO     [app.modules.nl_query.executor] Oracle query done in 203ms — 49 rows.
```

#### **29. "What is the average number of late arrivals in 2023, broken down by employee home district?"** - FAIL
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
- **Total Rows Returned:** 36 rows
- **Total Columns Returned:** 2 columns 
- **Sample Data Row:** `|HOME_DISTRICT|AVG_LATE_ARRIVALS||NILPHAMARI|86|`

Generated SQL: 
```SQL
SELECT
  e."PYCNTCDE" AS "HOME_DISTRICT_CODE",
  AVG(a."PYLATEFL") AS "AVG_LATE_ARRIVALS"
FROM orbhrm."PYATNYER" a
JOIN orbhrm."PYEMPMAS" e
  ON e."PYCOMCDE" = a."PYCOMCDE"
 AND e."PYEMPCDE" = a."PYEMPCDE"
WHERE EXTRACT(YEAR FROM a."PYATNDTE") = 2023
GROUP BY e."PYCNTCDE"
ORDER BY e."PYCNTCDE" ASC
```
- **Total Rows Returned:**  rows
- **Total Columns Returned:**  columns 
- **Sample Data Row:** ` `

CLI: 
```shell
INFO:     127.0.0.1:59076 - "GET /api/v1/insights/?limit=10&offset=0 HTTP/1.1" 200 OK
2026-10-09 20:05:42 INFO     [app.modules.nl_query.intent.classifier] Intent decision | route=sql_query relation=continuation source=lightweight escalations=- notes=- light=granite4.1:3b:valid:5882ms verifier=- prompt=intent-v4
2026-10-09 20:05:42 INFO     [app.modules.nl_query.agent.nodes.table_selector] Retrieval uses the topic question for a continuation turn.
2026-10-09 20:05:44 INFO     [app.modules.nl_query.context_builder] Table selection: 24 tables via fusion (document=30, heading=30, lexical=12) for: What is the average number of late arrivals in 2023, broken down by employee hom
2026-10-09 20:05:45 INFO     [app.modules.nl_query.context_builder] Table selection: 24 tables via fusion (document=30, heading=30, lexical=12) for: Show the full promotion/increment history for employee 000010, with readable des
2026-10-09 20:05:47 INFO     [app.modules.nl_query.schema_graph] AGE path query for ABSENT_APPROVAL_APPLICATION <-> PYCODMAS hit the 20-row limit — re-resolving by hop bound so the shortest path cannot be truncated away.
2026-10-09 20:05:47 INFO     [app.modules.nl_query.schema_graph] AGE join paths deduplicated: 120 edge(s) -> 13 unique for tables ['PYATNLOG', 'PYATNYER', 'PYLATDTL', 'PYTEMLAT', 'PYEMPMAS', 'PYGRWHDR', 'PYLEVBAL', 'ABSENT_APPROVAL_APPLICATION', 'PYDLYATN', 'PYCODMAS', 'PYLEVPRO', 'PYGRWDTL'].
2026-10-09 20:05:59 INFO     [app.modules.code_domains.retrieval] Value grounding: 5 code domain(s) ['XX@0.401', 'AP@0.399', 'PR@0.387', 'ER@0.376', 'LV@0.374'], 0 resolved term(s) [], appended tables []
2026-10-09 20:06:00 INFO     [app.modules.nl_query.knowledge_base.known_mistakes] Surfaced 3 known mistake(s) and 3 confirmed finding(s) for tables ['PYATNLOG', 'PYATNYER', 'PYLATDTL', 'PYTEMLAT', 'PYEMPMAS', 'PYGRWHDR', 'PYLEVBAL', 'ABSENT_APPROVAL_APPLICATION', 'PYDLYATN', 'PYCODMAS', 'PYLEVPRO', 'PYGRWDTL'].
2026-10-09 20:06:00 INFO     [app.modules.nl_query.agent.nodes.sql_generator] Generating SQL via openai/gpt-oss-120b (retry=0, temperature=0.0, client=ChatOpenAI): What is the average number of late arrivals in 2023, broken down by employee hom
2026-10-09 20:06:11 INFO     [app.modules.nl_query.agent.nodes.sql_generator] SQL generated — 468 chars in 299 chunks (prompt 85210 chars, finish='stop').
2026-10-09 20:06:11 INFO     [app.modules.nl_query.agent.nodes.syntax_validator] Syntax validation passed.
2026-10-09 20:07:51 INFO     [app.modules.nl_query.agent.nodes.semantic_critic] Semantic critic: pass.
2026-10-09 20:07:51 WARNING  [app.modules.nl_query.executor] Oracle SQL to execute:
SELECT "e"."PYCNTCDE" AS "HOME_DISTRICT_CODE", AVG("emp_late"."LATE_ARRIVALS") AS "AVG_LATE_ARRIVALS_PER_EMPLOYEE_2023" FROM (SELECT "PYEMPCDE", SUM("PYLATEFL") AS "LATE_ARRIVALS" FROM "ORBHRM"."PYATNYER" WHERE EXTRACT(YEAR FROM "PYATNDTE") = 2023 GROUP BY "PYEMPCDE") "emp_late" JOIN "ORBHRM"."PYEMPMAS" "e" ON "e"."PYCOMCDE" = "emp_late"."PYEMPCDE" AND "e"."PYEMPCDE" = "emp_late"."PYEMPCDE" GROUP BY "e"."PYCNTCDE" ORDER BY "HOME_DISTRICT_CODE" ASC
2026-10-09 20:07:52 INFO     [app.modules.nl_query.executor] Oracle query done in 365ms — 0 rows.
2026-10-09 20:07:52 INFO     [app.modules.nl_query.agent.nodes.sql_executor] Joined query returned 0 rows — retrying once with a join hint (attempt 1/1).
2026-10-09 20:07:53 INFO     [app.modules.nl_query.knowledge_base.known_mistakes] Surfaced 3 known mistake(s) and 3 confirmed finding(s) for tables ['PYATNLOG', 'PYATNYER', 'PYLATDTL', 'PYTEMLAT', 'PYEMPMAS', 'PYGRWHDR', 'PYLEVBAL', 'ABSENT_APPROVAL_APPLICATION', 'PYDLYATN', 'PYCODMAS', 'PYLEVPRO', 'PYGRWDTL'].
2026-10-09 20:07:54 INFO     [app.modules.nl_query.agent.nodes.sql_generator] Regenerating after an empty joined result for: What is the average number of late arrivals in 2023, broken down by employee hom
2026-10-09 20:07:54 INFO     [app.modules.nl_query.agent.nodes.sql_generator] Generating SQL via openai/gpt-oss-120b (retry=0, temperature=0.0, client=ChatOpenAI): What is the average number of late arrivals in 2023, broken down by employee hom
INFO:     127.0.0.1:51730 - "GET /api/v1/notifications/unread-count HTTP/1.1" 200 OK
2026-10-09 20:08:30 INFO     [app.modules.nl_query.agent.nodes.sql_generator] SQL generated — 414 chars in 719 chunks (prompt 134521 chars, finish='stop').
2026-10-09 20:08:30 INFO     [app.modules.nl_query.agent.nodes.syntax_validator] Syntax validation passed.
INFO:     127.0.0.1:61594 - "GET /api/v1/notifications/unread-count HTTP/1.1" 200 OK
2026-10-09 20:09:34 INFO     [app.modules.nl_query.agent.nodes.semantic_critic] Semantic critic: FAIL (attempt 1/1) — unrequested filter on company code '200'
2026-10-09 20:09:36 INFO     [app.modules.nl_query.knowledge_base.known_mistakes] Surfaced 3 known mistake(s) and 3 confirmed finding(s) for tables ['PYATNLOG', 'PYATNYER', 'PYLATDTL', 'PYTEMLAT', 'PYEMPMAS', 'PYGRWHDR', 'PYLEVBAL', 'ABSENT_APPROVAL_APPLICATION', 'PYDLYATN', 'PYCODMAS', 'PYLEVPRO', 'PYGRWDTL'].
2026-10-09 20:09:36 INFO     [app.modules.nl_query.agent.nodes.sql_generator] Regenerating after an empty joined result for: What is the average number of late arrivals in 2023, broken down by employee hom
2026-10-09 20:09:36 INFO     [app.modules.nl_query.agent.nodes.sql_generator] Regenerating SQL with semantic-critic feedback.
2026-10-09 20:09:36 INFO     [app.modules.nl_query.agent.nodes.sql_generator] Generating SQL via openai/gpt-oss-120b (retry=0, temperature=0.0, client=ChatOpenAI): What is the average number of late arrivals in 2023, broken down by employee hom
2026-10-09 20:09:53 INFO     [app.modules.nl_query.agent.nodes.sql_generator] SQL generated — 298 chars in 415 chunks (prompt 134813 chars, finish='stop').
2026-10-09 20:09:53 INFO     [app.modules.nl_query.agent.nodes.syntax_validator] Syntax validation passed.
2026-10-09 20:10:51 INFO     [app.modules.nl_query.agent.nodes.semantic_critic] Semantic critic: pass.
2026-10-09 20:10:51 INFO     [app.modules.nl_query.agent.nodes.semantic_critic] Semantic critic re-check: revision CONFIRMED fixed (1 finding(s)).
2026-10-09 20:10:51 INFO     [app.modules.nl_query.knowledge_base.known_mistakes] Recorded 1 confirmed critic finding(s) for ea1c2e5e-cfd2-4395-a7f3-da73d2150dbd/orbhrm.
2026-10-09 20:10:51 WARNING  [app.modules.nl_query.executor] Oracle SQL to execute:
SELECT "e"."PYCNTCDE" AS "HOME_DISTRICT_CODE", AVG("a"."PYLATEFL") AS "AVG_LATE_ARRIVALS" FROM "ORBHRM"."PYATNYER" "a" JOIN "ORBHRM"."PYEMPMAS" "e" ON "e"."PYCOMCDE" = "a"."PYCOMCDE" AND "e"."PYEMPCDE" = "a"."PYEMPCDE" WHERE EXTRACT(YEAR FROM "a"."PYATNDTE") = 2023 GROUP BY "e"."PYCNTCDE" ORDER BY "e"."PYCNTCDE" ASC
2026-10-09 20:10:51 INFO     [app.modules.nl_query.executor] Oracle query done in 316ms — 34 rows.
```

#### **30. "Which employees had more than 30 total days of approved out-of-station duty in 2023, and what's their designation?"** - PASS
```sql
SELECT e.PYEMPCDE, e.PYEMPNAM, d.PYCODDES AS designation, duty_days.total_days
FROM (
  SELECT PYEMPCDE, SUM(PYDATETO - PYDATFRM + 1) AS total_days
  FROM PYACSENY
  WHERE PYSTATUS = 'APR' AND EXTRACT(YEAR FROM PYDATFRM) = 2023
  GROUP BY PYEMPCDE
  HAVING SUM(PYDATETO - PYDATFRM + 1) > 30
) duty_days
JOIN PYEMPMAS e ON e.PYCOMCDE = '200' AND e.PYEMPCDE = duty_days.PYEMPCDE
LEFT JOIN PYCODMAS d ON d.PYHDRCDE || d.PYSOFCDE = e.PYDESCDE AND d.PYCOMCDE = '999';
```
- **Total Rows Returned:** 39 rows
- **Total Columns Returned:** 4 columns 
- **Sample Data Row:** `|PYEMPCDE|PYEMPNAM|DESIGNATION|TOTAL_DAYS||000183|Anwar Parvez|Executive|59|`

Generated SQL: 
```SQL
SELECT
  e."PYEMPCDE" AS "EMPLOYEE_CODE",
  d."PYCODDES" AS "DESIGNATION",
  SUM(
    CASE
      WHEN LEAST(a."PYDATETO", DATE '2023-12-31') >= GREATEST(a."PYDATFRM", DATE '2023-01-01')
      THEN (LEAST(a."PYDATETO", DATE '2023-12-31') - GREATEST(a."PYDATFRM", DATE '2023-01-01') + 1)
      ELSE 0
    END
  ) AS "TOTAL_APPROVED_DAYS_2023"
FROM orbhrm."PYACSENY" a
JOIN orbhrm."PYEMPMAS" e
  ON e."PYEMPCDE" = a."PYEMPCDE"
JOIN orbhrm."PYCODMAS" d
  ON d."PYHDRCDE" = 'DG'
  AND d."PYHDRCDE" || d."PYSOFCDE" = e."PYDESCDE"
WHERE
  UPPER(a."PYSTATUS") = UPPER('APR')
  AND a."PYDATFRM" IS NOT NULL
  AND a."PYDATETO" IS NOT NULL
GROUP BY
  e."PYEMPCDE",
  d."PYCODDES"
HAVING
  SUM(
    CASE
      WHEN LEAST(a."PYDATETO", DATE '2023-12-31') >= GREATEST(a."PYDATFRM", DATE '2023-01-01')
      THEN (LEAST(a."PYDATETO", DATE '2023-12-31') - GREATEST(a."PYDATFRM", DATE '2023-01-01') + 1)
      ELSE 0
    END
  ) > 30
ORDER BY
  "TOTAL_APPROVED_DAYS_2023" DESC
```
- **Total Rows Returned:**  rows
- **Total Columns Returned:**  columns 
- **Sample Data Row:** ` `

CLI: 
```shell
INFO:     127.0.0.1:59717 - "GET /api/v1/notifications/unread-count HTTP/1.1" 200 OK
2026-10-09 20:14:28 INFO     [app.modules.nl_query.intent.classifier] Intent decision | route=sql_query relation=continuation source=lightweight escalations=- notes=- light=granite4.1:3b:valid:5874ms verifier=- prompt=intent-v4
2026-10-09 20:14:28 INFO     [app.modules.nl_query.agent.nodes.table_selector] Retrieval uses the topic question for a continuation turn.
2026-10-09 20:14:30 INFO     [app.modules.nl_query.context_builder] Table selection: 24 tables via fusion (document=30, heading=30, lexical=12) for: Which employees had more than 30 total days of approved out-of-station duty in 2
2026-10-09 20:14:32 INFO     [app.modules.nl_query.context_builder] Table selection: 24 tables via fusion (document=30, heading=30, lexical=12) for: Which employees currently hold a different grade than what's recorded in their m
2026-10-09 20:14:33 INFO     [app.modules.nl_query.schema_graph] AGE path query for ABSENT_APPROVAL_APPLICATION <-> PYLEVDTL hit the 20-row limit — re-resolving by hop bound so the shortest path cannot be truncated away.
2026-10-09 20:14:34 INFO     [app.modules.nl_query.schema_graph] AGE join paths deduplicated: 98 edge(s) -> 13 unique for tables ['PYACSENY', 'ABSENT_APPROVAL_APPLICATION', 'PYEMPMAS', 'PYATNYER', 'PYLATDTL', 'PYATNLOG', 'PYLEVDTL', 'PYLEVMST', 'PYTEMLAT', 'PYLEVBAL', 'PYHEDDIF', 'PYLEVAPR'].
2026-10-09 20:14:46 INFO     [app.modules.nl_query.table_reranker] Re-rank promoted ['PYGRWHDR', 'PYCODMAS'] into the context for: Which employees currently hold a different grade than what's recorded 
2026-10-09 20:14:46 INFO     [app.modules.code_domains.retrieval] Value grounding: 4 code domain(s) ['ST@0.357', 'OT@0.322', 'LV@0.315', 'XX@0.312'], 0 resolved term(s) [], appended tables ['PYCODMAS']
2026-10-09 20:14:48 INFO     [app.modules.nl_query.knowledge_base.known_mistakes] Surfaced 3 known mistake(s) and 3 confirmed finding(s) for tables ['PYACSENY', 'ABSENT_APPROVAL_APPLICATION', 'PYEMPMAS', 'PYATNYER', 'PYLATDTL', 'PYATNLOG', 'PYLEVDTL', 'PYLEVMST', 'PYTEMLAT', 'PYLEVBAL', 'PYLEVAPR', 'PYGRWHDR', 'PYCODMAS'].
2026-10-09 20:14:48 INFO     [app.modules.nl_query.agent.nodes.sql_generator] Generating SQL via openai/gpt-oss-120b (retry=0, temperature=0.0, client=ChatOpenAI): Which employees had more than 30 total days of approved out-of-station duty in 2
2026-10-09 20:15:10 INFO     [app.modules.nl_query.agent.nodes.sql_generator] SQL generated — 659 chars in 783 chunks (prompt 94241 chars, finish='stop').
2026-10-09 20:15:10 INFO     [app.modules.nl_query.agent.nodes.syntax_validator] Syntax validation passed.
2026-10-09 20:15:14 INFO     [app.core.security] Fetched 2 JWKS signing key(s) from Keycloak (kids=['JwFN7oDEhhVuzEa8_ySXGLhTuxEGPoX8xre0C8B2eQI', 'cN-URMwg2qjY8i5ewhaDUBv-jh-MqVRhzAOBYltszOA']).
INFO:     127.0.0.1:64648 - "GET /api/v1/notifications/unread-count HTTP/1.1" 200 OK
INFO:     127.0.0.1:63648 - "GET /api/v1/notifications/unread-count HTTP/1.1" 200 OK
2026-10-09 20:16:14 INFO     [app.modules.nl_query.agent.nodes.semantic_critic] Semantic critic: FAIL (attempt 1/1) — Grain defect: GROUP BY includes employee name (e."PYEMPNAM") in addition to employee code and designation, causing finer grouping than requested.; Missing filter: WHERE clause only restricts PYDATFRM 
2026-10-09 20:16:15 INFO     [app.modules.nl_query.knowledge_base.known_mistakes] Surfaced 3 known mistake(s) and 3 confirmed finding(s) for tables ['PYACSENY', 'ABSENT_APPROVAL_APPLICATION', 'PYEMPMAS', 'PYATNYER', 'PYLATDTL', 'PYATNLOG', 'PYLEVDTL', 'PYLEVMST', 'PYTEMLAT', 'PYLEVBAL', 'PYLEVAPR', 'PYGRWHDR', 'PYCODMAS'].
2026-10-09 20:16:15 INFO     [app.modules.nl_query.agent.nodes.sql_generator] Regenerating SQL with semantic-critic feedback.
2026-10-09 20:16:16 INFO     [app.modules.nl_query.agent.nodes.sql_generator] Generating SQL via openai/gpt-oss-120b (retry=0, temperature=0.0, client=ChatOpenAI): Which employees had more than 30 total days of approved out-of-station duty in 2
2026-10-09 20:16:20 INFO     [app.modules.nl_query.agent.nodes.sql_generator] SQL generated — 959 chars in 731 chunks (prompt 145668 chars, finish='stop').
2026-10-09 20:16:20 INFO     [app.modules.nl_query.agent.nodes.syntax_validator] Syntax validation passed.
INFO:     127.0.0.1:64937 - "GET /api/v1/notifications/unread-count HTTP/1.1" 200 OK
2026-10-09 20:17:01 INFO     [app.modules.nl_query.agent.nodes.semantic_critic] Semantic critic: pass.
2026-10-09 20:17:01 INFO     [app.modules.nl_query.agent.nodes.semantic_critic] Semantic critic re-check: revision CONFIRMED fixed (3 finding(s)).
2026-10-09 20:17:04 INFO     [app.modules.nl_query.knowledge_base.known_mistakes] Recorded 3 confirmed critic finding(s) for ea1c2e5e-cfd2-4395-a7f3-da73d2150dbd/orbhrm.
2026-10-09 20:17:05 WARNING  [app.modules.nl_query.executor] Oracle SQL to execute:
SELECT "e"."PYEMPCDE" AS "EMPLOYEE_CODE", "d"."PYCODDES" AS "DESIGNATION", SUM(CASE WHEN LEAST("a"."PYDATETO", TO_DATE('2023-12-31', 'YYYY-MM-DD')) >= GREATEST("a"."PYDATFRM", TO_DATE('2023-01-01', 'YYYY-MM-DD')) THEN (LEAST("a"."PYDATETO", TO_DATE('2023-12-31', 'YYYY-MM-DD')) - GREATEST("a"."PYDATFRM", TO_DATE('2023-01-01', 'YYYY-MM-DD')) + 1) ELSE 0 END) AS "TOTAL_APPROVED_DAYS_2023" FROM "ORBHRM"."PYACSENY" "a" JOIN "ORBHRM"."PYEMPMAS" "e" ON "e"."PYEMPCDE" = "a"."PYEMPCDE" JOIN "ORBHRM"."PYCODMAS" "d" ON "d"."PYHDRCDE" = 'DG' AND "d"."PYHDRCDE" || "d"."PYSOFCDE" = "e"."PYDESCDE" WHERE UPPER("a"."PYSTATUS") = UPPER('APR') AND NOT "a"."PYDATFRM" IS NULL AND NOT "a"."PYDATETO" IS NULL GROUP BY "e"."PYEMPCDE", "d"."PYCODDES" HAVING SUM(CASE WHEN LEAST("a"."PYDATETO", TO_DATE('2023-12-31', 'YYYY-MM-DD')) >= GREATEST("a"."PYDATFRM", TO_DATE('2023-01-01', 'YYYY-MM-DD')) THEN (LEAST("a"."PYDATETO", TO_DATE('2023-12-31', 'YYYY-MM-DD')) - GREATEST("a"."PYDATFRM", TO_DATE('2023-01-01', 'YYYY-MM-DD')) + 1) ELSE 0 END) > 30 ORDER BY "TOTAL_APPROVED_DAYS_2023" DESC
2026-10-09 20:17:11 INFO     [app.modules.nl_query.executor] Oracle query done in 6272ms — 39 rows.
```

#### **31. "Compare full-day out-of-station duty applications against partial-day absence approvals per employee for 2022 — which employees used both?"** - PASS
```sql
SELECT COALESCE(o.PYEMPCDE, a.EMPLOYEE_CODE) AS employee_code,
       COALESCE(o.outstation_days, 0) AS outstation_duty_count,
       COALESCE(a.absence_count, 0) AS partial_absence_count
FROM (
  SELECT PYEMPCDE, COUNT(*) AS outstation_days
  FROM PYACSENY
  WHERE PYSTATUS = 'APR' AND EXTRACT(YEAR FROM PYDATFRM) = 2022
  GROUP BY PYEMPCDE
) o
FULL OUTER JOIN (
  SELECT EMPLOYEE_CODE, COUNT(*) AS absence_count
  FROM ABSENT_APPROVAL_APPLICATION
  WHERE APPLY_STATUS = 'APR' AND EXTRACT(YEAR FROM APPLY_DATE) = 2022
  GROUP BY EMPLOYEE_CODE
) a ON a.EMPLOYEE_CODE = o.PYEMPCDE
WHERE o.PYEMPCDE IS NOT NULL AND a.EMPLOYEE_CODE IS NOT NULL;
```
- **Total Rows Returned:** 151 rows
- **Total Columns Returned:** 3 columns 
- **Sample Data Row:** `|EMPLOYEE_CODE|OUTSTATION_DUTY_COUNT|PARTIAL_ABSENCE_COUNT||000199|32|20|`

Generated SQL: 
```SQL
SELECT
  e."PYEMPCDE" AS "EMPLOYEE_CODE",
  e."PYEMPNAM" AS "EMPLOYEE_NAME"
FROM orbhrm."PYEMPMAS" e
WHERE EXISTS (
  SELECT 1
  FROM orbhrm."PYACSENY" a
  WHERE a."PYEMPCDE" = e."PYEMPCDE"
    AND a."PYDATFRM" BETWEEN DATE '2022-01-01' AND DATE '2022-12-31'
)
AND EXISTS (
  SELECT 1
  FROM orbhrm."ABSENT_APPROVAL_APPLICATION" aa
  WHERE aa."EMPLOYEE_CODE" = e."PYEMPCDE"
    AND aa."APPLY_DATE" BETWEEN DATE '2022-01-01' AND DATE '2022-12-31'
)
ORDER BY e."PYEMPCDE" ASC
```
- **Total Rows Returned:**  rows
- **Total Columns Returned:**  columns 
- **Sample Data Row:** ` `

CLI: 
```shell
INFO:     127.0.0.1:52247 - "GET /api/v1/notifications/unread-count HTTP/1.1" 200 OK
2026-10-09 20:20:55 INFO     [app.modules.nl_query.intent.classifier] Intent decision | route=sql_query relation=refinement source=lightweight escalations=- notes=- light=granite4.1:3b:valid:5437ms verifier=- prompt=intent-v4
2026-10-09 20:20:55 INFO     [app.modules.nl_query.agent.nodes.table_selector] Retrieval uses the topic question for a refinement turn.
2026-10-09 20:20:57 INFO     [app.modules.nl_query.context_builder] Table selection: 24 tables via fusion (document=30, heading=30, lexical=12) for: Compare full-day out-of-station duty applications against partial-day absence ap
2026-10-09 20:21:00 INFO     [app.modules.nl_query.context_builder] Table selection: 24 tables via fusion (document=30, heading=30, lexical=12) for: For each leave-approval policy document, does the required number of approval st
2026-10-09 20:21:00 INFO     [app.modules.nl_query.schema_graph] AGE path query for ABSENT_APPROVAL_APPLICATION <-> PYLEVDTL hit the 20-row limit — re-resolving by hop bound so the shortest path cannot be truncated away.
2026-10-09 20:21:02 INFO     [app.modules.nl_query.schema_graph] AGE join paths deduplicated: 98 edge(s) -> 12 unique for tables ['ABSENT_APPROVAL_APPLICATION', 'PYACSENY', 'PYLEVDTL', 'PYLATDTL', 'PYLEVAPR', 'PYATNLOG', 'PYLEVBAL', 'PYLEVPRO', 'PYLEVMST', 'PYATNYER', 'PYLFAMPR', 'PYEMPMAS'].
2026-10-09 20:21:07 INFO     [app.modules.nl_query.table_reranker] Re-rank promoted ['PYLEVSTP', 'PYLEVSTD'] into the context for: For each leave-approval policy document, does the required number of a
2026-10-09 20:21:07 INFO     [app.modules.code_domains.retrieval] Value grounding: 1 code domain(s) ['LV@0.335'], 0 resolved term(s) [], appended tables ['PYCODMAS']
2026-10-09 20:21:09 INFO     [app.modules.nl_query.knowledge_base.known_mistakes] Surfaced 3 known mistake(s) and 3 confirmed finding(s) for tables ['ABSENT_APPROVAL_APPLICATION', 'PYACSENY', 'PYLEVDTL', 'PYLATDTL', 'PYLEVAPR', 'PYATNLOG', 'PYLEVBAL', 'PYLEVPRO', 'PYLEVMST', 'PYATNYER', 'PYEMPMAS', 'PYLEVSTP', 'PYCODMAS'].
2026-10-09 20:21:09 INFO     [app.modules.nl_query.agent.nodes.sql_generator] Generating SQL via openai/gpt-oss-120b (retry=0, temperature=0.0, client=ChatOpenAI): Compare full-day out-of-station duty applications against partial-day absence ap
INFO:     127.0.0.1:58080 - "GET /api/v1/notifications/unread-count HTTP/1.1" 200 OK
2026-10-09 20:21:42 INFO     [app.modules.nl_query.agent.nodes.sql_generator] SQL generated — 830 chars in 529 chunks (prompt 88406 chars, finish='stop').
2026-10-09 20:21:42 INFO     [app.modules.nl_query.agent.nodes.syntax_validator] Syntax validation passed.
INFO:     127.0.0.1:63346 - "GET /api/v1/notifications/unread-count HTTP/1.1" 200 OK
2026-10-09 20:22:50 WARNING  [app.core.security] Token verification failed: ExpiredSignatureError: Signature has expired
INFO:     127.0.0.1:53985 - "GET /api/v1/notifications/unread-count HTTP/1.1" 401 Unauthorized
INFO:     127.0.0.1:53985 - "POST /api/auth/refresh HTTP/1.1" 200 OK
INFO:     127.0.0.1:53985 - "GET /api/v1/notifications/unread-count HTTP/1.1" 200 OK
2026-10-09 20:23:42 INFO     [app.modules.nl_query.agent.nodes.semantic_critic] Semantic critic: FAIL (attempt 1/1) — GRAIN: includes designation column, causing more granular result than requested; UNREQUESTED JOIN: join to PYCODMAS for designation, not needed; UNREQUESTED FILTER: status filter on PYACSENY (PYSTATUS
2026-10-09 20:23:44 INFO     [app.modules.nl_query.knowledge_base.known_mistakes] Surfaced 3 known mistake(s) and 3 confirmed finding(s) for tables ['ABSENT_APPROVAL_APPLICATION', 'PYACSENY', 'PYLEVDTL', 'PYLATDTL', 'PYLEVAPR', 'PYATNLOG', 'PYLEVBAL', 'PYLEVPRO', 'PYLEVMST', 'PYATNYER', 'PYEMPMAS', 'PYLEVSTP', 'PYCODMAS'].
2026-10-09 20:23:45 INFO     [app.modules.nl_query.agent.nodes.sql_generator] Regenerating SQL with semantic-critic feedback.
2026-10-09 20:23:45 INFO     [app.modules.nl_query.agent.nodes.sql_generator] Generating SQL via openai/gpt-oss-120b (retry=0, temperature=0.0, client=ChatOpenAI): Compare full-day out-of-station duty applications against partial-day absence ap
INFO:     127.0.0.1:53564 - "GET /api/v1/notifications/unread-count HTTP/1.1" 200 OK
2026-10-09 20:24:24 INFO     [app.modules.nl_query.agent.nodes.sql_generator] SQL generated — 473 chars in 671 chunks (prompt 135248 chars, finish='stop').
2026-10-09 20:24:24 INFO     [app.modules.nl_query.agent.nodes.syntax_validator] Syntax validation passed.
INFO:     127.0.0.1:61339 - "GET /api/v1/notifications/unread-count HTTP/1.1" 200 OK
INFO:     127.0.0.1:64990 - "GET /api/v1/notifications/unread-count HTTP/1.1" 200 OK
2026-10-09 20:25:42 INFO     [app.modules.nl_query.agent.nodes.semantic_critic] Semantic critic: pass.
2026-10-09 20:25:42 INFO     [app.modules.nl_query.agent.nodes.semantic_critic] Semantic critic re-check: revision CONFIRMED fixed (6 finding(s)).
2026-10-09 20:25:42 INFO     [app.modules.nl_query.knowledge_base.known_mistakes] Recorded 6 confirmed critic finding(s) for ea1c2e5e-cfd2-4395-a7f3-da73d2150dbd/orbhrm.
2026-10-09 20:25:42 WARNING  [app.modules.nl_query.executor] Oracle SQL to execute:
SELECT "e"."PYEMPCDE" AS "EMPLOYEE_CODE", "e"."PYEMPNAM" AS "EMPLOYEE_NAME" FROM "ORBHRM"."PYEMPMAS" "e" WHERE EXISTS(SELECT 1 FROM "ORBHRM"."PYACSENY" "a" WHERE "a"."PYEMPCDE" = "e"."PYEMPCDE" AND "a"."PYDATFRM" BETWEEN TO_DATE('2022-01-01', 'YYYY-MM-DD') AND TO_DATE('2022-12-31', 'YYYY-MM-DD')) AND EXISTS(SELECT 1 FROM "ORBHRM"."ABSENT_APPROVAL_APPLICATION" "aa" WHERE "aa"."EMPLOYEE_CODE" = "e"."PYEMPCDE" AND "aa"."APPLY_DATE" BETWEEN TO_DATE('2022-01-01', 'YYYY-MM-DD') AND TO_DATE('2022-12-31', 'YYYY-MM-DD')) ORDER BY "e"."PYEMPCDE" ASC
2026-10-09 20:25:43 INFO     [app.modules.nl_query.executor] Oracle query done in 520ms — 151 rows.
```

#### **32. "For each leave type, how many applications were approved, and what's the average number of days between the application date and the leave start date?"** - PARTIALLY CORRECT
```sql
SELECT PYLEVTYP,
       COUNT(*) AS approved_applications,
       ROUND(AVG(PYAPPDTE - PYFRMDTE), 1) AS avg_days_advance_notice
FROM PYLEVDTL
WHERE PYCOMCDE = '200' AND PYLEVSTS = 'CLO'
GROUP BY PYLEVTYP
ORDER BY approved_applications DESC;
```
- **Total Rows Returned:** 18 rows
- **Total Columns Returned:** 3 columns 
- **Sample Data Row:** `PYLEVTYP|APPROVED_APPLICATIONS|AVG_DAYS_ADVANCE_NOTICE||CL001	|12067|57.1`

Generated SQL: 
```SQL
SELECT
  "PYLEVTYP" AS "LEAVE_TYPE",
  COUNT(*) AS "APPROVED_APPLICATIONS",
  AVG("PYFRMDTE" - "PYAPPDTE") AS "AVG_DAYS_BETWEEN_APP_AND_START"
FROM orbhrm."PYLEVAPR"
GROUP BY
  "PYLEVTYP"
ORDER BY
  "LEAVE_TYPE" ASC
```
- **Total Rows Returned:**  rows
- **Total Columns Returned:**  columns 
- **Sample Data Row:** ` `

CLI: 
```shell
INFO:     127.0.0.1:64096 - "GET /api/v1/insights/?limit=10&offset=0 HTTP/1.1" 200 OK
2026-10-09 20:30:03 INFO     [app.modules.nl_query.intent.classifier] Intent decision | route=sql_query relation=continuation source=lightweight escalations=- notes=- light=granite4.1:3b:valid:6764ms verifier=- prompt=intent-v4
INFO:     127.0.0.1:52198 - "GET /api/v1/nl-query/ea1c2e5e-cfd2-4395-a7f3-da73d2150dbd/suggestions?schema_name=orbhrm&limit=4 HTTP/1.1" 200 OK
INFO:     127.0.0.1:52043 - "GET /api/v1/insights/?limit=10&offset=0 HTTP/1.1" 200 OK
INFO:     127.0.0.1:61149 - "GET /api/v1/chat/conversations?limit=21 HTTP/1.1" 200 OK
INFO:     127.0.0.1:61726 - "GET /api/v1/notifications/unread-count HTTP/1.1" 200 OK
2026-10-09 20:30:07 INFO     [app.modules.nl_query.agent.nodes.table_selector] Retrieval uses the topic question for a continuation turn.
INFO:     127.0.0.1:61726 - "GET /api/v1/chat/conversations?limit=21 HTTP/1.1" 200 OK
INFO:     127.0.0.1:61149 - "GET /api/v1/insights/?limit=10&offset=0 HTTP/1.1" 200 OK
INFO:     127.0.0.1:52043 - "GET /api/v1/nl-query/ea1c2e5e-cfd2-4395-a7f3-da73d2150dbd/suggestions?schema_name=orbhrm&limit=4 HTTP/1.1" 200 OK
2026-10-09 20:30:23 INFO     [app.modules.nl_query.context_builder] Table selection: 24 tables via fusion (document=30, heading=30, lexical=12) for: For each leave type, how many applications were approved, and what's the average
2026-10-09 20:30:33 INFO     [app.modules.nl_query.context_builder] Table selection: 24 tables via fusion (document=30, heading=30, lexical=12) for: What is the average number of late arrivals in 2023, broken down by employee hom
INFO:     127.0.0.1:56609 - "GET /api/v1/nl-query/ea1c2e5e-cfd2-4395-a7f3-da73d2150dbd/suggestions?schema_name=orbhrm&limit=4 HTTP/1.1" 200 OK
2026-10-09 20:30:38 INFO     [app.modules.nl_query.schema_graph] AGE path query for PYLEVDTL <-> ABSENT_APPROVAL_APPLICATION hit the 20-row limit — re-resolving by hop bound so the shortest path cannot be truncated away.
INFO:     127.0.0.1:57526 - "GET /api/v1/chat/conversations?limit=21 HTTP/1.1" 200 OK
INFO:     127.0.0.1:59413 - "GET /api/v1/notifications/unread-count HTTP/1.1" 200 OK
INFO:     127.0.0.1:61628 - "GET /api/v1/insights/?limit=10&offset=0 HTTP/1.1" 200 OK
2026-10-09 20:30:42 INFO     [app.modules.nl_query.schema_graph] AGE path query for PYLEVDTL <-> PYCODMAS hit the 20-row limit — re-resolving by hop bound so the shortest path cannot be truncated away.
2026-10-09 20:30:43 INFO     [app.modules.nl_query.schema_graph] AGE path query for ABSENT_APPROVAL_APPLICATION <-> PYCODMAS hit the 20-row limit — re-resolving by hop bound so the shortest path cannot be truncated away.
2026-10-09 20:30:44 INFO     [app.modules.nl_query.schema_graph] AGE join paths deduplicated: 88 edge(s) -> 13 unique for tables ['PYLEVAPR', 'PYLEVDTL', 'ABSENT_APPROVAL_APPLICATION', 'PYLEVMST', 'PYLEVBAL', 'PYLATDTL', 'PYLEVPRO', 'PYLFAMPR', 'PYCODMAS', 'PYLFADUE', 'PYACSENY', 'PYLEVDEF'].
2026-10-09 20:31:04 INFO     [app.modules.nl_query.table_reranker] Re-rank promoted ['PYEMPMAS'] into the context for: What is the average number of late arrivals in 2023, broken down by em
2026-10-09 20:31:05 INFO     [app.modules.code_domains.retrieval] Value grounding: 2 code domain(s) ['LV@0.346', 'LT@0.319'], 0 resolved term(s) [], appended tables []
2026-10-09 20:31:07 INFO     [app.modules.nl_query.knowledge_base.known_mistakes] Surfaced 3 known mistake(s) and 3 confirmed finding(s) for tables ['PYLEVAPR', 'PYLEVDTL', 'ABSENT_APPROVAL_APPLICATION', 'PYLEVMST', 'PYLEVBAL', 'PYLATDTL', 'PYLEVPRO', 'PYCODMAS', 'PYLFADUE', 'PYACSENY', 'PYEMPMAS', 'PYLFAMPR'].
2026-10-09 20:31:08 INFO     [app.modules.nl_query.agent.nodes.sql_generator] Generating SQL via openai/gpt-oss-120b (retry=0, temperature=0.0, client=ChatOpenAI): For each leave type, how many applications were approved, and what's the average
INFO:     127.0.0.1:57269 - "GET /api/v1/chat/conversations?limit=21 HTTP/1.1" 200 OK
INFO:     127.0.0.1:56911 - "GET /api/v1/nl-query/ea1c2e5e-cfd2-4395-a7f3-da73d2150dbd/suggestions?schema_name=orbhrm&limit=4 HTTP/1.1" 200 OK
INFO:     127.0.0.1:61942 - "GET /api/v1/notifications/unread-count HTTP/1.1" 200 OK
INFO:     127.0.0.1:53491 - "GET /api/v1/insights/?limit=10&offset=0 HTTP/1.1" 200 OK
INFO:     127.0.0.1:53491 - "GET /api/v1/notifications/unread-count HTTP/1.1" 200 OK
2026-10-09 20:31:28 INFO     [app.modules.nl_query.agent.nodes.sql_generator] SQL generated — 426 chars in 394 chunks (prompt 78668 chars, finish='stop').
2026-10-09 20:31:28 INFO     [app.modules.nl_query.agent.nodes.syntax_validator] Syntax validation passed.
INFO:     127.0.0.1:57362 - "GET /api/v1/notifications/unread-count HTTP/1.1" 200 OK
2026-10-09 20:33:03 WARNING  [app.core.security] Token verification failed: ExpiredSignatureError: Signature has expired
INFO:     127.0.0.1:54594 - "GET /api/v1/notifications/unread-count HTTP/1.1" 401 Unauthorized
INFO:     127.0.0.1:54594 - "POST /api/auth/refresh HTTP/1.1" 200 OK
INFO:     127.0.0.1:54594 - "GET /api/v1/notifications/unread-count HTTP/1.1" 200 OK
INFO:     127.0.0.1:63241 - "GET /api/v1/notifications/unread-count HTTP/1.1" 200 OK
2026-10-09 20:34:15 INFO     [app.modules.nl_query.agent.nodes.semantic_critic] Semantic critic: pass.
2026-10-09 20:34:15 WARNING  [app.modules.nl_query.executor] Oracle SQL to execute:
SELECT "lt"."PYCODDES" AS "LEAVE_TYPE_DESCRIPTION", COUNT(*) AS "APPROVED_APPLICATIONS", AVG(TRUNC("d"."PYFRMDTE") - TRUNC("d"."PYAPPDTE")) AS "AVG_DAYS_BETWEEN_APPLICATION_AND_START" FROM "ORBHRM"."PYLEVDTL" "d" JOIN "ORBHRM"."PYCODMAS" "lt" ON "lt"."PYHDRCDE" = 'LV' AND "lt"."PYHDRCDE" || "lt"."PYSOFCDE" = "d"."PYLEVTYP" WHERE UPPER("d"."PYLEVSTS") = UPPER('APR') GROUP BY "lt"."PYCODDES" ORDER BY "LEAVE_TYPE_DESCRIPTION" ASC
2026-10-09 20:34:15 INFO     [app.modules.nl_query.executor] Oracle query done in 78ms — 0 rows.
2026-10-09 20:34:15 INFO     [app.modules.nl_query.agent.nodes.sql_executor] Joined query returned 0 rows — retrying once with a join hint (attempt 1/1).
2026-10-09 20:34:17 INFO     [app.modules.nl_query.knowledge_base.known_mistakes] Surfaced 3 known mistake(s) and 3 confirmed finding(s) for tables ['PYLEVAPR', 'PYLEVDTL', 'ABSENT_APPROVAL_APPLICATION', 'PYLEVMST', 'PYLEVBAL', 'PYLATDTL', 'PYLEVPRO', 'PYCODMAS', 'PYLFADUE', 'PYACSENY', 'PYEMPMAS', 'PYLFAMPR'].
2026-10-09 20:34:17 INFO     [app.modules.nl_query.agent.nodes.sql_generator] Regenerating after an empty joined result for: For each leave type, how many applications were approved, and what's the average
2026-10-09 20:34:17 INFO     [app.modules.nl_query.agent.nodes.sql_generator] Generating SQL via openai/gpt-oss-120b (retry=0, temperature=0.0, client=ChatOpenAI): For each leave type, how many applications were approved, and what's the average
INFO:     127.0.0.1:58727 - "GET /api/v1/notifications/unread-count HTTP/1.1" 200 OK
2026-10-09 20:34:43 INFO     [app.modules.nl_query.agent.nodes.sql_generator] SQL generated — 486 chars in 649 chunks (prompt 119762 chars, finish='stop').
2026-10-09 20:34:43 INFO     [app.modules.nl_query.agent.nodes.syntax_validator] Syntax validation passed.
INFO:     127.0.0.1:57624 - "GET /api/v1/notifications/unread-count HTTP/1.1" 200 OK
INFO:     127.0.0.1:53260 - "GET /api/v1/notifications/unread-count HTTP/1.1" 200 OK
2026-10-09 20:36:13 INFO     [app.modules.nl_query.agent.nodes.semantic_critic] Semantic critic: FAIL (attempt 1/1) — GRAIN: GROUP BY includes leave type description in addition to code, producing multiple rows per leave type.; UNREQUESTED JOIN: JOIN to PYCODMAS to retrieve leave type description, which was not reque
2026-10-09 20:36:14 INFO     [app.modules.nl_query.knowledge_base.known_mistakes] Surfaced 3 known mistake(s) and 3 confirmed finding(s) for tables ['PYLEVAPR', 'PYLEVDTL', 'ABSENT_APPROVAL_APPLICATION', 'PYLEVMST', 'PYLEVBAL', 'PYLATDTL', 'PYLEVPRO', 'PYCODMAS', 'PYLFADUE', 'PYACSENY', 'PYEMPMAS', 'PYLFAMPR'].
2026-10-09 20:36:15 INFO     [app.modules.nl_query.agent.nodes.sql_generator] Regenerating after an empty joined result for: For each leave type, how many applications were approved, and what's the average
2026-10-09 20:36:15 INFO     [app.modules.nl_query.agent.nodes.sql_generator] Regenerating SQL with semantic-critic feedback.
2026-10-09 20:36:15 INFO     [app.modules.nl_query.agent.nodes.sql_generator] Generating SQL via openai/gpt-oss-120b (retry=0, temperature=0.0, client=ChatOpenAI): For each leave type, how many applications were approved, and what's the average
INFO:     127.0.0.1:57526 - "GET /api/v1/notifications/unread-count HTTP/1.1" 200 OK
INFO:     127.0.0.1:51222 - "GET /api/v1/nl-query/ea1c2e5e-cfd2-4395-a7f3-da73d2150dbd/suggestions?schema_name=orbhrm&limit=4 HTTP/1.1" 200 OK
INFO:     127.0.0.1:51778 - "GET /api/v1/chat/conversations?limit=21 HTTP/1.1" 200 OK
INFO:     127.0.0.1:51556 - "GET /api/v1/insights/?limit=10&offset=0 HTTP/1.1" 200 OK
2026-10-09 20:36:48 INFO     [app.modules.nl_query.agent.nodes.sql_generator] SQL generated — 215 chars in 230 chunks (prompt 120241 chars, finish='stop').
2026-10-09 20:36:48 INFO     [app.modules.nl_query.agent.nodes.syntax_validator] Syntax validation passed.
INFO:     127.0.0.1:63424 - "GET /api/v1/notifications/unread-count HTTP/1.1" 200 OK
INFO:     127.0.0.1:55601 - "GET /api/v1/insights/?limit=10&offset=0 HTTP/1.1" 200 OK
INFO:     127.0.0.1:54106 - "GET /api/v1/nl-query/ea1c2e5e-cfd2-4395-a7f3-da73d2150dbd/suggestions?schema_name=orbhrm&limit=4 HTTP/1.1" 200 OK
INFO:     127.0.0.1:56574 - "GET /api/v1/chat/conversations?limit=21 HTTP/1.1" 200 OK
INFO:     127.0.0.1:50688 - "GET /api/v1/notifications/unread-count HTTP/1.1" 200 OK
2026-10-09 20:38:07 INFO     [app.modules.nl_query.agent.nodes.semantic_critic] Semantic critic: pass.
2026-10-09 20:38:07 INFO     [app.modules.nl_query.agent.nodes.semantic_critic] Semantic critic re-check: revision CONFIRMED fixed (2 finding(s)).
2026-10-09 20:38:07 INFO     [app.modules.nl_query.knowledge_base.known_mistakes] Recorded 2 confirmed critic finding(s) for ea1c2e5e-cfd2-4395-a7f3-da73d2150dbd/orbhrm.
2026-10-09 20:38:07 WARNING  [app.modules.nl_query.executor] Oracle SQL to execute:
SELECT "PYLEVTYP" AS "LEAVE_TYPE", COUNT(*) AS "APPROVED_APPLICATIONS", AVG("PYFRMDTE" - "PYAPPDTE") AS "AVG_DAYS_BETWEEN_APP_AND_START" FROM "ORBHRM"."PYLEVAPR" GROUP BY "PYLEVTYP" ORDER BY "LEAVE_TYPE" ASC
2026-10-09 20:38:08 INFO     [app.modules.nl_query.executor] Oracle query done in 1142ms — 18 rows.
2026-10-09 20:38:17 WARNING  [app.modules.nl_query.agent.nodes.result_analyzer] Summary generation failed: Expecting value: line 1 column 1 (char 0)
```


#### **33. "List all bonus payments made to employee 000032, with amount and posting status."** - PARTIAL PASS
```sql
SELECT PYBNSCDE, PYBNSMON, PYBNSYRS, PYBNSAMT, PYPSTFLG
FROM PYBNSDTL
WHERE PYCOMCDE = '200' AND PYEMPCDE = '000032'
ORDER BY PYBNSYRS, PYBNSMON;
```
- **Total Rows Returned:** 34 rows
- **Total Columns Returned:** 5 columns 
- **Sample Data Row:** `PYBNSCDE|PYBNSMON|PYBNSYRS|PYBNSAMT|PYPSTFLG||ER017|09|2008|1|Y`

Generated SQL: 
```SQL
SELECT
  "PYBNSDTL"."PYBNSCDE" AS "BONUS_CODE",
  "PYBNSDTL"."PYBNSMON" AS "BONUS_MONTH",
  "PYBNSDTL"."PYBNSYRS" AS "BONUS_YEAR",
  "PYBNSDTL"."PYBNSAMT" AS "BONUS_AMOUNT",
  "PYBNSDTL"."PYPSTFLG" AS "POSTING_STATUS"
FROM orbhrm."PYBNSDTL"
WHERE UPPER("PYBNSDTL"."PYEMPCDE") = UPPER('000032')
ORDER BY
  "PYBNSDTL"."PYBNSYRS" DESC,
  "PYBNSDTL"."PYBNSMON" DESC
```
- **Total Rows Returned:**  rows
- **Total Columns Returned:**  columns 
- **Sample Data Row:** ` `
CLI: 
```shell
INFO:     127.0.0.1:65060 - "GET /api/v1/nl-query/ea1c2e5e-cfd2-4395-a7f3-da73d2150dbd/suggestions?schema_name=orbhrm&limit=4 HTTP/1.1" 200 OK
2026-10-09 20:41:30 INFO     [app.modules.nl_query.intent.classifier] Intent decision | route=sql_query relation=new_topic source=lightweight escalations=- notes=- light=granite4.1:3b:valid:5924ms verifier=- prompt=intent-v4
INFO:     127.0.0.1:60564 - "GET /api/v1/notifications/unread-count HTTP/1.1" 200 OK
INFO:     127.0.0.1:59067 - "GET /api/v1/chat/conversations?limit=21 HTTP/1.1" 200 OK
INFO:     127.0.0.1:54622 - "GET /api/v1/insights/?limit=10&offset=0 HTTP/1.1" 200 OK
INFO:     127.0.0.1:50510 - "GET /api/v1/nl-query/ea1c2e5e-cfd2-4395-a7f3-da73d2150dbd/suggestions?schema_name=orbhrm&limit=4 HTTP/1.1" 200 OK
INFO:     127.0.0.1:51761 - "GET /api/v1/nl-query/ea1c2e5e-cfd2-4395-a7f3-da73d2150dbd/suggestions?schema_name=orbhrm&limit=4 HTTP/1.1" 200 OK
INFO:     127.0.0.1:50286 - "GET /api/v1/insights/?limit=10&offset=0 HTTP/1.1" 200 OK
INFO:     127.0.0.1:65081 - "GET /api/v1/notifications/unread-count HTTP/1.1" 200 OK
INFO:     127.0.0.1:60420 - "GET /api/v1/chat/conversations?limit=21 HTTP/1.1" 200 OK
2026-10-09 20:41:52 INFO     [app.modules.nl_query.context_builder] Table selection: 24 tables via fusion (document=30, heading=30, lexical=12) for: List all bonus payments made to employee 000032, with amount and posting status.
2026-10-09 20:42:01 INFO     [app.modules.nl_query.schema_graph] AGE join paths deduplicated: 100 edge(s) -> 11 unique for tables ['PYWKNMAS', 'PYBNSDTL', 'PYSUMOTH', 'PYEMPMAS', 'PYGRWHDR', 'PYLEVBAL', 'PYLONADV', 'ABSENT_APPROVAL_APPLICATION', 'PYTXEMHS', 'PYSUMATN_LOG', 'PYFNDPRF', 'PYVRTRNS'].
INFO:     127.0.0.1:52698 - "GET /api/v1/chat/conversations?limit=21 HTTP/1.1" 200 OK
INFO:     127.0.0.1:52100 - "GET /api/v1/notifications/unread-count HTTP/1.1" 200 OK
INFO:     127.0.0.1:49680 - "GET /api/v1/insights/?limit=10&offset=0 HTTP/1.1" 200 OK
INFO:     127.0.0.1:59119 - "GET /api/v1/nl-query/ea1c2e5e-cfd2-4395-a7f3-da73d2150dbd/suggestions?schema_name=orbhrm&limit=4 HTTP/1.1" 200 OK
2026-10-09 20:42:07 INFO     [app.modules.code_domains.retrieval] Value grounding: 5 code domain(s) ['ER@0.387', 'XX@0.378', 'DD@0.368', 'AE@0.356', 'ST@0.345'], 0 resolved term(s) [], appended tables ['PYCODMAS']
2026-10-09 20:42:10 INFO     [app.modules.nl_query.knowledge_base.known_mistakes] Surfaced 3 known mistake(s) and 3 confirmed finding(s) for tables ['PYWKNMAS', 'PYBNSDTL', 'PYSUMOTH', 'PYEMPMAS', 'PYGRWHDR', 'PYLEVBAL', 'PYLONADV', 'ABSENT_APPROVAL_APPLICATION', 'PYTXEMHS', 'PYSUMATN_LOG', 'PYFNDPRF', 'PYVRTRNS', 'PYCODMAS'].
INFO:     127.0.0.1:54200 - "GET /api/v1/notifications/unread-count HTTP/1.1" 200 OK
2026-10-09 20:42:13 INFO     [app.modules.nl_query.agent.nodes.sql_generator] Generating SQL via openai/gpt-oss-120b (retry=0, temperature=0.0, client=ChatOpenAI): List all bonus payments made to employee 000032, with amount and posting status.
2026-10-09 20:42:24 INFO     [app.modules.nl_query.agent.nodes.sql_generator] SQL generated — 361 chars in 276 chunks (prompt 79399 chars, finish='stop').
2026-10-09 20:42:25 INFO     [app.modules.nl_query.agent.nodes.syntax_validator] Syntax validation passed.
2026-10-09 20:42:25 WARNING  [app.modules.nl_query.executor] Oracle SQL to execute:
SELECT "PYBNSDTL"."PYBNSCDE" AS "BONUS_CODE", "PYBNSDTL"."PYBNSMON" AS "BONUS_MONTH", "PYBNSDTL"."PYBNSYRS" AS "BONUS_YEAR", "PYBNSDTL"."PYBNSAMT" AS "BONUS_AMOUNT", "PYBNSDTL"."PYPSTFLG" AS "POSTING_STATUS" FROM "ORBHRM"."PYBNSDTL" WHERE UPPER("PYBNSDTL"."PYEMPCDE") = UPPER('000032') ORDER BY "PYBNSDTL"."PYBNSYRS" DESC, "PYBNSDTL"."PYBNSMON" DESC
2026-10-09 20:42:26 INFO     [app.modules.nl_query.executor] Oracle query done in 902ms — 40 rows.
```

## Tier 5 — Real-Life Test Queries from HR Employees

#### 34. "How many employees are there in ERA currently?" - PASS
```sql
SELECT COUNT(*) AS active_employee_count
FROM PYEMPMAS e
JOIN PYCODMAS c
  ON c.PYHDRCDE || c.PYSOFCDE = e.PYSTATUS
 AND c.PYHDRCDE = 'ST'
 AND c.PYCOMCDE = '999'
WHERE e.PYCOMCDE = '200'
  AND c.PYDOPPRO = 'Y';
```
- **Total Rows Returned:** 1
- **Total Columns Returned:** 1  
- **Sample Data Row:** `|ACTIVE_EMPLOYEE_COUNT||166|`

Generated SQL: 
```SQL
SELECT
  COUNT(*) AS "CURRENT_EMPLOYEES_ERA"
FROM orbhrm."PYEMPMAS" e
JOIN orbhrm."PYCODMAS" s
  ON s."PYHDRCDE" = 'ST'
  AND s."PYHDRCDE" || s."PYSOFCDE" = e."PYSTATUS"
  AND s."PYDOPPRO" = 'Y'
WHERE
  e."PYCOMCDE" = '200'
```
- **Total Rows Returned:**  rows
- **Total Columns Returned:**  columns 
- **Sample Data Row:** ` `

CLI: 
```shell
INFO:     127.0.0.1:54296 - "GET /api/v1/notifications/unread-count HTTP/1.1" 200 OK
2026-10-12 18:00:20 WARNING  [app.modules.model_config.openrouter_client] OpenRouter catalog fetch failed: [Errno 11001] getaddrinfo failed
2026-10-12 18:00:32 INFO     [app.modules.nl_query.intent.classifier] Intent decision | route=sql_query relation=correction source=verifier escalations=model_requested_clarification,cautious_relation:correction notes=clarification_flag_synced light=granite4.1:3b:valid:5206ms verifier=openai/gpt-oss-20b:valid:23178ms prompt=intent-v4
2026-10-12 18:00:32 INFO     [app.modules.nl_query.agent.nodes.table_selector] Retrieval uses the topic question for a correction turn.
2026-10-12 18:00:44 INFO     [app.modules.nl_query.context_builder] Table selection: 24 tables via fusion (document=30, heading=30, lexical=12) for: Currently how many employees in total are working at ERA?
2026-10-12 18:00:45 INFO     [app.modules.nl_query.context_builder] Table selection: 24 tables via fusion (document=30, heading=30, lexical=12) for: Show the full name, current designation, and current leave balance for employee 
2026-10-12 18:00:46 INFO     [app.modules.nl_query.schema_graph] AGE path query for ABSENT_APPROVAL_APPLICATION <-> PYLEVDTL hit the 20-row limit — re-resolving by hop bound so the shortest path cannot be truncated away.
2026-10-12 18:00:46 INFO     [app.modules.nl_query.schema_graph] AGE join paths deduplicated: 119 edge(s) -> 14 unique for tables ['PYEMPMAS', 'PYLEVMST', 'ABSENT_APPROVAL_APPLICATION', 'PYLEVBAL', 'PYGRWHDR', 'PYATNYER', 'PYATNLOG', 'PYLEVAPR', 'PYLEVDTL', 'PYDLYATN', 'PYADDMAS', 'PYLEVPRO'].
2026-10-12 18:00:51 INFO     [app.modules.code_domains.retrieval] Value grounding: 5 code domain(s) ['ST@0.369', 'CT@0.343', 'AE@0.335', 'XX@0.331', 'LV@0.318'], 0 resolved term(s) [], appended tables ['PYCODMAS']
2026-10-12 18:00:52 INFO     [app.modules.nl_query.knowledge_base.known_mistakes] Surfaced 3 known mistake(s) and 3 confirmed finding(s) for tables ['PYEMPMAS', 'PYLEVMST', 'ABSENT_APPROVAL_APPLICATION', 'PYLEVBAL', 'PYGRWHDR', 'PYATNYER', 'PYATNLOG', 'PYLEVAPR', 'PYLEVDTL', 'PYDLYATN', 'PYADDMAS', 'PYLEVPRO', 'PYCODMAS'].
2026-10-12 18:00:53 INFO     [app.modules.nl_query.agent.nodes.sql_generator] Generating SQL via openai/gpt-oss-120b (retry=0, temperature=0.0, client=ChatOpenAI): Currently how many employees in total are working at ERA?
INFO:     127.0.0.1:56093 - "GET /api/v1/notifications/unread-count HTTP/1.1" 200 OK
INFO:     127.0.0.1:59314 - "GET /api/v1/insights/?limit=10&offset=0 HTTP/1.1" 200 OK
INFO:     127.0.0.1:59401 - "GET /api/v1/chat/conversations?limit=21 HTTP/1.1" 200 OK
INFO:     127.0.0.1:63529 - "GET /api/v1/nl-query/ea1c2e5e-cfd2-4395-a7f3-da73d2150dbd/suggestions?schema_name=orbhrm&limit=4 HTTP/1.1" 200 OK
2026-10-12 18:01:13 WARNING  [app.modules.model_config.token_usage_service] No catalog pricing for OpenRouter model 'openai/gpt-oss-120b' — recording this call at $0. The cost total will under-report until the model id is corrected in Settings.
2026-10-12 18:01:13 INFO     [app.modules.nl_query.agent.nodes.sql_generator] SQL generated — 223 chars in 277 chunks (prompt 89217 chars, finish='stop').
2026-10-12 18:01:13 INFO     [app.modules.nl_query.agent.nodes.syntax_validator] Syntax validation passed.
2026-10-12 18:01:48 INFO     [app.modules.nl_query.agent.nodes.semantic_critic] Semantic critic: pass.
2026-10-12 18:01:48 WARNING  [app.modules.nl_query.executor] Oracle SQL to execute:
SELECT COUNT(*) AS "CURRENT_EMPLOYEES_ERA" FROM "ORBHRM"."PYEMPMAS" "e" JOIN "ORBHRM"."PYCODMAS" "s" ON "s"."PYHDRCDE" = 'ST' AND "s"."PYHDRCDE" || "s"."PYSOFCDE" = "e"."PYSTATUS" AND "s"."PYDOPPRO" = 'Y' WHERE "e"."PYCOMCDE" = '200'
2026-10-12 18:01:48 INFO     [app.core.datasource_pool] Opened new oracle connection pool for datasource ea1c2e5e-cfd2-4395-a7f3-da73d2150dbd (min=1, max=10)
2026-10-12 18:01:48 INFO     [app.modules.nl_query.executor] Oracle query done in 334ms — 1 rows.
2026-10-12 18:01:52 INFO     [app.modules.nl_query.data_quality] Data-quality caveat(s) for executed SQL: ['PYEMPMAS.MOTHRNAM', 'PYEMPMAS.PYBASPAY', 'PYEMPMAS.PYMARTST', 'PYEMPMAS.PYSCQFLG', 'PYEMPMAS.PYSCQTYP']
2026-10-12 18:01:54 WARNING  [app.modules.model_config.token_usage_service] No catalog pricing for OpenRouter model 'openai/gpt-oss-20b' — recording this call at $0. The cost total will under-report until the model id is corrected in Settings.
```

#### 35. "Do you know person X? Tell me about X. " - PARTIAL PASS
```sql
WITH target_employee AS (
  SELECT PYEMPCDE FROM PYEMPMAS
  WHERE PYCOMCDE = '200' AND UPPER(TRIM(PYEMPNAM)) = UPPER(TRIM('Mohammad Nazim Ullah'))
)
SELECT
  e.PYEMPCDE,
  e.PYEMPNAM,
  e.PYEMPSEX,
  e.PYEMPDOB,
  e.PYJOINDT,
  e.PYSTATUS,
  st.PYCODDES                          AS status_description,
  des.PYCODDES                         AS designation,
  div.PYCODDES                         AS division,
  cat.PYCODDES                         AS employee_category,
  e.PYOFMAIL                           AS office_email,

  -- Address (folds PYADDMAS's up-to-2 rows into one readable string)
  (SELECT LISTAGG(a.ADDRTYPE || ': ' || a.ADDRCITY || ', ' || a.ADDRCNRY, ' | ')
          WITHIN GROUP (ORDER BY a.ADDRTYPE)
     FROM PYADDMAS a
    WHERE a.COMPCODE = e.PYCOMCDE AND a.EMPLCODE = e.PYEMPCDE)
                                        AS addresses,

  -- Education (PYPRFMAS, PROFCATG='PCEDN')
  (SELECT LISTAGG(p.DCPLCODE || ' (passed ' || p.PYYRPASS || ')', ' | ')
          WITHIN GROUP (ORDER BY p.LEVLCODE DESC)
     FROM PYPRFMAS p
    WHERE p.COMPCODE = e.PYCOMCDE AND p.EMPLCODE = e.PYEMPCDE AND p.PROFCATG = 'PCEDN')
                                        AS education,

  -- Prior work experience (PYPRFMAS, PROFCATG='PCEXP')
  (SELECT LISTAGG(p.REMARKS1, ' | ') WITHIN GROUP (ORDER BY p.LEVLCODE)
     FROM PYPRFMAS p
    WHERE p.COMPCODE = e.PYCOMCDE AND p.EMPLCODE = e.PYEMPCDE AND p.PROFCATG = 'PCEXP')
                                        AS prior_employers,

  -- Languages (PYEXTCUR)
  (SELECT LISTAGG(x.ACTVDESC, ', ') WITHIN GROUP (ORDER BY x.ACTVDESC)
     FROM PYEXTCUR x
    WHERE x.COMPCODE = e.PYCOMCDE AND x.EMPLCODE = e.PYEMPCDE AND x.ACTVCODE LIKE 'LG%')
                                        AS languages,

  -- Current leave balances (PYLEVMST)
  (SELECT LISTAGG(m.PYLEVCDE || ': ' || m.PYYRLBAL || ' days', ' | ')
          WITHIN GROUP (ORDER BY m.PYLEVCDE)
     FROM PYLEVMST m
    WHERE m.PYCOMCDE = e.PYCOMCDE AND m.PYEMPCDE = e.PYEMPCDE)
                                        AS current_leave_balances,

  -- Active loans/advances (PYLONADV)
  (SELECT LISTAGG(adv.PYADVCDE || ': ' || adv.PYLNAMNT || ' BDT', ' | ')
          WITHIN GROUP (ORDER BY adv.PYADVCDE)
     FROM PYLONADV adv
    WHERE adv.PYCOMCDE = e.PYCOMCDE AND adv.PYEMPCDE = e.PYEMPCDE)
                                        AS loans_advances,

  -- Currently-effective division/department headship, if any (PYHEDDIF)
  (SELECT CASE h.PYFUNDES WHEN 'FD001' THEN 'Division Head of ' || h.PYDIVCDE
                           WHEN 'FD002' THEN 'Department Head'
                           ELSE 'Functional Head (' || h.PYFUNDES || ')' END
     FROM PYHEDDIF h
    WHERE h.PYEMPCDE = e.PYEMPCDE
      AND h.PYEFFDTE <= SYSDATE
      AND (h.PYEXPDTE IS NULL OR h.PYEXPDTE >= SYSDATE)
      AND ROWNUM = 1)
                                        AS headship_role

FROM PYEMPMAS e
JOIN target_employee t   ON t.PYEMPCDE = e.PYEMPCDE
LEFT JOIN PYCODMAS st  ON st.PYHDRCDE || st.PYSOFCDE = e.PYSTATUS AND st.PYHDRCDE = 'ST' AND st.PYCOMCDE = '999'
LEFT JOIN PYCODMAS des ON des.PYHDRCDE || des.PYSOFCDE = e.PYDESCDE AND des.PYHDRCDE = 'DG' AND des.PYCOMCDE = '999'
LEFT JOIN PYCODMAS div ON div.PYHDRCDE || div.PYSOFCDE = e.PYDIVCDE AND div.PYHDRCDE = 'DV' AND div.PYCOMCDE = '999'
LEFT JOIN PYCODMAS cat ON cat.PYHDRCDE || cat.PYSOFCDE = e.PYCATCDE AND cat.PYHDRCDE = 'CT' AND cat.PYCOMCDE = '999';
```
- **Total Rows Returned:** 1 rows
- **Total Columns Returned:** 18 columns 
- **Sample Data Row:** `|PYEMPCDE|PYEMPNAM|PYEMPSEX|PYEMPDOB|PYJOINDT|PYSTATUS|STATUS_DESCRIPTION|DESIGNATION|DIVISION|EMPLOYEE_CATEGORY|OFFICE_EMAIL|ADDRESSES|EDUCATION|PRIOR_EMPLOYERS|LANGUAGES|CURRENT_LEAVE_BALANCES|LOANS_ADVANCES|HEADSHIP_ROLE||000030|Mohammad Nazim Ullah|M|14/Sep/81|01/Dec/07|ST001|ACTIVE|Executive Vice President|SOFTWARE ENGINEERING|EXECUTIVE|nazim@erainfotechbd.com|AY001: Dhaka, CRBN0 \| AY002: Brahmanbaria, CRBN0|SBBSE (passed 2004) \| SBHSC (passed 1999) \| SBSSC (passed 1997)|BISWANET BD LTD. \| INFOBASE LTD. \| SYNESIS I T LTD.||LV001: 27 days \| LV002: -1 days \| LV003: 14 days \| LV013: 23 days|AD002: 11500 BDT \| AD004: 1073559 BDT \| AD004: 1213559 BDT \| AD004: 1241559 BDT \| AD004: 1278559 BDT \| AD004: 1312559 BDT \| AD004: 1383559 BDT \| AD004: 1411559 BDT \| AD004: 1465559 BDT \| AD004: 1472059 BDT \| AD004: 1522059 BDT \| AD004: 1613559 BDT \| AD004: 1693559 BDT \| AD004: 1726559 BDT \| AD004: 190000 BDT \| AD004: 275759 BDT \| AD004: 372259 BDT \| AD004: 459259 BDT \| AD004: 539759 BDT \| AD004: 557359 BDT \| AD004: 801559 BDT \| AD008: 1800000 BDT|Department Head|`

Generated SQL: 
```SQL
SELECT
  e."PYEMPCDE" AS "EMPLOYEE_CODE",
  e."PYEMPNAM" AS "EMPLOYEE_NAME",
  e."PYEMPDOB" AS "DATE_OF_BIRTH",
  e."PYJOINDT" AS "JOIN_DATE",
  e."PYCOMCDE" AS "COMPANY_CODE"
FROM orbhrm."PYEMPMAS" e
WHERE
  UPPER(e."PYEMPNAM") LIKE '%NAHID%' AND UPPER(e."PYEMPNAM") LIKE '%CHOWDHURY%'
```
- **Total Rows Returned:**  rows
- **Total Columns Returned:**  columns 
- **Sample Data Row:** ` `

```SQL
SELECT
  e."PYEMPCDE" AS "EMPLOYEE_CODE",
  e."PYEMPNAM" AS "EMPLOYEE_NAME",
  a."ADDRTYPE" AS "ADDRESS_TYPE",
  a."ADDRCITY" AS "ADDRESS_CITY",
  a."ADDRLN01" AS "ADDRESS_LINE1",
  (SELECT LISTAGG(p."REMARKS2", ', ') WITHIN GROUP (ORDER BY p."LEVLCODE")
     FROM orbhrm."PYPRFMAS" p
    WHERE p."EMPLCODE" = e."PYEMPCDE"
      AND p."PROFCATG" = 'PCEDN') AS "EDUCATION",
  (SELECT LISTAGG(p."REMARKS1" || ' - ' || p."REMARKS2", '; ') WITHIN GROUP (ORDER BY p."LEVLCODE")
     FROM orbhrm."PYPRFMAS" p
    WHERE p."EMPLCODE" = e."PYEMPCDE"
      AND p."PROFCATG" = 'PCEXP') AS "PRIOR_EXPERIENCE",
  (SELECT COUNT(*)
     FROM orbhrm."PYLEVDTL" l
    WHERE l."PYEMPCDE" = e."PYEMPCDE") AS "TOTAL_LEAVE_APPLICATIONS",
  (SELECT LISTAGG(c."ACTVDESC" || ': S='||c."SPEAKFLG"||' R='||c."READFLAG"||' W='||c."WRITEFLG"||' L='||c."LISTNFLG", '; ')
          WITHIN GROUP (ORDER BY c."ACTVCODE")
     FROM orbhrm."PYEXTCUR" c
    WHERE c."COMPCODE" = e."PYCOMCDE"
      AND c."EMPLCODE" = e."PYEMPCDE"
      AND c."ACTVCODE" LIKE 'LG%') AS "LANGUAGE_PROFICIENCY",
  (SELECT hd."PYDIVCDE" || ' ('||asn."PYASNNAM"||')'
     FROM orbhrm."PYHEDDIF" hd
     JOIN orbhrm."PYHEDASN" asn ON asn."PYDIFCDE" = hd."PYFUNDES"
    WHERE hd."PYEMPCDE" = e."PYEMPCDE"
      AND hd."PYEXPDTE" IS NULL
      AND UPPER(asn."PYASNNAM") LIKE '%HEAD%') AS "CURRENT_HEADSHIP"
FROM orbhrm."PYEMPMAS" e
LEFT JOIN orbhrm."PYADDMAS" a
  ON a."EMPLCODE" = e."PYEMPCDE"
 AND a."ADDRTYPE" = 'AY001'   -- present address
WHERE UPPER(e."PYEMPNAM") LIKE '%NAHID%'
  AND UPPER(e."PYEMPNAM") LIKE '%CHOWDHURY%'
FETCH FIRST 1 ROW ONLY;
```
- **Total Rows Returned:**  rows
- **Total Columns Returned:**  columns 
- **Sample Data Row:** ` `

CLI: 
```shell
INFO:     127.0.0.1:54749 - "GET /api/v1/notifications/unread-count HTTP/1.1" 200 OK
2026-10-11 15:56:20 INFO     [app.modules.nl_query.intent.classifier] Intent decision | route=sql_query relation=new_topic source=lightweight escalations=- notes=- light=granite4.1:3b:valid:5055ms verifier=- prompt=intent-v4
2026-10-11 15:56:23 INFO     [app.modules.nl_query.context_builder] Table selection: 24 tables via fusion (document=30, heading=30, lexical=1) for: Do you know Nahid Chowdhury? Tell me about Nahid Chowdhury.
2026-10-11 15:56:24 INFO     [app.modules.nl_query.schema_graph] AGE join paths deduplicated: 30 edge(s) -> 6 unique for tables ['PYHEDASN', 'PYPCYCLE', 'PYADDMAS', 'PYEXTCUR', 'PYNOTIFICATION', 'PYTXEMHS', 'PYCODMAS', 'PYPRFMAS', 'PYHEDDIF', 'PYLEVDEF', 'PYACSUSR', 'PYLEVSTD'].
2026-10-11 15:56:27 INFO     [app.modules.nl_query.table_reranker] Re-rank promoted ['PYEMPMAS'] into the context for: Do you know Nahid Chowdhury? Tell me about Nahid Chowdhury.
2026-10-11 15:56:30 INFO     [app.modules.nl_query.knowledge_base.known_mistakes] Surfaced 3 known mistake(s) and 3 confirmed finding(s) for tables ['PYADDMAS', 'PYEXTCUR', 'PYNOTIFICATION', 'PYTXEMHS', 'PYCODMAS', 'PYPRFMAS', 'PYEMPMAS', 'PYHEDASN', 'PYPCYCLE', 'PYHEDDIF', 'PYLEVDEF', 'PYACSUSR'].
2026-10-11 15:56:30 INFO     [app.modules.nl_query.agent.nodes.sql_generator] Generating SQL via openai/gpt-oss-120b (retry=0, temperature=0.0, client=ChatOpenAI): Do you know Nahid Chowdhury? Tell me about Nahid Chowdhury.
2026-10-11 15:56:36 INFO     [app.modules.nl_query.agent.nodes.sql_generator] SQL generated — 950 chars in 1247 chunks (prompt 59939 chars, finish='stop').
2026-10-11 15:56:36 INFO     [app.modules.nl_query.agent.nodes.syntax_validator] Syntax validation passed.
2026-10-11 15:58:00 INFO     [app.modules.nl_query.agent.nodes.semantic_critic] Semantic critic: FAIL (attempt 1/1) — UNREQUESTED JOINS: The query joins PYCODMAS for status, category, designation, division, but the question only asked for information about Nahid Chowdhury, not these additional attributes.
2026-10-11 15:58:02 INFO     [app.modules.nl_query.knowledge_base.known_mistakes] Surfaced 3 known mistake(s) and 3 confirmed finding(s) for tables ['PYADDMAS', 'PYEXTCUR', 'PYNOTIFICATION', 'PYTXEMHS', 'PYCODMAS', 'PYPRFMAS', 'PYEMPMAS', 'PYHEDASN', 'PYPCYCLE', 'PYHEDDIF', 'PYLEVDEF', 'PYACSUSR'].
2026-10-11 15:58:02 INFO     [app.modules.nl_query.agent.nodes.sql_generator] Regenerating SQL with semantic-critic feedback.
2026-10-11 15:58:02 INFO     [app.modules.nl_query.agent.nodes.sql_generator] Generating SQL via openai/gpt-oss-120b (retry=0, temperature=0.0, client=ChatOpenAI): Do you know Nahid Chowdhury? Tell me about Nahid Chowdhury.
2026-10-11 15:58:06 INFO     [app.modules.nl_query.agent.nodes.sql_generator] SQL generated — 287 chars in 561 chunks (prompt 96033 chars, finish='stop').
2026-10-11 15:58:06 INFO     [app.modules.nl_query.agent.nodes.syntax_validator] Syntax validation passed.
2026-10-11 15:58:06 WARNING  [app.modules.nl_query.executor] Oracle SQL to execute:
SELECT "e"."PYEMPCDE" AS "EMPLOYEE_CODE", "e"."PYEMPNAM" AS "EMPLOYEE_NAME", "e"."PYEMPDOB" AS "DATE_OF_BIRTH", "e"."PYJOINDT" AS "JOIN_DATE", "e"."PYCOMCDE" AS "COMPANY_CODE" FROM "ORBHRM"."PYEMPMAS" "e" WHERE UPPER("e"."PYEMPNAM") LIKE '%NAHID%' AND UPPER("e"."PYEMPNAM") LIKE '%CHOWDHURY%'
2026-10-11 15:58:14 INFO     [app.modules.nl_query.executor] Oracle query done in 7899ms — 1 rows.

----------------------------------------------------------------------------------

INFO:     127.0.0.1:60574 - "GET /api/v1/insights/?limit=10&offset=0 HTTP/1.1" 200 OK
2026-10-11 16:45:13 INFO     [app.modules.nl_query.intent.classifier] Intent decision | route=sql_query relation=refinement source=verifier escalations=model_requested_clarification,cautious_relation:correction notes=- light=granite4.1:3b:valid:5095ms verifier=openai/gpt-oss-20b:valid:17376ms prompt=intent-v4
2026-10-11 16:45:14 INFO     [app.modules.nl_query.agent.nodes.table_selector] Retrieval uses the topic question for a refinement turn.
INFO:     127.0.0.1:62737 - "GET /api/v1/notifications/unread-count HTTP/1.1" 200 OK
2026-10-11 16:45:15 INFO     [app.modules.nl_query.context_builder] Table selection: 24 tables via fusion (document=30, heading=30, lexical=12) for: I am referring to Nahid Chowdhury. Previously you have told me about him. Now I 
2026-10-11 16:45:17 INFO     [app.modules.nl_query.context_builder] Table selection: 24 tables via fusion (document=30, heading=30, lexical=12) for: I need all the details that I just mentioned.
I am referring to Nahid Chowdhury.
2026-10-11 16:45:17 INFO     [app.modules.nl_query.schema_graph] AGE path query for PYCODMAS <-> PYLEVDTL hit the 20-row limit — re-resolving by hop bound so the shortest path cannot be truncated away.
2026-10-11 16:45:18 INFO     [app.modules.nl_query.schema_graph] AGE join paths deduplicated: 79 edge(s) -> 11 unique for tables ['PYPRFMAS', 'PYEMPMAS', 'PYCODMAS', 'PYADDMAS', 'PYEXTCUR', 'PYLEVDTL', 'PYGRWHDR', 'PYATNLOG', 'PYLEVBAL', 'PYLEVMST', 'PYHEDASN', 'PYHEDDIF'].
2026-10-11 16:45:24 INFO     [app.modules.code_domains.retrieval] Value grounding: 5 code domain(s) ['CT@0.346', 'FD@0.335', 'XX@0.330', 'JB@0.316', 'EL@0.315'], 0 resolved term(s) [], appended tables []
2026-10-11 16:45:26 INFO     [app.modules.nl_query.knowledge_base.known_mistakes] Surfaced 3 known mistake(s) and 3 confirmed finding(s) for tables ['PYPRFMAS', 'PYEMPMAS', 'PYCODMAS', 'PYADDMAS', 'PYEXTCUR', 'PYLEVDTL', 'PYGRWHDR', 'PYATNLOG', 'PYLEVBAL', 'PYLEVMST', 'PYHEDDIF', 'PYHEDASN'].
2026-10-11 16:45:26 INFO     [app.modules.nl_query.agent.nodes.sql_generator] Generating SQL via openai/gpt-oss-120b (retry=0, temperature=0.0, client=ChatOpenAI): I am referring to Nahid Chowdhury. Previously you have told me about him. Now I 
2026-10-11 16:45:36 INFO     [app.modules.nl_query.agent.nodes.sql_generator] SQL generated — 1593 chars in 780 chunks (prompt 87905 chars, finish='stop').
2026-10-11 16:45:36 INFO     [app.modules.nl_query.agent.nodes.syntax_validator] Syntax validation passed.
INFO:     127.0.0.1:60470 - "GET /api/v1/notifications/unread-count HTTP/1.1" 200 OK
INFO:     127.0.0.1:57540 - "GET /api/v1/notifications/unread-count HTTP/1.1" 200 OK
2026-10-11 16:46:55 INFO     [app.modules.nl_query.agent.nodes.semantic_critic] Semantic critic: pass.
2026-10-11 16:46:55 WARNING  [app.modules.nl_query.executor] Oracle SQL to execute:
SELECT "e"."PYEMPCDE" AS "EMPLOYEE_CODE", "e"."PYEMPNAM" AS "EMPLOYEE_NAME", "a"."ADDRTYPE" AS "ADDRESS_TYPE", "a"."ADDRCITY" AS "ADDRESS_CITY", "a"."ADDRLN01" AS "ADDRESS_LINE1", (SELECT LISTAGG("p"."REMARKS2", ', ') WITHIN GROUP (ORDER BY "p"."LEVLCODE") FROM "ORBHRM"."PYPRFMAS" "p" WHERE "p"."EMPLCODE" = "e"."PYEMPCDE" AND "p"."PROFCATG" = 'PCEDN') AS "EDUCATION", (SELECT LISTAGG("p"."REMARKS1" || ' - ' || "p"."REMARKS2", '; ') WITHIN GROUP (ORDER BY "p"."LEVLCODE") FROM "ORBHRM"."PYPRFMAS" "p" WHERE "p"."EMPLCODE" = "e"."PYEMPCDE" AND "p"."PROFCATG" = 'PCEXP') AS "PRIOR_EXPERIENCE", (SELECT COUNT(*) FROM "ORBHRM"."PYLEVDTL" "l" WHERE "l"."PYEMPCDE" = "e"."PYEMPCDE") AS "TOTAL_LEAVE_APPLICATIONS", (SELECT LISTAGG("c"."ACTVDESC" || ': S=' || "c"."SPEAKFLG" || ' R=' || "c"."READFLAG" || ' W=' || "c"."WRITEFLG" || ' L=' || "c"."LISTNFLG", '; ') WITHIN GROUP (ORDER BY "c"."ACTVCODE") FROM "ORBHRM"."PYEXTCUR" "c" WHERE "c"."COMPCODE" = "e"."PYCOMCDE" AND "c"."EMPLCODE" = "e"."PYEMPCDE" AND "c"."ACTVCODE" LIKE 'LG%') AS "LANGUAGE_PROFICIENCY", (SELECT "hd"."PYDIVCDE" || ' (' || "asn"."PYASNNAM" || ')' FROM "ORBHRM"."PYHEDDIF" "hd" JOIN "ORBHRM"."PYHEDASN" "asn" ON "asn"."PYDIFCDE" = "hd"."PYFUNDES" WHERE "hd"."PYEMPCDE" = "e"."PYEMPCDE" AND "hd"."PYEXPDTE" IS NULL AND UPPER("asn"."PYASNNAM") LIKE '%HEAD%') AS "CURRENT_HEADSHIP" FROM "ORBHRM"."PYEMPMAS" "e" LEFT JOIN "ORBHRM"."PYADDMAS" "a" ON "a"."EMPLCODE" = "e"."PYEMPCDE" AND "a"."ADDRTYPE" = 'AY001' /* present address */ WHERE UPPER("e"."PYEMPNAM") LIKE '%NAHID%' AND UPPER("e"."PYEMPNAM") LIKE '%CHOWDHURY%' FETCH FIRST 1 ROWS ONLY
2026-10-11 16:46:55 INFO     [app.core.datasource_pool] Opened new oracle connection pool for datasource ea1c2e5e-cfd2-4395-a7f3-da73d2150dbd (min=1, max=10)
```

#### 36. "How many leaves did employee X take from dates DD-MM-YYYY to DD-MM-YYYY?" - FAIL
```sql
WITH target_employee AS (
  SELECT PYEMPCDE, PYEMPNAM FROM PYEMPMAS
  WHERE PYCOMCDE = '200' AND UPPER(TRIM(PYEMPNAM)) = UPPER(TRIM('Mohammad Nazim Ullah'))
)
SELECT
  PYEMPNAM,
  SUM(
    LEAST(l.PYCLSDTE, TO_DATE('2024-12-31','YYYY-MM-DD'))
    - GREATEST(l.PYSTRDTE, TO_DATE('2024-01-01','YYYY-MM-DD'))
    + 1
  ) AS leave_days_taken
FROM PYLEVAPR l
JOIN target_employee t ON t.PYEMPCDE = l.PYEMPCDE
WHERE l.PYSTRDTE <= TO_DATE('2024-12-31','YYYY-MM-DD')
  AND l.PYCLSDTE >= TO_DATE('2024-01-01','YYYY-MM-DD')
GROUP BY t.PYEMPNAM;
```
- **Total Rows Returned:** 1 rows
- **Total Columns Returned:** 2 columns 
- **Sample Data Row:** `|PYEMPNAM|LEAVE_DAYS_TAKEN||Mohammad Nazim Ullah|8|`

Generated SQL: 
```SQL
SELECT
  COUNT(*) AS "LEAVES_TAKEN_2023"
FROM orbhrm."PYLEVAPR" a
JOIN orbhrm."PYEMPMAS" e
  ON e."PYCOMCDE" = a."PYCOMCDE" AND e."PYEMPCDE" = a."PYEMPCDE"
WHERE
  UPPER(e."PYEMPNAM") LIKE '%NAHID%'
  AND UPPER(e."PYEMPNAM") LIKE '%CHOWDHURY%'
  AND a."PYSTRDTE" >= TO_DATE('2023-01-01', 'YYYY-MM-DD')
  AND a."PYCLSDTE" <= TO_DATE('2023-12-31', 'YYYY-MM-DD')
```
- **Total Rows Returned:**  rows
- **Total Columns Returned:**  columns 
- **Sample Data Row:** ` `

CLI: 
```shell
INFO:     127.0.0.1:51369 - "GET /api/v1/notifications/unread-count HTTP/1.1" 200 OK
2026-10-11 16:49:16 INFO     [app.modules.nl_query.intent.classifier] Intent decision | route=sql_query relation=refinement source=lightweight escalations=- notes=- light=granite4.1:3b:valid:6010ms verifier=- prompt=intent-v4
2026-10-11 16:49:16 INFO     [app.modules.nl_query.agent.nodes.table_selector] Retrieval uses the topic question for a refinement turn.
2026-10-11 16:49:18 INFO     [app.modules.nl_query.context_builder] Table selection: 24 tables via fusion (document=30, heading=30, lexical=12) for: How many leaves did Nahid Chowdhury take from 1st January 2023 to 31st December 
2026-10-11 16:49:19 INFO     [app.modules.nl_query.context_builder] Table selection: 24 tables via fusion (document=30, heading=30, lexical=12) for: I need all the details that I just mentioned.
How many leaves did Nahid Chowdhur
2026-10-11 16:49:20 INFO     [app.modules.nl_query.schema_graph] AGE path query for PYLEVDTL <-> PYCODMAS hit the 20-row limit — re-resolving by hop bound so the shortest path cannot be truncated away.
2026-10-11 16:49:21 INFO     [app.modules.nl_query.schema_graph] AGE path query for PYLEVDTL <-> ABSENT_APPROVAL_APPLICATION hit the 20-row limit — re-resolving by hop bound so the shortest path cannot be truncated away.
2026-10-11 16:49:21 INFO     [app.modules.nl_query.schema_graph] AGE path query for PYCODMAS <-> ABSENT_APPROVAL_APPLICATION hit the 20-row limit — re-resolving by hop bound so the shortest path cannot be truncated away.
2026-10-11 16:49:21 INFO     [app.modules.nl_query.schema_graph] AGE join paths deduplicated: 70 edge(s) -> 11 unique for tables ['PYLEVMST', 'PYLEVBAL', 'PYLEVDTL', 'PYLEVPRO', 'PYLEVDEF', 'PYGRWHDR', 'PYLEVAPR', 'PYLFADUE', 'PYCODMAS', 'ABSENT_APPROVAL_APPLICATION', 'PYHOLTAB', 'PYLFAMPR'].
2026-10-11 16:49:25 INFO     [app.modules.nl_query.table_reranker] Re-rank promoted ['PYEMPMAS'] into the context for: I need all the details that I just mentioned.
How many leaves did Nahi
2026-10-11 16:49:27 INFO     [app.modules.nl_query.knowledge_base.known_mistakes] Surfaced 3 known mistake(s) and 3 confirmed finding(s) for tables ['PYLEVMST', 'PYLEVBAL', 'PYLEVDTL', 'PYLEVPRO', 'PYGRWHDR', 'PYLEVAPR', 'PYLFADUE', 'PYCODMAS', 'ABSENT_APPROVAL_APPLICATION', 'PYEMPMAS', 'PYLEVDEF', 'PYHOLTAB'].
2026-10-11 16:49:27 INFO     [app.modules.nl_query.agent.nodes.sql_generator] Generating SQL via openai/gpt-oss-120b (retry=0, temperature=0.0, client=ChatOpenAI): How many leaves did Nahid Chowdhury take from 1st January 2023 to 31st December 
2026-10-11 16:49:33 INFO     [app.modules.nl_query.agent.nodes.sql_generator] SQL generated — 326 chars in 233 chunks (prompt 81501 chars, finish='stop').
2026-10-11 16:49:33 INFO     [app.modules.nl_query.agent.nodes.syntax_validator] Syntax validation passed.
INFO:     connection closed
2026-10-11 16:50:45 INFO     [app.modules.chat.socket_handlers] Socket.IO disconnected: sid=V2M40D4BbSdaY-V6AAAD
INFO:     ('127.0.0.1', 51770) - "WebSocket /socket.io/?EIO=4&transport=websocket" [accepted]
INFO:     connection open
2026-10-11 16:50:49 INFO     [app.modules.chat.socket_handlers] Socket.IO connected: sid=AR5eszYivcmiSMxFAAAF user=97ab05e6-8f47-4154-96b7-f6ec3bb71213
INFO:     127.0.0.1:62318 - "GET /api/v1/chat/conversations/2bc66bec-4460-42b4-a408-e92bba57d7eb?limit=5 HTTP/1.1" 200 OK
2026-10-11 16:51:00 INFO     [app.modules.nl_query.agent.nodes.semantic_critic] Semantic critic: pass.
2026-10-11 16:51:00 WARNING  [app.modules.nl_query.executor] Oracle SQL to execute:
SELECT COUNT(*) AS "LEAVES_TAKEN_2023" FROM "ORBHRM"."PYLEVAPR" "a" JOIN "ORBHRM"."PYEMPMAS" "e" ON "e"."PYCOMCDE" = "a"."PYCOMCDE" AND "e"."PYEMPCDE" = "a"."PYEMPCDE" WHERE UPPER("e"."PYEMPNAM") LIKE '%NAHID%' AND UPPER("e"."PYEMPNAM") LIKE '%CHOWDHURY%' AND "a"."PYSTRDTE" >= TO_DATE('2023-01-01', 'YYYY-MM-DD') AND "a"."PYCLSDTE" <= TO_DATE('2023-12-31', 'YYYY-MM-DD')
2026-10-11 16:51:05 INFO     [app.modules.nl_query.executor] Oracle query done in 4684ms — 1 rows.
2026-10-11 16:51:08 INFO     [app.modules.nl_query.data_quality] Data-quality caveat(s) for executed SQL: ['PYEMPMAS.MOTHRNAM', 'PYEMPMAS.PYBASPAY', 'PYEMPMAS.PYMARTST', 'PYEMPMAS.PYSCQFLG', 'PYEMPMAS.PYSCQTYP']
```

#### 37. "How many working hours are there between dates DD-MM-YYYY to DD-MM-YYYY?" - FAIL
```sql
WITH cal AS (
    SELECT TO_DATE('01-01-2023','DD-MM-YYYY') + LEVEL - 1 AS cal_date
    FROM dual
    CONNECT BY TO_DATE('01-01-2023','DD-MM-YYYY') + LEVEL - 1 <= TO_DATE('31-12-2023','DD-MM-YYYY')
),
sched_days AS (
    SELECT cal_date FROM cal c
    WHERE NOT EXISTS (
            SELECT 1 FROM PYWKNMAS w
            WHERE w.PYCOMCDE = '200' AND w.STATUS = 'A'
              AND c.cal_date BETWEEN w.EFFDTFROM AND w.EFFDTTO
              AND TRIM(UPPER(TO_CHAR(c.cal_date,'FMDAY'))) = w.PYWEEKEND
          )
      AND NOT EXISTS (
            SELECT 1 FROM PYHOLTAB h
            WHERE h.PYCOMCDE = '200' AND h.PYHOLDTE = c.cal_date
          )
)
SELECT ROUND(SUM(
         (TO_NUMBER(SUBSTR(s.PYENDTIM,1,2)) + TO_NUMBER(SUBSTR(s.PYENDTIM,3,2))/60)
       - (TO_NUMBER(SUBSTR(s.PYSTRTIM,1,2)) + TO_NUMBER(SUBSTR(s.PYSTRTIM,3,2))/60)
       ), 2) AS scheduled_working_hours
FROM sched_days d
JOIN PYATTSDL s
  ON s.PYCOMCDE  = '200'
 AND s.PYSDLCDE  = 'SC001'      -- default; see caveat
 AND s.PYVLDFLG  = 'Y'
 AND d.cal_date BETWEEN s.PYSTRDTE AND s.PYENDDTE;
```
- **Total Rows Returned:** 1 rows
- **Total Columns Returned:** 1 columns 
- **Sample Data Row:** `|SCHEDULED_WORKING_HOURS||2028|`

Generated SQL: 
```SQL
SELECT
  SUM("PYATNHRS") AS "TOTAL_WORKING_HOURS_2023"
FROM orbhrm."PYDLYATN"
WHERE "PYATNDTE" >= TO_DATE('2023-01-01', 'YYYY-MM-DD')
  AND "PYATNDTE" <= TO_DATE('2023-12-31', 'YYYY-MM-DD');
```
- **Total Rows Returned:**  rows
- **Total Columns Returned:**  columns 
- **Sample Data Row:** ` `

CLI: 
```shell
INFO:     127.0.0.1:63224 - "GET /api/v1/chat/conversations?limit=21 HTTP/1.1" 200 OK
2026-10-11 17:22:03 INFO     [app.modules.nl_query.intent.classifier] Intent decision | route=sql_query relation=refinement source=lightweight escalations=- notes=- light=granite4.1:3b:valid:4820ms verifier=- prompt=intent-v4
2026-10-11 17:22:03 INFO     [app.modules.nl_query.agent.nodes.table_selector] Retrieval uses the topic question for a refinement turn.
2026-10-11 17:22:15 INFO     [app.modules.nl_query.context_builder] Table selection: 24 tables via fusion (document=30, heading=30, lexical=12) for: How many working hours are there between 1st January 2023 to 31st December 2023?
2026-10-11 17:22:16 INFO     [app.modules.nl_query.context_builder] Table selection: 24 tables via fusion (document=30, heading=30, lexical=12) for: How many working days are there between 1st January 2023 to 31st December 2023?

2026-10-11 17:22:17 INFO     [app.modules.nl_query.schema_graph] AGE join paths deduplicated: 42 edge(s) -> 7 unique for tables ['PYPCYCLE', 'PYWKNMAS', 'PYDLYATN', 'PYATTSDL', 'PYATNLOG', 'PYLATDTL', 'PYVRTRNS', 'PYHOLTAB', 'PYSALHLD', 'PYTEMLAT', 'PYSUMATN_LOG', 'PYCODMAS'].
2026-10-11 17:22:21 INFO     [app.modules.nl_query.knowledge_base.known_mistakes] Surfaced 3 known mistake(s) and 3 confirmed finding(s) for tables ['PYDLYATN', 'PYATNLOG', 'PYLATDTL', 'PYVRTRNS', 'PYTEMLAT', 'PYSUMATN_LOG', 'PYCODMAS', 'PYEMPMAS', 'PYHOLTAB', 'PYWKNMAS', 'PYPCYCLE', 'PYATTSDL'].
2026-10-11 17:22:22 INFO     [app.modules.nl_query.agent.nodes.sql_generator] Generating SQL via openai/gpt-oss-120b (retry=0, temperature=0.0, client=ChatOpenAI): How many working hours are there between 1st January 2023 to 31st December 2023?
2026-10-11 17:22:30 INFO     [app.modules.nl_query.agent.nodes.sql_generator] SQL generated — 643 chars in 321 chunks (prompt 75440 chars, finish='stop').
2026-10-11 17:22:30 INFO     [app.modules.nl_query.agent.nodes.syntax_validator] Syntax validation passed.
2026-10-11 17:23:24 INFO     [app.modules.nl_query.agent.nodes.semantic_critic] Semantic critic: FAIL (attempt 1/1) — Unrequested filter: excludes weekend days and holidays for company code '200'.
2026-10-11 17:23:25 INFO     [app.modules.nl_query.knowledge_base.known_mistakes] Surfaced 3 known mistake(s) and 3 confirmed finding(s) for tables ['PYDLYATN', 'PYATNLOG', 'PYLATDTL', 'PYVRTRNS', 'PYTEMLAT', 'PYSUMATN_LOG', 'PYCODMAS', 'PYEMPMAS', 'PYHOLTAB', 'PYWKNMAS', 'PYPCYCLE', 'PYATTSDL'].
2026-10-11 17:23:25 INFO     [app.modules.nl_query.agent.nodes.sql_generator] Regenerating SQL with semantic-critic feedback.
2026-10-11 17:23:25 INFO     [app.modules.nl_query.agent.nodes.sql_generator] Generating SQL via openai/gpt-oss-120b (retry=0, temperature=0.0, client=ChatOpenAI): How many working hours are there between 1st January 2023 to 31st December 2023?
2026-10-11 17:23:28 INFO     [app.modules.nl_query.agent.nodes.sql_generator] SQL generated — 190 chars in 155 chunks (prompt 119497 chars, finish='stop').
2026-10-11 17:23:28 INFO     [app.modules.nl_query.agent.nodes.syntax_validator] Syntax validation passed.
2026-10-11 17:25:04 INFO     [app.modules.nl_query.agent.nodes.semantic_critic] Semantic critic: pass.
2026-10-11 17:25:04 INFO     [app.modules.nl_query.agent.nodes.semantic_critic] Semantic critic re-check: revision CONFIRMED fixed (1 finding(s)).
2026-10-11 17:25:04 INFO     [app.modules.nl_query.knowledge_base.known_mistakes] Recorded 1 confirmed critic finding(s) for ea1c2e5e-cfd2-4395-a7f3-da73d2150dbd/orbhrm.
2026-10-11 17:25:04 WARNING  [app.modules.nl_query.executor] Oracle SQL to execute:
SELECT SUM("PYATNHRS") AS "TOTAL_WORKING_HOURS_2023" FROM "ORBHRM"."PYDLYATN" WHERE "PYATNDTE" >= TO_DATE('2023-01-01', 'YYYY-MM-DD') AND "PYATNDTE" <= TO_DATE('2023-12-31', 'YYYY-MM-DD')
2026-10-11 17:25:06 INFO     [app.modules.nl_query.executor] Oracle query done in 1688ms — 1 rows.
```

#### 38. "Break down all of Era's employees down by gender. How many are males and how may are females?" - PASS
```sql
SELECT e.PYEMPSEX, COUNT(*) AS employee_count
FROM PYEMPMAS e
JOIN PYCODMAS c
  ON c.PYHDRCDE || c.PYSOFCDE = e.PYSTATUS
 AND c.PYHDRCDE = 'ST'
 AND c.PYCOMCDE = '999'
WHERE e.PYCOMCDE = '200'
  AND c.PYDOPPRO = 'Y'
GROUP BY e.PYEMPSEX;
```
- **Total Rows Returned:** 2 rows
- **Total Columns Returned:** 2 columns 
- **Sample Data Row:** `|PYEMPSEX|EMPLOYEE_COUNT||M|130||F|36|`

Generated SQL: 
```SQL
SELECT
  CASE UPPER(e."PYEMPSEX")
    WHEN 'M' THEN 'Male'
    WHEN 'F' THEN 'Female'
    ELSE 'Other'
  END AS "GENDER",
  COUNT(*) AS "EMPLOYEE_COUNT"
FROM orbhrm."PYEMPMAS" e
JOIN orbhrm."PYCODMAS" s
  ON s."PYHDRCDE" = 'ST'
  AND s."PYHDRCDE" || s."PYSOFCDE" = e."PYSTATUS"
  AND s."PYDOPPRO" = 'Y'
WHERE e."PYCOMCDE" = '200'
GROUP BY CASE UPPER(e."PYEMPSEX")
  WHEN 'M' THEN 'Male'
  WHEN 'F' THEN 'Female'
  ELSE 'Other'
END
ORDER BY "GENDER";
```
- **Total Rows Returned:**  rows
- **Total Columns Returned:**  columns 
- **Sample Data Row:** ` `

CLI: 
```shell
2026-10-11 17:26:30 INFO     [app.modules.nl_query.intent.classifier] Intent decision | route=sql_query relation=new_topic source=lightweight escalations=- notes=- light=granite4.1:3b:valid:4252ms verifier=- prompt=intent-v4
2026-10-11 17:26:31 INFO     [app.modules.nl_query.context_builder] Table selection: 24 tables via fusion (document=30, heading=30, lexical=12) for: Break down all of Era's employees down by gender. How many are males and how may
2026-10-11 17:26:32 INFO     [app.modules.nl_query.schema_graph] AGE join paths deduplicated: 80 edge(s) -> 10 unique for tables ['PYEMPMAS', 'PYATNYER', 'PYGRWHDR', 'PYLEVMST', 'PYATNLOG', 'PYPRFMAS', 'PYADDMAS', 'PYACSUSR', 'PYDLYATN', 'PYHEDDIF', 'PYFNDPRF', 'PYLEVDTL'].
2026-10-11 17:26:33 INFO     [app.modules.code_domains.retrieval] Value grounding: 1 code domain(s) ['SX@0.309'], 0 resolved term(s) [], appended tables ['PYCODMAS']
2026-10-11 17:26:35 INFO     [app.modules.nl_query.knowledge_base.known_mistakes] Surfaced 3 known mistake(s) and 3 confirmed finding(s) for tables ['PYEMPMAS', 'PYATNYER', 'PYGRWHDR', 'PYLEVMST', 'PYATNLOG', 'PYPRFMAS', 'PYADDMAS', 'PYDLYATN', 'PYFNDPRF', 'PYLEVDTL', 'PYACSUSR', 'PYHEDDIF', 'PYCODMAS'].
2026-10-11 17:26:35 INFO     [app.modules.nl_query.agent.nodes.sql_generator] Generating SQL via openai/gpt-oss-120b (retry=0, temperature=0.0, client=ChatOpenAI): Break down all of Era's employees down by gender. How many are males and how may
INFO:     127.0.0.1:61150 - "GET /api/v1/notifications/unread-count HTTP/1.1" 200 OK
2026-10-11 17:26:52 INFO     [app.modules.nl_query.agent.nodes.sql_generator] SQL generated — 449 chars in 532 chunks (prompt 80005 chars, finish='stop').
2026-10-11 17:26:52 INFO     [app.modules.nl_query.agent.nodes.syntax_validator] Syntax validation passed.
INFO:     127.0.0.1:56893 - "GET /api/v1/notifications/unread-count HTTP/1.1" 200 OK
INFO:     127.0.0.1:55430 - "GET /api/v1/notifications/unread-count HTTP/1.1" 200 OK
2026-10-11 17:28:16 INFO     [app.modules.nl_query.agent.nodes.semantic_critic] Semantic critic: pass.
2026-10-11 17:28:17 WARNING  [app.modules.nl_query.executor] Oracle SQL to execute:
SELECT CASE UPPER("e"."PYEMPSEX") WHEN 'M' THEN 'Male' WHEN 'F' THEN 'Female' ELSE 'Other' END AS "GENDER", COUNT(*) AS "EMPLOYEE_COUNT" FROM "ORBHRM"."PYEMPMAS" "e" JOIN "ORBHRM"."PYCODMAS" "s" ON "s"."PYHDRCDE" = 'ST' AND "s"."PYHDRCDE" || "s"."PYSOFCDE" = "e"."PYSTATUS" AND "s"."PYDOPPRO" = 'Y' WHERE "e"."PYCOMCDE" = '200' GROUP BY CASE UPPER("e"."PYEMPSEX") WHEN 'M' THEN 'Male' WHEN 'F' THEN 'Female' ELSE 'Other' END ORDER BY "GENDER"
2026-10-11 17:28:18 INFO     [app.modules.nl_query.executor] Oracle query done in 540ms — 2 rows.
2026-10-11 17:28:20 WARNING  [app.modules.nl_query.visualization_builder] Viz-type pick returned '', not in candidates ['pie_chart', 'bar_chart', 'data_table'] — using first.
2026-10-11 17:28:21 INFO     [app.modules.nl_query.data_quality] Data-quality caveat(s) for executed SQL: ['PYEMPMAS.MOTHRNAM', 'PYEMPMAS.PYBASPAY', 'PYEMPMAS.PYMARTST', 'PYEMPMAS.PYSCQFLG', 'PYEMPMAS.PYSCQTYP']
```

#### 39. "How many working days are between 01-01-2023 and 31-12-2023?" - PASS
```sql
SELECT COUNT(*) AS working_days
FROM (
  SELECT TO_DATE('01-01-2023','DD-MM-YYYY') + LEVEL - 1 AS cal_date
  FROM DUAL
  CONNECT BY LEVEL <= (TO_DATE('31-12-2023','DD-MM-YYYY') - TO_DATE('01-01-2023','DD-MM-YYYY') + 1)
) days
WHERE TO_CHAR(cal_date, 'DY', 'NLS_DATE_LANGUAGE=ENGLISH') NOT IN ('FRI','SAT')
  AND cal_date NOT IN (
    SELECT PYHOLDTE FROM PYHOLTAB WHERE PYCOMCDE = '200'
  );
```
- **Total Rows Returned:** 1 rows
- **Total Columns Returned:** 1 columns 
- **Sample Data Row:** `|WORKING_DAYS||237|`

Generated SQL: 
```SQL
SELECT
  COUNT(*) AS "WORKING_DAYS_2023"
FROM (
  SELECT
    TRUNC(TO_DATE('2023-01-01', 'YYYY-MM-DD') + LEVEL - 1) AS "CAL_DATE"
  FROM DUAL
  CONNECT BY LEVEL <= TRUNC(TO_DATE('2023-12-31', 'YYYY-MM-DD'), 'DD') - TRUNC(TO_DATE('2023-01-01', 'YYYY-MM-DD'), 'DD') + 1
) d
WHERE
  NOT EXISTS(
    SELECT
      1
    FROM orbhrm."PYWKNMAS" wk
    WHERE
      wk."PYCOMCDE" = '200' AND wk."PYWEEKEND" = UPPER(TO_CHAR(d."CAL_DATE", 'FMDAY'))
  )
  AND NOT EXISTS(
    SELECT
      1
    FROM orbhrm."PYHOLTAB" h
    WHERE
      h."PYCOMCDE" = '200' AND h."PYHOLDTE" = d."CAL_DATE"
  )
```
- **Total Rows Returned:**  rows
- **Total Columns Returned:**  columns 
- **Sample Data Row:** ` `

CLI: 
```shell
INFO:     127.0.0.1:55722 - "GET /api/v1/nl-query/ea1c2e5e-cfd2-4395-a7f3-da73d2150dbd/suggestions?schema_name=orbhrm&limit=4 HTTP/1.1" 200 OK
2026-10-11 17:14:56 INFO     [app.modules.nl_query.intent.classifier] Intent decision | route=sql_query relation=new_topic source=verifier escalations=inconsistent:previous_result_without_operation notes=- light=granite4.1:3b:valid:5287ms verifier=openai/gpt-oss-20b:valid:15898ms prompt=intent-v4
2026-10-11 17:15:07 INFO     [app.modules.nl_query.context_builder] Table selection: 24 tables via fusion (document=30, heading=30, lexical=12) for: How many working days are there between 1st January 2023 to 31st December 2023?
2026-10-11 17:15:07 INFO     [app.modules.nl_query.schema_graph] AGE join paths deduplicated: 56 edge(s) -> 8 unique for tables ['PYWKNMAS', 'PYPCYCLE', 'PYLATDTL', 'PYHOLTAB', 'PYDLYATN', 'PYTEMLAT', 'PYATNYER', 'PYCODMAS', 'PYATTSDL', 'PYACSENY', 'PYATNLOG', 'PYLEVBAL'].
2026-10-11 17:15:12 INFO     [app.modules.nl_query.knowledge_base.known_mistakes] Surfaced 3 known mistake(s) and 3 confirmed finding(s) for tables ['PYLATDTL', 'PYDLYATN', 'PYTEMLAT', 'PYATNYER', 'PYCODMAS', 'PYACSENY', 'PYATNLOG', 'PYLEVBAL', 'PYEMPMAS', 'PYHOLTAB', 'PYWKNMAS', 'PYPCYCLE'].
2026-10-11 17:15:12 INFO     [app.modules.nl_query.agent.nodes.sql_generator] Generating SQL via openai/gpt-oss-120b (retry=0, temperature=0.0, client=ChatOpenAI): How many working days are there between 1st January 2023 to 31st December 2023?
2026-10-11 17:15:30 INFO     [app.modules.nl_query.agent.nodes.sql_generator] SQL generated — 564 chars in 243 chunks (prompt 74783 chars, finish='stop').
2026-10-11 17:15:30 INFO     [app.modules.nl_query.agent.nodes.syntax_validator] Syntax validation passed.
2026-10-11 17:17:39 INFO     [app.core.datasource_pool] Closed connection pool for datasource ea1c2e5e-cfd2-4395-a7f3-da73d2150dbd
2026-10-11 17:17:39 INFO     [app.core.datasource_pool] Idle-pool reaper closed 1 unused datasource pool(s).
2026-10-11 17:19:33 INFO     [app.modules.nl_query.agent.nodes.semantic_critic] Semantic critic: pass.
2026-10-11 17:19:33 WARNING  [app.modules.nl_query.executor] Oracle SQL to execute:
SELECT COUNT(*) AS "WORKING_DAYS_2023" FROM (SELECT TRUNC(TO_DATE('2023-01-01', 'YYYY-MM-DD') + LEVEL - 1) AS "CAL_DATE" FROM DUAL CONNECT BY LEVEL <= TRUNC(TO_DATE('2023-12-31', 'YYYY-MM-DD'), 'DD') - TRUNC(TO_DATE('2023-01-01', 'YYYY-MM-DD'), 'DD') + 1) "d" WHERE NOT EXISTS(SELECT 1 FROM "ORBHRM"."PYWKNMAS" "wk" WHERE "wk"."PYCOMCDE" = '200' AND "wk"."PYWEEKEND" = UPPER(TO_CHAR("d"."CAL_DATE", 'FMDAY'))) AND NOT EXISTS(SELECT 1 FROM "ORBHRM"."PYHOLTAB" "h" WHERE "h"."PYCOMCDE" = '200' AND "h"."PYHOLDTE" = "d"."CAL_DATE")
2026-10-11 17:19:33 INFO     [app.core.datasource_pool] Opened new oracle connection pool for datasource ea1c2e5e-cfd2-4395-a7f3-da73d2150dbd (min=1, max=10)
2026-10-11 17:19:34 INFO     [app.modules.nl_query.executor] Oracle query done in 577ms — 1 rows.
```

#### 40. "Distinct types of leaves taken from DD-MM-YYYY to DD-MM-YYYY" - PASS
```sql
WITH target_employee AS (
  SELECT PYEMPCDE FROM PYEMPMAS
  WHERE PYCOMCDE = '200' AND UPPER(TRIM(PYEMPNAM)) = UPPER(TRIM('rahat ahmed'))
)
SELECT COUNT(DISTINCT l.PYLEVTYP) AS distinct_leave_types
FROM PYLEVAPR l
JOIN target_employee t ON t.PYEMPCDE = l.PYEMPCDE
WHERE l.PYSTRDTE <= TO_DATE('31-12-2024','DD-MM-YYYY')
  AND l.PYCLSDTE >= TO_DATE('01-01-2024','DD-MM-YYYY');
```
- **Total Rows Returned:** 1 rows
- **Total Columns Returned:** 1 columns 
- **Sample Data Row:** `|DISTINCT_LEAVE_TYPES||4|`

Generated SQL: 
```SQL
SELECT
  COUNT(DISTINCT a."PYLEVTYP") AS "DISTINCT_LEAVE_TYPES_TAKEN_2024"
FROM orbhrm."PYLEVAPR" a
JOIN orbhrm."PYEMPMAS" e
  ON e."PYCOMCDE" = a."PYCOMCDE" AND e."PYEMPCDE" = a."PYEMPCDE"
WHERE
  UPPER(e."PYEMPNAM") LIKE '%NAHID%'
  AND UPPER(e."PYEMPNAM") LIKE '%CHOWDHURY%'
  AND a."PYFRMDTE" >= TO_DATE('2024-01-01', 'YYYY-MM-DD')
  AND a."PYFRMDTE" <= TO_DATE('2024-12-31', 'YYYY-MM-DD')
```
- **Total Rows Returned:**  rows
- **Total Columns Returned:**  columns 
- **Sample Data Row:** ` `

CLI: 
```shell
INFO:     127.0.0.1:64879 - "GET /api/v1/notifications/unread-count HTTP/1.1" 200 OK
2026-10-12 12:21:57 INFO     [app.modules.nl_query.intent.classifier] Intent decision | route=sql_query relation=new_topic source=verifier escalations=lightweight_timeout notes=- light=granite4.1:3b:timeout:12691ms verifier=openai/gpt-oss-20b:valid:6785ms prompt=intent-v4
2026-10-12 12:22:08 INFO     [app.modules.nl_query.context_builder] Table selection: 24 tables via fusion (document=30, heading=30, lexical=12) for: Tell me how many distinct types of leaves Nahid Chowdhury took from 1st January 
2026-10-12 12:22:08 INFO     [app.modules.nl_query.schema_graph] AGE path query for PYLEVDTL <-> PYCODMAS hit the 20-row limit — re-resolving by hop bound so the shortest path cannot be truncated away.
2026-10-12 12:22:09 INFO     [app.modules.nl_query.schema_graph] AGE join paths deduplicated: 79 edge(s) -> 11 unique for tables ['PYLEVDTL', 'PYLEVBAL', 'PYLEVMST', 'PYLEVPRO', 'PYLEVSTP', 'PYCODMAS', 'PYLFADUE', 'PYLEVAPR', 'PYEMPMAS', 'PYGRWHDR', 'PYLONADV', 'PYPCYCLE'].
2026-10-12 12:22:21 INFO     [app.modules.nl_query.knowledge_base.known_mistakes] Surfaced 3 known mistake(s) and 3 confirmed finding(s) for tables ['PYLEVDTL', 'PYLEVBAL', 'PYLEVMST', 'PYLEVPRO', 'PYCODMAS', 'PYLFADUE', 'PYLEVAPR', 'PYEMPMAS', 'PYGRWHDR', 'PYLONADV', 'PYLEVSTP', 'PYPCYCLE'].
2026-10-12 12:22:21 INFO     [app.modules.nl_query.agent.nodes.sql_generator] Generating SQL via openai/gpt-oss-120b (retry=0, temperature=0.0, client=ChatOpenAI): Tell me how many distinct types of leaves Nahid Chowdhury took from 1st January 
2026-10-12 12:22:26 INFO     [app.modules.nl_query.agent.nodes.sql_generator] SQL generated — 393 chars in 284 chunks (prompt 79465 chars, finish='stop').
2026-10-12 12:22:26 INFO     [app.modules.nl_query.agent.nodes.syntax_validator] Syntax validation passed.
2026-10-12 12:23:04 INFO     [app.modules.nl_query.agent.nodes.semantic_critic] Semantic critic: pass.
2026-10-12 12:23:04 WARNING  [app.modules.nl_query.executor] Oracle SQL to execute:
SELECT COUNT(DISTINCT "a"."PYLEVTYP") AS "DISTINCT_LEAVE_TYPES_TAKEN_2024" FROM "ORBHRM"."PYLEVAPR" "a" JOIN "ORBHRM"."PYEMPMAS" "e" ON "e"."PYCOMCDE" = "a"."PYCOMCDE" AND "e"."PYEMPCDE" = "a"."PYEMPCDE" WHERE UPPER("e"."PYEMPNAM") LIKE '%NAHID%' AND UPPER("e"."PYEMPNAM") LIKE '%CHOWDHURY%' AND "a"."PYFRMDTE" >= TO_DATE('2024-01-01', 'YYYY-MM-DD') AND "a"."PYFRMDTE" <= TO_DATE('2024-12-31', 'YYYY-MM-DD')
2026-10-12 12:23:04 INFO     [app.core.datasource_pool] Opened new oracle connection pool for datasource ea1c2e5e-cfd2-4395-a7f3-da73d2150dbd (min=1, max=10)
2026-10-12 12:23:04 INFO     [app.modules.nl_query.executor] Oracle query done in 641ms — 1 rows.
```

#### 41. "Total Overtime Days of Employee X broken down by when employee stayed after 6:30 pm and after 9 pm" - FAIL
```sql
WITH punches AS (
    SELECT TRUNC(LOGDTIME) AS log_date, LOGDTIME
    FROM PYACSLOG
    WHERE COMPCODE = '200'
      AND EMPLCODE = '000030000000000'   -- PYACSLOG stores EMPLCODE zero-padded to 18 chars, e.g. '000030000000000'
      AND LOGDTIME BETWEEN TO_DATE('01-01-2024','DD-MM-YYYY') AND TO_DATE('31-12-2024','DD-MM-YYYY') + 1
),
daily_last_out AS (
    SELECT log_date, MAX(LOGDTIME) AS last_punch
    FROM punches
    GROUP BY log_date
)
SELECT
    COUNT(CASE WHEN TO_CHAR(last_punch,'HH24:MI') >= '19:00' THEN 1 END) AS days_after_7pm,
    COUNT(CASE WHEN TO_CHAR(last_punch,'HH24:MI') >= '21:00' THEN 1 END) AS days_after_9pm,
    COUNT(CASE WHEN TO_CHAR(last_punch,'HH24:MI') >= '18:30' THEN 1 END) AS overtime_days
FROM daily_last_out;
```
- **Total Rows Returned:** 1 rows
- **Total Columns Returned:** 3 columns 
- **Sample Data Row:** `|DAYS_AFTER_7PM|DAYS_AFTER_9PM|OVERTIME_DAYS||154|18|174|`

Generated SQL: 
```SQL
SELECT
  SUM(CASE WHEN TO_CHAR(a."PYOUTTIM",'HH24:MI') > '18:30' THEN 1 ELSE 0 END) AS "OVERTIME_DAYS_AFTER_1830",
  SUM(CASE WHEN TO_CHAR(a."PYOUTTIM",'HH24:MI') > '21:00' THEN 1 ELSE 0 END) AS "OVERTIME_DAYS_AFTER_2100"
FROM orbhrm."PYATNYER" a
JOIN orbhrm."PYDLYATN" d
  ON d."PYCOMCDE" = a."PYCOMCDE"
  AND d."PYEMPCDE" = a."PYEMPCDE"
  AND d."PYATNDTE" = a."PYATNDTE"
JOIN orbhrm."PYEMPMAS" e
  ON e."PYCOMCDE" = a."PYCOMCDE"
  AND e."PYEMPCDE" = a."PYEMPCDE"
WHERE
  UPPER(e."PYEMPNAM") LIKE '%NAHID%' AND UPPER(e."PYEMPNAM") LIKE '%CHOWDHURY%'
  AND d."PYATNTYP" IN ('OT001','OT002')
  AND a."PYOUTTIM" IS NOT NULL;
```
- **Total Rows Returned:**  rows
- **Total Columns Returned:**  columns 
- **Sample Data Row:** ` `

CLI: 
```shell
INFO:     127.0.0.1:59551 - "GET /api/v1/chat/conversations?limit=21 HTTP/1.1" 200 OK
2026-10-12 12:25:47 INFO     [app.modules.nl_query.intent.classifier] Intent decision | route=sql_query relation=new_topic source=verifier escalations=lightweight_timeout notes=- light=granite4.1:3b:timeout:12337ms verifier=openai/gpt-oss-20b:valid:23819ms prompt=intent-v4
2026-10-12 12:25:49 INFO     [app.modules.nl_query.context_builder] Table selection: 24 tables via fusion (document=30, heading=30, lexical=12) for: Show me the Total Overtime Days of Nahid Chowdhury broken down by when employee 
2026-10-12 12:25:50 INFO     [app.modules.nl_query.schema_graph] AGE join paths deduplicated: 84 edge(s) -> 10 unique for tables ['PYLATDTL', 'PYACSENY', 'PYATNYER', 'PYGRWHDR', 'PYATTSFT', 'PYATNLOG', 'PYPCYCLE', 'PYATTSDL', 'PYDLYATN', 'PYCODMAS', 'PYTEMLAT', 'PYEMPMAS'].
2026-10-12 12:25:54 INFO     [app.modules.code_domains.retrieval] Value grounding: 2 code domain(s) ['OT@0.342', 'SC@0.327'], 0 resolved term(s) [], appended tables []
2026-10-12 12:25:55 INFO     [app.modules.nl_query.knowledge_base.known_mistakes] Surfaced 3 known mistake(s) and 3 confirmed finding(s) for tables ['PYLATDTL', 'PYACSENY', 'PYATNYER', 'PYGRWHDR', 'PYATTSFT', 'PYATNLOG', 'PYATTSDL', 'PYDLYATN', 'PYCODMAS', 'PYTEMLAT', 'PYEMPMAS', 'PYPCYCLE'].
2026-10-12 12:25:56 INFO     [app.modules.nl_query.agent.nodes.sql_generator] Generating SQL via openai/gpt-oss-120b (retry=0, temperature=0.0, client=ChatOpenAI): Show me the Total Overtime Days of Nahid Chowdhury broken down by when employee 
2026-10-12 12:26:19 INFO     [app.modules.nl_query.agent.nodes.sql_generator] SQL generated — 828 chars in 755 chunks (prompt 78210 chars, finish='stop').
2026-10-12 12:26:19 WARNING  [app.modules.nl_query.agent.nodes.syntax_validator] Hallucinated column(s) detected (attempt 1): These columns don't exist in the schema: a.PYOUTTIM, a.PYOUTTIM, a.PYOUTTIM, a.PYOUTTIM, a.PYOUTTIM, a.PYOUTTIM, a.PYOUTTIM. Double-check the DDL above — do not invent column names. | sql=SELECT
  CASE
    WHEN TO_CHAR(a."PYOUTTIM", 'HH24:MI') > '18:30'
    AND TO_CHAR(a."PYOUTTIM", 'HH24:MI') <= '21:00'
  
2026-10-12 12:26:21 INFO     [app.modules.nl_query.knowledge_base.known_mistakes] Surfaced 3 known mistake(s) and 3 confirmed finding(s) for tables ['PYLATDTL', 'PYACSENY', 'PYATNYER', 'PYGRWHDR', 'PYATTSFT', 'PYATNLOG', 'PYATTSDL', 'PYDLYATN', 'PYCODMAS', 'PYTEMLAT', 'PYEMPMAS', 'PYPCYCLE'].
2026-10-12 12:26:21 INFO     [app.modules.nl_query.agent.nodes.sql_generator] SQL retry 1/3 for: Show me the Total Overtime Days of Nahid Chowdhury broken down by when employee  | error: These columns don't exist in the schema: a.PYOUTTIM, a.PYOUTTIM, a.PYOUTTIM, a.PYOUTTIM, a.PYOUTTIM, a.PYOUTTIM, a.PYOUT
2026-10-12 12:26:21 INFO     [app.modules.nl_query.agent.nodes.sql_generator] Generating SQL via openai/gpt-oss-120b (retry=1, temperature=0.0, client=ChatOpenAI): Show me the Total Overtime Days of Nahid Chowdhury broken down by when employee 
2026-10-12 12:28:32 INFO     [app.modules.nl_query.agent.nodes.semantic_critic] Semantic critic: pass.
2026-10-12 12:28:32 WARNING  [app.modules.nl_query.executor] Oracle SQL to execute:
SELECT SUM(CASE WHEN TO_CHAR("a"."PYOUTTIM", 'HH24:MI') > '18:30' THEN 1 ELSE 0 END) AS "OVERTIME_DAYS_AFTER_1830", SUM(CASE WHEN TO_CHAR("a"."PYOUTTIM", 'HH24:MI') > '21:00' THEN 1 ELSE 0 END) AS "OVERTIME_DAYS_AFTER_2100" FROM "ORBHRM"."PYATNYER" "a" JOIN "ORBHRM"."PYDLYATN" "d" ON "d"."PYCOMCDE" = "a"."PYCOMCDE" AND "d"."PYEMPCDE" = "a"."PYEMPCDE" AND "d"."PYATNDTE" = "a"."PYATNDTE" JOIN "ORBHRM"."PYEMPMAS" "e" ON "e"."PYCOMCDE" = "a"."PYCOMCDE" AND "e"."PYEMPCDE" = "a"."PYEMPCDE" WHERE UPPER("e"."PYEMPNAM") LIKE '%NAHID%' AND UPPER("e"."PYEMPNAM") LIKE '%CHOWDHURY%' AND "d"."PYATNTYP" IN ('OT001', 'OT002') AND NOT "a"."PYOUTTIM" IS NULL
2026-10-12 12:28:36 INFO     [app.modules.nl_query.executor] Oracle query done in 3700ms — 1 rows.
```

#### 42. "List of Employees who used more than 80% of their leave" - FAIL

```sql
WITH leave_totals AS (
    SELECT l.PYEMPCDE,
           SUM(LEAST(l.PYCLSDTE, DATE '2024-12-31') - GREATEST(l.PYSTRDTE, DATE '2024-01-01') + 1) AS total_leave
    FROM PYLEVAPR l
    WHERE l.PYSTRDTE <= DATE '2024-12-31' AND l.PYCLSDTE >= DATE '2024-01-01'
    GROUP BY l.PYEMPCDE
)
SELECT e.PYEMPNAM, lt.total_leave, ROUND(lt.total_leave/44*100,2) AS utilization_pct
FROM leave_totals lt
JOIN PYEMPMAS e ON e.PYCOMCDE='200' AND e.PYEMPCDE = lt.PYEMPCDE
WHERE lt.total_leave/44 > 0.80
ORDER BY utilization_pct DESC;
```
- **Total Rows Returned:** 1 rows
- **Total Columns Returned:** 3 columns 
- **Sample Data Row:** `|DAYS_AFTER_7PM|DAYS_AFTER_9PM|OVERTIME_DAYS||154|18|174|`

Generated SQL: 
```SQL
SELECT
  e."PYEMPCDE" AS "EMPLOYEE_CODE",
  e."PYEMPNAM" AS "EMPLOYEE_NAME",
  ROUND(
    SUM( (a."PYCLSDTE" - a."PYSTRDTE") + 1 ) /
    ( SUM( (a."PYCLSDTE" - a."PYSTRDTE") + 1 ) + vm."PYYRLBAL" )
    * 100,
    2
  ) AS "PERCENT_LEAVE_USED"
FROM orbhrm."PYEMPMAS" e
JOIN orbhrm."PYLEVAPR" a
  ON a."PYCOMCDE" = e."PYCOMCDE"
  AND a."PYEMPCDE" = e."PYEMPCDE"
JOIN orbhrm."PYLEVMST" vm
  ON vm."PYCOMCDE" = e."PYCOMCDE"
  AND vm."PYEMPCDE" = e."PYEMPCDE"
WHERE a."PYSTRDTE" >= DATE '2023-01-01'
  AND a."PYCLSDTE" <= DATE '2023-12-31'
GROUP BY
  e."PYEMPCDE",
  e."PYEMPNAM",
  vm."PYYRLBAL"
HAVING
  ROUND(
    SUM( (a."PYCLSDTE" - a."PYSTRDTE") + 1 ) /
    ( SUM( (a."PYCLSDTE" - a."PYSTRDTE") + 1 ) + vm."PYYRLBAL" )
    * 100,
    2
  ) > 80
ORDER BY "PERCENT_LEAVE_USED" DESC;
```
- **Total Rows Returned:**  rows
- **Total Columns Returned:**  columns 
- **Sample Data Row:** ` `

CLI: 
```shell
2026-10-11 17:49:15 INFO     [app.modules.nl_query.intent.classifier] Intent decision | route=sql_query relation=continuation source=lightweight escalations=- notes=answer_period_change_rerouted_to_sql light=granite4.1:3b:valid:4843ms verifier=- prompt=intent-v4
2026-10-11 17:49:16 INFO     [app.modules.nl_query.agent.nodes.table_selector] Retrieval uses the topic question for a continuation turn.
2026-10-11 17:49:29 INFO     [app.modules.nl_query.context_builder] Table selection: 24 tables via fusion (document=30, heading=30, lexical=12) for: List employees who used more than 80% of their leave from 1st January 2023 to 31
2026-10-11 17:49:31 INFO     [app.modules.nl_query.context_builder] Table selection: 24 tables via fusion (document=30, heading=30, lexical=12) for: Break down all of Era's employees down by gender. How many are males and how may
2026-10-11 17:49:31 INFO     [app.modules.nl_query.schema_graph] AGE path query for PYLEVDTL <-> ABSENT_APPROVAL_APPLICATION hit the 20-row limit — re-resolving by hop bound so the shortest path cannot be truncated away.
2026-10-11 17:49:32 INFO     [app.modules.nl_query.schema_graph] AGE join paths deduplicated: 98 edge(s) -> 13 unique for tables ['PYLEVMST', 'PYLEVAPR', 'PYLEVBAL', 'PYLEVDTL', 'PYLEVPRO', 'PYEMPMAS', 'PYLATDTL', 'ABSENT_APPROVAL_APPLICATION', 'PYGRWHDR', 'PYLEVDEF', 'PYATNLOG', 'PYLFADUE'].
2026-10-11 17:49:47 INFO     [app.modules.code_domains.retrieval] Value grounding: 1 code domain(s) ['LV@0.301'], 0 resolved term(s) [], appended tables ['PYCODMAS']
2026-10-11 17:49:48 INFO     [app.modules.nl_query.knowledge_base.known_mistakes] Surfaced 3 known mistake(s) and 3 confirmed finding(s) for tables ['PYLEVMST', 'PYLEVAPR', 'PYLEVBAL', 'PYLEVDTL', 'PYLEVPRO', 'PYEMPMAS', 'PYLATDTL', 'ABSENT_APPROVAL_APPLICATION', 'PYGRWHDR', 'PYATNLOG', 'PYLFADUE', 'PYLEVDEF', 'PYCODMAS'].
2026-10-11 17:49:49 INFO     [app.modules.nl_query.agent.nodes.sql_generator] Generating SQL via openai/gpt-oss-120b (retry=0, temperature=0.0, client=ChatOpenAI): List employees who used more than 80% of their leave from 1st January 2023 to 31
INFO:     127.0.0.1:49884 - "GET /api/v1/notifications/unread-count HTTP/1.1" 200 OK
2026-10-11 17:50:09 INFO     [app.modules.nl_query.agent.nodes.sql_generator] SQL generated — 1192 chars in 779 chunks (prompt 89416 chars, finish='stop').
2026-10-11 17:50:10 INFO     [app.modules.nl_query.agent.nodes.syntax_validator] Syntax validation passed.
INFO:     127.0.0.1:50920 - "GET /api/v1/notifications/unread-count HTTP/1.1" 200 OK
2026-10-11 17:51:31 INFO     [app.modules.nl_query.agent.nodes.semantic_critic] Semantic critic: FAIL (attempt 1/1) — GRAIN defect: GROUP BY includes leave description and remaining days, causing multiple rows per employee; UNREQUESTED FILTER: WHERE clause filters by company code '200', not requested by the question;
2026-10-11 17:51:32 INFO     [app.modules.nl_query.knowledge_base.known_mistakes] Surfaced 3 known mistake(s) and 3 confirmed finding(s) for tables ['PYLEVMST', 'PYLEVAPR', 'PYLEVBAL', 'PYLEVDTL', 'PYLEVPRO', 'PYEMPMAS', 'PYLATDTL', 'ABSENT_APPROVAL_APPLICATION', 'PYGRWHDR', 'PYATNLOG', 'PYLFADUE', 'PYLEVDEF', 'PYCODMAS'].
2026-10-11 17:51:33 INFO     [app.modules.nl_query.agent.nodes.sql_generator] Regenerating SQL with semantic-critic feedback.
2026-10-11 17:51:33 INFO     [app.modules.nl_query.agent.nodes.sql_generator] Generating SQL via openai/gpt-oss-120b (retry=0, temperature=0.0, client=ChatOpenAI): List employees who used more than 80% of their leave from 1st January 2023 to 31
2026-10-11 17:52:00 INFO     [app.modules.nl_query.agent.nodes.sql_generator] SQL generated — 781 chars in 635 chunks (prompt 139215 chars, finish='stop').
2026-10-11 17:52:00 INFO     [app.modules.nl_query.agent.nodes.syntax_validator] Syntax validation passed.
2026-10-11 17:53:24 INFO     [app.modules.nl_query.agent.nodes.semantic_critic] Semantic critic: pass.
2026-10-11 17:53:24 INFO     [app.modules.nl_query.agent.nodes.semantic_critic] Semantic critic re-check: revision CONFIRMED fixed (6 finding(s)).
2026-10-11 17:53:24 INFO     [app.modules.nl_query.knowledge_base.known_mistakes] Recorded 6 confirmed critic finding(s) for ea1c2e5e-cfd2-4395-a7f3-da73d2150dbd/orbhrm.
2026-10-11 17:53:24 WARNING  [app.modules.nl_query.executor] Oracle SQL to execute:
SELECT "e"."PYEMPCDE" AS "EMPLOYEE_CODE", "e"."PYEMPNAM" AS "EMPLOYEE_NAME", ROUND(SUM(("a"."PYCLSDTE" - "a"."PYSTRDTE") + 1) / (SUM(("a"."PYCLSDTE" - "a"."PYSTRDTE") + 1) + "vm"."PYYRLBAL") * 100, 2) AS "PERCENT_LEAVE_USED" FROM "ORBHRM"."PYEMPMAS" "e" JOIN "ORBHRM"."PYLEVAPR" "a" ON "a"."PYCOMCDE" = "e"."PYCOMCDE" AND "a"."PYEMPCDE" = "e"."PYEMPCDE" JOIN "ORBHRM"."PYLEVMST" "vm" ON "vm"."PYCOMCDE" = "e"."PYCOMCDE" AND "vm"."PYEMPCDE" = "e"."PYEMPCDE" WHERE "a"."PYSTRDTE" >= TO_DATE('2023-01-01', 'YYYY-MM-DD') AND "a"."PYCLSDTE" <= TO_DATE('2023-12-31', 'YYYY-MM-DD') GROUP BY "e"."PYEMPCDE", "e"."PYEMPNAM", "vm"."PYYRLBAL" HAVING ROUND(SUM(("a"."PYCLSDTE" - "a"."PYSTRDTE") + 1) / (SUM(("a"."PYCLSDTE" - "a"."PYSTRDTE") + 1) + "vm"."PYYRLBAL") * 100, 2) > 80 ORDER BY "PERCENT_LEAVE_USED" DESC
2026-10-11 17:53:24 INFO     [app.core.datasource_pool] Opened new oracle connection pool for datasource ea1c2e5e-cfd2-4395-a7f3-da73d2150dbd (min=1, max=10)
2026-10-11 17:53:26 INFO     [app.modules.nl_query.executor] Oracle query done in 2010ms — 72 rows.
2026-10-11 17:53:37 WARNING  [app.modules.nl_query.agent.nodes.result_analyzer] Summary generation failed: Expecting value: line 1 column 1 (char 0)
```

---

## Tier 6 — Attendance Engine Queries (reverse-engineered from PYACSLOG + schedule tables)

#### **43. "Give me the attendance details of everyone for 2024 — scheduled days, present days, absences, late count, worked hours, overtime and leave by category, exactly like the yearly attendance report."** -  FAIL
```sql
WITH params AS (
    SELECT '200'             AS company_code,
           DATE '2024-01-01' AS date_from,
           DATE '2024-12-31' AS date_to,
           'CALENDAR'        AS leave_basis,      -- 'CALENDAR' | 'WORKING'
           44                AS leave_entitlement -- 20 annual + 14 medical + 10 casual
    FROM dual
),
/* (a) One row per calendar day in the requested range. */
calendar AS (
    SELECT p.date_from + LEVEL - 1 AS cal_date
    FROM   params p
    CONNECT BY LEVEL <= p.date_to - p.date_from + 1
),
/* (b) Weekend days (PYWKNMAS: effective-dated weekend weekday names). */
weekend_days AS (
    SELECT DISTINCT c.cal_date
    FROM   calendar c CROSS JOIN params p
    JOIN   PYWKNMAS w
      ON   w.PYCOMCDE = p.company_code
     AND   NVL(w.STATUS, 'A') = 'A'
     AND   c.cal_date BETWEEN TRUNC(w.EFFDTFROM)
                          AND TRUNC(NVL(w.EFFDTTO, DATE '9999-12-31'))
     AND   TO_CHAR(c.cal_date, 'FMDAY', 'NLS_DATE_LANGUAGE=ENGLISH') = UPPER(TRIM(w.PYWEEKEND))
),
/* (c) Public/company holidays. */
holiday_days AS (
    SELECT DISTINCT TRUNC(h.PYHOLDTE) AS cal_date
    FROM   PYHOLTAB h CROSS JOIN params p
    WHERE  h.PYCOMCDE  = p.company_code
    AND    h.PYHOLDTE >= p.date_from
    AND    h.PYHOLDTE <  p.date_to + 1
),
/* (d) Shift for each day: company-wide schedule SC001. Most recently
       maintained row wins if two valid rows ever overlap. */
schedule_ranked AS (
    SELECT c.cal_date,
           s.PYSTRTIM, s.PYENDTIM, s.PYLATTIM,
           ROW_NUMBER() OVER (PARTITION BY c.cal_date
                              ORDER BY s.TIMSTAMP DESC, s.PYSTRDTE DESC) AS rn
    FROM   calendar c CROSS JOIN params p
    JOIN   PYATTSDL s
      ON   s.PYCOMCDE = p.company_code
     AND   s.PYSDLCDE = 'SC001'
     AND   s.PYVLDFLG = 'Y'
     AND   c.cal_date BETWEEN TRUNC(s.PYSTRDTE) AND TRUNC(s.PYENDDTE)
),
schedule AS (
    SELECT cal_date,
           cal_date + (TO_NUMBER(SUBSTR(PYSTRTIM, 1, 2)) * 60 + TO_NUMBER(SUBSTR(PYSTRTIM, 3, 2))) / 1440 AS shift_start,
           cal_date + (TO_NUMBER(SUBSTR(PYENDTIM, 1, 2)) * 60 + TO_NUMBER(SUBSTR(PYENDTIM, 3, 2))) / 1440 AS shift_end,
           cal_date + (TO_NUMBER(SUBSTR(PYLATTIM, 1, 2)) * 60 + TO_NUMBER(SUBSTR(PYLATTIM, 3, 2))) / 1440 AS late_after
    FROM   schedule_ranked
    WHERE  rn = 1
),
/* (e) Employment window per employee (exit statuses ST004/ST005/ST010). */
employees AS (
    SELECT e.PYEMPCDE                                   AS emp_code,
           TRUNC(e.PYJOINDT)                            AS join_date,
           CASE WHEN e.PYSTATUS IN ('ST004', 'ST005', 'ST010')
                THEN NVL(TRUNC(e.PYSTDATE), TRUNC(e.PYJOINDT) - 1)
                ELSE DATE '9999-12-31'
           END                                          AS exit_date
    FROM   PYEMPMAS e CROSS JOIN params p
    WHERE  e.PYCOMCDE = p.company_code
),
/* (f) Employee x day grid, limited to each person's employment window. */
emp_days AS (
    SELECT e.emp_code, c.cal_date
    FROM   employees e
    JOIN   calendar  c ON c.cal_date BETWEEN e.join_date AND e.exit_date
),
/* (g) Raw punches -> first/last punch per employee per day, all terminals. */
punches AS (
    SELECT SUBSTR(a.EMPLCODE, 1, 6) AS emp_code,
           TRUNC(a.LOGDTIME)        AS cal_date,
           MIN(a.LOGDTIME)          AS first_punch,
           MAX(a.LOGDTIME)          AS last_punch,
           COUNT(*)                 AS punch_count
    FROM   PYACSLOG a CROSS JOIN params p
    WHERE  a.COMPCODE  = p.company_code
    AND    a.LOGDTIME >= p.date_from
    AND    a.LOGDTIME <  p.date_to + 1
    GROUP  BY SUBSTR(a.EMPLCODE, 1, 6), TRUNC(a.LOGDTIME)
),
/* (h) Exception applications, any APPLY_STATUS (see rule 4 above). */
exception_days AS (
    SELECT DISTINCT x.EMPLOYEE_CODE AS emp_code, c.cal_date
    FROM   ABSENT_APPROVAL_APPLICATION x CROSS JOIN params p
    JOIN   calendar c ON c.cal_date BETWEEN TRUNC(x.ABSENT_FROM) AND TRUNC(x.ABSENT_TO)
    WHERE  x.COMPANY_CODE = p.company_code
),
/* (i) Movement register entries, dated by out-time. */
movement_days AS (
    SELECT DISTINCT m.PYEMPCDE AS emp_code, TRUNC(m.PYOUTTIM) AS cal_date
    FROM   PYMOVDTL m CROSS JOIN params p
    WHERE  m.PYCOMCDE  = p.company_code
    AND    m.PYOUTTIM >= p.date_from
    AND    m.PYOUTTIM <  p.date_to + 1
),
/* (j) Leave coverage per day, counted per category (a day can count twice
       when two leave rows overlap - it happened 12 times in 2023-2024). */
leave_days AS (
    SELECT l.PYEMPCDE AS emp_code,
           c.cal_date,
           SUM(CASE WHEN l.PYLEVCDE = 'LV001' THEN 1 ELSE 0 END) AS annual_cnt,
           SUM(CASE WHEN l.PYLEVCDE = 'LV003' THEN 1 ELSE 0 END) AS medical_cnt,
           SUM(CASE WHEN l.PYLEVCDE = 'LV013' THEN 1 ELSE 0 END) AS casual_cnt,
           SUM(CASE WHEN l.PYLEVCDE = 'LV002' THEN 1 ELSE 0 END) AS special_cnt
    FROM   PYLEVAPR l CROSS JOIN params p
    JOIN   calendar c ON c.cal_date BETWEEN TRUNC(l.PYSTRDTE) AND TRUNC(l.PYCLSDTE)
    WHERE  l.PYCOMCDE = p.company_code
    GROUP  BY l.PYEMPCDE, c.cal_date
),
/* (k) Assemble every input fact for each employee-day (flags as 0/1). */
day_raw AS (
    SELECT ed.emp_code,
           ed.cal_date,
           CASE WHEN wk.cal_date IS NOT NULL THEN 1 ELSE 0 END                         AS is_weekend,
           CASE WHEN hd.cal_date IS NOT NULL THEN 1 ELSE 0 END                         AS is_holiday,
           CASE WHEN wk.cal_date IS NULL AND hd.cal_date IS NULL THEN 1 ELSE 0 END     AS is_working_day,
           sc.shift_start,
           sc.shift_end,
           sc.late_after,
           ROUND((sc.shift_end - sc.shift_start) * 86400) / 3600                       AS scheduled_hours,
           pu.first_punch,
           pu.last_punch,
           NVL(pu.punch_count, 0)                                                      AS punch_count,
           CASE WHEN pu.first_punch IS NOT NULL THEN 1 ELSE 0 END                      AS has_punch,
           CASE WHEN xd.cal_date   IS NOT NULL THEN 1 ELSE 0 END                       AS has_exception,
           CASE WHEN md.cal_date   IS NOT NULL THEN 1 ELSE 0 END                       AS has_movement,
           CASE WHEN ld.cal_date   IS NOT NULL THEN 1 ELSE 0 END                       AS is_on_leave,
           NVL(ld.annual_cnt, 0)                                                       AS annual_cnt,
           NVL(ld.medical_cnt, 0)                                                      AS medical_cnt,
           NVL(ld.casual_cnt, 0)                                                       AS casual_cnt,
           NVL(ld.special_cnt, 0)                                                      AS special_cnt
    FROM   emp_days ed CROSS JOIN params p
    LEFT JOIN weekend_days   wk ON wk.cal_date = ed.cal_date
    LEFT JOIN holiday_days   hd ON hd.cal_date = ed.cal_date
    LEFT JOIN schedule       sc ON sc.cal_date = ed.cal_date
    LEFT JOIN punches        pu ON pu.emp_code  = ed.emp_code AND pu.cal_date  = ed.cal_date
    LEFT JOIN exception_days xd ON xd.emp_code = ed.emp_code AND xd.cal_date = ed.cal_date
    LEFT JOIN movement_days  md ON md.emp_code = ed.emp_code AND md.cal_date = ed.cal_date
    LEFT JOIN leave_days     ld ON ld.emp_code = ed.emp_code AND ld.cal_date = ed.cal_date
),
/* (l) Apply the business rules. Columns are aliased to the same names the
       procedure-based file uses (EMPLOYEE_CODE, ATTENDANCE_DATE, IS_LATE,
       ...) so the downstream query logic below is otherwise unchanged. */
day_facts AS (
    SELECT f.emp_code                                                        AS EMPLOYEE_CODE,
           f.cal_date                                                        AS ATTENDANCE_DATE,
           f.is_weekend                                                      AS IS_WEEKEND,
           f.is_holiday                                                      AS IS_HOLIDAY,
           f.is_working_day                                                  AS IS_WORKING_DAY,
           f.shift_start                                                     AS SHIFT_START,
           f.shift_end                                                       AS SHIFT_END,
           f.late_after                                                      AS LATE_AFTER,
           f.scheduled_hours                                                 AS SCHEDULED_HOURS,
           f.first_punch                                                     AS FIRST_PUNCH,
           f.last_punch                                                      AS LAST_PUNCH,
           f.punch_count                                                     AS PUNCH_COUNT,
           f.has_exception                                                   AS HAS_EXCEPTION,
           f.has_movement                                                    AS HAS_MOVEMENT,
           f.is_on_leave                                                     AS IS_ON_LEAVE,
           f.annual_cnt                                                      AS ANNUAL_LEAVE_CNT,
           f.medical_cnt                                                     AS MEDICAL_LEAVE_CNT,
           f.casual_cnt                                                      AS CASUAL_LEAVE_CNT,
           f.special_cnt                                                     AS SPECIAL_LEAVE_CNT,
           -- Rule 6: present
           CASE WHEN f.is_working_day = 1 AND (f.has_punch = 1 OR f.has_exception = 1)
                THEN 1 ELSE 0 END                                            AS IS_PRESENT,
           -- Rule 7: absent
           CASE WHEN f.is_working_day = 1 AND f.has_punch = 0
                 AND f.has_exception = 0 AND f.is_on_leave = 0
                THEN 1 ELSE 0 END                                            AS IS_ABSENT,
           -- Rule 8: late
           CASE WHEN f.is_working_day = 1 AND f.has_punch = 1
                 AND f.has_exception = 0 AND f.has_movement = 0
                 AND f.first_punch > f.late_after
                THEN 1 ELSE 0 END                                            AS IS_LATE,
           CASE WHEN f.is_working_day = 1 AND f.has_punch = 1
                 AND f.has_exception = 0 AND f.has_movement = 0
                 AND f.first_punch > f.late_after
                THEN ROUND((f.first_punch - f.shift_start) * 86400) / 3600
                ELSE 0 END                                                   AS LATE_HOURS,
           -- Rule 9: worked hours
           CASE WHEN f.is_working_day = 0 THEN 0
                WHEN f.has_exception = 1 OR (f.has_movement = 1 AND f.has_punch = 1)
                THEN ROUND((GREATEST(NVL(f.last_punch,  f.shift_end),   f.shift_end)
                          - LEAST   (NVL(f.first_punch, f.shift_start), f.shift_start)) * 86400) / 3600
                WHEN f.has_punch = 1
                THEN ROUND((f.last_punch - f.first_punch) * 86400) / 3600
                ELSE 0 END                                                   AS WORKED_HOURS,
           -- "Avg Hours Missed/Day" baseline: full shift on every day punched/excused,
           -- including weekends/holidays (source quirk, reproduced faithfully).
           CASE WHEN f.has_punch = 1 OR f.has_exception = 1
                THEN NVL(f.scheduled_hours, 0) ELSE 0 END                    AS EXPECTED_HOURS,
           -- Rule 10: stayed after 19:00 (= overtime day), any day of the week
           CASE WHEN f.has_punch = 1 AND f.last_punch > f.cal_date + 19/24
                THEN 1 ELSE 0 END                                            AS STAYED_AFTER_7PM,
           CASE WHEN f.has_punch = 1 AND f.last_punch > f.cal_date + 21/24
                THEN 1 ELSE 0 END                                            AS STAYED_AFTER_9PM,
           CASE WHEN f.has_punch = 1 AND f.last_punch > f.cal_date + 19/24
                THEN ROUND((f.last_punch - f.shift_end) * 86400) / 3600
                ELSE 0 END                                                   AS OVERTIME_HOURS
    FROM   day_raw f
),
/* Human-readable names for code columns (see PYCODMAS note in the file header). */
code_names AS (
    SELECT code, name
    FROM (SELECT cm.PYHDRCDE || cm.PYSOFCDE AS code,
                 cm.PYCODDES                AS name,
                 ROW_NUMBER() OVER (PARTITION BY cm.PYHDRCDE || cm.PYSOFCDE
                                    ORDER BY CASE WHEN cm.PYCOMCDE = '999' THEN 2 ELSE 1 END) AS rn
          FROM   PYCODMAS cm
          WHERE  cm.PYCOMCDE IN ('200', '999'))
    WHERE rn = 1
),
agg AS (
    SELECT d.EMPLOYEE_CODE,
           SUM(d.IS_WORKING_DAY)                                                          AS scheduled_days,
           SUM(CASE WHEN d.IS_WORKING_DAY = 1 THEN d.SCHEDULED_HOURS ELSE 0 END)          AS scheduled_hours,
           SUM(d.IS_PRESENT)                                                              AS present_days,
           SUM(CASE WHEN d.IS_ON_LEAVE = 1
                     AND (p.leave_basis = 'CALENDAR' OR d.IS_WORKING_DAY = 1)
                    THEN 1 ELSE 0 END)                                                    AS on_leave_days,
           SUM(d.IS_ABSENT)                                                               AS absent_days,
           SUM(d.WORKED_HOURS)                                                            AS worked_hours,
           SUM(d.IS_LATE)                                                                 AS late_days,
           SUM(d.LATE_HOURS)                                                              AS late_hours,
           SUM(d.EXPECTED_HOURS)                                                          AS expected_hours,
           SUM(d.STAYED_AFTER_7PM)                                                        AS after_7pm_days,
           SUM(d.STAYED_AFTER_9PM)                                                        AS after_9pm_days,
           SUM(d.OVERTIME_HOURS)                                                          AS overtime_hours,
           SUM(CASE WHEN p.leave_basis = 'CALENDAR' OR d.IS_WORKING_DAY = 1 THEN d.ANNUAL_LEAVE_CNT  ELSE 0 END) AS annual_leave,
           SUM(CASE WHEN p.leave_basis = 'CALENDAR' OR d.IS_WORKING_DAY = 1 THEN d.MEDICAL_LEAVE_CNT ELSE 0 END) AS medical_leave,
           SUM(CASE WHEN p.leave_basis = 'CALENDAR' OR d.IS_WORKING_DAY = 1 THEN d.CASUAL_LEAVE_CNT  ELSE 0 END) AS casual_leave,
           SUM(CASE WHEN p.leave_basis = 'CALENDAR' OR d.IS_WORKING_DAY = 1 THEN d.SPECIAL_LEAVE_CNT ELSE 0 END) AS special_leave,
           MAX(MONTHS_BETWEEN(p.date_to + 1, p.date_from))                                AS months_in_period,
           MAX(p.leave_entitlement)                                                       AS leave_entitlement
    FROM   day_facts d
    CROSS  JOIN params p
    GROUP  BY d.EMPLOYEE_CODE
),
calc AS (
    /* Averages computed once here, in MINUTES (keeps exact .5 cases exact in Oracle's
       decimal arithmetic, e.g. 110.5 min -> "1 hrs 51 mins" as in the Excel).
       NULLIF guards against division by zero. */
    SELECT a.*,
           a.worked_hours * 60 / NULLIF(a.present_days, 0)                                AS avg_worked_min,
           GREATEST(a.expected_hours - a.worked_hours, 0) * 60 / NULLIF(a.present_days, 0) AS avg_missed_min,
           a.late_hours * 60 / NULLIF(a.scheduled_days, 0)                                AS avg_late_min,
           a.overtime_hours * 60 / NULLIF(a.after_7pm_days, 0)                            AS avg_ot_min,
           a.annual_leave + a.medical_leave + a.casual_leave + a.special_leave            AS total_leave
    FROM agg a
)
SELECT e.PYEMPCDE                                                     AS "Employee ID",
       e.PYEMPNAM                                                     AS "Employee Name",
       NVL(e.FUN_DESIG_NAME, dg.name)                                 AS "Designation",
       e.PYGRDCDE                                                     AS "Division",          -- NB: PYGRDCDE holds the DIVISION
       dv.name                                                        AS "Division Name",
       e.PYDIVCDE                                                     AS "Department",        -- NB: PYDIVCDE holds the DEPARTMENT
       dp.name                                                        AS "Department Name",
       c.scheduled_days                                               AS "Scheduled Working Days",
       c.present_days                                                 AS "Present (Days)",
       c.on_leave_days                                                AS "On Leave (Days)",
       c.absent_days                                                  AS "Absent (Days)",
       ROUND(c.scheduled_hours)                                       AS "Scheduled Working Hours",
       ROUND(c.worked_hours, 2)                                       AS "Actual Worked Hours",
       c.late_days                                                    AS "Late Count (Days)",
       ROUND(c.late_hours, 2)                                         AS "Late Hours",
       ROUND(c.present_days / NULLIF(c.scheduled_days, 0) * 100, 2)   AS "Attendance Rate %",
       ROUND((c.on_leave_days + c.absent_days) / NULLIF(c.scheduled_days, 0) * 100, 2) AS "Absence %",
       -- "H hrs M mins": whole hours truncated, leftover minutes rounded
       -- (this is why the Excel can show "7 hrs 60 mins" for 479.5 minutes).
       -- CASE ... IS NULL keeps the cell NULL (not ' hrs  mins') when the divisor is 0.
       CASE WHEN c.avg_worked_min IS NULL THEN NULL ELSE
       TRUNC(c.avg_worked_min / 60) || ' hrs ' ||
           ROUND(c.avg_worked_min - 60 * TRUNC(c.avg_worked_min / 60)) || ' mins' END    AS "Avg. Worked Hours/Day",
       CASE WHEN c.avg_missed_min IS NULL THEN NULL ELSE
       TRUNC(c.avg_missed_min / 60) || ' hrs ' ||
           ROUND(c.avg_missed_min - 60 * TRUNC(c.avg_missed_min / 60), 2) || ' mins' END AS "Avg. Hours Missed/Day",
       ROUND(c.late_days / c.months_in_period, 2)                     AS "Avg Late per Month",
       CASE WHEN c.avg_late_min IS NULL THEN NULL ELSE
       TRUNC(c.avg_late_min / 60) || ' hrs ' ||
           ROUND(c.avg_late_min - 60 * TRUNC(c.avg_late_min / 60)) || ' mins' END        AS "Avg Late Time per Day",
       c.after_7pm_days                                               AS "Days stayed after 7:00 PM",
       c.after_9pm_days                                               AS "Days stayed after 9:00 PM",
       c.after_7pm_days                                               AS "Total Overtime Days",
       ROUND(c.overtime_hours)                                        AS "Total Overtime Hours",
       NVL(TRUNC(c.avg_ot_min / 60), 0) || ' hrs ' ||
           NVL(ROUND(c.avg_ot_min - 60 * TRUNC(c.avg_ot_min / 60)), 0) || ' mins'    AS "Avg. Overtime Hours/Day",
       c.annual_leave                                                 AS "Annual Leave (20 Days)",
       c.medical_leave                                                AS "Medical Leave (14 Days)",
       c.casual_leave                                                 AS "Casual Leave (10 Days)",
       c.special_leave                                                AS "Special Leave",
       c.total_leave                                                  AS "Total Leave",
       ROUND(c.total_leave / c.leave_entitlement * 100, 2)            AS "Leave Utilization Rate %",
       -- unformatted numeric versions (easier to sort/filter in InsightX)
       ROUND(c.avg_worked_min / 60, 4)                                AS avg_worked_hours_per_day,
       ROUND(c.avg_missed_min / 60, 4)                                AS avg_missed_hours_per_day,
       ROUND(c.overtime_hours, 4)                                     AS overtime_hours_exact
FROM   calc c
CROSS  JOIN params p
JOIN   PYEMPMAS e    ON e.PYCOMCDE = p.company_code AND e.PYEMPCDE = c.EMPLOYEE_CODE
LEFT JOIN code_names dv ON dv.code = e.PYGRDCDE
LEFT JOIN code_names dp ON dp.code = e.PYDIVCDE
LEFT JOIN code_names dg ON dg.code = e.PYDESCDE
-- Optional filters, e.g.:
-- WHERE UPPER(dv.name) LIKE '%SOFTWARE ENGINEERING%'
ORDER  BY e.PYEMPCDE;
```
- **Total Rows Returned:**  rows
- **Total Columns Returned:**  columns 
- **Sample Data Row:** ` `

Generated Query: 
```sql
SELECT
  e."PYEMPCDE" AS "EMPLOYEE_CODE",
  e."PYEMPNAM" AS "EMPLOYEE_NAME",
  cat."PYCODDES" AS "CATEGORY",
  COUNT(*) AS "SCHEDULED_DAYS",
  SUM(CASE WHEN a."PYPRESEN" = 1 THEN 1 ELSE 0 END) AS "PRESENT_DAYS",
  SUM(CASE WHEN a."PYABSENT" = 1 THEN 1 ELSE 0 END) AS "ABSENT_DAYS",
  SUM(CASE WHEN a."PYLATEFL" = 1 THEN 1 ELSE 0 END) AS "LATE_COUNT",
  SUM(CASE WHEN a."PYONLEAV" = 1 THEN 1 ELSE 0 END) AS "LEAVE_DAYS",
  SUM(COALESCE(d."PYATNHRS", 0)) AS "TOTAL_WORKED_HOURS",
  SUM(CASE WHEN COALESCE(d."PYATNHRS", 0) > 8 THEN COALESCE(d."PYATNHRS", 0) - 8 ELSE 0 END) AS "OVERTIME_HOURS"
FROM orbhrm."PYATNYER" a
JOIN orbhrm."PYEMPMAS" e
  ON e."PYCOMCDE" = a."PYCOMCDE"
 AND e."PYEMPCDE" = a."PYEMPCDE"
JOIN orbhrm."PYCODMAS" cat
  ON cat."PYHDRCDE" = 'CT'
 AND cat."PYCOMCDE" = '999'
 AND cat."PYHDRCDE" || cat."PYSOFCDE" = e."PYCATCDE"
LEFT JOIN orbhrm."PYDLYATN" d
  ON d."PYCOMCDE" = a."PYCOMCDE"
 AND d."PYEMPCDE" = a."PYEMPCDE"
 AND d."PYATNDTE" = a."PYATNDTE"
WHERE
  a."PYATNDTE" BETWEEN DATE '2024-01-01' AND DATE '2024-12-31'
GROUP BY
  e."PYEMPCDE",
  e."PYEMPNAM",
  cat."PYCODDES"
ORDER BY
  e."PYEMPCDE" ASC
```
- **Total Rows Returned:**  rows
- **Total Columns Returned:**  columns 
- **Sample Data Row:** ` `
CLI: 
```shell
INFO:     127.0.0.1:55141 - "GET /api/v1/nl-query/ea1c2e5e-cfd2-4395-a7f3-da73d2150dbd/suggestions?schema_name=orbhrm&limit=4 HTTP/1.1" 200 OK
2026-10-12 12:31:56 INFO     [app.modules.nl_query.intent.classifier] Intent decision | route=sql_query relation=new_topic source=verifier escalations=lightweight_timeout notes=- light=granite4.1:3b:timeout:12531ms verifier=openai/gpt-oss-20b:valid:2755ms prompt=intent-v4
2026-10-12 12:31:57 INFO     [app.modules.nl_query.context_builder] Table selection: 24 tables via fusion (document=30, heading=30, lexical=12) for: Give me the attendance details of everyone for 2024 — scheduled days, present da
2026-10-12 12:31:58 INFO     [app.modules.nl_query.schema_graph] AGE join paths deduplicated: 90 edge(s) -> 12 unique for tables ['PYLATDTL', 'PYATNYER', 'PYATNLOG', 'PYTEMLAT', 'PYDLYATN', 'PYLEVMST', 'PYLEVBAL', 'PYLEVPRO', 'PYATTSFT', 'PYPCYCLE', 'PYCODMAS', 'PYATTSDL'].
2026-10-12 12:32:05 INFO     [app.modules.nl_query.table_reranker] Re-rank promoted ['PYEMPMAS', 'PYSUMATN_LOG'] into the context for: Give me the attendance details of everyone for 2024 — scheduled days, 
2026-10-12 12:32:06 INFO     [app.modules.code_domains.retrieval] Value grounding: 5 code domain(s) ['ER@0.370', 'LV@0.367', 'LT@0.351', 'XX@0.344', 'SC@0.342'], 0 resolved term(s) [], appended tables []
2026-10-12 12:32:07 INFO     [app.modules.nl_query.knowledge_base.known_mistakes] Surfaced 3 known mistake(s) and 3 confirmed finding(s) for tables ['PYLATDTL', 'PYATNYER', 'PYATNLOG', 'PYTEMLAT', 'PYDLYATN', 'PYLEVMST', 'PYLEVBAL', 'PYLEVPRO', 'PYATTSFT', 'PYCODMAS', 'PYEMPMAS', 'PYATTSDL'].
2026-10-12 12:32:08 INFO     [app.modules.nl_query.agent.nodes.sql_generator] Generating SQL via openai/gpt-oss-120b (retry=0, temperature=0.0, client=ChatOpenAI): Give me the attendance details of everyone for 2024 — scheduled days, present da
2026-10-12 12:32:31 INFO     [app.modules.nl_query.agent.nodes.sql_generator] SQL generated — 740 chars in 661 chunks (prompt 82215 chars, finish='stop').
2026-10-12 12:32:31 WARNING  [app.modules.nl_query.agent.nodes.syntax_validator] Hallucinated column(s) detected (attempt 1): These columns don't exist in the schema: a.PYATNHRS, a.PYATNHRS. Double-check the DDL above — do not invent column names. | sql=SELECT
  e."PYEMPCDE" AS "EMPLOYEE_CODE",
  e."PYEMPNAM" AS "EMPLOYEE_NAME",
  COUNT(*) AS "SCHEDULED_DAYS_2024",
  SUM(
2026-10-12 12:32:33 INFO     [app.modules.nl_query.knowledge_base.known_mistakes] Surfaced 3 known mistake(s) and 3 confirmed finding(s) for tables ['PYLATDTL', 'PYATNYER', 'PYATNLOG', 'PYTEMLAT', 'PYDLYATN', 'PYLEVMST', 'PYLEVBAL', 'PYLEVPRO', 'PYATTSFT', 'PYCODMAS', 'PYEMPMAS', 'PYATTSDL'].
2026-10-12 12:32:33 INFO     [app.modules.nl_query.agent.nodes.sql_generator] SQL retry 1/3 for: Give me the attendance details of everyone for 2024 — scheduled days, present da | error: These columns don't exist in the schema: a.PYATNHRS, a.PYATNHRS. Double-check the DDL above — do not invent column names
2026-10-12 12:32:33 INFO     [app.modules.nl_query.agent.nodes.sql_generator] Generating SQL via openai/gpt-oss-120b (retry=1, temperature=0.0, client=ChatOpenAI): Give me the attendance details of everyone for 2024 — scheduled days, present da
2026-10-12 12:32:55 INFO     [app.modules.nl_query.agent.nodes.sql_generator] SQL generated — 1245 chars in 1646 chunks (prompt 123960 chars, finish='stop').
2026-10-12 12:32:55 INFO     [app.modules.nl_query.agent.nodes.syntax_validator] Syntax validation passed.
2026-10-12 12:33:45 INFO     [app.modules.nl_query.agent.nodes.semantic_critic] Semantic critic: FAIL (attempt 1/1) — GRAIN defect: GROUP BY includes employee name in addition to code, which splits groups unnecessarily; UNREQUESTED FILTER: WHERE clause filters by company code '200', a restriction not mentioned in the
2026-10-12 12:33:46 INFO     [app.modules.nl_query.knowledge_base.known_mistakes] Surfaced 3 known mistake(s) and 3 confirmed finding(s) for tables ['PYLATDTL', 'PYATNYER', 'PYATNLOG', 'PYTEMLAT', 'PYDLYATN', 'PYLEVMST', 'PYLEVBAL', 'PYLEVPRO', 'PYATTSFT', 'PYCODMAS', 'PYEMPMAS', 'PYATTSDL'].
2026-10-12 12:33:46 INFO     [app.modules.nl_query.agent.nodes.sql_generator] Regenerating SQL with semantic-critic feedback.
2026-10-12 12:33:46 INFO     [app.modules.nl_query.agent.nodes.sql_generator] Generating SQL via openai/gpt-oss-120b (retry=1, temperature=0.0, client=ChatOpenAI): Give me the attendance details of everyone for 2024 — scheduled days, present da
2026-10-12 12:33:52 INFO     [app.modules.nl_query.agent.nodes.sql_generator] SQL generated — 1125 chars in 1142 chunks (prompt 124194 chars, finish='stop').
2026-10-12 12:33:52 INFO     [app.modules.nl_query.agent.nodes.syntax_validator] Syntax validation passed.
2026-10-12 12:34:59 INFO     [app.modules.nl_query.agent.nodes.semantic_critic] Semantic critic: pass.
2026-10-12 12:34:59 INFO     [app.modules.nl_query.agent.nodes.semantic_critic] Semantic critic re-check: revision CONFIRMED fixed (2 finding(s)).
2026-10-12 12:35:00 INFO     [app.modules.nl_query.knowledge_base.known_mistakes] Recorded 2 confirmed critic finding(s) for ea1c2e5e-cfd2-4395-a7f3-da73d2150dbd/orbhrm.
2026-10-12 12:35:00 WARNING  [app.modules.nl_query.executor] Oracle SQL to execute:
SELECT "e"."PYEMPCDE" AS "EMPLOYEE_CODE", "e"."PYEMPNAM" AS "EMPLOYEE_NAME", "cat"."PYCODDES" AS "CATEGORY", COUNT(*) AS "SCHEDULED_DAYS", SUM(CASE WHEN "a"."PYPRESEN" = 1 THEN 1 ELSE 0 END) AS "PRESENT_DAYS", SUM(CASE WHEN "a"."PYABSENT" = 1 THEN 1 ELSE 0 END) AS "ABSENT_DAYS", SUM(CASE WHEN "a"."PYLATEFL" = 1 THEN 1 ELSE 0 END) AS "LATE_COUNT", SUM(CASE WHEN "a"."PYONLEAV" = 1 THEN 1 ELSE 0 END) AS "LEAVE_DAYS", SUM(COALESCE("d"."PYATNHRS", 0)) AS "TOTAL_WORKED_HOURS", SUM(CASE WHEN COALESCE("d"."PYATNHRS", 0) > 8 THEN COALESCE("d"."PYATNHRS", 0) - 8 ELSE 0 END) AS "OVERTIME_HOURS" FROM "ORBHRM"."PYATNYER" "a" JOIN "ORBHRM"."PYEMPMAS" "e" ON "e"."PYCOMCDE" = "a"."PYCOMCDE" AND "e"."PYEMPCDE" = "a"."PYEMPCDE" JOIN "ORBHRM"."PYCODMAS" "cat" ON "cat"."PYHDRCDE" = 'CT' AND "cat"."PYCOMCDE" = '999' AND "cat"."PYHDRCDE" || "cat"."PYSOFCDE" = "e"."PYCATCDE" LEFT JOIN "ORBHRM"."PYDLYATN" "d" ON "d"."PYCOMCDE" = "a"."PYCOMCDE" AND "d"."PYEMPCDE" = "a"."PYEMPCDE" AND "d"."PYATNDTE" = "a"."PYATNDTE" WHERE "a"."PYATNDTE" BETWEEN TO_DATE('2024-01-01', 'YYYY-MM-DD') AND TO_DATE('2024-12-31', 'YYYY-MM-DD') GROUP BY "e"."PYEMPCDE", "e"."PYEMPNAM", "cat"."PYCODDES" ORDER BY "e"."PYEMPCDE" ASC
2026-10-12 12:35:01 INFO     [app.modules.nl_query.executor] Oracle query done in 1161ms — 157 rows.
2026-10-12 12:35:01 INFO     [app.modules.nl_query.data_quality] Data-quality caveat(s) for executed SQL: ['PYEMPMAS.MOTHRNAM', 'PYEMPMAS.PYBASPAY', 'PYEMPMAS.PYMARTST', 'PYEMPMAS.PYSCQFLG', 'PYEMPMAS.PYSCQTYP']
2026-10-12 12:35:14 WARNING  [app.modules.nl_query.agent.nodes.result_analyzer] Summary generation failed: Expecting value: line 1 column 1 (char 0)
```
#### **44. "How many times was Nahid Chowdhury late in 2024, and what were his total late hours?" ** - FAIL

```sql
WITH params AS (
    SELECT '200' AS company_code, 'Nazim' AS employee_name,
           DATE '2024-01-01' AS date_from, DATE '2024-12-31' AS date_to
    FROM dual
),
target_employee AS (
    SELECT e.PYEMPCDE, e.PYEMPNAM
    FROM   PYEMPMAS e CROSS JOIN params p
    WHERE  e.PYCOMCDE = p.company_code
    AND    TRIM(p.employee_name) IS NOT NULL             -- a blank name must not match everyone
    AND    UPPER(e.PYEMPNAM) LIKE '%' || UPPER(TRIM(p.employee_name)) || '%'
),
/* (a) One row per calendar day in the requested range. */
calendar AS (
    SELECT p.date_from + LEVEL - 1 AS cal_date
    FROM   params p
    CONNECT BY LEVEL <= p.date_to - p.date_from + 1
),
/* (b) Weekend days (PYWKNMAS: effective-dated weekend weekday names). */
weekend_days AS (
    SELECT DISTINCT c.cal_date
    FROM   calendar c CROSS JOIN params p
    JOIN   PYWKNMAS w
      ON   w.PYCOMCDE = p.company_code
     AND   NVL(w.STATUS, 'A') = 'A'
     AND   c.cal_date BETWEEN TRUNC(w.EFFDTFROM)
                          AND TRUNC(NVL(w.EFFDTTO, DATE '9999-12-31'))
     AND   TO_CHAR(c.cal_date, 'FMDAY', 'NLS_DATE_LANGUAGE=ENGLISH') = UPPER(TRIM(w.PYWEEKEND))
),
/* (c) Public/company holidays. */
holiday_days AS (
    SELECT DISTINCT TRUNC(h.PYHOLDTE) AS cal_date
    FROM   PYHOLTAB h CROSS JOIN params p
    WHERE  h.PYCOMCDE  = p.company_code
    AND    h.PYHOLDTE >= p.date_from
    AND    h.PYHOLDTE <  p.date_to + 1
),
/* (d) Shift for each day: company-wide schedule SC001. Most recently
       maintained row wins if two valid rows ever overlap. */
schedule_ranked AS (
    SELECT c.cal_date,
           s.PYSTRTIM, s.PYENDTIM, s.PYLATTIM,
           ROW_NUMBER() OVER (PARTITION BY c.cal_date
                              ORDER BY s.TIMSTAMP DESC, s.PYSTRDTE DESC) AS rn
    FROM   calendar c CROSS JOIN params p
    JOIN   PYATTSDL s
      ON   s.PYCOMCDE = p.company_code
     AND   s.PYSDLCDE = 'SC001'
     AND   s.PYVLDFLG = 'Y'
     AND   c.cal_date BETWEEN TRUNC(s.PYSTRDTE) AND TRUNC(s.PYENDDTE)
),
schedule AS (
    SELECT cal_date,
           cal_date + (TO_NUMBER(SUBSTR(PYSTRTIM, 1, 2)) * 60 + TO_NUMBER(SUBSTR(PYSTRTIM, 3, 2))) / 1440 AS shift_start,
           cal_date + (TO_NUMBER(SUBSTR(PYENDTIM, 1, 2)) * 60 + TO_NUMBER(SUBSTR(PYENDTIM, 3, 2))) / 1440 AS shift_end,
           cal_date + (TO_NUMBER(SUBSTR(PYLATTIM, 1, 2)) * 60 + TO_NUMBER(SUBSTR(PYLATTIM, 3, 2))) / 1440 AS late_after
    FROM   schedule_ranked
    WHERE  rn = 1
),
/* (e) Employment window per employee (exit statuses ST004/ST005/ST010). */
employees AS (
    SELECT e.PYEMPCDE                                   AS emp_code,
           TRUNC(e.PYJOINDT)                            AS join_date,
           CASE WHEN e.PYSTATUS IN ('ST004', 'ST005', 'ST010')
                THEN NVL(TRUNC(e.PYSTDATE), TRUNC(e.PYJOINDT) - 1)
                ELSE DATE '9999-12-31'
           END                                          AS exit_date
    FROM   PYEMPMAS e CROSS JOIN params p
    WHERE  e.PYCOMCDE = p.company_code
),
/* (f) Employee x day grid, limited to each person's employment window. */
emp_days AS (
    SELECT e.emp_code, c.cal_date
    FROM   employees e
    JOIN   calendar  c ON c.cal_date BETWEEN e.join_date AND e.exit_date
),
/* (g) Raw punches -> first/last punch per employee per day, all terminals. */
punches AS (
    SELECT SUBSTR(a.EMPLCODE, 1, 6) AS emp_code,
           TRUNC(a.LOGDTIME)        AS cal_date,
           MIN(a.LOGDTIME)          AS first_punch,
           MAX(a.LOGDTIME)          AS last_punch,
           COUNT(*)                 AS punch_count
    FROM   PYACSLOG a CROSS JOIN params p
    WHERE  a.COMPCODE  = p.company_code
    AND    a.LOGDTIME >= p.date_from
    AND    a.LOGDTIME <  p.date_to + 1
    GROUP  BY SUBSTR(a.EMPLCODE, 1, 6), TRUNC(a.LOGDTIME)
),
/* (h) Exception applications, any APPLY_STATUS (see rule 4 above). */
exception_days AS (
    SELECT DISTINCT x.EMPLOYEE_CODE AS emp_code, c.cal_date
    FROM   ABSENT_APPROVAL_APPLICATION x CROSS JOIN params p
    JOIN   calendar c ON c.cal_date BETWEEN TRUNC(x.ABSENT_FROM) AND TRUNC(x.ABSENT_TO)
    WHERE  x.COMPANY_CODE = p.company_code
),
/* (i) Movement register entries, dated by out-time. */
movement_days AS (
    SELECT DISTINCT m.PYEMPCDE AS emp_code, TRUNC(m.PYOUTTIM) AS cal_date
    FROM   PYMOVDTL m CROSS JOIN params p
    WHERE  m.PYCOMCDE  = p.company_code
    AND    m.PYOUTTIM >= p.date_from
    AND    m.PYOUTTIM <  p.date_to + 1
),
/* (j) Leave coverage per day, counted per category (a day can count twice
       when two leave rows overlap - it happened 12 times in 2023-2024). */
leave_days AS (
    SELECT l.PYEMPCDE AS emp_code,
           c.cal_date,
           SUM(CASE WHEN l.PYLEVCDE = 'LV001' THEN 1 ELSE 0 END) AS annual_cnt,
           SUM(CASE WHEN l.PYLEVCDE = 'LV003' THEN 1 ELSE 0 END) AS medical_cnt,
           SUM(CASE WHEN l.PYLEVCDE = 'LV013' THEN 1 ELSE 0 END) AS casual_cnt,
           SUM(CASE WHEN l.PYLEVCDE = 'LV002' THEN 1 ELSE 0 END) AS special_cnt
    FROM   PYLEVAPR l CROSS JOIN params p
    JOIN   calendar c ON c.cal_date BETWEEN TRUNC(l.PYSTRDTE) AND TRUNC(l.PYCLSDTE)
    WHERE  l.PYCOMCDE = p.company_code
    GROUP  BY l.PYEMPCDE, c.cal_date
),
/* (k) Assemble every input fact for each employee-day (flags as 0/1). */
day_raw AS (
    SELECT ed.emp_code,
           ed.cal_date,
           CASE WHEN wk.cal_date IS NOT NULL THEN 1 ELSE 0 END                         AS is_weekend,
           CASE WHEN hd.cal_date IS NOT NULL THEN 1 ELSE 0 END                         AS is_holiday,
           CASE WHEN wk.cal_date IS NULL AND hd.cal_date IS NULL THEN 1 ELSE 0 END     AS is_working_day,
           sc.shift_start,
           sc.shift_end,
           sc.late_after,
           ROUND((sc.shift_end - sc.shift_start) * 86400) / 3600                       AS scheduled_hours,
           pu.first_punch,
           pu.last_punch,
           NVL(pu.punch_count, 0)                                                      AS punch_count,
           CASE WHEN pu.first_punch IS NOT NULL THEN 1 ELSE 0 END                      AS has_punch,
           CASE WHEN xd.cal_date   IS NOT NULL THEN 1 ELSE 0 END                       AS has_exception,
           CASE WHEN md.cal_date   IS NOT NULL THEN 1 ELSE 0 END                       AS has_movement,
           CASE WHEN ld.cal_date   IS NOT NULL THEN 1 ELSE 0 END                       AS is_on_leave,
           NVL(ld.annual_cnt, 0)                                                       AS annual_cnt,
           NVL(ld.medical_cnt, 0)                                                      AS medical_cnt,
           NVL(ld.casual_cnt, 0)                                                       AS casual_cnt,
           NVL(ld.special_cnt, 0)                                                      AS special_cnt
    FROM   emp_days ed CROSS JOIN params p
    LEFT JOIN weekend_days   wk ON wk.cal_date = ed.cal_date
    LEFT JOIN holiday_days   hd ON hd.cal_date = ed.cal_date
    LEFT JOIN schedule       sc ON sc.cal_date = ed.cal_date
    LEFT JOIN punches        pu ON pu.emp_code  = ed.emp_code AND pu.cal_date  = ed.cal_date
    LEFT JOIN exception_days xd ON xd.emp_code = ed.emp_code AND xd.cal_date = ed.cal_date
    LEFT JOIN movement_days  md ON md.emp_code = ed.emp_code AND md.cal_date = ed.cal_date
    LEFT JOIN leave_days     ld ON ld.emp_code = ed.emp_code AND ld.cal_date = ed.cal_date
),
/* (l) Apply the business rules. Columns are aliased to the same names the
       procedure-based file uses (EMPLOYEE_CODE, ATTENDANCE_DATE, IS_LATE,
       ...) so the downstream query logic below is otherwise unchanged. */
day_facts AS (
    SELECT f.emp_code                                                        AS EMPLOYEE_CODE,
           f.cal_date                                                        AS ATTENDANCE_DATE,
           f.is_weekend                                                      AS IS_WEEKEND,
           f.is_holiday                                                      AS IS_HOLIDAY,
           f.is_working_day                                                  AS IS_WORKING_DAY,
           f.shift_start                                                     AS SHIFT_START,
           f.shift_end                                                       AS SHIFT_END,
           f.late_after                                                      AS LATE_AFTER,
           f.scheduled_hours                                                 AS SCHEDULED_HOURS,
           f.first_punch                                                     AS FIRST_PUNCH,
           f.last_punch                                                      AS LAST_PUNCH,
           f.punch_count                                                     AS PUNCH_COUNT,
           f.has_exception                                                   AS HAS_EXCEPTION,
           f.has_movement                                                    AS HAS_MOVEMENT,
           f.is_on_leave                                                     AS IS_ON_LEAVE,
           f.annual_cnt                                                      AS ANNUAL_LEAVE_CNT,
           f.medical_cnt                                                     AS MEDICAL_LEAVE_CNT,
           f.casual_cnt                                                      AS CASUAL_LEAVE_CNT,
           f.special_cnt                                                     AS SPECIAL_LEAVE_CNT,
           -- Rule 6: present
           CASE WHEN f.is_working_day = 1 AND (f.has_punch = 1 OR f.has_exception = 1)
                THEN 1 ELSE 0 END                                            AS IS_PRESENT,
           -- Rule 7: absent
           CASE WHEN f.is_working_day = 1 AND f.has_punch = 0
                 AND f.has_exception = 0 AND f.is_on_leave = 0
                THEN 1 ELSE 0 END                                            AS IS_ABSENT,
           -- Rule 8: late
           CASE WHEN f.is_working_day = 1 AND f.has_punch = 1
                 AND f.has_exception = 0 AND f.has_movement = 0
                 AND f.first_punch > f.late_after
                THEN 1 ELSE 0 END                                            AS IS_LATE,
           CASE WHEN f.is_working_day = 1 AND f.has_punch = 1
                 AND f.has_exception = 0 AND f.has_movement = 0
                 AND f.first_punch > f.late_after
                THEN ROUND((f.first_punch - f.shift_start) * 86400) / 3600
                ELSE 0 END                                                   AS LATE_HOURS,
           -- Rule 9: worked hours
           CASE WHEN f.is_working_day = 0 THEN 0
                WHEN f.has_exception = 1 OR (f.has_movement = 1 AND f.has_punch = 1)
                THEN ROUND((GREATEST(NVL(f.last_punch,  f.shift_end),   f.shift_end)
                          - LEAST   (NVL(f.first_punch, f.shift_start), f.shift_start)) * 86400) / 3600
                WHEN f.has_punch = 1
                THEN ROUND((f.last_punch - f.first_punch) * 86400) / 3600
                ELSE 0 END                                                   AS WORKED_HOURS,
           -- "Avg Hours Missed/Day" baseline: full shift on every day punched/excused,
           -- including weekends/holidays (source quirk, reproduced faithfully).
           CASE WHEN f.has_punch = 1 OR f.has_exception = 1
                THEN NVL(f.scheduled_hours, 0) ELSE 0 END                    AS EXPECTED_HOURS,
           -- Rule 10: stayed after 19:00 (= overtime day), any day of the week
           CASE WHEN f.has_punch = 1 AND f.last_punch > f.cal_date + 19/24
                THEN 1 ELSE 0 END                                            AS STAYED_AFTER_7PM,
           CASE WHEN f.has_punch = 1 AND f.last_punch > f.cal_date + 21/24
                THEN 1 ELSE 0 END                                            AS STAYED_AFTER_9PM,
           CASE WHEN f.has_punch = 1 AND f.last_punch > f.cal_date + 19/24
                THEN ROUND((f.last_punch - f.shift_end) * 86400) / 3600
                ELSE 0 END                                                   AS OVERTIME_HOURS
    FROM   day_raw f
)
SELECT t.PYEMPCDE                       AS employee_code,
       t.PYEMPNAM                       AS employee_name,
       SUM(d.IS_LATE)                   AS late_days,
       ROUND(SUM(d.LATE_HOURS), 2)      AS late_hours,
       ROUND(SUM(d.LATE_HOURS) * 60 / NULLIF(SUM(d.IS_LATE), 0)) AS avg_minutes_late_when_late
FROM   target_employee t
JOIN   day_facts d ON d.EMPLOYEE_CODE = t.PYEMPCDE
GROUP  BY t.PYEMPCDE, t.PYEMPNAM;
```
- **Total Rows Returned:**  rows
- **Total Columns Returned:**  columns 
- **Sample Data Row:** ` `
Generated SQL: 
```sql
SELECT
  e."PYEMPCDE" AS "EMPLOYEE_CODE",
  e."PYEMPNAM" AS "EMPLOYEE_NAME",
  SUM(CASE WHEN a."PYLATEFL" = 1 THEN 1 ELSE 0 END) AS "LATE_DAYS_2024",
  SUM(CASE WHEN a."PYLATEFL" = 1 THEN COALESCE(d."PYATNHRS", 0) ELSE 0 END) AS "TOTAL_LATE_HOURS_2024"
FROM orbhrm."PYEMPMAS" e
JOIN orbhrm."PYATNYER" a
  ON a."PYCOMCDE" = e."PYCOMCDE" AND a."PYEMPCDE" = e."PYEMPCDE"
LEFT JOIN orbhrm."PYDLYATN" d
  ON d."PYCOMCDE" = e."PYCOMCDE"
  AND d."PYEMPCDE" = e."PYEMPCDE"
  AND d."PYATNDTE" = a."PYATNDTE"
WHERE
  UPPER(e."PYEMPNAM") LIKE '%NAHID%'
  AND UPPER(e."PYEMPNAM") LIKE '%CHOWDHURY%'
  AND a."PYATNDTE" BETWEEN TO_DATE('2024-01-01', 'YYYY-MM-DD') AND TO_DATE('2024-12-31', 'YYYY-MM-DD')
GROUP BY
  e."PYEMPCDE",
  e."PYEMPNAM"
```
- **Total Rows Returned:**  rows
- **Total Columns Returned:**  columns 
- **Sample Data Row:** ` `
CLI: 
```shell
INFO:     127.0.0.1:65160 - "GET /api/v1/nl-query/ea1c2e5e-cfd2-4395-a7f3-da73d2150dbd/suggestions?schema_name=orbhrm&limit=4 HTTP/1.1" 200 OK
2026-10-11 18:49:33 INFO     [app.modules.nl_query.context_builder] Table selection: 24 tables via fusion (document=30, heading=30, lexical=12) for: How many times was Nahid Chowdhury late in 2024, and what were his total late ho
2026-10-11 18:49:34 INFO     [app.modules.nl_query.context_builder] Table selection: 24 tables via fusion (document=30, heading=30, lexical=12) for: List of Employees who used more than 80% of their leave
How many times was Nahid
2026-10-11 18:49:35 INFO     [app.modules.nl_query.schema_graph] AGE join paths deduplicated: 72 edge(s) -> 11 unique for tables ['PYLATDTL', 'PYATTSDL', 'PYATNLOG', 'PYTEMLAT', 'PYATTSFT', 'PYATNYER', 'PYCODMAS', 'PYLEVMST', 'PYPCYCLE', 'PYLEVBAL', 'PYDLYATN', 'PYWKNMAS'].
2026-10-11 18:49:37 INFO     [app.modules.nl_query.table_reranker] Re-rank promoted ['PYEMPMAS', 'PYLEVAPR'] into the context for: List of Employees who used more than 80% of their leave
How many times
2026-10-11 18:49:39 INFO     [app.modules.nl_query.knowledge_base.known_mistakes] Surfaced 3 known mistake(s) and 3 confirmed finding(s) for tables ['PYLATDTL', 'PYATNLOG', 'PYTEMLAT', 'PYATTSFT', 'PYATNYER', 'PYCODMAS', 'PYLEVMST', 'PYLEVBAL', 'PYDLYATN', 'PYEMPMAS', 'PYLEVAPR', 'PYATTSDL'].
2026-10-11 18:49:39 INFO     [app.modules.nl_query.agent.nodes.sql_generator] Generating SQL via openai/gpt-oss-120b (retry=0, temperature=0.0, client=ChatOpenAI): How many times was Nahid Chowdhury late in 2024, and what were his total late ho
2026-10-11 18:49:43 INFO     [app.modules.nl_query.agent.nodes.sql_generator] SQL generated — 686 chars in 434 chunks (prompt 83238 chars, finish='stop').
2026-10-11 18:49:43 INFO     [app.modules.nl_query.agent.nodes.syntax_validator] Syntax validation passed.
2026-10-11 18:51:04 INFO     [app.modules.nl_query.agent.nodes.semantic_critic] Semantic critic: pass.
2026-10-11 18:51:04 WARNING  [app.modules.nl_query.executor] Oracle SQL to execute:
SELECT "e"."PYEMPCDE" AS "EMPLOYEE_CODE", "e"."PYEMPNAM" AS "EMPLOYEE_NAME", SUM(CASE WHEN "a"."PYLATEFL" = 1 THEN 1 ELSE 0 END) AS "LATE_DAYS_2024", SUM(CASE WHEN "a"."PYLATEFL" = 1 THEN COALESCE("d"."PYATNHRS", 0) ELSE 0 END) AS "TOTAL_LATE_HOURS_2024" FROM "ORBHRM"."PYEMPMAS" "e" JOIN "ORBHRM"."PYATNYER" "a" ON "a"."PYCOMCDE" = "e"."PYCOMCDE" AND "a"."PYEMPCDE" = "e"."PYEMPCDE" LEFT JOIN "ORBHRM"."PYDLYATN" "d" ON "d"."PYCOMCDE" = "e"."PYCOMCDE" AND "d"."PYEMPCDE" = "e"."PYEMPCDE" AND "d"."PYATNDTE" = "a"."PYATNDTE" WHERE UPPER("e"."PYEMPNAM") LIKE '%NAHID%' AND UPPER("e"."PYEMPNAM") LIKE '%CHOWDHURY%' AND "a"."PYATNDTE" BETWEEN TO_DATE('2024-01-01', 'YYYY-MM-DD') AND TO_DATE('2024-12-31', 'YYYY-MM-DD') GROUP BY "e"."PYEMPCDE", "e"."PYEMPNAM"
2026-10-11 18:51:04 INFO     [app.core.datasource_pool] Opened new oracle connection pool for datasource ea1c2e5e-cfd2-4395-a7f3-da73d2150dbd (min=1, max=10)
2026-10-11 18:51:06 INFO     [app.modules.nl_query.executor] Oracle query done in 2569ms — 1 rows.
```
#### **45. "How many days was Mohammad Nazim Ullah absent in 2024, and on which dates?" ** - FAIL
```sql
WITH params AS (
    SELECT '200' AS company_code, 'Nazim' AS employee_name,
           DATE '2024-01-01' AS date_from, DATE '2024-12-31' AS date_to
    FROM dual
),
target_employee AS (
    SELECT e.PYEMPCDE, e.PYEMPNAM
    FROM   PYEMPMAS e CROSS JOIN params p
    WHERE  e.PYCOMCDE = p.company_code
    AND    TRIM(p.employee_name) IS NOT NULL             -- a blank name must not match everyone
    AND    UPPER(e.PYEMPNAM) LIKE '%' || UPPER(TRIM(p.employee_name)) || '%'
),
/* (a) One row per calendar day in the requested range. */
calendar AS (
    SELECT p.date_from + LEVEL - 1 AS cal_date
    FROM   params p
    CONNECT BY LEVEL <= p.date_to - p.date_from + 1
),
/* (b) Weekend days (PYWKNMAS: effective-dated weekend weekday names). */
weekend_days AS (
    SELECT DISTINCT c.cal_date
    FROM   calendar c CROSS JOIN params p
    JOIN   PYWKNMAS w
      ON   w.PYCOMCDE = p.company_code
     AND   NVL(w.STATUS, 'A') = 'A'
     AND   c.cal_date BETWEEN TRUNC(w.EFFDTFROM)
                          AND TRUNC(NVL(w.EFFDTTO, DATE '9999-12-31'))
     AND   TO_CHAR(c.cal_date, 'FMDAY', 'NLS_DATE_LANGUAGE=ENGLISH') = UPPER(TRIM(w.PYWEEKEND))
),
/* (c) Public/company holidays. */
holiday_days AS (
    SELECT DISTINCT TRUNC(h.PYHOLDTE) AS cal_date
    FROM   PYHOLTAB h CROSS JOIN params p
    WHERE  h.PYCOMCDE  = p.company_code
    AND    h.PYHOLDTE >= p.date_from
    AND    h.PYHOLDTE <  p.date_to + 1
),
/* (d) Shift for each day: company-wide schedule SC001. Most recently
       maintained row wins if two valid rows ever overlap. */
schedule_ranked AS (
    SELECT c.cal_date,
           s.PYSTRTIM, s.PYENDTIM, s.PYLATTIM,
           ROW_NUMBER() OVER (PARTITION BY c.cal_date
                              ORDER BY s.TIMSTAMP DESC, s.PYSTRDTE DESC) AS rn
    FROM   calendar c CROSS JOIN params p
    JOIN   PYATTSDL s
      ON   s.PYCOMCDE = p.company_code
     AND   s.PYSDLCDE = 'SC001'
     AND   s.PYVLDFLG = 'Y'
     AND   c.cal_date BETWEEN TRUNC(s.PYSTRDTE) AND TRUNC(s.PYENDDTE)
),
schedule AS (
    SELECT cal_date,
           cal_date + (TO_NUMBER(SUBSTR(PYSTRTIM, 1, 2)) * 60 + TO_NUMBER(SUBSTR(PYSTRTIM, 3, 2))) / 1440 AS shift_start,
           cal_date + (TO_NUMBER(SUBSTR(PYENDTIM, 1, 2)) * 60 + TO_NUMBER(SUBSTR(PYENDTIM, 3, 2))) / 1440 AS shift_end,
           cal_date + (TO_NUMBER(SUBSTR(PYLATTIM, 1, 2)) * 60 + TO_NUMBER(SUBSTR(PYLATTIM, 3, 2))) / 1440 AS late_after
    FROM   schedule_ranked
    WHERE  rn = 1
),
/* (e) Employment window per employee (exit statuses ST004/ST005/ST010). */
employees AS (
    SELECT e.PYEMPCDE                                   AS emp_code,
           TRUNC(e.PYJOINDT)                            AS join_date,
           CASE WHEN e.PYSTATUS IN ('ST004', 'ST005', 'ST010')
                THEN NVL(TRUNC(e.PYSTDATE), TRUNC(e.PYJOINDT) - 1)
                ELSE DATE '9999-12-31'
           END                                          AS exit_date
    FROM   PYEMPMAS e CROSS JOIN params p
    WHERE  e.PYCOMCDE = p.company_code
),
/* (f) Employee x day grid, limited to each person's employment window. */
emp_days AS (
    SELECT e.emp_code, c.cal_date
    FROM   employees e
    JOIN   calendar  c ON c.cal_date BETWEEN e.join_date AND e.exit_date
),
/* (g) Raw punches -> first/last punch per employee per day, all terminals. */
punches AS (
    SELECT SUBSTR(a.EMPLCODE, 1, 6) AS emp_code,
           TRUNC(a.LOGDTIME)        AS cal_date,
           MIN(a.LOGDTIME)          AS first_punch,
           MAX(a.LOGDTIME)          AS last_punch,
           COUNT(*)                 AS punch_count
    FROM   PYACSLOG a CROSS JOIN params p
    WHERE  a.COMPCODE  = p.company_code
    AND    a.LOGDTIME >= p.date_from
    AND    a.LOGDTIME <  p.date_to + 1
    GROUP  BY SUBSTR(a.EMPLCODE, 1, 6), TRUNC(a.LOGDTIME)
),
/* (h) Exception applications, any APPLY_STATUS (see rule 4 above). */
exception_days AS (
    SELECT DISTINCT x.EMPLOYEE_CODE AS emp_code, c.cal_date
    FROM   ABSENT_APPROVAL_APPLICATION x CROSS JOIN params p
    JOIN   calendar c ON c.cal_date BETWEEN TRUNC(x.ABSENT_FROM) AND TRUNC(x.ABSENT_TO)
    WHERE  x.COMPANY_CODE = p.company_code
),
/* (i) Movement register entries, dated by out-time. */
movement_days AS (
    SELECT DISTINCT m.PYEMPCDE AS emp_code, TRUNC(m.PYOUTTIM) AS cal_date
    FROM   PYMOVDTL m CROSS JOIN params p
    WHERE  m.PYCOMCDE  = p.company_code
    AND    m.PYOUTTIM >= p.date_from
    AND    m.PYOUTTIM <  p.date_to + 1
),
/* (j) Leave coverage per day, counted per category (a day can count twice
       when two leave rows overlap - it happened 12 times in 2023-2024). */
leave_days AS (
    SELECT l.PYEMPCDE AS emp_code,
           c.cal_date,
           SUM(CASE WHEN l.PYLEVCDE = 'LV001' THEN 1 ELSE 0 END) AS annual_cnt,
           SUM(CASE WHEN l.PYLEVCDE = 'LV003' THEN 1 ELSE 0 END) AS medical_cnt,
           SUM(CASE WHEN l.PYLEVCDE = 'LV013' THEN 1 ELSE 0 END) AS casual_cnt,
           SUM(CASE WHEN l.PYLEVCDE = 'LV002' THEN 1 ELSE 0 END) AS special_cnt
    FROM   PYLEVAPR l CROSS JOIN params p
    JOIN   calendar c ON c.cal_date BETWEEN TRUNC(l.PYSTRDTE) AND TRUNC(l.PYCLSDTE)
    WHERE  l.PYCOMCDE = p.company_code
    GROUP  BY l.PYEMPCDE, c.cal_date
),
/* (k) Assemble every input fact for each employee-day (flags as 0/1). */
day_raw AS (
    SELECT ed.emp_code,
           ed.cal_date,
           CASE WHEN wk.cal_date IS NOT NULL THEN 1 ELSE 0 END                         AS is_weekend,
           CASE WHEN hd.cal_date IS NOT NULL THEN 1 ELSE 0 END                         AS is_holiday,
           CASE WHEN wk.cal_date IS NULL AND hd.cal_date IS NULL THEN 1 ELSE 0 END     AS is_working_day,
           sc.shift_start,
           sc.shift_end,
           sc.late_after,
           ROUND((sc.shift_end - sc.shift_start) * 86400) / 3600                       AS scheduled_hours,
           pu.first_punch,
           pu.last_punch,
           NVL(pu.punch_count, 0)                                                      AS punch_count,
           CASE WHEN pu.first_punch IS NOT NULL THEN 1 ELSE 0 END                      AS has_punch,
           CASE WHEN xd.cal_date   IS NOT NULL THEN 1 ELSE 0 END                       AS has_exception,
           CASE WHEN md.cal_date   IS NOT NULL THEN 1 ELSE 0 END                       AS has_movement,
           CASE WHEN ld.cal_date   IS NOT NULL THEN 1 ELSE 0 END                       AS is_on_leave,
           NVL(ld.annual_cnt, 0)                                                       AS annual_cnt,
           NVL(ld.medical_cnt, 0)                                                      AS medical_cnt,
           NVL(ld.casual_cnt, 0)                                                       AS casual_cnt,
           NVL(ld.special_cnt, 0)                                                      AS special_cnt
    FROM   emp_days ed CROSS JOIN params p
    LEFT JOIN weekend_days   wk ON wk.cal_date = ed.cal_date
    LEFT JOIN holiday_days   hd ON hd.cal_date = ed.cal_date
    LEFT JOIN schedule       sc ON sc.cal_date = ed.cal_date
    LEFT JOIN punches        pu ON pu.emp_code  = ed.emp_code AND pu.cal_date  = ed.cal_date
    LEFT JOIN exception_days xd ON xd.emp_code = ed.emp_code AND xd.cal_date = ed.cal_date
    LEFT JOIN movement_days  md ON md.emp_code = ed.emp_code AND md.cal_date = ed.cal_date
    LEFT JOIN leave_days     ld ON ld.emp_code = ed.emp_code AND ld.cal_date = ed.cal_date
),
/* (l) Apply the business rules. Columns are aliased to the same names the
       procedure-based file uses (EMPLOYEE_CODE, ATTENDANCE_DATE, IS_LATE,
       ...) so the downstream query logic below is otherwise unchanged. */
day_facts AS (
    SELECT f.emp_code                                                        AS EMPLOYEE_CODE,
           f.cal_date                                                        AS ATTENDANCE_DATE,
           f.is_weekend                                                      AS IS_WEEKEND,
           f.is_holiday                                                      AS IS_HOLIDAY,
           f.is_working_day                                                  AS IS_WORKING_DAY,
           f.shift_start                                                     AS SHIFT_START,
           f.shift_end                                                       AS SHIFT_END,
           f.late_after                                                      AS LATE_AFTER,
           f.scheduled_hours                                                 AS SCHEDULED_HOURS,
           f.first_punch                                                     AS FIRST_PUNCH,
           f.last_punch                                                      AS LAST_PUNCH,
           f.punch_count                                                     AS PUNCH_COUNT,
           f.has_exception                                                   AS HAS_EXCEPTION,
           f.has_movement                                                    AS HAS_MOVEMENT,
           f.is_on_leave                                                     AS IS_ON_LEAVE,
           f.annual_cnt                                                      AS ANNUAL_LEAVE_CNT,
           f.medical_cnt                                                     AS MEDICAL_LEAVE_CNT,
           f.casual_cnt                                                      AS CASUAL_LEAVE_CNT,
           f.special_cnt                                                     AS SPECIAL_LEAVE_CNT,
           -- Rule 6: present
           CASE WHEN f.is_working_day = 1 AND (f.has_punch = 1 OR f.has_exception = 1)
                THEN 1 ELSE 0 END                                            AS IS_PRESENT,
           -- Rule 7: absent
           CASE WHEN f.is_working_day = 1 AND f.has_punch = 0
                 AND f.has_exception = 0 AND f.is_on_leave = 0
                THEN 1 ELSE 0 END                                            AS IS_ABSENT,
           -- Rule 8: late
           CASE WHEN f.is_working_day = 1 AND f.has_punch = 1
                 AND f.has_exception = 0 AND f.has_movement = 0
                 AND f.first_punch > f.late_after
                THEN 1 ELSE 0 END                                            AS IS_LATE,
           CASE WHEN f.is_working_day = 1 AND f.has_punch = 1
                 AND f.has_exception = 0 AND f.has_movement = 0
                 AND f.first_punch > f.late_after
                THEN ROUND((f.first_punch - f.shift_start) * 86400) / 3600
                ELSE 0 END                                                   AS LATE_HOURS,
           -- Rule 9: worked hours
           CASE WHEN f.is_working_day = 0 THEN 0
                WHEN f.has_exception = 1 OR (f.has_movement = 1 AND f.has_punch = 1)
                THEN ROUND((GREATEST(NVL(f.last_punch,  f.shift_end),   f.shift_end)
                          - LEAST   (NVL(f.first_punch, f.shift_start), f.shift_start)) * 86400) / 3600
                WHEN f.has_punch = 1
                THEN ROUND((f.last_punch - f.first_punch) * 86400) / 3600
                ELSE 0 END                                                   AS WORKED_HOURS,
           -- "Avg Hours Missed/Day" baseline: full shift on every day punched/excused,
           -- including weekends/holidays (source quirk, reproduced faithfully).
           CASE WHEN f.has_punch = 1 OR f.has_exception = 1
                THEN NVL(f.scheduled_hours, 0) ELSE 0 END                    AS EXPECTED_HOURS,
           -- Rule 10: stayed after 19:00 (= overtime day), any day of the week
           CASE WHEN f.has_punch = 1 AND f.last_punch > f.cal_date + 19/24
                THEN 1 ELSE 0 END                                            AS STAYED_AFTER_7PM,
           CASE WHEN f.has_punch = 1 AND f.last_punch > f.cal_date + 21/24
                THEN 1 ELSE 0 END                                            AS STAYED_AFTER_9PM,
           CASE WHEN f.has_punch = 1 AND f.last_punch > f.cal_date + 19/24
                THEN ROUND((f.last_punch - f.shift_end) * 86400) / 3600
                ELSE 0 END                                                   AS OVERTIME_HOURS
    FROM   day_raw f
)
SELECT t.PYEMPCDE        AS employee_code,
       t.PYEMPNAM        AS employee_name,
       d.ATTENDANCE_DATE AS absent_date,
       COUNT(*) OVER (PARTITION BY t.PYEMPCDE) AS total_absent_days   -- same number on every row
FROM   target_employee t
JOIN   day_facts d ON d.EMPLOYEE_CODE = t.PYEMPCDE
WHERE  d.IS_ABSENT = 1
ORDER  BY t.PYEMPCDE, d.ATTENDANCE_DATE;
```
1 day (29-May-2024).
- **Total Rows Returned:**  rows
- **Total Columns Returned:**  columns 
- **Sample Data Row:** ` `

Generated sql: 
```sql
SELECT
  "a"."PYATNDTE" AS "ABSENT_DATE",
  COUNT(*) OVER () AS "TOTAL_ABSENCES_2024"
FROM orbhrm."PYATNYER" "a"
JOIN orbhrm."PYEMPMAS" "e"
  ON "a"."PYCOMCDE" = "e"."PYCOMCDE" AND "a"."PYEMPCDE" = "e"."PYEMPCDE"
WHERE
  UPPER("e"."PYEMPNAM") LIKE '%MOHAMMAD%'
  AND UPPER("e"."PYEMPNAM") LIKE '%NAZIM%'
  AND UPPER("e"."PYEMPNAM") LIKE '%ULLAH%'
  AND "a"."PYABSENT" = 1
  AND "a"."PYATNDTE" BETWEEN TO_DATE('2024-01-01', 'YYYY-MM-DD') AND TO_DATE('2024-12-31', 'YYYY-MM-DD')
ORDER BY
  "a"."PYATNDTE" ASC
```
- **Total Rows Returned:**  rows
- **Total Columns Returned:**  columns 
- **Sample Data Row:** ` `
CLI: 
```shell
2026-10-12 09:28:18 INFO     [app.modules.nl_query.intent.classifier] Intent decision | route=sql_query relation=new_topic source=verifier escalations=lightweight_timeout notes=- light=granite4.1:3b:timeout:12622ms verifier=openai/gpt-oss-20b:valid:12277ms prompt=intent-v4
2026-10-12 09:28:30 INFO     [app.modules.nl_query.context_builder] Table selection: 24 tables via fusion (document=30, heading=30, lexical=12) for: How many times was Mohammad Nazim Ullah absent in 2024, and on which dates?
2026-10-12 09:28:31 INFO     [app.modules.nl_query.schema_graph] AGE join paths deduplicated: 81 edge(s) -> 10 unique for tables ['PYTEMLAT', 'ABSENT_APPROVAL_APPLICATION', 'PYATNLOG', 'PYSUMATN_LOG', 'PYLEVBAL', 'PYLFADUE', 'PYHEDDIF', 'PYATNYER', 'PYLATDTL', 'PYHOLTAB', 'PYDLYATN', 'PYEMPMAS'].
2026-10-12 09:28:36 INFO     [app.modules.nl_query.knowledge_base.known_mistakes] Surfaced 3 known mistake(s) and 3 confirmed finding(s) for tables ['PYTEMLAT', 'ABSENT_APPROVAL_APPLICATION', 'PYATNLOG', 'PYSUMATN_LOG', 'PYLEVBAL', 'PYLFADUE', 'PYATNYER', 'PYLATDTL', 'PYDLYATN', 'PYEMPMAS', 'PYHEDDIF', 'PYHOLTAB'].
2026-10-12 09:28:37 INFO     [app.modules.nl_query.agent.nodes.sql_generator] Generating SQL via openai/gpt-oss-120b (retry=0, temperature=0.0, client=ChatOpenAI): How many times was Mohammad Nazim Ullah absent in 2024, and on which dates?
2026-10-12 09:29:05 INFO     [app.modules.nl_query.agent.nodes.sql_generator] SQL generated — 537 chars in 507 chunks (prompt 69447 chars, finish='stop').
2026-10-12 09:29:05 INFO     [app.modules.nl_query.agent.nodes.syntax_validator] Syntax validation passed.
2026-10-12 09:33:08 INFO     [app.modules.nl_query.agent.nodes.semantic_critic] Semantic critic: pass.
2026-10-12 09:33:08 WARNING  [app.modules.nl_query.executor] Oracle SQL to execute:
SELECT "e"."PYEMPCDE" AS "EMPLOYEE_CODE", "e"."PYEMPNAM" AS "EMPLOYEE_NAME", "a"."PYATNDTE" AS "ABSENT_DATE", COUNT(*) OVER (PARTITION BY "e"."PYEMPCDE") AS "TOTAL_ABSENT_COUNT" FROM "ORBHRM"."PYEMPMAS" "e" JOIN "ORBHRM"."PYATNYER" "a" ON "a"."PYCOMCDE" = "e"."PYCOMCDE" AND "a"."PYEMPCDE" = "e"."PYEMPCDE" WHERE UPPER("e"."PYEMPNAM") LIKE '%MOHAMMAD%' AND UPPER("e"."PYEMPNAM") LIKE '%NAZIM%' AND UPPER("e"."PYEMPNAM") LIKE '%ULLAH%' AND "a"."PYATNDTE" BETWEEN TO_DATE('2024-01-01', 'YYYY-MM-DD') AND TO_DATE('2024-12-31', 'YYYY-MM-DD') AND "a"."PYABSENT" = 1 ORDER BY "a"."PYATNDTE"
2026-10-12 09:33:08 INFO     [app.core.datasource_pool] Opened new oracle connection pool for datasource ea1c2e5e-cfd2-4395-a7f3-da73d2150dbd (min=1, max=10)
2026-10-12 09:33:30 INFO     [app.modules.nl_query.executor] Oracle query done in 21794ms — 0 rows.
2026-10-12 09:33:30 INFO     [app.modules.nl_query.agent.nodes.sql_executor] Joined query returned 0 rows — retrying once with a join hint (attempt 1/1).
2026-10-12 09:33:32 INFO     [app.modules.nl_query.knowledge_base.known_mistakes] Surfaced 3 known mistake(s) and 3 confirmed finding(s) for tables ['PYTEMLAT', 'ABSENT_APPROVAL_APPLICATION', 'PYATNLOG', 'PYSUMATN_LOG', 'PYLEVBAL', 'PYLFADUE', 'PYATNYER', 'PYLATDTL', 'PYDLYATN', 'PYEMPMAS', 'PYHEDDIF', 'PYHOLTAB'].
2026-10-12 09:33:33 INFO     [app.modules.nl_query.agent.nodes.sql_generator] Regenerating after an empty joined result for: How many times was Mohammad Nazim Ullah absent in 2024, and on which dates?
2026-10-12 09:33:33 INFO     [app.modules.nl_query.agent.nodes.sql_generator] Generating SQL via openai/gpt-oss-120b (retry=0, temperature=0.0, client=ChatOpenAI): How many times was Mohammad Nazim Ullah absent in 2024, and on which dates?
2026-10-12 09:33:51 INFO     [app.modules.nl_query.agent.nodes.sql_generator] SQL generated — 598 chars in 345 chunks (prompt 110846 chars, finish='stop').
2026-10-12 09:33:51 INFO     [app.modules.nl_query.agent.nodes.syntax_validator] Syntax validation passed.
2026-10-12 09:34:37 INFO     [app.modules.nl_query.agent.nodes.semantic_critic] Semantic critic: FAIL (attempt 1/1) — GRAIN: GROUP BY includes employee name in addition to employee code, causing an unnecessary split of the result set.
2026-10-12 09:34:39 INFO     [app.modules.nl_query.knowledge_base.known_mistakes] Surfaced 3 known mistake(s) and 3 confirmed finding(s) for tables ['PYTEMLAT', 'ABSENT_APPROVAL_APPLICATION', 'PYATNLOG', 'PYSUMATN_LOG', 'PYLEVBAL', 'PYLFADUE', 'PYATNYER', 'PYLATDTL', 'PYDLYATN', 'PYEMPMAS', 'PYHEDDIF', 'PYHOLTAB'].
2026-10-12 09:34:39 INFO     [app.modules.nl_query.agent.nodes.sql_generator] Regenerating after an empty joined result for: How many times was Mohammad Nazim Ullah absent in 2024, and on which dates?
2026-10-12 09:34:39 INFO     [app.modules.nl_query.agent.nodes.sql_generator] Regenerating SQL with semantic-critic feedback.
2026-10-12 09:34:39 INFO     [app.modules.nl_query.agent.nodes.sql_generator] Generating SQL via openai/gpt-oss-120b (retry=0, temperature=0.0, client=ChatOpenAI): How many times was Mohammad Nazim Ullah absent in 2024, and on which dates?
2026-10-12 09:34:56 INFO     [app.modules.nl_query.agent.nodes.sql_generator] SQL generated — 471 chars in 424 chunks (prompt 111214 chars, finish='stop').
2026-10-12 09:34:56 INFO     [app.modules.nl_query.agent.nodes.syntax_validator] Syntax validation passed.
2026-10-12 09:35:39 INFO     [app.modules.nl_query.agent.nodes.semantic_critic] Semantic critic: pass.
2026-10-12 09:35:39 INFO     [app.modules.nl_query.agent.nodes.semantic_critic] Semantic critic re-check: revision CONFIRMED fixed (1 finding(s)).
2026-10-12 09:35:39 INFO     [app.modules.nl_query.knowledge_base.known_mistakes] Recorded 1 confirmed critic finding(s) for ea1c2e5e-cfd2-4395-a7f3-da73d2150dbd/orbhrm.
2026-10-12 09:35:39 WARNING  [app.modules.nl_query.executor] Oracle SQL to execute:
SELECT "a"."PYATNDTE" AS "ABSENT_DATE", COUNT(*) OVER () AS "TOTAL_ABSENCES_2024" FROM "ORBHRM"."PYATNYER" "a" JOIN "ORBHRM"."PYEMPMAS" "e" ON "a"."PYCOMCDE" = "e"."PYCOMCDE" AND "a"."PYEMPCDE" = "e"."PYEMPCDE" WHERE UPPER("e"."PYEMPNAM") LIKE '%MOHAMMAD%' AND UPPER("e"."PYEMPNAM") LIKE '%NAZIM%' AND UPPER("e"."PYEMPNAM") LIKE '%ULLAH%' AND "a"."PYABSENT" = 1 AND "a"."PYATNDTE" BETWEEN TO_DATE('2024-01-01', 'YYYY-MM-DD') AND TO_DATE('2024-12-31', 'YYYY-MM-DD') ORDER BY "a"."PYATNDTE" ASC
2026-10-12 09:35:39 INFO     [app.modules.nl_query.executor] Oracle query done in 113ms — 0 rows.
2026-10-12 09:35:39 INFO     [app.modules.nl_query.data_quality] Data-quality caveat(s) for executed SQL: ['PYEMPMAS.MOTHRNAM', 'PYEMPMAS.PYBASPAY', 'PYEMPMAS.PYMARTST', 'PYEMPMAS.PYSCQFLG', 'PYEMPMAS.PYSCQTYP']
```

#### **46. "Who was late the most in 2024? Give me the top 10."** - Partial Pass
```sql
WITH params AS (
    SELECT '200' AS company_code, DATE '2024-01-01' AS date_from, DATE '2024-12-31' AS date_to,
           10 AS top_n
    FROM dual
),
/* (a) One row per calendar day in the requested range. */
calendar AS (
    SELECT p.date_from + LEVEL - 1 AS cal_date
    FROM   params p
    CONNECT BY LEVEL <= p.date_to - p.date_from + 1
),
/* (b) Weekend days (PYWKNMAS: effective-dated weekend weekday names). */
weekend_days AS (
    SELECT DISTINCT c.cal_date
    FROM   calendar c CROSS JOIN params p
    JOIN   PYWKNMAS w
      ON   w.PYCOMCDE = p.company_code
     AND   NVL(w.STATUS, 'A') = 'A'
     AND   c.cal_date BETWEEN TRUNC(w.EFFDTFROM)
                          AND TRUNC(NVL(w.EFFDTTO, DATE '9999-12-31'))
     AND   TO_CHAR(c.cal_date, 'FMDAY', 'NLS_DATE_LANGUAGE=ENGLISH') = UPPER(TRIM(w.PYWEEKEND))
),
/* (c) Public/company holidays. */
holiday_days AS (
    SELECT DISTINCT TRUNC(h.PYHOLDTE) AS cal_date
    FROM   PYHOLTAB h CROSS JOIN params p
    WHERE  h.PYCOMCDE  = p.company_code
    AND    h.PYHOLDTE >= p.date_from
    AND    h.PYHOLDTE <  p.date_to + 1
),
/* (d) Shift for each day: company-wide schedule SC001. Most recently
       maintained row wins if two valid rows ever overlap. */
schedule_ranked AS (
    SELECT c.cal_date,
           s.PYSTRTIM, s.PYENDTIM, s.PYLATTIM,
           ROW_NUMBER() OVER (PARTITION BY c.cal_date
                              ORDER BY s.TIMSTAMP DESC, s.PYSTRDTE DESC) AS rn
    FROM   calendar c CROSS JOIN params p
    JOIN   PYATTSDL s
      ON   s.PYCOMCDE = p.company_code
     AND   s.PYSDLCDE = 'SC001'
     AND   s.PYVLDFLG = 'Y'
     AND   c.cal_date BETWEEN TRUNC(s.PYSTRDTE) AND TRUNC(s.PYENDDTE)
),
schedule AS (
    SELECT cal_date,
           cal_date + (TO_NUMBER(SUBSTR(PYSTRTIM, 1, 2)) * 60 + TO_NUMBER(SUBSTR(PYSTRTIM, 3, 2))) / 1440 AS shift_start,
           cal_date + (TO_NUMBER(SUBSTR(PYENDTIM, 1, 2)) * 60 + TO_NUMBER(SUBSTR(PYENDTIM, 3, 2))) / 1440 AS shift_end,
           cal_date + (TO_NUMBER(SUBSTR(PYLATTIM, 1, 2)) * 60 + TO_NUMBER(SUBSTR(PYLATTIM, 3, 2))) / 1440 AS late_after
    FROM   schedule_ranked
    WHERE  rn = 1
),
/* (e) Employment window per employee (exit statuses ST004/ST005/ST010). */
employees AS (
    SELECT e.PYEMPCDE                                   AS emp_code,
           TRUNC(e.PYJOINDT)                            AS join_date,
           CASE WHEN e.PYSTATUS IN ('ST004', 'ST005', 'ST010')
                THEN NVL(TRUNC(e.PYSTDATE), TRUNC(e.PYJOINDT) - 1)
                ELSE DATE '9999-12-31'
           END                                          AS exit_date
    FROM   PYEMPMAS e CROSS JOIN params p
    WHERE  e.PYCOMCDE = p.company_code
),
/* (f) Employee x day grid, limited to each person's employment window. */
emp_days AS (
    SELECT e.emp_code, c.cal_date
    FROM   employees e
    JOIN   calendar  c ON c.cal_date BETWEEN e.join_date AND e.exit_date
),
/* (g) Raw punches -> first/last punch per employee per day, all terminals. */
punches AS (
    SELECT SUBSTR(a.EMPLCODE, 1, 6) AS emp_code,
           TRUNC(a.LOGDTIME)        AS cal_date,
           MIN(a.LOGDTIME)          AS first_punch,
           MAX(a.LOGDTIME)          AS last_punch,
           COUNT(*)                 AS punch_count
    FROM   PYACSLOG a CROSS JOIN params p
    WHERE  a.COMPCODE  = p.company_code
    AND    a.LOGDTIME >= p.date_from
    AND    a.LOGDTIME <  p.date_to + 1
    GROUP  BY SUBSTR(a.EMPLCODE, 1, 6), TRUNC(a.LOGDTIME)
),
/* (h) Exception applications, any APPLY_STATUS (see rule 4 above). */
exception_days AS (
    SELECT DISTINCT x.EMPLOYEE_CODE AS emp_code, c.cal_date
    FROM   ABSENT_APPROVAL_APPLICATION x CROSS JOIN params p
    JOIN   calendar c ON c.cal_date BETWEEN TRUNC(x.ABSENT_FROM) AND TRUNC(x.ABSENT_TO)
    WHERE  x.COMPANY_CODE = p.company_code
),
/* (i) Movement register entries, dated by out-time. */
movement_days AS (
    SELECT DISTINCT m.PYEMPCDE AS emp_code, TRUNC(m.PYOUTTIM) AS cal_date
    FROM   PYMOVDTL m CROSS JOIN params p
    WHERE  m.PYCOMCDE  = p.company_code
    AND    m.PYOUTTIM >= p.date_from
    AND    m.PYOUTTIM <  p.date_to + 1
),
/* (j) Leave coverage per day, counted per category (a day can count twice
       when two leave rows overlap - it happened 12 times in 2023-2024). */
leave_days AS (
    SELECT l.PYEMPCDE AS emp_code,
           c.cal_date,
           SUM(CASE WHEN l.PYLEVCDE = 'LV001' THEN 1 ELSE 0 END) AS annual_cnt,
           SUM(CASE WHEN l.PYLEVCDE = 'LV003' THEN 1 ELSE 0 END) AS medical_cnt,
           SUM(CASE WHEN l.PYLEVCDE = 'LV013' THEN 1 ELSE 0 END) AS casual_cnt,
           SUM(CASE WHEN l.PYLEVCDE = 'LV002' THEN 1 ELSE 0 END) AS special_cnt
    FROM   PYLEVAPR l CROSS JOIN params p
    JOIN   calendar c ON c.cal_date BETWEEN TRUNC(l.PYSTRDTE) AND TRUNC(l.PYCLSDTE)
    WHERE  l.PYCOMCDE = p.company_code
    GROUP  BY l.PYEMPCDE, c.cal_date
),
/* (k) Assemble every input fact for each employee-day (flags as 0/1). */
day_raw AS (
    SELECT ed.emp_code,
           ed.cal_date,
           CASE WHEN wk.cal_date IS NOT NULL THEN 1 ELSE 0 END                         AS is_weekend,
           CASE WHEN hd.cal_date IS NOT NULL THEN 1 ELSE 0 END                         AS is_holiday,
           CASE WHEN wk.cal_date IS NULL AND hd.cal_date IS NULL THEN 1 ELSE 0 END     AS is_working_day,
           sc.shift_start,
           sc.shift_end,
           sc.late_after,
           ROUND((sc.shift_end - sc.shift_start) * 86400) / 3600                       AS scheduled_hours,
           pu.first_punch,
           pu.last_punch,
           NVL(pu.punch_count, 0)                                                      AS punch_count,
           CASE WHEN pu.first_punch IS NOT NULL THEN 1 ELSE 0 END                      AS has_punch,
           CASE WHEN xd.cal_date   IS NOT NULL THEN 1 ELSE 0 END                       AS has_exception,
           CASE WHEN md.cal_date   IS NOT NULL THEN 1 ELSE 0 END                       AS has_movement,
           CASE WHEN ld.cal_date   IS NOT NULL THEN 1 ELSE 0 END                       AS is_on_leave,
           NVL(ld.annual_cnt, 0)                                                       AS annual_cnt,
           NVL(ld.medical_cnt, 0)                                                      AS medical_cnt,
           NVL(ld.casual_cnt, 0)                                                       AS casual_cnt,
           NVL(ld.special_cnt, 0)                                                      AS special_cnt
    FROM   emp_days ed CROSS JOIN params p
    LEFT JOIN weekend_days   wk ON wk.cal_date = ed.cal_date
    LEFT JOIN holiday_days   hd ON hd.cal_date = ed.cal_date
    LEFT JOIN schedule       sc ON sc.cal_date = ed.cal_date
    LEFT JOIN punches        pu ON pu.emp_code  = ed.emp_code AND pu.cal_date  = ed.cal_date
    LEFT JOIN exception_days xd ON xd.emp_code = ed.emp_code AND xd.cal_date = ed.cal_date
    LEFT JOIN movement_days  md ON md.emp_code = ed.emp_code AND md.cal_date = ed.cal_date
    LEFT JOIN leave_days     ld ON ld.emp_code = ed.emp_code AND ld.cal_date = ed.cal_date
),
/* (l) Apply the business rules. Columns are aliased to the same names the
       procedure-based file uses (EMPLOYEE_CODE, ATTENDANCE_DATE, IS_LATE,
       ...) so the downstream query logic below is otherwise unchanged. */
day_facts AS (
    SELECT f.emp_code                                                        AS EMPLOYEE_CODE,
           f.cal_date                                                        AS ATTENDANCE_DATE,
           f.is_weekend                                                      AS IS_WEEKEND,
           f.is_holiday                                                      AS IS_HOLIDAY,
           f.is_working_day                                                  AS IS_WORKING_DAY,
           f.shift_start                                                     AS SHIFT_START,
           f.shift_end                                                       AS SHIFT_END,
           f.late_after                                                      AS LATE_AFTER,
           f.scheduled_hours                                                 AS SCHEDULED_HOURS,
           f.first_punch                                                     AS FIRST_PUNCH,
           f.last_punch                                                      AS LAST_PUNCH,
           f.punch_count                                                     AS PUNCH_COUNT,
           f.has_exception                                                   AS HAS_EXCEPTION,
           f.has_movement                                                    AS HAS_MOVEMENT,
           f.is_on_leave                                                     AS IS_ON_LEAVE,
           f.annual_cnt                                                      AS ANNUAL_LEAVE_CNT,
           f.medical_cnt                                                     AS MEDICAL_LEAVE_CNT,
           f.casual_cnt                                                      AS CASUAL_LEAVE_CNT,
           f.special_cnt                                                     AS SPECIAL_LEAVE_CNT,
           -- Rule 6: present
           CASE WHEN f.is_working_day = 1 AND (f.has_punch = 1 OR f.has_exception = 1)
                THEN 1 ELSE 0 END                                            AS IS_PRESENT,
           -- Rule 7: absent
           CASE WHEN f.is_working_day = 1 AND f.has_punch = 0
                 AND f.has_exception = 0 AND f.is_on_leave = 0
                THEN 1 ELSE 0 END                                            AS IS_ABSENT,
           -- Rule 8: late
           CASE WHEN f.is_working_day = 1 AND f.has_punch = 1
                 AND f.has_exception = 0 AND f.has_movement = 0
                 AND f.first_punch > f.late_after
                THEN 1 ELSE 0 END                                            AS IS_LATE,
           CASE WHEN f.is_working_day = 1 AND f.has_punch = 1
                 AND f.has_exception = 0 AND f.has_movement = 0
                 AND f.first_punch > f.late_after
                THEN ROUND((f.first_punch - f.shift_start) * 86400) / 3600
                ELSE 0 END                                                   AS LATE_HOURS,
           -- Rule 9: worked hours
           CASE WHEN f.is_working_day = 0 THEN 0
                WHEN f.has_exception = 1 OR (f.has_movement = 1 AND f.has_punch = 1)
                THEN ROUND((GREATEST(NVL(f.last_punch,  f.shift_end),   f.shift_end)
                          - LEAST   (NVL(f.first_punch, f.shift_start), f.shift_start)) * 86400) / 3600
                WHEN f.has_punch = 1
                THEN ROUND((f.last_punch - f.first_punch) * 86400) / 3600
                ELSE 0 END                                                   AS WORKED_HOURS,
           -- "Avg Hours Missed/Day" baseline: full shift on every day punched/excused,
           -- including weekends/holidays (source quirk, reproduced faithfully).
           CASE WHEN f.has_punch = 1 OR f.has_exception = 1
                THEN NVL(f.scheduled_hours, 0) ELSE 0 END                    AS EXPECTED_HOURS,
           -- Rule 10: stayed after 19:00 (= overtime day), any day of the week
           CASE WHEN f.has_punch = 1 AND f.last_punch > f.cal_date + 19/24
                THEN 1 ELSE 0 END                                            AS STAYED_AFTER_7PM,
           CASE WHEN f.has_punch = 1 AND f.last_punch > f.cal_date + 21/24
                THEN 1 ELSE 0 END                                            AS STAYED_AFTER_9PM,
           CASE WHEN f.has_punch = 1 AND f.last_punch > f.cal_date + 19/24
                THEN ROUND((f.last_punch - f.shift_end) * 86400) / 3600
                ELSE 0 END                                                   AS OVERTIME_HOURS
    FROM   day_raw f
),
late_totals AS (
    SELECT d.EMPLOYEE_CODE,
           SUM(d.IS_LATE)    AS late_days,
           SUM(d.LATE_HOURS) AS late_hours
    FROM   day_facts d
    GROUP  BY d.EMPLOYEE_CODE
),
ranked AS (
    -- RANK (not ROW_NUMBER) so ties share a position instead of being cut arbitrarily
    SELECT lt.*, RANK() OVER (ORDER BY lt.late_days DESC, lt.late_hours DESC) AS late_rank
    FROM   late_totals lt
    WHERE  lt.late_days > 0
)
SELECT r.late_rank, r.EMPLOYEE_CODE AS employee_code, e.PYEMPNAM AS employee_name,
       r.late_days, ROUND(r.late_hours, 2) AS late_hours
FROM   ranked r
CROSS  JOIN params p
JOIN   PYEMPMAS e ON e.PYCOMCDE = p.company_code AND e.PYEMPCDE = r.EMPLOYEE_CODE
WHERE  r.late_rank <= p.top_n
ORDER  BY r.late_rank, r.EMPLOYEE_CODE;
```
#1 Khandaker Zahid Bin Ahmed, 192 late days, 316.01 late hours.
- **Total Rows Returned:**  rows
- **Total Columns Returned:**  columns 
- **Sample Data Row:** ` `

Generated Query: 
```sql
SELECT
  a."PYEMPCDE" AS "EMPLOYEE_CODE",
  e."PYEMPNAM" AS "EMPLOYEE_NAME",
  COUNT(*) AS "LATE_DAYS_2024"
FROM orbhrm."PYATNYER" a
JOIN orbhrm."PYEMPMAS" e
  ON a."PYCOMCDE" = e."PYCOMCDE"
  AND a."PYEMPCDE" = e."PYEMPCDE"
WHERE
  a."PYCOMCDE" = '200'
  AND a."PYLATEFL" = 1
  AND a."PYATNDTE" BETWEEN TO_DATE('2024-01-01','YYYY-MM-DD')
                        AND TO_DATE('2024-12-31','YYYY-MM-DD')
GROUP BY
  a."PYEMPCDE",
  e."PYEMPNAM"
ORDER BY
  "LATE_DAYS_2024" DESC
FETCH FIRST 10 ROWS ONLY
```
- **Total Rows Returned:**  rows
- **Total Columns Returned:**  columns 
- **Sample Data Row:** ` `
CLI: 
```shell
INFO:     127.0.0.1:60630 - "GET /api/v1/nl-query/ea1c2e5e-cfd2-4395-a7f3-da73d2150dbd/suggestions?schema_name=orbhrm&limit=4 HTTP/1.1" 200 OK
2026-10-12 09:38:42 INFO     [app.modules.nl_query.intent.classifier] Intent decision | route=sql_query relation=topic_switch source=verifier escalations=lightweight_timeout notes=- light=granite4.1:3b:timeout:12397ms verifier=openai/gpt-oss-20b:valid:3040ms prompt=intent-v4
2026-10-12 09:38:43 INFO     [app.modules.nl_query.context_builder] Table selection: 24 tables via fusion (document=30, heading=30, lexical=11) for: Who was late the most in 2024? Give me the top 10.
2026-10-12 09:38:45 INFO     [app.modules.nl_query.schema_graph] AGE join paths deduplicated: 91 edge(s) -> 11 unique for tables ['PYLATDTL', 'PYTEMLAT', 'PYATNYER', 'PYATNLOG', 'PYATTSDL', 'PYDLYATN', 'PYATTSFT', 'PYLEVPRO', 'PYCODMAS', 'PYHEDDIF', 'PYBNSDTL', 'PYLEVBAL'].
2026-10-12 09:38:46 INFO     [app.modules.nl_query.table_reranker] Re-rank promoted ['PYEMPMAS'] into the context for: Who was late the most in 2024? Give me the top 10.
2026-10-12 09:38:48 INFO     [app.modules.nl_query.knowledge_base.known_mistakes] Surfaced 3 known mistake(s) and 3 confirmed finding(s) for tables ['PYLATDTL', 'PYTEMLAT', 'PYATNYER', 'PYATNLOG', 'PYDLYATN', 'PYATTSFT', 'PYLEVPRO', 'PYCODMAS', 'PYBNSDTL', 'PYLEVBAL', 'PYEMPMAS', 'PYATTSDL'].
2026-10-12 09:38:48 INFO     [app.modules.nl_query.agent.nodes.sql_generator] Generating SQL via openai/gpt-oss-120b (retry=0, temperature=0.0, client=ChatOpenAI): Who was late the most in 2024? Give me the top 10.
2026-10-12 09:38:55 INFO     [app.modules.nl_query.agent.nodes.sql_generator] SQL generated — 499 chars in 308 chunks (prompt 77214 chars, finish='stop').
2026-10-12 09:38:55 INFO     [app.modules.nl_query.agent.nodes.syntax_validator] Syntax validation passed.
2026-10-12 09:41:39 INFO     [app.modules.nl_query.agent.nodes.semantic_critic] Semantic critic: pass.
2026-10-12 09:41:39 WARNING  [app.modules.nl_query.executor] Oracle SQL to execute:
SELECT "a"."PYEMPCDE" AS "EMPLOYEE_CODE", "e"."PYEMPNAM" AS "EMPLOYEE_NAME", COUNT(*) AS "LATE_DAYS_2024" FROM "ORBHRM"."PYATNYER" "a" JOIN "ORBHRM"."PYEMPMAS" "e" ON "a"."PYCOMCDE" = "e"."PYCOMCDE" AND "a"."PYEMPCDE" = "e"."PYEMPCDE" WHERE "a"."PYCOMCDE" = '200' AND "a"."PYLATEFL" = 1 AND "a"."PYATNDTE" BETWEEN TO_DATE('2024-01-01', 'YYYY-MM-DD') AND TO_DATE('2024-12-31', 'YYYY-MM-DD') GROUP BY "a"."PYEMPCDE", "e"."PYEMPNAM" ORDER BY "LATE_DAYS_2024" DESC FETCH FIRST 10 ROWS ONLY
2026-10-12 09:41:39 INFO     [app.modules.nl_query.executor] Oracle query done in 368ms — 10 rows.
2026-10-12 09:41:40 INFO     [app.modules.nl_query.data_quality] Data-quality caveat(s) for executed SQL: ['PYEMPMAS.MOTHRNAM', 'PYEMPMAS.PYBASPAY', 'PYEMPMAS.PYMARTST', 'PYEMPMAS.PYSCQFLG', 'PYEMPMAS.PYSCQTYP']
```

#### **47. "Which employees had at least one absence in 2024?"** - FAIL
```sql
WITH params AS (
    SELECT '200' AS company_code, DATE '2024-01-01' AS date_from, DATE '2024-12-31' AS date_to
    FROM dual
),
/* (a) One row per calendar day in the requested range. */
calendar AS (
    SELECT p.date_from + LEVEL - 1 AS cal_date
    FROM   params p
    CONNECT BY LEVEL <= p.date_to - p.date_from + 1
),
/* (b) Weekend days (PYWKNMAS: effective-dated weekend weekday names). */
weekend_days AS (
    SELECT DISTINCT c.cal_date
    FROM   calendar c CROSS JOIN params p
    JOIN   PYWKNMAS w
      ON   w.PYCOMCDE = p.company_code
     AND   NVL(w.STATUS, 'A') = 'A'
     AND   c.cal_date BETWEEN TRUNC(w.EFFDTFROM)
                          AND TRUNC(NVL(w.EFFDTTO, DATE '9999-12-31'))
     AND   TO_CHAR(c.cal_date, 'FMDAY', 'NLS_DATE_LANGUAGE=ENGLISH') = UPPER(TRIM(w.PYWEEKEND))
),
/* (c) Public/company holidays. */
holiday_days AS (
    SELECT DISTINCT TRUNC(h.PYHOLDTE) AS cal_date
    FROM   PYHOLTAB h CROSS JOIN params p
    WHERE  h.PYCOMCDE  = p.company_code
    AND    h.PYHOLDTE >= p.date_from
    AND    h.PYHOLDTE <  p.date_to + 1
),
/* (d) Shift for each day: company-wide schedule SC001. Most recently
       maintained row wins if two valid rows ever overlap. */
schedule_ranked AS (
    SELECT c.cal_date,
           s.PYSTRTIM, s.PYENDTIM, s.PYLATTIM,
           ROW_NUMBER() OVER (PARTITION BY c.cal_date
                              ORDER BY s.TIMSTAMP DESC, s.PYSTRDTE DESC) AS rn
    FROM   calendar c CROSS JOIN params p
    JOIN   PYATTSDL s
      ON   s.PYCOMCDE = p.company_code
     AND   s.PYSDLCDE = 'SC001'
     AND   s.PYVLDFLG = 'Y'
     AND   c.cal_date BETWEEN TRUNC(s.PYSTRDTE) AND TRUNC(s.PYENDDTE)
),
schedule AS (
    SELECT cal_date,
           cal_date + (TO_NUMBER(SUBSTR(PYSTRTIM, 1, 2)) * 60 + TO_NUMBER(SUBSTR(PYSTRTIM, 3, 2))) / 1440 AS shift_start,
           cal_date + (TO_NUMBER(SUBSTR(PYENDTIM, 1, 2)) * 60 + TO_NUMBER(SUBSTR(PYENDTIM, 3, 2))) / 1440 AS shift_end,
           cal_date + (TO_NUMBER(SUBSTR(PYLATTIM, 1, 2)) * 60 + TO_NUMBER(SUBSTR(PYLATTIM, 3, 2))) / 1440 AS late_after
    FROM   schedule_ranked
    WHERE  rn = 1
),
/* (e) Employment window per employee (exit statuses ST004/ST005/ST010). */
employees AS (
    SELECT e.PYEMPCDE                                   AS emp_code,
           TRUNC(e.PYJOINDT)                            AS join_date,
           CASE WHEN e.PYSTATUS IN ('ST004', 'ST005', 'ST010')
                THEN NVL(TRUNC(e.PYSTDATE), TRUNC(e.PYJOINDT) - 1)
                ELSE DATE '9999-12-31'
           END                                          AS exit_date
    FROM   PYEMPMAS e CROSS JOIN params p
    WHERE  e.PYCOMCDE = p.company_code
),
/* (f) Employee x day grid, limited to each person's employment window. */
emp_days AS (
    SELECT e.emp_code, c.cal_date
    FROM   employees e
    JOIN   calendar  c ON c.cal_date BETWEEN e.join_date AND e.exit_date
),
/* (g) Raw punches -> first/last punch per employee per day, all terminals. */
punches AS (
    SELECT SUBSTR(a.EMPLCODE, 1, 6) AS emp_code,
           TRUNC(a.LOGDTIME)        AS cal_date,
           MIN(a.LOGDTIME)          AS first_punch,
           MAX(a.LOGDTIME)          AS last_punch,
           COUNT(*)                 AS punch_count
    FROM   PYACSLOG a CROSS JOIN params p
    WHERE  a.COMPCODE  = p.company_code
    AND    a.LOGDTIME >= p.date_from
    AND    a.LOGDTIME <  p.date_to + 1
    GROUP  BY SUBSTR(a.EMPLCODE, 1, 6), TRUNC(a.LOGDTIME)
),
/* (h) Exception applications, any APPLY_STATUS (see rule 4 above). */
exception_days AS (
    SELECT DISTINCT x.EMPLOYEE_CODE AS emp_code, c.cal_date
    FROM   ABSENT_APPROVAL_APPLICATION x CROSS JOIN params p
    JOIN   calendar c ON c.cal_date BETWEEN TRUNC(x.ABSENT_FROM) AND TRUNC(x.ABSENT_TO)
    WHERE  x.COMPANY_CODE = p.company_code
),
/* (i) Movement register entries, dated by out-time. */
movement_days AS (
    SELECT DISTINCT m.PYEMPCDE AS emp_code, TRUNC(m.PYOUTTIM) AS cal_date
    FROM   PYMOVDTL m CROSS JOIN params p
    WHERE  m.PYCOMCDE  = p.company_code
    AND    m.PYOUTTIM >= p.date_from
    AND    m.PYOUTTIM <  p.date_to + 1
),
/* (j) Leave coverage per day, counted per category (a day can count twice
       when two leave rows overlap - it happened 12 times in 2023-2024). */
leave_days AS (
    SELECT l.PYEMPCDE AS emp_code,
           c.cal_date,
           SUM(CASE WHEN l.PYLEVCDE = 'LV001' THEN 1 ELSE 0 END) AS annual_cnt,
           SUM(CASE WHEN l.PYLEVCDE = 'LV003' THEN 1 ELSE 0 END) AS medical_cnt,
           SUM(CASE WHEN l.PYLEVCDE = 'LV013' THEN 1 ELSE 0 END) AS casual_cnt,
           SUM(CASE WHEN l.PYLEVCDE = 'LV002' THEN 1 ELSE 0 END) AS special_cnt
    FROM   PYLEVAPR l CROSS JOIN params p
    JOIN   calendar c ON c.cal_date BETWEEN TRUNC(l.PYSTRDTE) AND TRUNC(l.PYCLSDTE)
    WHERE  l.PYCOMCDE = p.company_code
    GROUP  BY l.PYEMPCDE, c.cal_date
),
/* (k) Assemble every input fact for each employee-day (flags as 0/1). */
day_raw AS (
    SELECT ed.emp_code,
           ed.cal_date,
           CASE WHEN wk.cal_date IS NOT NULL THEN 1 ELSE 0 END                         AS is_weekend,
           CASE WHEN hd.cal_date IS NOT NULL THEN 1 ELSE 0 END                         AS is_holiday,
           CASE WHEN wk.cal_date IS NULL AND hd.cal_date IS NULL THEN 1 ELSE 0 END     AS is_working_day,
           sc.shift_start,
           sc.shift_end,
           sc.late_after,
           ROUND((sc.shift_end - sc.shift_start) * 86400) / 3600                       AS scheduled_hours,
           pu.first_punch,
           pu.last_punch,
           NVL(pu.punch_count, 0)                                                      AS punch_count,
           CASE WHEN pu.first_punch IS NOT NULL THEN 1 ELSE 0 END                      AS has_punch,
           CASE WHEN xd.cal_date   IS NOT NULL THEN 1 ELSE 0 END                       AS has_exception,
           CASE WHEN md.cal_date   IS NOT NULL THEN 1 ELSE 0 END                       AS has_movement,
           CASE WHEN ld.cal_date   IS NOT NULL THEN 1 ELSE 0 END                       AS is_on_leave,
           NVL(ld.annual_cnt, 0)                                                       AS annual_cnt,
           NVL(ld.medical_cnt, 0)                                                      AS medical_cnt,
           NVL(ld.casual_cnt, 0)                                                       AS casual_cnt,
           NVL(ld.special_cnt, 0)                                                      AS special_cnt
    FROM   emp_days ed CROSS JOIN params p
    LEFT JOIN weekend_days   wk ON wk.cal_date = ed.cal_date
    LEFT JOIN holiday_days   hd ON hd.cal_date = ed.cal_date
    LEFT JOIN schedule       sc ON sc.cal_date = ed.cal_date
    LEFT JOIN punches        pu ON pu.emp_code  = ed.emp_code AND pu.cal_date  = ed.cal_date
    LEFT JOIN exception_days xd ON xd.emp_code = ed.emp_code AND xd.cal_date = ed.cal_date
    LEFT JOIN movement_days  md ON md.emp_code = ed.emp_code AND md.cal_date = ed.cal_date
    LEFT JOIN leave_days     ld ON ld.emp_code = ed.emp_code AND ld.cal_date = ed.cal_date
),
/* (l) Apply the business rules. Columns are aliased to the same names the
       procedure-based file uses (EMPLOYEE_CODE, ATTENDANCE_DATE, IS_LATE,
       ...) so the downstream query logic below is otherwise unchanged. */
day_facts AS (
    SELECT f.emp_code                                                        AS EMPLOYEE_CODE,
           f.cal_date                                                        AS ATTENDANCE_DATE,
           f.is_weekend                                                      AS IS_WEEKEND,
           f.is_holiday                                                      AS IS_HOLIDAY,
           f.is_working_day                                                  AS IS_WORKING_DAY,
           f.shift_start                                                     AS SHIFT_START,
           f.shift_end                                                       AS SHIFT_END,
           f.late_after                                                      AS LATE_AFTER,
           f.scheduled_hours                                                 AS SCHEDULED_HOURS,
           f.first_punch                                                     AS FIRST_PUNCH,
           f.last_punch                                                      AS LAST_PUNCH,
           f.punch_count                                                     AS PUNCH_COUNT,
           f.has_exception                                                   AS HAS_EXCEPTION,
           f.has_movement                                                    AS HAS_MOVEMENT,
           f.is_on_leave                                                     AS IS_ON_LEAVE,
           f.annual_cnt                                                      AS ANNUAL_LEAVE_CNT,
           f.medical_cnt                                                     AS MEDICAL_LEAVE_CNT,
           f.casual_cnt                                                      AS CASUAL_LEAVE_CNT,
           f.special_cnt                                                     AS SPECIAL_LEAVE_CNT,
           -- Rule 6: present
           CASE WHEN f.is_working_day = 1 AND (f.has_punch = 1 OR f.has_exception = 1)
                THEN 1 ELSE 0 END                                            AS IS_PRESENT,
           -- Rule 7: absent
           CASE WHEN f.is_working_day = 1 AND f.has_punch = 0
                 AND f.has_exception = 0 AND f.is_on_leave = 0
                THEN 1 ELSE 0 END                                            AS IS_ABSENT,
           -- Rule 8: late
           CASE WHEN f.is_working_day = 1 AND f.has_punch = 1
                 AND f.has_exception = 0 AND f.has_movement = 0
                 AND f.first_punch > f.late_after
                THEN 1 ELSE 0 END                                            AS IS_LATE,
           CASE WHEN f.is_working_day = 1 AND f.has_punch = 1
                 AND f.has_exception = 0 AND f.has_movement = 0
                 AND f.first_punch > f.late_after
                THEN ROUND((f.first_punch - f.shift_start) * 86400) / 3600
                ELSE 0 END                                                   AS LATE_HOURS,
           -- Rule 9: worked hours
           CASE WHEN f.is_working_day = 0 THEN 0
                WHEN f.has_exception = 1 OR (f.has_movement = 1 AND f.has_punch = 1)
                THEN ROUND((GREATEST(NVL(f.last_punch,  f.shift_end),   f.shift_end)
                          - LEAST   (NVL(f.first_punch, f.shift_start), f.shift_start)) * 86400) / 3600
                WHEN f.has_punch = 1
                THEN ROUND((f.last_punch - f.first_punch) * 86400) / 3600
                ELSE 0 END                                                   AS WORKED_HOURS,
           -- "Avg Hours Missed/Day" baseline: full shift on every day punched/excused,
           -- including weekends/holidays (source quirk, reproduced faithfully).
           CASE WHEN f.has_punch = 1 OR f.has_exception = 1
                THEN NVL(f.scheduled_hours, 0) ELSE 0 END                    AS EXPECTED_HOURS,
           -- Rule 10: stayed after 19:00 (= overtime day), any day of the week
           CASE WHEN f.has_punch = 1 AND f.last_punch > f.cal_date + 19/24
                THEN 1 ELSE 0 END                                            AS STAYED_AFTER_7PM,
           CASE WHEN f.has_punch = 1 AND f.last_punch > f.cal_date + 21/24
                THEN 1 ELSE 0 END                                            AS STAYED_AFTER_9PM,
           CASE WHEN f.has_punch = 1 AND f.last_punch > f.cal_date + 19/24
                THEN ROUND((f.last_punch - f.shift_end) * 86400) / 3600
                ELSE 0 END                                                   AS OVERTIME_HOURS
    FROM   day_raw f
)
SELECT d.EMPLOYEE_CODE AS employee_code,
       e.PYEMPNAM      AS employee_name,
       SUM(d.IS_ABSENT) AS absent_days
FROM   day_facts d
CROSS  JOIN params p
JOIN   PYEMPMAS e ON e.PYCOMCDE = p.company_code AND e.PYEMPCDE = d.EMPLOYEE_CODE
GROUP  BY d.EMPLOYEE_CODE, e.PYEMPNAM
HAVING SUM(d.IS_ABSENT) > 0
ORDER  BY absent_days DESC, d.EMPLOYEE_CODE;
```
52 employees.
- **Total Rows Returned:**  rows
- **Total Columns Returned:**  columns 
- **Sample Data Row:** ` `

Generated Query: 
```sql
SELECT DISTINCT
  "e"."PYEMPCDE" AS "EMPLOYEE_CODE",
  "e"."PYEMPNAM" AS "EMPLOYEE_NAME"
FROM orbhrm."PYATNYER" "a"
JOIN orbhrm."PYEMPMAS" "e"
  ON "a"."PYCOMCDE" = "e"."PYCOMCDE"
  AND "a"."PYEMPCDE" = "e"."PYEMPCDE"
WHERE "a"."PYABSENT" = 1
  AND "a"."PYATNDTE" BETWEEN TO_DATE('2024-01-01','YYYY-MM-DD') AND TO_DATE('2024-12-31','YYYY-MM-DD')
ORDER BY "e"."PYEMPCDE" ASC
```
- **Total Rows Returned:**  rows
- **Total Columns Returned:**  columns 
- **Sample Data Row:** ` `
CLI: 
```shell
INFO:     127.0.0.1:56079 - "GET /api/v1/chat/conversations?limit=21 HTTP/1.1" 200 OK
2026-10-12 09:43:53 INFO     [app.modules.nl_query.intent.classifier] Intent decision | route=sql_query relation=new_topic source=verifier escalations=lightweight_timeout notes=- light=granite4.1:3b:timeout:12501ms verifier=openai/gpt-oss-20b:valid:13709ms prompt=intent-v4
2026-10-12 09:44:05 INFO     [app.modules.nl_query.context_builder] Table selection: 24 tables via fusion (document=30, heading=30, lexical=12) for: Which employees had at least one absence in 2024?
2026-10-12 09:44:06 INFO     [app.modules.nl_query.schema_graph] AGE join paths deduplicated: 120 edge(s) -> 12 unique for tables ['ABSENT_APPROVAL_APPLICATION', 'PYATNYER', 'PYATNLOG', 'PYEMPMAS', 'PYLATDTL', 'PYLEVBAL', 'PYLEVPRO', 'PYDLYATN', 'PYERRLOG', 'PYLEVMST', 'PYACSENY', 'PYATTSFT'].
2026-10-12 09:44:11 INFO     [app.modules.nl_query.knowledge_base.known_mistakes] Surfaced 3 known mistake(s) and 3 confirmed finding(s) for tables ['ABSENT_APPROVAL_APPLICATION', 'PYATNYER', 'PYATNLOG', 'PYEMPMAS', 'PYLATDTL', 'PYLEVBAL', 'PYLEVPRO', 'PYDLYATN', 'PYERRLOG', 'PYLEVMST', 'PYACSENY', 'PYATTSFT'].
2026-10-12 09:44:11 INFO     [app.modules.nl_query.agent.nodes.sql_generator] Generating SQL via openai/gpt-oss-120b (retry=0, temperature=0.0, client=ChatOpenAI): Which employees had at least one absence in 2024?
2026-10-12 09:44:21 INFO     [app.modules.nl_query.agent.nodes.sql_generator] SQL generated — 373 chars in 202 chunks (prompt 67205 chars, finish='stop').
2026-10-12 09:44:21 INFO     [app.modules.nl_query.agent.nodes.syntax_validator] Syntax validation passed.
2026-10-12 09:44:21 WARNING  [app.modules.nl_query.executor] Oracle SQL to execute:
SELECT DISTINCT "e"."PYEMPCDE" AS "EMPLOYEE_CODE", "e"."PYEMPNAM" AS "EMPLOYEE_NAME" FROM "ORBHRM"."PYATNYER" "a" JOIN "ORBHRM"."PYEMPMAS" "e" ON "a"."PYCOMCDE" = "e"."PYCOMCDE" AND "a"."PYEMPCDE" = "e"."PYEMPCDE" WHERE "a"."PYABSENT" = 1 AND "a"."PYATNDTE" BETWEEN TO_DATE('2024-01-01', 'YYYY-MM-DD') AND TO_DATE('2024-12-31', 'YYYY-MM-DD') ORDER BY "e"."PYEMPCDE" ASC
2026-10-12 09:44:21 INFO     [app.modules.nl_query.executor] Oracle query done in 113ms — 14 rows.
```
#### **48. "Who is the most punctual employee in 2024 (among people with at least 60 arrival days)?"**- FAIL
```sql
WITH params AS (
    SELECT '200' AS company_code, DATE '2024-01-01' AS date_from, DATE '2024-12-31' AS date_to,
           60 AS min_arrival_days, 10 AS top_n
    FROM dual
),
/* (a) One row per calendar day in the requested range. */
calendar AS (
    SELECT p.date_from + LEVEL - 1 AS cal_date
    FROM   params p
    CONNECT BY LEVEL <= p.date_to - p.date_from + 1
),
/* (b) Weekend days (PYWKNMAS: effective-dated weekend weekday names). */
weekend_days AS (
    SELECT DISTINCT c.cal_date
    FROM   calendar c CROSS JOIN params p
    JOIN   PYWKNMAS w
      ON   w.PYCOMCDE = p.company_code
     AND   NVL(w.STATUS, 'A') = 'A'
     AND   c.cal_date BETWEEN TRUNC(w.EFFDTFROM)
                          AND TRUNC(NVL(w.EFFDTTO, DATE '9999-12-31'))
     AND   TO_CHAR(c.cal_date, 'FMDAY', 'NLS_DATE_LANGUAGE=ENGLISH') = UPPER(TRIM(w.PYWEEKEND))
),
/* (c) Public/company holidays. */
holiday_days AS (
    SELECT DISTINCT TRUNC(h.PYHOLDTE) AS cal_date
    FROM   PYHOLTAB h CROSS JOIN params p
    WHERE  h.PYCOMCDE  = p.company_code
    AND    h.PYHOLDTE >= p.date_from
    AND    h.PYHOLDTE <  p.date_to + 1
),
/* (d) Shift for each day: company-wide schedule SC001. Most recently
       maintained row wins if two valid rows ever overlap. */
schedule_ranked AS (
    SELECT c.cal_date,
           s.PYSTRTIM, s.PYENDTIM, s.PYLATTIM,
           ROW_NUMBER() OVER (PARTITION BY c.cal_date
                              ORDER BY s.TIMSTAMP DESC, s.PYSTRDTE DESC) AS rn
    FROM   calendar c CROSS JOIN params p
    JOIN   PYATTSDL s
      ON   s.PYCOMCDE = p.company_code
     AND   s.PYSDLCDE = 'SC001'
     AND   s.PYVLDFLG = 'Y'
     AND   c.cal_date BETWEEN TRUNC(s.PYSTRDTE) AND TRUNC(s.PYENDDTE)
),
schedule AS (
    SELECT cal_date,
           cal_date + (TO_NUMBER(SUBSTR(PYSTRTIM, 1, 2)) * 60 + TO_NUMBER(SUBSTR(PYSTRTIM, 3, 2))) / 1440 AS shift_start,
           cal_date + (TO_NUMBER(SUBSTR(PYENDTIM, 1, 2)) * 60 + TO_NUMBER(SUBSTR(PYENDTIM, 3, 2))) / 1440 AS shift_end,
           cal_date + (TO_NUMBER(SUBSTR(PYLATTIM, 1, 2)) * 60 + TO_NUMBER(SUBSTR(PYLATTIM, 3, 2))) / 1440 AS late_after
    FROM   schedule_ranked
    WHERE  rn = 1
),
/* (e) Employment window per employee (exit statuses ST004/ST005/ST010). */
employees AS (
    SELECT e.PYEMPCDE                                   AS emp_code,
           TRUNC(e.PYJOINDT)                            AS join_date,
           CASE WHEN e.PYSTATUS IN ('ST004', 'ST005', 'ST010')
                THEN NVL(TRUNC(e.PYSTDATE), TRUNC(e.PYJOINDT) - 1)
                ELSE DATE '9999-12-31'
           END                                          AS exit_date
    FROM   PYEMPMAS e CROSS JOIN params p
    WHERE  e.PYCOMCDE = p.company_code
),
/* (f) Employee x day grid, limited to each person's employment window. */
emp_days AS (
    SELECT e.emp_code, c.cal_date
    FROM   employees e
    JOIN   calendar  c ON c.cal_date BETWEEN e.join_date AND e.exit_date
),
/* (g) Raw punches -> first/last punch per employee per day, all terminals. */
punches AS (
    SELECT SUBSTR(a.EMPLCODE, 1, 6) AS emp_code,
           TRUNC(a.LOGDTIME)        AS cal_date,
           MIN(a.LOGDTIME)          AS first_punch,
           MAX(a.LOGDTIME)          AS last_punch,
           COUNT(*)                 AS punch_count
    FROM   PYACSLOG a CROSS JOIN params p
    WHERE  a.COMPCODE  = p.company_code
    AND    a.LOGDTIME >= p.date_from
    AND    a.LOGDTIME <  p.date_to + 1
    GROUP  BY SUBSTR(a.EMPLCODE, 1, 6), TRUNC(a.LOGDTIME)
),
/* (h) Exception applications, any APPLY_STATUS (see rule 4 above). */
exception_days AS (
    SELECT DISTINCT x.EMPLOYEE_CODE AS emp_code, c.cal_date
    FROM   ABSENT_APPROVAL_APPLICATION x CROSS JOIN params p
    JOIN   calendar c ON c.cal_date BETWEEN TRUNC(x.ABSENT_FROM) AND TRUNC(x.ABSENT_TO)
    WHERE  x.COMPANY_CODE = p.company_code
),
/* (i) Movement register entries, dated by out-time. */
movement_days AS (
    SELECT DISTINCT m.PYEMPCDE AS emp_code, TRUNC(m.PYOUTTIM) AS cal_date
    FROM   PYMOVDTL m CROSS JOIN params p
    WHERE  m.PYCOMCDE  = p.company_code
    AND    m.PYOUTTIM >= p.date_from
    AND    m.PYOUTTIM <  p.date_to + 1
),
/* (j) Leave coverage per day, counted per category (a day can count twice
       when two leave rows overlap - it happened 12 times in 2023-2024). */
leave_days AS (
    SELECT l.PYEMPCDE AS emp_code,
           c.cal_date,
           SUM(CASE WHEN l.PYLEVCDE = 'LV001' THEN 1 ELSE 0 END) AS annual_cnt,
           SUM(CASE WHEN l.PYLEVCDE = 'LV003' THEN 1 ELSE 0 END) AS medical_cnt,
           SUM(CASE WHEN l.PYLEVCDE = 'LV013' THEN 1 ELSE 0 END) AS casual_cnt,
           SUM(CASE WHEN l.PYLEVCDE = 'LV002' THEN 1 ELSE 0 END) AS special_cnt
    FROM   PYLEVAPR l CROSS JOIN params p
    JOIN   calendar c ON c.cal_date BETWEEN TRUNC(l.PYSTRDTE) AND TRUNC(l.PYCLSDTE)
    WHERE  l.PYCOMCDE = p.company_code
    GROUP  BY l.PYEMPCDE, c.cal_date
),
/* (k) Assemble every input fact for each employee-day (flags as 0/1). */
day_raw AS (
    SELECT ed.emp_code,
           ed.cal_date,
           CASE WHEN wk.cal_date IS NOT NULL THEN 1 ELSE 0 END                         AS is_weekend,
           CASE WHEN hd.cal_date IS NOT NULL THEN 1 ELSE 0 END                         AS is_holiday,
           CASE WHEN wk.cal_date IS NULL AND hd.cal_date IS NULL THEN 1 ELSE 0 END     AS is_working_day,
           sc.shift_start,
           sc.shift_end,
           sc.late_after,
           ROUND((sc.shift_end - sc.shift_start) * 86400) / 3600                       AS scheduled_hours,
           pu.first_punch,
           pu.last_punch,
           NVL(pu.punch_count, 0)                                                      AS punch_count,
           CASE WHEN pu.first_punch IS NOT NULL THEN 1 ELSE 0 END                      AS has_punch,
           CASE WHEN xd.cal_date   IS NOT NULL THEN 1 ELSE 0 END                       AS has_exception,
           CASE WHEN md.cal_date   IS NOT NULL THEN 1 ELSE 0 END                       AS has_movement,
           CASE WHEN ld.cal_date   IS NOT NULL THEN 1 ELSE 0 END                       AS is_on_leave,
           NVL(ld.annual_cnt, 0)                                                       AS annual_cnt,
           NVL(ld.medical_cnt, 0)                                                      AS medical_cnt,
           NVL(ld.casual_cnt, 0)                                                       AS casual_cnt,
           NVL(ld.special_cnt, 0)                                                      AS special_cnt
    FROM   emp_days ed CROSS JOIN params p
    LEFT JOIN weekend_days   wk ON wk.cal_date = ed.cal_date
    LEFT JOIN holiday_days   hd ON hd.cal_date = ed.cal_date
    LEFT JOIN schedule       sc ON sc.cal_date = ed.cal_date
    LEFT JOIN punches        pu ON pu.emp_code  = ed.emp_code AND pu.cal_date  = ed.cal_date
    LEFT JOIN exception_days xd ON xd.emp_code = ed.emp_code AND xd.cal_date = ed.cal_date
    LEFT JOIN movement_days  md ON md.emp_code = ed.emp_code AND md.cal_date = ed.cal_date
    LEFT JOIN leave_days     ld ON ld.emp_code = ed.emp_code AND ld.cal_date = ed.cal_date
),
/* (l) Apply the business rules. Columns are aliased to the same names the
       procedure-based file uses (EMPLOYEE_CODE, ATTENDANCE_DATE, IS_LATE,
       ...) so the downstream query logic below is otherwise unchanged. */
day_facts AS (
    SELECT f.emp_code                                                        AS EMPLOYEE_CODE,
           f.cal_date                                                        AS ATTENDANCE_DATE,
           f.is_weekend                                                      AS IS_WEEKEND,
           f.is_holiday                                                      AS IS_HOLIDAY,
           f.is_working_day                                                  AS IS_WORKING_DAY,
           f.shift_start                                                     AS SHIFT_START,
           f.shift_end                                                       AS SHIFT_END,
           f.late_after                                                      AS LATE_AFTER,
           f.scheduled_hours                                                 AS SCHEDULED_HOURS,
           f.first_punch                                                     AS FIRST_PUNCH,
           f.last_punch                                                      AS LAST_PUNCH,
           f.punch_count                                                     AS PUNCH_COUNT,
           f.has_exception                                                   AS HAS_EXCEPTION,
           f.has_movement                                                    AS HAS_MOVEMENT,
           f.is_on_leave                                                     AS IS_ON_LEAVE,
           f.annual_cnt                                                      AS ANNUAL_LEAVE_CNT,
           f.medical_cnt                                                     AS MEDICAL_LEAVE_CNT,
           f.casual_cnt                                                      AS CASUAL_LEAVE_CNT,
           f.special_cnt                                                     AS SPECIAL_LEAVE_CNT,
           -- Rule 6: present
           CASE WHEN f.is_working_day = 1 AND (f.has_punch = 1 OR f.has_exception = 1)
                THEN 1 ELSE 0 END                                            AS IS_PRESENT,
           -- Rule 7: absent
           CASE WHEN f.is_working_day = 1 AND f.has_punch = 0
                 AND f.has_exception = 0 AND f.is_on_leave = 0
                THEN 1 ELSE 0 END                                            AS IS_ABSENT,
           -- Rule 8: late
           CASE WHEN f.is_working_day = 1 AND f.has_punch = 1
                 AND f.has_exception = 0 AND f.has_movement = 0
                 AND f.first_punch > f.late_after
                THEN 1 ELSE 0 END                                            AS IS_LATE,
           CASE WHEN f.is_working_day = 1 AND f.has_punch = 1
                 AND f.has_exception = 0 AND f.has_movement = 0
                 AND f.first_punch > f.late_after
                THEN ROUND((f.first_punch - f.shift_start) * 86400) / 3600
                ELSE 0 END                                                   AS LATE_HOURS,
           -- Rule 9: worked hours
           CASE WHEN f.is_working_day = 0 THEN 0
                WHEN f.has_exception = 1 OR (f.has_movement = 1 AND f.has_punch = 1)
                THEN ROUND((GREATEST(NVL(f.last_punch,  f.shift_end),   f.shift_end)
                          - LEAST   (NVL(f.first_punch, f.shift_start), f.shift_start)) * 86400) / 3600
                WHEN f.has_punch = 1
                THEN ROUND((f.last_punch - f.first_punch) * 86400) / 3600
                ELSE 0 END                                                   AS WORKED_HOURS,
           -- "Avg Hours Missed/Day" baseline: full shift on every day punched/excused,
           -- including weekends/holidays (source quirk, reproduced faithfully).
           CASE WHEN f.has_punch = 1 OR f.has_exception = 1
                THEN NVL(f.scheduled_hours, 0) ELSE 0 END                    AS EXPECTED_HOURS,
           -- Rule 10: stayed after 19:00 (= overtime day), any day of the week
           CASE WHEN f.has_punch = 1 AND f.last_punch > f.cal_date + 19/24
                THEN 1 ELSE 0 END                                            AS STAYED_AFTER_7PM,
           CASE WHEN f.has_punch = 1 AND f.last_punch > f.cal_date + 21/24
                THEN 1 ELSE 0 END                                            AS STAYED_AFTER_9PM,
           CASE WHEN f.has_punch = 1 AND f.last_punch > f.cal_date + 19/24
                THEN ROUND((f.last_punch - f.shift_end) * 86400) / 3600
                ELSE 0 END                                                   AS OVERTIME_HOURS
    FROM   day_raw f
),
per_employee AS (
    SELECT d.EMPLOYEE_CODE,
           SUM(CASE WHEN d.IS_WORKING_DAY = 1 AND d.FIRST_PUNCH IS NOT NULL
                     AND d.HAS_EXCEPTION = 0 AND d.HAS_MOVEMENT = 0 THEN 1 ELSE 0 END)  AS arrival_days,
           SUM(d.IS_LATE)                                                                AS late_days,
           SUM(d.LATE_HOURS)                                                             AS late_hours,
           -- average clock-in time as hours after midnight (e.g. 9.35 = 09:21)
           AVG(CASE WHEN d.IS_WORKING_DAY = 1 AND d.FIRST_PUNCH IS NOT NULL
                     AND d.HAS_EXCEPTION = 0 AND d.HAS_MOVEMENT = 0
                    THEN (d.FIRST_PUNCH - d.ATTENDANCE_DATE) * 24 END)                   AS avg_arrival_hour
    FROM   day_facts d
    GROUP  BY d.EMPLOYEE_CODE
),
scored AS (
    SELECT pe.*,
           (pe.arrival_days - pe.late_days) / pe.arrival_days * 100 AS punctuality_pct,
           RANK() OVER (ORDER BY (pe.arrival_days - pe.late_days) / pe.arrival_days DESC,
                                 pe.late_hours ASC,
                                 pe.avg_arrival_hour ASC)          AS punctuality_rank
    FROM   per_employee pe CROSS JOIN params p
    WHERE  pe.arrival_days >= p.min_arrival_days
)
SELECT s.punctuality_rank,
       s.EMPLOYEE_CODE                     AS employee_code,
       e.PYEMPNAM                          AS employee_name,
       s.arrival_days,
       s.late_days,
       ROUND(s.punctuality_pct, 2)         AS punctuality_pct,
       ROUND(s.late_hours, 2)              AS late_hours,
       -- hours-after-midnight -> 'HH24:MI' by adding it to an arbitrary date
       TO_CHAR(DATE '2000-01-01' + s.avg_arrival_hour / 24, 'HH24:MI') AS avg_clock_in
FROM   scored s
CROSS  JOIN params p
JOIN   PYEMPMAS e ON e.PYCOMCDE = p.company_code AND e.PYEMPCDE = s.EMPLOYEE_CODE
WHERE  s.punctuality_rank <= p.top_n
ORDER  BY s.punctuality_rank, s.EMPLOYEE_CODE;
```
Julker Nayeem, 99.57% punctual (1 late day out of 231 arrival days).
- **Total Rows Returned:**  rows
- **Total Columns Returned:**  columns 
- **Sample Data Row:** ` `

Generated Query: 
```sql
SELECT
  e."PYEMPCDE" AS "EMPLOYEE_CODE",
  e."PYEMPNAM" AS "EMPLOYEE_NAME",
  COUNT(CASE WHEN a."PYPRESEN" = 1 THEN 1 END) AS "PRESENT_DAYS_2024",
  COUNT(CASE WHEN a."PYLATEFL" = 1 THEN 1 END) AS "LATE_DAYS_2024"
FROM orbhrm."PYATNYER" a
JOIN orbhrm."PYEMPMAS" e
  ON a."PYCOMCDE" = e."PYCOMCDE"
 AND a."PYEMPCDE" = e."PYEMPCDE"
WHERE a."PYATNDTE" BETWEEN DATE '2024-01-01' AND DATE '2024-12-31'
GROUP BY e."PYEMPCDE", e."PYEMPNAM"
HAVING COUNT(CASE WHEN a."PYPRESEN" = 1 THEN 1 END) >= 60
ORDER BY "LATE_DAYS_2024" ASC, "PRESENT_DAYS_2024" DESC
FETCH FIRST 1 ROW ONLY
```
- **Total Rows Returned:**  rows
- **Total Columns Returned:**  columns 
- **Sample Data Row:** ` `
CLI: 
```shell
INFO:     127.0.0.1:49816 - "GET /api/v1/notifications/unread-count HTTP/1.1" 200 OK
2026-10-12 09:48:54 INFO     [app.modules.nl_query.intent.classifier] Intent decision | route=sql_query relation=refinement source=verifier escalations=lightweight_timeout notes=- light=granite4.1:3b:timeout:12536ms verifier=openai/gpt-oss-20b:valid:7672ms prompt=intent-v4
2026-10-12 09:48:54 INFO     [app.modules.nl_query.agent.nodes.table_selector] Retrieval uses the topic question for a refinement turn.
2026-10-12 09:48:56 INFO     [app.modules.nl_query.context_builder] Table selection: 24 tables via fusion (document=30, heading=30, lexical=12) for: Who is the most punctual employee in 2024 (among people with at least 60 arrival
2026-10-12 09:48:57 INFO     [app.modules.nl_query.context_builder] Table selection: 24 tables via fusion (document=30, heading=30, lexical=12) for: Which employees had at least one absence in 2024?
Who is the most punctual emplo
2026-10-12 09:48:59 INFO     [app.modules.nl_query.schema_graph] AGE join paths deduplicated: 120 edge(s) -> 13 unique for tables ['PYATNYER', 'PYLATDTL', 'PYATNLOG', 'ABSENT_APPROVAL_APPLICATION', 'PYEMPMAS', 'PYTEMLAT', 'PYACSENY', 'PYLEVBAL', 'PYDLYATN', 'PYLFADUE', 'PYATTSFT', 'PYLEVMST'].
2026-10-12 09:49:03 INFO     [app.modules.nl_query.knowledge_base.known_mistakes] Surfaced 3 known mistake(s) and 3 confirmed finding(s) for tables ['PYATNYER', 'PYLATDTL', 'PYATNLOG', 'ABSENT_APPROVAL_APPLICATION', 'PYEMPMAS', 'PYTEMLAT', 'PYACSENY', 'PYLEVBAL', 'PYDLYATN', 'PYLFADUE', 'PYATTSFT', 'PYLEVMST'].
2026-10-12 09:49:03 INFO     [app.modules.nl_query.agent.nodes.sql_generator] Generating SQL via openai/gpt-oss-120b (retry=0, temperature=0.0, client=ChatOpenAI): Who is the most punctual employee in 2024 (among people with at least 60 arrival
2026-10-12 09:49:06 INFO     [app.modules.nl_query.agent.nodes.sql_generator] SQL generated — 655 chars in 365 chunks (prompt 69624 chars, finish='stop').
2026-10-12 09:49:06 INFO     [app.modules.nl_query.agent.nodes.syntax_validator] Syntax validation passed.
2026-10-12 09:49:06 INFO     [app.modules.nl_query.agent.nodes.semantic_critic] Filter carry-over: ['PYABSENT = 1'] dropped on a follow-up - requesting a rewrite.
2026-10-12 09:49:06 INFO     [app.modules.nl_query.agent.nodes.semantic_critic] Semantic critic: FAIL (attempt 1/1) — Dropped filter: PYABSENT = 1
2026-10-12 09:49:09 INFO     [app.modules.nl_query.knowledge_base.known_mistakes] Surfaced 3 known mistake(s) and 3 confirmed finding(s) for tables ['PYATNYER', 'PYLATDTL', 'PYATNLOG', 'ABSENT_APPROVAL_APPLICATION', 'PYEMPMAS', 'PYTEMLAT', 'PYACSENY', 'PYLEVBAL', 'PYDLYATN', 'PYLFADUE', 'PYATTSFT', 'PYLEVMST'].
2026-10-12 09:49:09 INFO     [app.modules.nl_query.agent.nodes.sql_generator] Regenerating SQL with semantic-critic feedback.
2026-10-12 09:49:09 INFO     [app.modules.nl_query.agent.nodes.sql_generator] Generating SQL via openai/gpt-oss-120b (retry=0, temperature=0.0, client=ChatOpenAI): Who is the most punctual employee in 2024 (among people with at least 60 arrival
2026-10-12 09:49:39 INFO     [app.modules.nl_query.agent.nodes.sql_generator] SQL generated — 669 chars in 599 chunks (prompt 104619 chars, finish='stop').
2026-10-12 09:49:39 INFO     [app.modules.nl_query.agent.nodes.syntax_validator] Syntax validation passed.
2026-10-12 09:50:03 INFO     [app.modules.nl_query.agent.nodes.semantic_critic] Semantic critic: pass.
2026-10-12 09:50:03 INFO     [app.modules.nl_query.agent.nodes.semantic_critic] Semantic critic re-check: revision CONFIRMED fixed (1 finding(s)).
2026-10-12 09:50:03 INFO     [app.modules.nl_query.knowledge_base.known_mistakes] Recorded 1 confirmed critic finding(s) for ea1c2e5e-cfd2-4395-a7f3-da73d2150dbd/orbhrm.
2026-10-12 09:50:03 WARNING  [app.modules.nl_query.executor] Oracle SQL to execute:
SELECT "e"."PYEMPCDE" AS "EMPLOYEE_CODE", "e"."PYEMPNAM" AS "EMPLOYEE_NAME", COUNT(CASE WHEN "a"."PYPRESEN" = 1 THEN 1 END) AS "PRESENT_DAYS_2024", SUM(CASE WHEN "a"."PYLATEFL" = 1 THEN 1 ELSE 0 END) AS "LATE_COUNT_2024" FROM "ORBHRM"."PYATNYER" "a" JOIN "ORBHRM"."PYEMPMAS" "e" ON "a"."PYCOMCDE" = "e"."PYCOMCDE" AND "a"."PYEMPCDE" = "e"."PYEMPCDE" WHERE "a"."PYABSENT" = 1 AND "a"."PYPRESEN" = 1 AND "a"."PYATNDTE" BETWEEN TO_DATE('2024-01-01', 'YYYY-MM-DD') AND TO_DATE('2024-12-31', 'YYYY-MM-DD') GROUP BY "e"."PYEMPCDE", "e"."PYEMPNAM" HAVING COUNT(CASE WHEN "a"."PYPRESEN" = 1 THEN 1 END) >= 60 ORDER BY "LATE_COUNT_2024" ASC, "PRESENT_DAYS_2024" DESC FETCH FIRST 1 ROWS ONLY
2026-10-12 09:50:03 INFO     [app.modules.nl_query.executor] Oracle query done in 267ms — 0 rows.
2026-10-12 09:50:03 INFO     [app.modules.nl_query.agent.nodes.sql_executor] Joined query returned 0 rows — retrying once with a join hint (attempt 1/1).
2026-10-12 09:50:05 INFO     [app.modules.nl_query.knowledge_base.known_mistakes] Surfaced 3 known mistake(s) and 3 confirmed finding(s) for tables ['PYATNYER', 'PYLATDTL', 'PYATNLOG', 'ABSENT_APPROVAL_APPLICATION', 'PYEMPMAS', 'PYTEMLAT', 'PYACSENY', 'PYLEVBAL', 'PYDLYATN', 'PYLFADUE', 'PYATTSFT', 'PYLEVMST'].
2026-10-12 09:50:05 INFO     [app.modules.nl_query.agent.nodes.sql_generator] Regenerating after an empty joined result for: Who is the most punctual employee in 2024 (among people with at least 60 arrival
2026-10-12 09:50:05 INFO     [app.modules.nl_query.agent.nodes.sql_generator] Regenerating SQL with semantic-critic feedback.
2026-10-12 09:50:05 INFO     [app.modules.nl_query.agent.nodes.sql_generator] Generating SQL via openai/gpt-oss-120b (retry=0, temperature=0.0, client=ChatOpenAI): Who is the most punctual employee in 2024 (among people with at least 60 arrival
2026-10-12 09:50:29 INFO     [app.modules.nl_query.agent.nodes.sql_generator] SQL generated — 570 chars in 442 chunks (prompt 105271 chars, finish='stop').
2026-10-12 09:50:29 INFO     [app.modules.nl_query.agent.nodes.syntax_validator] Syntax validation passed.
2026-10-12 09:50:29 WARNING  [app.modules.nl_query.executor] Oracle SQL to execute:
SELECT "e"."PYEMPCDE" AS "EMPLOYEE_CODE", "e"."PYEMPNAM" AS "EMPLOYEE_NAME", COUNT(CASE WHEN "a"."PYPRESEN" = 1 THEN 1 END) AS "PRESENT_DAYS_2024", COUNT(CASE WHEN "a"."PYLATEFL" = 1 THEN 1 END) AS "LATE_DAYS_2024" FROM "ORBHRM"."PYATNYER" "a" JOIN "ORBHRM"."PYEMPMAS" "e" ON "a"."PYCOMCDE" = "e"."PYCOMCDE" AND "a"."PYEMPCDE" = "e"."PYEMPCDE" WHERE "a"."PYATNDTE" BETWEEN TO_DATE('2024-01-01', 'YYYY-MM-DD') AND TO_DATE('2024-12-31', 'YYYY-MM-DD') GROUP BY "e"."PYEMPCDE", "e"."PYEMPNAM" HAVING COUNT(CASE WHEN "a"."PYPRESEN" = 1 THEN 1 END) >= 60 ORDER BY "LATE_DAYS_2024" ASC, "PRESENT_DAYS_2024" DESC FETCH FIRST 1 ROWS ONLY
2026-10-12 09:50:29 INFO     [app.modules.nl_query.executor] Oracle query done in 309ms — 1 rows.
2026-10-12 09:50:38 WARNING  [app.modules.nl_query.agent.nodes.result_analyzer] Summary generation failed: Expecting value: line 1 column 1 (char 0)
```
#### **49. "How punctual is Mohammad Nazim Ullah in 2024, and how does he rank against his colleagues?"** - FAIL
```sql
WITH params AS (
    SELECT '200' AS company_code, 'Nazim' AS employee_name,
           DATE '2024-01-01' AS date_from, DATE '2024-12-31' AS date_to,
           60 AS min_arrival_days
    FROM dual
),
/* (a) One row per calendar day in the requested range. */
calendar AS (
    SELECT p.date_from + LEVEL - 1 AS cal_date
    FROM   params p
    CONNECT BY LEVEL <= p.date_to - p.date_from + 1
),
/* (b) Weekend days (PYWKNMAS: effective-dated weekend weekday names). */
weekend_days AS (
    SELECT DISTINCT c.cal_date
    FROM   calendar c CROSS JOIN params p
    JOIN   PYWKNMAS w
      ON   w.PYCOMCDE = p.company_code
     AND   NVL(w.STATUS, 'A') = 'A'
     AND   c.cal_date BETWEEN TRUNC(w.EFFDTFROM)
                          AND TRUNC(NVL(w.EFFDTTO, DATE '9999-12-31'))
     AND   TO_CHAR(c.cal_date, 'FMDAY', 'NLS_DATE_LANGUAGE=ENGLISH') = UPPER(TRIM(w.PYWEEKEND))
),
/* (c) Public/company holidays. */
holiday_days AS (
    SELECT DISTINCT TRUNC(h.PYHOLDTE) AS cal_date
    FROM   PYHOLTAB h CROSS JOIN params p
    WHERE  h.PYCOMCDE  = p.company_code
    AND    h.PYHOLDTE >= p.date_from
    AND    h.PYHOLDTE <  p.date_to + 1
),
/* (d) Shift for each day: company-wide schedule SC001. Most recently
       maintained row wins if two valid rows ever overlap. */
schedule_ranked AS (
    SELECT c.cal_date,
           s.PYSTRTIM, s.PYENDTIM, s.PYLATTIM,
           ROW_NUMBER() OVER (PARTITION BY c.cal_date
                              ORDER BY s.TIMSTAMP DESC, s.PYSTRDTE DESC) AS rn
    FROM   calendar c CROSS JOIN params p
    JOIN   PYATTSDL s
      ON   s.PYCOMCDE = p.company_code
     AND   s.PYSDLCDE = 'SC001'
     AND   s.PYVLDFLG = 'Y'
     AND   c.cal_date BETWEEN TRUNC(s.PYSTRDTE) AND TRUNC(s.PYENDDTE)
),
schedule AS (
    SELECT cal_date,
           cal_date + (TO_NUMBER(SUBSTR(PYSTRTIM, 1, 2)) * 60 + TO_NUMBER(SUBSTR(PYSTRTIM, 3, 2))) / 1440 AS shift_start,
           cal_date + (TO_NUMBER(SUBSTR(PYENDTIM, 1, 2)) * 60 + TO_NUMBER(SUBSTR(PYENDTIM, 3, 2))) / 1440 AS shift_end,
           cal_date + (TO_NUMBER(SUBSTR(PYLATTIM, 1, 2)) * 60 + TO_NUMBER(SUBSTR(PYLATTIM, 3, 2))) / 1440 AS late_after
    FROM   schedule_ranked
    WHERE  rn = 1
),
/* (e) Employment window per employee (exit statuses ST004/ST005/ST010). */
employees AS (
    SELECT e.PYEMPCDE                                   AS emp_code,
           TRUNC(e.PYJOINDT)                            AS join_date,
           CASE WHEN e.PYSTATUS IN ('ST004', 'ST005', 'ST010')
                THEN NVL(TRUNC(e.PYSTDATE), TRUNC(e.PYJOINDT) - 1)
                ELSE DATE '9999-12-31'
           END                                          AS exit_date
    FROM   PYEMPMAS e CROSS JOIN params p
    WHERE  e.PYCOMCDE = p.company_code
),
/* (f) Employee x day grid, limited to each person's employment window. */
emp_days AS (
    SELECT e.emp_code, c.cal_date
    FROM   employees e
    JOIN   calendar  c ON c.cal_date BETWEEN e.join_date AND e.exit_date
),
/* (g) Raw punches -> first/last punch per employee per day, all terminals. */
punches AS (
    SELECT SUBSTR(a.EMPLCODE, 1, 6) AS emp_code,
           TRUNC(a.LOGDTIME)        AS cal_date,
           MIN(a.LOGDTIME)          AS first_punch,
           MAX(a.LOGDTIME)          AS last_punch,
           COUNT(*)                 AS punch_count
    FROM   PYACSLOG a CROSS JOIN params p
    WHERE  a.COMPCODE  = p.company_code
    AND    a.LOGDTIME >= p.date_from
    AND    a.LOGDTIME <  p.date_to + 1
    GROUP  BY SUBSTR(a.EMPLCODE, 1, 6), TRUNC(a.LOGDTIME)
),
/* (h) Exception applications, any APPLY_STATUS (see rule 4 above). */
exception_days AS (
    SELECT DISTINCT x.EMPLOYEE_CODE AS emp_code, c.cal_date
    FROM   ABSENT_APPROVAL_APPLICATION x CROSS JOIN params p
    JOIN   calendar c ON c.cal_date BETWEEN TRUNC(x.ABSENT_FROM) AND TRUNC(x.ABSENT_TO)
    WHERE  x.COMPANY_CODE = p.company_code
),
/* (i) Movement register entries, dated by out-time. */
movement_days AS (
    SELECT DISTINCT m.PYEMPCDE AS emp_code, TRUNC(m.PYOUTTIM) AS cal_date
    FROM   PYMOVDTL m CROSS JOIN params p
    WHERE  m.PYCOMCDE  = p.company_code
    AND    m.PYOUTTIM >= p.date_from
    AND    m.PYOUTTIM <  p.date_to + 1
),
/* (j) Leave coverage per day, counted per category (a day can count twice
       when two leave rows overlap - it happened 12 times in 2023-2024). */
leave_days AS (
    SELECT l.PYEMPCDE AS emp_code,
           c.cal_date,
           SUM(CASE WHEN l.PYLEVCDE = 'LV001' THEN 1 ELSE 0 END) AS annual_cnt,
           SUM(CASE WHEN l.PYLEVCDE = 'LV003' THEN 1 ELSE 0 END) AS medical_cnt,
           SUM(CASE WHEN l.PYLEVCDE = 'LV013' THEN 1 ELSE 0 END) AS casual_cnt,
           SUM(CASE WHEN l.PYLEVCDE = 'LV002' THEN 1 ELSE 0 END) AS special_cnt
    FROM   PYLEVAPR l CROSS JOIN params p
    JOIN   calendar c ON c.cal_date BETWEEN TRUNC(l.PYSTRDTE) AND TRUNC(l.PYCLSDTE)
    WHERE  l.PYCOMCDE = p.company_code
    GROUP  BY l.PYEMPCDE, c.cal_date
),
/* (k) Assemble every input fact for each employee-day (flags as 0/1). */
day_raw AS (
    SELECT ed.emp_code,
           ed.cal_date,
           CASE WHEN wk.cal_date IS NOT NULL THEN 1 ELSE 0 END                         AS is_weekend,
           CASE WHEN hd.cal_date IS NOT NULL THEN 1 ELSE 0 END                         AS is_holiday,
           CASE WHEN wk.cal_date IS NULL AND hd.cal_date IS NULL THEN 1 ELSE 0 END     AS is_working_day,
           sc.shift_start,
           sc.shift_end,
           sc.late_after,
           ROUND((sc.shift_end - sc.shift_start) * 86400) / 3600                       AS scheduled_hours,
           pu.first_punch,
           pu.last_punch,
           NVL(pu.punch_count, 0)                                                      AS punch_count,
           CASE WHEN pu.first_punch IS NOT NULL THEN 1 ELSE 0 END                      AS has_punch,
           CASE WHEN xd.cal_date   IS NOT NULL THEN 1 ELSE 0 END                       AS has_exception,
           CASE WHEN md.cal_date   IS NOT NULL THEN 1 ELSE 0 END                       AS has_movement,
           CASE WHEN ld.cal_date   IS NOT NULL THEN 1 ELSE 0 END                       AS is_on_leave,
           NVL(ld.annual_cnt, 0)                                                       AS annual_cnt,
           NVL(ld.medical_cnt, 0)                                                      AS medical_cnt,
           NVL(ld.casual_cnt, 0)                                                       AS casual_cnt,
           NVL(ld.special_cnt, 0)                                                      AS special_cnt
    FROM   emp_days ed CROSS JOIN params p
    LEFT JOIN weekend_days   wk ON wk.cal_date = ed.cal_date
    LEFT JOIN holiday_days   hd ON hd.cal_date = ed.cal_date
    LEFT JOIN schedule       sc ON sc.cal_date = ed.cal_date
    LEFT JOIN punches        pu ON pu.emp_code  = ed.emp_code AND pu.cal_date  = ed.cal_date
    LEFT JOIN exception_days xd ON xd.emp_code = ed.emp_code AND xd.cal_date = ed.cal_date
    LEFT JOIN movement_days  md ON md.emp_code = ed.emp_code AND md.cal_date = ed.cal_date
    LEFT JOIN leave_days     ld ON ld.emp_code = ed.emp_code AND ld.cal_date = ed.cal_date
),
/* (l) Apply the business rules. Columns are aliased to the same names the
       procedure-based file uses (EMPLOYEE_CODE, ATTENDANCE_DATE, IS_LATE,
       ...) so the downstream query logic below is otherwise unchanged. */
day_facts AS (
    SELECT f.emp_code                                                        AS EMPLOYEE_CODE,
           f.cal_date                                                        AS ATTENDANCE_DATE,
           f.is_weekend                                                      AS IS_WEEKEND,
           f.is_holiday                                                      AS IS_HOLIDAY,
           f.is_working_day                                                  AS IS_WORKING_DAY,
           f.shift_start                                                     AS SHIFT_START,
           f.shift_end                                                       AS SHIFT_END,
           f.late_after                                                      AS LATE_AFTER,
           f.scheduled_hours                                                 AS SCHEDULED_HOURS,
           f.first_punch                                                     AS FIRST_PUNCH,
           f.last_punch                                                      AS LAST_PUNCH,
           f.punch_count                                                     AS PUNCH_COUNT,
           f.has_exception                                                   AS HAS_EXCEPTION,
           f.has_movement                                                    AS HAS_MOVEMENT,
           f.is_on_leave                                                     AS IS_ON_LEAVE,
           f.annual_cnt                                                      AS ANNUAL_LEAVE_CNT,
           f.medical_cnt                                                     AS MEDICAL_LEAVE_CNT,
           f.casual_cnt                                                      AS CASUAL_LEAVE_CNT,
           f.special_cnt                                                     AS SPECIAL_LEAVE_CNT,
           -- Rule 6: present
           CASE WHEN f.is_working_day = 1 AND (f.has_punch = 1 OR f.has_exception = 1)
                THEN 1 ELSE 0 END                                            AS IS_PRESENT,
           -- Rule 7: absent
           CASE WHEN f.is_working_day = 1 AND f.has_punch = 0
                 AND f.has_exception = 0 AND f.is_on_leave = 0
                THEN 1 ELSE 0 END                                            AS IS_ABSENT,
           -- Rule 8: late
           CASE WHEN f.is_working_day = 1 AND f.has_punch = 1
                 AND f.has_exception = 0 AND f.has_movement = 0
                 AND f.first_punch > f.late_after
                THEN 1 ELSE 0 END                                            AS IS_LATE,
           CASE WHEN f.is_working_day = 1 AND f.has_punch = 1
                 AND f.has_exception = 0 AND f.has_movement = 0
                 AND f.first_punch > f.late_after
                THEN ROUND((f.first_punch - f.shift_start) * 86400) / 3600
                ELSE 0 END                                                   AS LATE_HOURS,
           -- Rule 9: worked hours
           CASE WHEN f.is_working_day = 0 THEN 0
                WHEN f.has_exception = 1 OR (f.has_movement = 1 AND f.has_punch = 1)
                THEN ROUND((GREATEST(NVL(f.last_punch,  f.shift_end),   f.shift_end)
                          - LEAST   (NVL(f.first_punch, f.shift_start), f.shift_start)) * 86400) / 3600
                WHEN f.has_punch = 1
                THEN ROUND((f.last_punch - f.first_punch) * 86400) / 3600
                ELSE 0 END                                                   AS WORKED_HOURS,
           -- "Avg Hours Missed/Day" baseline: full shift on every day punched/excused,
           -- including weekends/holidays (source quirk, reproduced faithfully).
           CASE WHEN f.has_punch = 1 OR f.has_exception = 1
                THEN NVL(f.scheduled_hours, 0) ELSE 0 END                    AS EXPECTED_HOURS,
           -- Rule 10: stayed after 19:00 (= overtime day), any day of the week
           CASE WHEN f.has_punch = 1 AND f.last_punch > f.cal_date + 19/24
                THEN 1 ELSE 0 END                                            AS STAYED_AFTER_7PM,
           CASE WHEN f.has_punch = 1 AND f.last_punch > f.cal_date + 21/24
                THEN 1 ELSE 0 END                                            AS STAYED_AFTER_9PM,
           CASE WHEN f.has_punch = 1 AND f.last_punch > f.cal_date + 19/24
                THEN ROUND((f.last_punch - f.shift_end) * 86400) / 3600
                ELSE 0 END                                                   AS OVERTIME_HOURS
    FROM   day_raw f
),
per_employee AS (
    SELECT d.EMPLOYEE_CODE,
           SUM(CASE WHEN d.IS_WORKING_DAY = 1 AND d.FIRST_PUNCH IS NOT NULL
                     AND d.HAS_EXCEPTION = 0 AND d.HAS_MOVEMENT = 0 THEN 1 ELSE 0 END)  AS arrival_days,
           SUM(d.IS_LATE)                                                                AS late_days,
           SUM(d.LATE_HOURS)                                                             AS late_hours,
           SUM(d.IS_WORKING_DAY)                                                         AS scheduled_days,
           AVG(CASE WHEN d.IS_WORKING_DAY = 1 AND d.FIRST_PUNCH IS NOT NULL
                     AND d.HAS_EXCEPTION = 0 AND d.HAS_MOVEMENT = 0
                    THEN (d.FIRST_PUNCH - d.ATTENDANCE_DATE) * 24 END)                   AS avg_arrival_hour
    FROM   day_facts d
    GROUP  BY d.EMPLOYEE_CODE
),
ranked AS (
    -- rank among everyone with enough arrival days; people below the minimum get no rank
    SELECT pe.*,
           CASE WHEN pe.arrival_days >= p.min_arrival_days
                THEN RANK() OVER (PARTITION BY CASE WHEN pe.arrival_days >= p.min_arrival_days THEN 1 ELSE 0 END
                                  ORDER BY (pe.arrival_days - pe.late_days) / NULLIF(pe.arrival_days, 0) DESC,
                                           pe.late_hours ASC, pe.avg_arrival_hour ASC)
           END AS punctuality_rank,
           COUNT(CASE WHEN pe.arrival_days >= p.min_arrival_days THEN 1 END) OVER () AS ranked_population
    FROM   per_employee pe CROSS JOIN params p
)
SELECT e.PYEMPCDE                                               AS employee_code,
       e.PYEMPNAM                                               AS employee_name,
       r.arrival_days,
       r.late_days,
       ROUND((r.arrival_days - r.late_days) / NULLIF(r.arrival_days, 0) * 100, 2) AS punctuality_pct,
       ROUND(r.late_hours, 2)                                   AS late_hours,
       ROUND(r.late_hours * 60 / NULLIF(r.late_days, 0))        AS avg_minutes_late_when_late,
       TO_CHAR(DATE '2000-01-01' + r.avg_arrival_hour / 24, 'HH24:MI') AS avg_clock_in,
       r.punctuality_rank,
       r.ranked_population
FROM   ranked r
CROSS  JOIN params p
JOIN   PYEMPMAS e ON e.PYCOMCDE = p.company_code AND e.PYEMPCDE = r.EMPLOYEE_CODE
WHERE  TRIM(p.employee_name) IS NOT NULL                    -- a blank name must not match everyone
AND    UPPER(e.PYEMPNAM) LIKE '%' || UPPER(TRIM(p.employee_name)) || '%';
```
54.59% punctual; average clock-in 09:53; ranked 134th of 165 employees with enough arrival days to rank.
- **Total Rows Returned:**  rows
- **Total Columns Returned:**  columns 
- **Sample Data Row:** ` `

Generated Query:
```sql
SELECT *
FROM (
  SELECT
    "e"."PYEMPCDE" AS "EMPLOYEE_CODE",
    "e"."PYEMPNAM" AS "EMPLOYEE_NAME",
    SUM(CASE WHEN "a"."PYPRESEN" = 1 THEN 1 ELSE 0 END) AS "PRESENT_DAYS_2024",
    SUM(CASE WHEN "a"."PYLATEFL" = 1 THEN 1 ELSE 0 END) AS "LATE_DAYS_2024",
    RANK() OVER (
      ORDER BY
        SUM(CASE WHEN "a"."PYLATEFL" = 1 THEN 1 ELSE 0 END) ASC,
        SUM(CASE WHEN "a"."PYPRESEN" = 1 THEN 1 ELSE 0 END) DESC
    ) AS "RANK_AMONG_COLLEAGUES"
  FROM orbhrm."PYATNYER" "a"
  JOIN orbhrm."PYEMPMAS" "e"
    ON "a"."PYCOMCDE" = "e"."PYCOMCDE"
   AND "a"."PYEMPCDE" = "e"."PYEMPCDE"
  WHERE "a"."PYATNDTE" BETWEEN DATE '2024-01-01' AND DATE '2024-12-31'
  GROUP BY "e"."PYEMPCDE", "e"."PYEMPNAM"
) "stats"
WHERE UPPER("stats"."EMPLOYEE_NAME") LIKE '%MOHAMMAD%'
  AND UPPER("stats"."EMPLOYEE_NAME") LIKE '%NAZIM%'
  AND UPPER("stats"."EMPLOYEE_NAME") LIKE '%ULLAH%'
```
- **Total Rows Returned:**  rows
- **Total Columns Returned:**  columns 
- **Sample Data Row:** ` `
CLI: 
```shell
INFO:     127.0.0.1:50697 - "GET /api/v1/insights/?limit=10&offset=0 HTTP/1.1" 200 OK
2026-10-12 09:53:26 INFO     [app.modules.nl_query.intent.classifier] Intent decision | route=sql_query relation=new_topic source=verifier escalations=lightweight_timeout notes=- light=granite4.1:3b:timeout:12782ms verifier=openai/gpt-oss-20b:valid:16208ms prompt=intent-v4
2026-10-12 09:53:28 INFO     [app.modules.nl_query.context_builder] Table selection: 24 tables via fusion (document=30, heading=30, lexical=6) for: How punctual is Mohammad Nazim Ullah in 2024, and how does he rank against his c
2026-10-12 09:53:30 INFO     [app.modules.nl_query.schema_graph] AGE join paths deduplicated: 49 edge(s) -> 7 unique for tables ['PYATNLOG', 'PYEMPMAS', 'PYLATDTL', 'PYCODMAS', 'PYTEMLAT', 'PYBNSDTL', 'PYHEDDIF', 'PYTXEMHS', 'PYLEVPRO', 'PYHOLTAB', 'PYHEDASN', 'PYTXDSMS'].
2026-10-12 09:53:33 INFO     [app.modules.nl_query.table_reranker] Re-rank promoted ['PYATNYER'] into the context for: How punctual is Mohammad Nazim Ullah in 2024, and how does he rank aga
2026-10-12 09:53:35 INFO     [app.modules.nl_query.knowledge_base.known_mistakes] Surfaced 3 known mistake(s) and 3 confirmed finding(s) for tables ['PYATNLOG', 'PYEMPMAS', 'PYLATDTL', 'PYCODMAS', 'PYTEMLAT', 'PYBNSDTL', 'PYTXEMHS', 'PYLEVPRO', 'PYATNYER', 'PYHEDDIF', 'PYHOLTAB', 'PYHEDASN'].
2026-10-12 09:53:35 INFO     [app.modules.nl_query.agent.nodes.sql_generator] Generating SQL via openai/gpt-oss-120b (retry=0, temperature=0.0, client=ChatOpenAI): How punctual is Mohammad Nazim Ullah in 2024, and how does he rank against his c
2026-10-12 09:53:42 INFO     [app.modules.nl_query.agent.nodes.sql_generator] SQL generated — 986 chars in 1361 chunks (prompt 72678 chars, finish='stop').
2026-10-12 09:53:42 INFO     [app.modules.nl_query.agent.nodes.syntax_validator] Syntax validation passed.
2026-10-12 09:54:49 INFO     [app.modules.nl_query.agent.nodes.semantic_critic] Semantic critic: FAIL (attempt 1/1) — LIMITS: query uses FETCH FIRST 1 ROWS ONLY, returning only the top-ranked employee instead of Mohammad Nazim Ullah’s row and his rank among colleagues.
2026-10-12 09:54:51 INFO     [app.modules.nl_query.knowledge_base.known_mistakes] Surfaced 3 known mistake(s) and 3 confirmed finding(s) for tables ['PYATNLOG', 'PYEMPMAS', 'PYLATDTL', 'PYCODMAS', 'PYTEMLAT', 'PYBNSDTL', 'PYTXEMHS', 'PYLEVPRO', 'PYATNYER', 'PYHEDDIF', 'PYHOLTAB', 'PYHEDASN'].
2026-10-12 09:54:52 INFO     [app.modules.nl_query.agent.nodes.sql_generator] Regenerating SQL with semantic-critic feedback.
2026-10-12 09:54:52 INFO     [app.modules.nl_query.agent.nodes.sql_generator] Generating SQL via openai/gpt-oss-120b (retry=0, temperature=0.0, client=ChatOpenAI): How punctual is Mohammad Nazim Ullah in 2024, and how does he rank against his c
2026-10-12 09:55:06 INFO     [app.modules.nl_query.agent.nodes.sql_generator] SQL generated — 861 chars in 544 chunks (prompt 119978 chars, finish='stop').
2026-10-12 09:55:06 WARNING  [app.modules.nl_query.agent.nodes.syntax_validator] Syntax validation failed (attempt 1): SQL syntax error: Invalid expression / Unexpected token. Line 20, Col: 90.
  DE"
QUALIFY
  RANK() OVER (ORDER BY "stats"."LATE_DAYS_2024" ASC, "stats"."PRESENT_DAYS_2024" DESC) AS "RANK_AMONG_COLLEAGUES"
WHERE
  UPPER("emp"."PYEMPNAM") LIKE '%MOHAMMAD%'
  AND UPPER("emp"."PYEMPN | sql=SELECT
  "emp"."PYEMPCDE" AS "EMPLOYEE_CODE",
  "emp"."PYEMPNAM" AS "EMPLOYEE_NAME",
  "stats"."PRESENT_DAYS_2024",
  "s
2026-10-12 09:55:08 INFO     [app.modules.nl_query.knowledge_base.known_mistakes] Surfaced 3 known mistake(s) and 3 confirmed finding(s) for tables ['PYATNLOG', 'PYEMPMAS', 'PYLATDTL', 'PYCODMAS', 'PYTEMLAT', 'PYBNSDTL', 'PYTXEMHS', 'PYLEVPRO', 'PYATNYER', 'PYHEDDIF', 'PYHOLTAB', 'PYHEDASN'].
2026-10-12 09:55:08 INFO     [app.modules.nl_query.agent.nodes.sql_generator] SQL retry 1/3 for: How punctual is Mohammad Nazim Ullah in 2024, and how does he rank against his c | error: SQL syntax error: Invalid expression / Unexpected token. Line 20, Col: 90.
  DE"
QUALIFY
  RANK() OVER (ORDER BY "stats"
2026-10-12 09:55:08 INFO     [app.modules.nl_query.agent.nodes.sql_generator] Regenerating SQL with semantic-critic feedback.
2026-10-12 09:55:08 INFO     [app.modules.nl_query.agent.nodes.sql_generator] Generating SQL via openai/gpt-oss-120b (retry=1, temperature=0.0, client=ChatOpenAI): How punctual is Mohammad Nazim Ullah in 2024, and how does he rank against his c
2026-10-12 09:55:17 INFO     [app.modules.nl_query.agent.nodes.sql_generator] SQL generated — 873 chars in 1316 chunks (prompt 120369 chars, finish='stop').
2026-10-12 09:55:17 INFO     [app.modules.nl_query.agent.nodes.syntax_validator] Syntax validation passed.
2026-10-12 09:55:37 INFO     [app.modules.nl_query.agent.nodes.semantic_critic] Semantic critic: pass.
2026-10-12 09:55:37 INFO     [app.modules.nl_query.agent.nodes.semantic_critic] Semantic critic re-check: revision CONFIRMED fixed (1 finding(s)).
2026-10-12 09:55:37 INFO     [app.modules.nl_query.knowledge_base.known_mistakes] Recorded 1 confirmed critic finding(s) for ea1c2e5e-cfd2-4395-a7f3-da73d2150dbd/orbhrm.
2026-10-12 09:55:37 WARNING  [app.modules.nl_query.executor] Oracle SQL to execute:
SELECT * FROM (SELECT "e"."PYEMPCDE" AS "EMPLOYEE_CODE", "e"."PYEMPNAM" AS "EMPLOYEE_NAME", SUM(CASE WHEN "a"."PYPRESEN" = 1 THEN 1 ELSE 0 END) AS "PRESENT_DAYS_2024", SUM(CASE WHEN "a"."PYLATEFL" = 1 THEN 1 ELSE 0 END) AS "LATE_DAYS_2024", RANK() OVER (ORDER BY SUM(CASE WHEN "a"."PYLATEFL" = 1 THEN 1 ELSE 0 END) ASC, SUM(CASE WHEN "a"."PYPRESEN" = 1 THEN 1 ELSE 0 END) DESC) AS "RANK_AMONG_COLLEAGUES" FROM "ORBHRM"."PYATNYER" "a" JOIN "ORBHRM"."PYEMPMAS" "e" ON "a"."PYCOMCDE" = "e"."PYCOMCDE" AND "a"."PYEMPCDE" = "e"."PYEMPCDE" WHERE "a"."PYATNDTE" BETWEEN TO_DATE('2024-01-01', 'YYYY-MM-DD') AND TO_DATE('2024-12-31', 'YYYY-MM-DD') GROUP BY "e"."PYEMPCDE", "e"."PYEMPNAM") "stats" WHERE UPPER("stats"."EMPLOYEE_NAME") LIKE '%MOHAMMAD%' AND UPPER("stats"."EMPLOYEE_NAME") LIKE '%NAZIM%' AND UPPER("stats"."EMPLOYEE_NAME") LIKE '%ULLAH%'
2026-10-12 09:55:37 INFO     [app.modules.nl_query.executor] Oracle query done in 127ms — 1 rows.
2026-10-12 09:55:37 INFO     [app.modules.nl_query.data_quality] Data-quality caveat(s) for executed SQL: ['PYEMPMAS.MOTHRNAM', 'PYEMPMAS.PYBASPAY', 'PYEMPMAS.PYMARTST', 'PYEMPMAS.PYSCQFLG', 'PYEMPMAS.PYSCQTYP']
2026-10-12 09:55:47 WARNING  [app.modules.nl_query.agent.nodes.result_analyzer] Summary generation failed: Expecting value: line 1 column 1 (char 0)
```

#### **50. "Give me Mohammad Nazim Ullah's full attendance snapshot for 2024 — scheduled vs. actual hours, attendance rate, overtime."** -  FAIL
```sql
WITH params AS (
    SELECT '200' AS company_code, 'Nazim' AS employee_name,
           DATE '2024-01-01' AS date_from, DATE '2024-12-31' AS date_to
    FROM dual
),
/* (a) One row per calendar day in the requested range. */
calendar AS (
    SELECT p.date_from + LEVEL - 1 AS cal_date
    FROM   params p
    CONNECT BY LEVEL <= p.date_to - p.date_from + 1
),
/* (b) Weekend days (PYWKNMAS: effective-dated weekend weekday names). */
weekend_days AS (
    SELECT DISTINCT c.cal_date
    FROM   calendar c CROSS JOIN params p
    JOIN   PYWKNMAS w
      ON   w.PYCOMCDE = p.company_code
     AND   NVL(w.STATUS, 'A') = 'A'
     AND   c.cal_date BETWEEN TRUNC(w.EFFDTFROM)
                          AND TRUNC(NVL(w.EFFDTTO, DATE '9999-12-31'))
     AND   TO_CHAR(c.cal_date, 'FMDAY', 'NLS_DATE_LANGUAGE=ENGLISH') = UPPER(TRIM(w.PYWEEKEND))
),
/* (c) Public/company holidays. */
holiday_days AS (
    SELECT DISTINCT TRUNC(h.PYHOLDTE) AS cal_date
    FROM   PYHOLTAB h CROSS JOIN params p
    WHERE  h.PYCOMCDE  = p.company_code
    AND    h.PYHOLDTE >= p.date_from
    AND    h.PYHOLDTE <  p.date_to + 1
),
/* (d) Shift for each day: company-wide schedule SC001. Most recently
       maintained row wins if two valid rows ever overlap. */
schedule_ranked AS (
    SELECT c.cal_date,
           s.PYSTRTIM, s.PYENDTIM, s.PYLATTIM,
           ROW_NUMBER() OVER (PARTITION BY c.cal_date
                              ORDER BY s.TIMSTAMP DESC, s.PYSTRDTE DESC) AS rn
    FROM   calendar c CROSS JOIN params p
    JOIN   PYATTSDL s
      ON   s.PYCOMCDE = p.company_code
     AND   s.PYSDLCDE = 'SC001'
     AND   s.PYVLDFLG = 'Y'
     AND   c.cal_date BETWEEN TRUNC(s.PYSTRDTE) AND TRUNC(s.PYENDDTE)
),
schedule AS (
    SELECT cal_date,
           cal_date + (TO_NUMBER(SUBSTR(PYSTRTIM, 1, 2)) * 60 + TO_NUMBER(SUBSTR(PYSTRTIM, 3, 2))) / 1440 AS shift_start,
           cal_date + (TO_NUMBER(SUBSTR(PYENDTIM, 1, 2)) * 60 + TO_NUMBER(SUBSTR(PYENDTIM, 3, 2))) / 1440 AS shift_end,
           cal_date + (TO_NUMBER(SUBSTR(PYLATTIM, 1, 2)) * 60 + TO_NUMBER(SUBSTR(PYLATTIM, 3, 2))) / 1440 AS late_after
    FROM   schedule_ranked
    WHERE  rn = 1
),
/* (e) Employment window per employee (exit statuses ST004/ST005/ST010). */
employees AS (
    SELECT e.PYEMPCDE                                   AS emp_code,
           TRUNC(e.PYJOINDT)                            AS join_date,
           CASE WHEN e.PYSTATUS IN ('ST004', 'ST005', 'ST010')
                THEN NVL(TRUNC(e.PYSTDATE), TRUNC(e.PYJOINDT) - 1)
                ELSE DATE '9999-12-31'
           END                                          AS exit_date
    FROM   PYEMPMAS e CROSS JOIN params p
    WHERE  e.PYCOMCDE = p.company_code
),
/* (f) Employee x day grid, limited to each person's employment window. */
emp_days AS (
    SELECT e.emp_code, c.cal_date
    FROM   employees e
    JOIN   calendar  c ON c.cal_date BETWEEN e.join_date AND e.exit_date
),
/* (g) Raw punches -> first/last punch per employee per day, all terminals. */
punches AS (
    SELECT SUBSTR(a.EMPLCODE, 1, 6) AS emp_code,
           TRUNC(a.LOGDTIME)        AS cal_date,
           MIN(a.LOGDTIME)          AS first_punch,
           MAX(a.LOGDTIME)          AS last_punch,
           COUNT(*)                 AS punch_count
    FROM   PYACSLOG a CROSS JOIN params p
    WHERE  a.COMPCODE  = p.company_code
    AND    a.LOGDTIME >= p.date_from
    AND    a.LOGDTIME <  p.date_to + 1
    GROUP  BY SUBSTR(a.EMPLCODE, 1, 6), TRUNC(a.LOGDTIME)
),
/* (h) Exception applications, any APPLY_STATUS (see rule 4 above). */
exception_days AS (
    SELECT DISTINCT x.EMPLOYEE_CODE AS emp_code, c.cal_date
    FROM   ABSENT_APPROVAL_APPLICATION x CROSS JOIN params p
    JOIN   calendar c ON c.cal_date BETWEEN TRUNC(x.ABSENT_FROM) AND TRUNC(x.ABSENT_TO)
    WHERE  x.COMPANY_CODE = p.company_code
),
/* (i) Movement register entries, dated by out-time. */
movement_days AS (
    SELECT DISTINCT m.PYEMPCDE AS emp_code, TRUNC(m.PYOUTTIM) AS cal_date
    FROM   PYMOVDTL m CROSS JOIN params p
    WHERE  m.PYCOMCDE  = p.company_code
    AND    m.PYOUTTIM >= p.date_from
    AND    m.PYOUTTIM <  p.date_to + 1
),
/* (j) Leave coverage per day, counted per category (a day can count twice
       when two leave rows overlap - it happened 12 times in 2023-2024). */
leave_days AS (
    SELECT l.PYEMPCDE AS emp_code,
           c.cal_date,
           SUM(CASE WHEN l.PYLEVCDE = 'LV001' THEN 1 ELSE 0 END) AS annual_cnt,
           SUM(CASE WHEN l.PYLEVCDE = 'LV003' THEN 1 ELSE 0 END) AS medical_cnt,
           SUM(CASE WHEN l.PYLEVCDE = 'LV013' THEN 1 ELSE 0 END) AS casual_cnt,
           SUM(CASE WHEN l.PYLEVCDE = 'LV002' THEN 1 ELSE 0 END) AS special_cnt
    FROM   PYLEVAPR l CROSS JOIN params p
    JOIN   calendar c ON c.cal_date BETWEEN TRUNC(l.PYSTRDTE) AND TRUNC(l.PYCLSDTE)
    WHERE  l.PYCOMCDE = p.company_code
    GROUP  BY l.PYEMPCDE, c.cal_date
),
/* (k) Assemble every input fact for each employee-day (flags as 0/1). */
day_raw AS (
    SELECT ed.emp_code,
           ed.cal_date,
           CASE WHEN wk.cal_date IS NOT NULL THEN 1 ELSE 0 END                         AS is_weekend,
           CASE WHEN hd.cal_date IS NOT NULL THEN 1 ELSE 0 END                         AS is_holiday,
           CASE WHEN wk.cal_date IS NULL AND hd.cal_date IS NULL THEN 1 ELSE 0 END     AS is_working_day,
           sc.shift_start,
           sc.shift_end,
           sc.late_after,
           ROUND((sc.shift_end - sc.shift_start) * 86400) / 3600                       AS scheduled_hours,
           pu.first_punch,
           pu.last_punch,
           NVL(pu.punch_count, 0)                                                      AS punch_count,
           CASE WHEN pu.first_punch IS NOT NULL THEN 1 ELSE 0 END                      AS has_punch,
           CASE WHEN xd.cal_date   IS NOT NULL THEN 1 ELSE 0 END                       AS has_exception,
           CASE WHEN md.cal_date   IS NOT NULL THEN 1 ELSE 0 END                       AS has_movement,
           CASE WHEN ld.cal_date   IS NOT NULL THEN 1 ELSE 0 END                       AS is_on_leave,
           NVL(ld.annual_cnt, 0)                                                       AS annual_cnt,
           NVL(ld.medical_cnt, 0)                                                      AS medical_cnt,
           NVL(ld.casual_cnt, 0)                                                       AS casual_cnt,
           NVL(ld.special_cnt, 0)                                                      AS special_cnt
    FROM   emp_days ed CROSS JOIN params p
    LEFT JOIN weekend_days   wk ON wk.cal_date = ed.cal_date
    LEFT JOIN holiday_days   hd ON hd.cal_date = ed.cal_date
    LEFT JOIN schedule       sc ON sc.cal_date = ed.cal_date
    LEFT JOIN punches        pu ON pu.emp_code  = ed.emp_code AND pu.cal_date  = ed.cal_date
    LEFT JOIN exception_days xd ON xd.emp_code = ed.emp_code AND xd.cal_date = ed.cal_date
    LEFT JOIN movement_days  md ON md.emp_code = ed.emp_code AND md.cal_date = ed.cal_date
    LEFT JOIN leave_days     ld ON ld.emp_code = ed.emp_code AND ld.cal_date = ed.cal_date
),
/* (l) Apply the business rules. Columns are aliased to the same names the
       procedure-based file uses (EMPLOYEE_CODE, ATTENDANCE_DATE, IS_LATE,
       ...) so the downstream query logic below is otherwise unchanged. */
day_facts AS (
    SELECT f.emp_code                                                        AS EMPLOYEE_CODE,
           f.cal_date                                                        AS ATTENDANCE_DATE,
           f.is_weekend                                                      AS IS_WEEKEND,
           f.is_holiday                                                      AS IS_HOLIDAY,
           f.is_working_day                                                  AS IS_WORKING_DAY,
           f.shift_start                                                     AS SHIFT_START,
           f.shift_end                                                       AS SHIFT_END,
           f.late_after                                                      AS LATE_AFTER,
           f.scheduled_hours                                                 AS SCHEDULED_HOURS,
           f.first_punch                                                     AS FIRST_PUNCH,
           f.last_punch                                                      AS LAST_PUNCH,
           f.punch_count                                                     AS PUNCH_COUNT,
           f.has_exception                                                   AS HAS_EXCEPTION,
           f.has_movement                                                    AS HAS_MOVEMENT,
           f.is_on_leave                                                     AS IS_ON_LEAVE,
           f.annual_cnt                                                      AS ANNUAL_LEAVE_CNT,
           f.medical_cnt                                                     AS MEDICAL_LEAVE_CNT,
           f.casual_cnt                                                      AS CASUAL_LEAVE_CNT,
           f.special_cnt                                                     AS SPECIAL_LEAVE_CNT,
           -- Rule 6: present
           CASE WHEN f.is_working_day = 1 AND (f.has_punch = 1 OR f.has_exception = 1)
                THEN 1 ELSE 0 END                                            AS IS_PRESENT,
           -- Rule 7: absent
           CASE WHEN f.is_working_day = 1 AND f.has_punch = 0
                 AND f.has_exception = 0 AND f.is_on_leave = 0
                THEN 1 ELSE 0 END                                            AS IS_ABSENT,
           -- Rule 8: late
           CASE WHEN f.is_working_day = 1 AND f.has_punch = 1
                 AND f.has_exception = 0 AND f.has_movement = 0
                 AND f.first_punch > f.late_after
                THEN 1 ELSE 0 END                                            AS IS_LATE,
           CASE WHEN f.is_working_day = 1 AND f.has_punch = 1
                 AND f.has_exception = 0 AND f.has_movement = 0
                 AND f.first_punch > f.late_after
                THEN ROUND((f.first_punch - f.shift_start) * 86400) / 3600
                ELSE 0 END                                                   AS LATE_HOURS,
           -- Rule 9: worked hours
           CASE WHEN f.is_working_day = 0 THEN 0
                WHEN f.has_exception = 1 OR (f.has_movement = 1 AND f.has_punch = 1)
                THEN ROUND((GREATEST(NVL(f.last_punch,  f.shift_end),   f.shift_end)
                          - LEAST   (NVL(f.first_punch, f.shift_start), f.shift_start)) * 86400) / 3600
                WHEN f.has_punch = 1
                THEN ROUND((f.last_punch - f.first_punch) * 86400) / 3600
                ELSE 0 END                                                   AS WORKED_HOURS,
           -- "Avg Hours Missed/Day" baseline: full shift on every day punched/excused,
           -- including weekends/holidays (source quirk, reproduced faithfully).
           CASE WHEN f.has_punch = 1 OR f.has_exception = 1
                THEN NVL(f.scheduled_hours, 0) ELSE 0 END                    AS EXPECTED_HOURS,
           -- Rule 10: stayed after 19:00 (= overtime day), any day of the week
           CASE WHEN f.has_punch = 1 AND f.last_punch > f.cal_date + 19/24
                THEN 1 ELSE 0 END                                            AS STAYED_AFTER_7PM,
           CASE WHEN f.has_punch = 1 AND f.last_punch > f.cal_date + 21/24
                THEN 1 ELSE 0 END                                            AS STAYED_AFTER_9PM,
           CASE WHEN f.has_punch = 1 AND f.last_punch > f.cal_date + 19/24
                THEN ROUND((f.last_punch - f.shift_end) * 86400) / 3600
                ELSE 0 END                                                   AS OVERTIME_HOURS
    FROM   day_raw f
)
SELECT e.PYEMPCDE                                                               AS employee_code,
       e.PYEMPNAM                                                               AS employee_name,
       SUM(d.IS_WORKING_DAY)                                                    AS scheduled_days,
       SUM(d.IS_PRESENT)                                                        AS present_days,
       SUM(d.IS_ABSENT)                                                         AS absent_days,
       ROUND(SUM(CASE WHEN d.IS_WORKING_DAY = 1 THEN d.SCHEDULED_HOURS ELSE 0 END)) AS scheduled_hours,
       ROUND(SUM(d.WORKED_HOURS), 2)                                            AS actual_worked_hours,
       ROUND(SUM(d.WORKED_HOURS) - SUM(CASE WHEN d.IS_WORKING_DAY = 1 THEN d.SCHEDULED_HOURS ELSE 0 END), 2)
                                                                                AS hours_above_schedule,
       ROUND(SUM(d.IS_PRESENT) / NULLIF(SUM(d.IS_WORKING_DAY), 0) * 100, 2)     AS attendance_rate_pct,
       ROUND(SUM(d.WORKED_HOURS) / NULLIF(SUM(d.IS_PRESENT), 0), 2)             AS avg_worked_hours_per_day,
       SUM(d.STAYED_AFTER_7PM)                                                  AS overtime_days,
       ROUND(SUM(d.OVERTIME_HOURS))                                             AS overtime_hours,
       SUM(d.STAYED_AFTER_9PM)                                                  AS days_after_9pm
FROM   PYEMPMAS e
CROSS  JOIN params p
JOIN   day_facts d ON d.EMPLOYEE_CODE = e.PYEMPCDE
WHERE  e.PYCOMCDE = p.company_code
AND    TRIM(p.employee_name) IS NOT NULL                    -- a blank name must not match everyone
AND    UPPER(e.PYEMPNAM) LIKE '%' || UPPER(TRIM(p.employee_name)) || '%'
GROUP  BY e.PYEMPCDE, e.PYEMPNAM;
```
237 scheduled days / 231 present / 1,978 scheduled hours / 2,138.62 worked hours / 154 overtime days / 323 overtime hours.
- **Total Rows Returned:**  rows
- **Total Columns Returned:**  columns 
- **Sample Data Row:** ` `

Generated Query: 
```sql
SELECT
  e."PYEMPCDE" AS "EMPLOYEE_CODE",
  e."PYEMPNAM" AS "EMPLOYEE_NAME",
  COUNT(a."PYATNDTE") AS "TOTAL_DAYS_2024",
  SUM(CASE WHEN a."PYPRESEN" = 1 THEN 1 ELSE 0 END) AS "PRESENT_DAYS_2024",
  SUM(CASE WHEN a."PYABSENT" = 1 THEN 1 ELSE 0 END) AS "ABSENT_DAYS_2024",
  SUM(CASE WHEN a."PYLATEFL" = 1 THEN 1 ELSE 0 END) AS "LATE_DAYS_2024",
  /* Actual worked hours: difference between out‑time and in‑time (in hours) */
  SUM(
    CASE
      WHEN a."PYINTIME" IS NOT NULL AND a."PYOUTTIM" IS NOT NULL
      THEN (a."PYOUTTIM" - a."PYINTIME") * 24
      ELSE 0
    END
  ) AS "ACTUAL_WORK_HOURS_2024",
  /* Scheduled hours: assume 8‑hour workday for each calendar day */
  COUNT(a."PYATNDTE") * 8 AS "SCHEDULED_WORK_HOURS_2024",
  /* Overtime = actual – scheduled (only positive values) */
  GREATEST(
    SUM(
      CASE
        WHEN a."PYINTIME" IS NOT NULL AND a."PYOUTTIM" IS NOT NULL
        THEN (a."PYOUTTIM" - a."PYINTIME") * 24
        ELSE 0
      END
    ) - (COUNT(a."PYATNDTE") * 8),
    0
  ) AS "OVERTIME_HOURS_2024",
  /* Attendance rate = present days / total days */
  CASE
    WHEN COUNT(a."PYATNDTE") = 0 THEN 0
    ELSE ROUND(
      SUM(CASE WHEN a."PYPRESEN" = 1 THEN 1 ELSE 0 END) /
      COUNT(a."PYATNDTE") * 100,
      2
    )
  END AS "ATTENDANCE_RATE_PCT_2024"
FROM orbhrm."PYATNYER" a
JOIN orbhrm."PYEMPMAS" e
  ON a."PYCOMCDE" = e."PYCOMCDE"
 AND a."PYEMPCDE" = e."PYEMPCDE"
WHERE a."PYATNDTE" BETWEEN DATE '2024-01-01' AND DATE '2024-12-31'
  AND UPPER(e."PYEMPNAM") LIKE '%MOHAMMAD%'
  AND UPPER(e."PYEMPNAM") LIKE '%NAZIM%'
  AND UPPER(e."PYEMPNAM") LIKE '%ULLAH%'
GROUP BY e."PYEMPCDE", e."PYEMPNAM"
```
- **Total Rows Returned:**  rows
- **Total Columns Returned:**  columns 
- **Sample Data Row:** ` `
CLI: 
```shell 
INFO:     127.0.0.1:64153 - "GET /api/v1/nl-query/ea1c2e5e-cfd2-4395-a7f3-da73d2150dbd/suggestions?schema_name=orbhrm&limit=4 HTTP/1.1" 200 OK
2026-10-12 10:00:46 INFO     [app.modules.nl_query.intent.classifier] Intent decision | route=sql_query relation=new_topic source=verifier escalations=lightweight_timeout notes=- light=granite4.1:3b:timeout:12989ms verifier=openai/gpt-oss-20b:valid:13919ms prompt=intent-v4
2026-10-12 10:00:57 INFO     [app.modules.nl_query.context_builder] Table selection: 24 tables via fusion (document=30, heading=30, lexical=12) for: Give me Mohammad Nazim Ullah's full attendance snapshot for 2024 — scheduled vs.
2026-10-12 10:00:58 INFO     [app.modules.nl_query.schema_graph] AGE join paths deduplicated: 67 edge(s) -> 9 unique for tables ['PYATNLOG', 'PYATNYER', 'PYLATDTL', 'PYTEMLAT', 'PYDLYATN', 'PYATTSDL', 'PYPCYCLE', 'PYATTSFT', 'PYWKNMAS', 'PYEMPMAS', 'PYCODMAS', 'PYSUMATN_LOG'].
2026-10-12 10:01:00 INFO     [app.modules.nl_query.table_reranker] Re-rank promoted ['PYHOLTAB'] into the context for: Give me Mohammad Nazim Ullah's full attendance snapshot for 2024 — sch
2026-10-12 10:01:02 INFO     [app.modules.nl_query.knowledge_base.known_mistakes] Surfaced 3 known mistake(s) and 3 confirmed finding(s) for tables ['PYATNLOG', 'PYATNYER', 'PYLATDTL', 'PYTEMLAT', 'PYDLYATN', 'PYATTSDL', 'PYATTSFT', 'PYEMPMAS', 'PYCODMAS', 'PYSUMATN_LOG', 'PYHOLTAB', 'PYPCYCLE'].
2026-10-12 10:01:02 INFO     [app.modules.nl_query.agent.nodes.sql_generator] Generating SQL via openai/gpt-oss-120b (retry=0, temperature=0.0, client=ChatOpenAI): Give me Mohammad Nazim Ullah's full attendance snapshot for 2024 — scheduled vs.
2026-10-12 10:01:20 INFO     [app.modules.nl_query.agent.nodes.sql_generator] SQL generated — 862 chars in 1006 chunks (prompt 74405 chars, finish='stop').
2026-10-12 10:01:20 WARNING  [app.modules.nl_query.agent.nodes.syntax_validator] Hallucinated column(s) detected (attempt 1): These columns don't exist in the schema: a.PYOVRTIM. Double-check the DDL above — do not invent column names. | sql=SELECT
  e."PYEMPCDE" AS "EMPLOYEE_CODE",
  e."PYEMPNAM" AS "EMPLOYEE_NAME",
  a."PYATNDTE" AS "ATTENDANCE_DATE",
  d."P
2026-10-12 10:01:22 INFO     [app.modules.nl_query.knowledge_base.known_mistakes] Surfaced 3 known mistake(s) and 3 confirmed finding(s) for tables ['PYATNLOG', 'PYATNYER', 'PYLATDTL', 'PYTEMLAT', 'PYDLYATN', 'PYATTSDL', 'PYATTSFT', 'PYEMPMAS', 'PYCODMAS', 'PYSUMATN_LOG', 'PYHOLTAB', 'PYPCYCLE'].
2026-10-12 10:01:22 INFO     [app.modules.nl_query.agent.nodes.sql_generator] SQL retry 1/3 for: Give me Mohammad Nazim Ullah's full attendance snapshot for 2024 — scheduled vs. | error: These columns don't exist in the schema: a.PYOVRTIM. Double-check the DDL above — do not invent column names.
2026-10-12 10:01:22 INFO     [app.modules.nl_query.agent.nodes.sql_generator] Generating SQL via openai/gpt-oss-120b (retry=1, temperature=0.0, client=ChatOpenAI): Give me Mohammad Nazim Ullah's full attendance snapshot for 2024 — scheduled vs.
2026-10-12 10:01:44 INFO     [app.modules.nl_query.agent.nodes.sql_generator] SQL generated — 948 chars in 1096 chunks (prompt 118772 chars, finish='stop').
2026-10-12 10:01:44 WARNING  [app.modules.nl_query.agent.nodes.syntax_validator] Hallucinated column(s) detected (attempt 2): These columns don't exist in the schema: a.PYWORKHR. Double-check the DDL above — do not invent column names. | sql=SELECT
  e."PYEMPCDE" AS "EMPLOYEE_CODE",
  e."PYEMPNAM" AS "EMPLOYEE_NAME",
  COUNT(CASE WHEN a."PYPRESEN" = 1 THEN 1 E
2026-10-12 10:01:46 INFO     [app.modules.nl_query.knowledge_base.known_mistakes] Surfaced 3 known mistake(s) and 3 confirmed finding(s) for tables ['PYATNLOG', 'PYATNYER', 'PYLATDTL', 'PYTEMLAT', 'PYDLYATN', 'PYATTSDL', 'PYATTSFT', 'PYEMPMAS', 'PYCODMAS', 'PYSUMATN_LOG', 'PYHOLTAB', 'PYPCYCLE'].
2026-10-12 10:01:46 INFO     [app.modules.nl_query.agent.nodes.sql_generator] SQL retry 2/3 for: Give me Mohammad Nazim Ullah's full attendance snapshot for 2024 — scheduled vs. | error: These columns don't exist in the schema: a.PYWORKHR. Double-check the DDL above — do not invent column names.
2026-10-12 10:01:46 INFO     [app.modules.nl_query.agent.nodes.sql_generator] Generating SQL via openai/gpt-oss-120b (retry=2, temperature=0.0, client=ChatOpenAI): Give me Mohammad Nazim Ullah's full attendance snapshot for 2024 — scheduled vs.
2026-10-12 10:02:06 INFO     [app.modules.nl_query.agent.nodes.sql_generator] SQL generated — 1637 chars in 1070 chunks (prompt 118772 chars, finish='stop').
2026-10-12 10:02:06 INFO     [app.modules.nl_query.agent.nodes.syntax_validator] Syntax validation passed.
2026-10-12 10:03:19 INFO     [app.modules.nl_query.agent.nodes.semantic_critic] Semantic critic: pass.
2026-10-12 10:03:19 WARNING  [app.modules.nl_query.executor] Oracle SQL to execute:
SELECT "e"."PYEMPCDE" AS "EMPLOYEE_CODE", "e"."PYEMPNAM" AS "EMPLOYEE_NAME", COUNT("a"."PYATNDTE") AS "TOTAL_DAYS_2024", SUM(CASE WHEN "a"."PYPRESEN" = 1 THEN 1 ELSE 0 END) AS "PRESENT_DAYS_2024", SUM(CASE WHEN "a"."PYABSENT" = 1 THEN 1 ELSE 0 END) AS "ABSENT_DAYS_2024", SUM(CASE WHEN "a"."PYLATEFL" = 1 THEN 1 ELSE 0 END) AS "LATE_DAYS_2024", SUM(CASE WHEN NOT "a"."PYINTIME" IS NULL AND NOT "a"."PYOUTTIM" IS NULL THEN ("a"."PYOUTTIM" - "a"."PYINTIME") * 24 ELSE 0 END) AS "ACTUAL_WORK_HOURS_2024" /* Actual worked hours: difference between out‑time and in‑time (in hours) */, COUNT("a"."PYATNDTE") /* Scheduled hours: assume 8‑hour workday for each calendar day */ * 8 AS "SCHEDULED_WORK_HOURS_2024", GREATEST(SUM(CASE WHEN NOT "a"."PYINTIME" IS NULL AND NOT "a"."PYOUTTIM" IS NULL THEN ("a"."PYOUTTIM" - "a"."PYINTIME") * 24 ELSE 0 END) - (COUNT("a"."PYATNDTE") * 8), 0) AS "OVERTIME_HOURS_2024" /* Overtime = actual – scheduled (only positive values) */, CASE WHEN COUNT("a"."PYATNDTE") = 0 THEN 0 ELSE ROUND(SUM(CASE WHEN "a"."PYPRESEN" = 1 THEN 1 ELSE 0 END) / COUNT("a"."PYATNDTE") * 100, 2) END AS "ATTENDANCE_RATE_PCT_2024" /* Attendance rate = present days / total days */ FROM "ORBHRM"."PYATNYER" "a" JOIN "ORBHRM"."PYEMPMAS" "e" ON "a"."PYCOMCDE" = "e"."PYCOMCDE" AND "a"."PYEMPCDE" = "e"."PYEMPCDE" WHERE "a"."PYATNDTE" BETWEEN TO_DATE('2024-01-01', 'YYYY-MM-DD') AND TO_DATE('2024-12-31', 'YYYY-MM-DD') AND UPPER("e"."PYEMPNAM") LIKE '%MOHAMMAD%' AND UPPER("e"."PYEMPNAM") LIKE '%NAZIM%' AND UPPER("e"."PYEMPNAM") LIKE '%ULLAH%' GROUP BY "e"."PYEMPCDE", "e"."PYEMPNAM"
2026-10-12 10:03:19 INFO     [app.modules.nl_query.executor] Oracle query done in 566ms — 1 rows.
```
#### **51. "How many employees took more than 15 days of leave in 2024?"**
```sql
WITH params AS (
    SELECT '200' AS company_code, DATE '2024-01-01' AS date_from, DATE '2024-12-31' AS date_to,
           'CALENDAR' AS leave_basis, 15 AS min_days_exclusive,
           'ALL'      AS leave_scope   -- 'ALL' = every leave code (Excel "On Leave (Days)")
                                       -- 'ENTITLED' = annual+medical+casual+special only (Excel "Total Leave")
    FROM dual
),
/* (a) One row per calendar day in the requested range. */
calendar AS (
    SELECT p.date_from + LEVEL - 1 AS cal_date
    FROM   params p
    CONNECT BY LEVEL <= p.date_to - p.date_from + 1
),
/* (b) Weekend days (PYWKNMAS: effective-dated weekend weekday names). */
weekend_days AS (
    SELECT DISTINCT c.cal_date
    FROM   calendar c CROSS JOIN params p
    JOIN   PYWKNMAS w
      ON   w.PYCOMCDE = p.company_code
     AND   NVL(w.STATUS, 'A') = 'A'
     AND   c.cal_date BETWEEN TRUNC(w.EFFDTFROM)
                          AND TRUNC(NVL(w.EFFDTTO, DATE '9999-12-31'))
     AND   TO_CHAR(c.cal_date, 'FMDAY', 'NLS_DATE_LANGUAGE=ENGLISH') = UPPER(TRIM(w.PYWEEKEND))
),
/* (c) Public/company holidays. */
holiday_days AS (
    SELECT DISTINCT TRUNC(h.PYHOLDTE) AS cal_date
    FROM   PYHOLTAB h CROSS JOIN params p
    WHERE  h.PYCOMCDE  = p.company_code
    AND    h.PYHOLDTE >= p.date_from
    AND    h.PYHOLDTE <  p.date_to + 1
),
/* (d) Shift for each day: company-wide schedule SC001. Most recently
       maintained row wins if two valid rows ever overlap. */
schedule_ranked AS (
    SELECT c.cal_date,
           s.PYSTRTIM, s.PYENDTIM, s.PYLATTIM,
           ROW_NUMBER() OVER (PARTITION BY c.cal_date
                              ORDER BY s.TIMSTAMP DESC, s.PYSTRDTE DESC) AS rn
    FROM   calendar c CROSS JOIN params p
    JOIN   PYATTSDL s
      ON   s.PYCOMCDE = p.company_code
     AND   s.PYSDLCDE = 'SC001'
     AND   s.PYVLDFLG = 'Y'
     AND   c.cal_date BETWEEN TRUNC(s.PYSTRDTE) AND TRUNC(s.PYENDDTE)
),
schedule AS (
    SELECT cal_date,
           cal_date + (TO_NUMBER(SUBSTR(PYSTRTIM, 1, 2)) * 60 + TO_NUMBER(SUBSTR(PYSTRTIM, 3, 2))) / 1440 AS shift_start,
           cal_date + (TO_NUMBER(SUBSTR(PYENDTIM, 1, 2)) * 60 + TO_NUMBER(SUBSTR(PYENDTIM, 3, 2))) / 1440 AS shift_end,
           cal_date + (TO_NUMBER(SUBSTR(PYLATTIM, 1, 2)) * 60 + TO_NUMBER(SUBSTR(PYLATTIM, 3, 2))) / 1440 AS late_after
    FROM   schedule_ranked
    WHERE  rn = 1
),
/* (e) Employment window per employee (exit statuses ST004/ST005/ST010). */
employees AS (
    SELECT e.PYEMPCDE                                   AS emp_code,
           TRUNC(e.PYJOINDT)                            AS join_date,
           CASE WHEN e.PYSTATUS IN ('ST004', 'ST005', 'ST010')
                THEN NVL(TRUNC(e.PYSTDATE), TRUNC(e.PYJOINDT) - 1)
                ELSE DATE '9999-12-31'
           END                                          AS exit_date
    FROM   PYEMPMAS e CROSS JOIN params p
    WHERE  e.PYCOMCDE = p.company_code
),
/* (f) Employee x day grid, limited to each person's employment window. */
emp_days AS (
    SELECT e.emp_code, c.cal_date
    FROM   employees e
    JOIN   calendar  c ON c.cal_date BETWEEN e.join_date AND e.exit_date
),
/* (g) Raw punches -> first/last punch per employee per day, all terminals. */
punches AS (
    SELECT SUBSTR(a.EMPLCODE, 1, 6) AS emp_code,
           TRUNC(a.LOGDTIME)        AS cal_date,
           MIN(a.LOGDTIME)          AS first_punch,
           MAX(a.LOGDTIME)          AS last_punch,
           COUNT(*)                 AS punch_count
    FROM   PYACSLOG a CROSS JOIN params p
    WHERE  a.COMPCODE  = p.company_code
    AND    a.LOGDTIME >= p.date_from
    AND    a.LOGDTIME <  p.date_to + 1
    GROUP  BY SUBSTR(a.EMPLCODE, 1, 6), TRUNC(a.LOGDTIME)
),
/* (h) Exception applications, any APPLY_STATUS (see rule 4 above). */
exception_days AS (
    SELECT DISTINCT x.EMPLOYEE_CODE AS emp_code, c.cal_date
    FROM   ABSENT_APPROVAL_APPLICATION x CROSS JOIN params p
    JOIN   calendar c ON c.cal_date BETWEEN TRUNC(x.ABSENT_FROM) AND TRUNC(x.ABSENT_TO)
    WHERE  x.COMPANY_CODE = p.company_code
),
/* (i) Movement register entries, dated by out-time. */
movement_days AS (
    SELECT DISTINCT m.PYEMPCDE AS emp_code, TRUNC(m.PYOUTTIM) AS cal_date
    FROM   PYMOVDTL m CROSS JOIN params p
    WHERE  m.PYCOMCDE  = p.company_code
    AND    m.PYOUTTIM >= p.date_from
    AND    m.PYOUTTIM <  p.date_to + 1
),
/* (j) Leave coverage per day, counted per category (a day can count twice
       when two leave rows overlap - it happened 12 times in 2023-2024). */
leave_days AS (
    SELECT l.PYEMPCDE AS emp_code,
           c.cal_date,
           SUM(CASE WHEN l.PYLEVCDE = 'LV001' THEN 1 ELSE 0 END) AS annual_cnt,
           SUM(CASE WHEN l.PYLEVCDE = 'LV003' THEN 1 ELSE 0 END) AS medical_cnt,
           SUM(CASE WHEN l.PYLEVCDE = 'LV013' THEN 1 ELSE 0 END) AS casual_cnt,
           SUM(CASE WHEN l.PYLEVCDE = 'LV002' THEN 1 ELSE 0 END) AS special_cnt
    FROM   PYLEVAPR l CROSS JOIN params p
    JOIN   calendar c ON c.cal_date BETWEEN TRUNC(l.PYSTRDTE) AND TRUNC(l.PYCLSDTE)
    WHERE  l.PYCOMCDE = p.company_code
    GROUP  BY l.PYEMPCDE, c.cal_date
),
/* (k) Assemble every input fact for each employee-day (flags as 0/1). */
day_raw AS (
    SELECT ed.emp_code,
           ed.cal_date,
           CASE WHEN wk.cal_date IS NOT NULL THEN 1 ELSE 0 END                         AS is_weekend,
           CASE WHEN hd.cal_date IS NOT NULL THEN 1 ELSE 0 END                         AS is_holiday,
           CASE WHEN wk.cal_date IS NULL AND hd.cal_date IS NULL THEN 1 ELSE 0 END     AS is_working_day,
           sc.shift_start,
           sc.shift_end,
           sc.late_after,
           ROUND((sc.shift_end - sc.shift_start) * 86400) / 3600                       AS scheduled_hours,
           pu.first_punch,
           pu.last_punch,
           NVL(pu.punch_count, 0)                                                      AS punch_count,
           CASE WHEN pu.first_punch IS NOT NULL THEN 1 ELSE 0 END                      AS has_punch,
           CASE WHEN xd.cal_date   IS NOT NULL THEN 1 ELSE 0 END                       AS has_exception,
           CASE WHEN md.cal_date   IS NOT NULL THEN 1 ELSE 0 END                       AS has_movement,
           CASE WHEN ld.cal_date   IS NOT NULL THEN 1 ELSE 0 END                       AS is_on_leave,
           NVL(ld.annual_cnt, 0)                                                       AS annual_cnt,
           NVL(ld.medical_cnt, 0)                                                      AS medical_cnt,
           NVL(ld.casual_cnt, 0)                                                       AS casual_cnt,
           NVL(ld.special_cnt, 0)                                                      AS special_cnt
    FROM   emp_days ed CROSS JOIN params p
    LEFT JOIN weekend_days   wk ON wk.cal_date = ed.cal_date
    LEFT JOIN holiday_days   hd ON hd.cal_date = ed.cal_date
    LEFT JOIN schedule       sc ON sc.cal_date = ed.cal_date
    LEFT JOIN punches        pu ON pu.emp_code  = ed.emp_code AND pu.cal_date  = ed.cal_date
    LEFT JOIN exception_days xd ON xd.emp_code = ed.emp_code AND xd.cal_date = ed.cal_date
    LEFT JOIN movement_days  md ON md.emp_code = ed.emp_code AND md.cal_date = ed.cal_date
    LEFT JOIN leave_days     ld ON ld.emp_code = ed.emp_code AND ld.cal_date = ed.cal_date
),
/* (l) Apply the business rules. Columns are aliased to the same names the
       procedure-based file uses (EMPLOYEE_CODE, ATTENDANCE_DATE, IS_LATE,
       ...) so the downstream query logic below is otherwise unchanged. */
day_facts AS (
    SELECT f.emp_code                                                        AS EMPLOYEE_CODE,
           f.cal_date                                                        AS ATTENDANCE_DATE,
           f.is_weekend                                                      AS IS_WEEKEND,
           f.is_holiday                                                      AS IS_HOLIDAY,
           f.is_working_day                                                  AS IS_WORKING_DAY,
           f.shift_start                                                     AS SHIFT_START,
           f.shift_end                                                       AS SHIFT_END,
           f.late_after                                                      AS LATE_AFTER,
           f.scheduled_hours                                                 AS SCHEDULED_HOURS,
           f.first_punch                                                     AS FIRST_PUNCH,
           f.last_punch                                                      AS LAST_PUNCH,
           f.punch_count                                                     AS PUNCH_COUNT,
           f.has_exception                                                   AS HAS_EXCEPTION,
           f.has_movement                                                    AS HAS_MOVEMENT,
           f.is_on_leave                                                     AS IS_ON_LEAVE,
           f.annual_cnt                                                      AS ANNUAL_LEAVE_CNT,
           f.medical_cnt                                                     AS MEDICAL_LEAVE_CNT,
           f.casual_cnt                                                      AS CASUAL_LEAVE_CNT,
           f.special_cnt                                                     AS SPECIAL_LEAVE_CNT,
           -- Rule 6: present
           CASE WHEN f.is_working_day = 1 AND (f.has_punch = 1 OR f.has_exception = 1)
                THEN 1 ELSE 0 END                                            AS IS_PRESENT,
           -- Rule 7: absent
           CASE WHEN f.is_working_day = 1 AND f.has_punch = 0
                 AND f.has_exception = 0 AND f.is_on_leave = 0
                THEN 1 ELSE 0 END                                            AS IS_ABSENT,
           -- Rule 8: late
           CASE WHEN f.is_working_day = 1 AND f.has_punch = 1
                 AND f.has_exception = 0 AND f.has_movement = 0
                 AND f.first_punch > f.late_after
                THEN 1 ELSE 0 END                                            AS IS_LATE,
           CASE WHEN f.is_working_day = 1 AND f.has_punch = 1
                 AND f.has_exception = 0 AND f.has_movement = 0
                 AND f.first_punch > f.late_after
                THEN ROUND((f.first_punch - f.shift_start) * 86400) / 3600
                ELSE 0 END                                                   AS LATE_HOURS,
           -- Rule 9: worked hours
           CASE WHEN f.is_working_day = 0 THEN 0
                WHEN f.has_exception = 1 OR (f.has_movement = 1 AND f.has_punch = 1)
                THEN ROUND((GREATEST(NVL(f.last_punch,  f.shift_end),   f.shift_end)
                          - LEAST   (NVL(f.first_punch, f.shift_start), f.shift_start)) * 86400) / 3600
                WHEN f.has_punch = 1
                THEN ROUND((f.last_punch - f.first_punch) * 86400) / 3600
                ELSE 0 END                                                   AS WORKED_HOURS,
           -- "Avg Hours Missed/Day" baseline: full shift on every day punched/excused,
           -- including weekends/holidays (source quirk, reproduced faithfully).
           CASE WHEN f.has_punch = 1 OR f.has_exception = 1
                THEN NVL(f.scheduled_hours, 0) ELSE 0 END                    AS EXPECTED_HOURS,
           -- Rule 10: stayed after 19:00 (= overtime day), any day of the week
           CASE WHEN f.has_punch = 1 AND f.last_punch > f.cal_date + 19/24
                THEN 1 ELSE 0 END                                            AS STAYED_AFTER_7PM,
           CASE WHEN f.has_punch = 1 AND f.last_punch > f.cal_date + 21/24
                THEN 1 ELSE 0 END                                            AS STAYED_AFTER_9PM,
           CASE WHEN f.has_punch = 1 AND f.last_punch > f.cal_date + 19/24
                THEN ROUND((f.last_punch - f.shift_end) * 86400) / 3600
                ELSE 0 END                                                   AS OVERTIME_HOURS
    FROM   day_raw f
),
leave_per_employee AS (
    SELECT d.EMPLOYEE_CODE,
           SUM(CASE WHEN p.leave_basis = 'CALENDAR' OR d.IS_WORKING_DAY = 1
                    THEN CASE WHEN p.leave_scope = 'ENTITLED'
                              THEN d.ANNUAL_LEAVE_CNT + d.MEDICAL_LEAVE_CNT + d.CASUAL_LEAVE_CNT + d.SPECIAL_LEAVE_CNT
                              ELSE d.IS_ON_LEAVE END
                    ELSE 0 END)                                                        AS leave_days
    FROM   day_facts d CROSS JOIN params p
    GROUP  BY d.EMPLOYEE_CODE
)
SELECT COUNT(*) AS employees_over_threshold
FROM   leave_per_employee l CROSS JOIN params p
WHERE  l.leave_days > p.min_days_exclusive;
```
87 employees (calendar-day basis; 75 on a working-day basis).
- **Total Rows Returned:**  rows
- **Total Columns Returned:**  columns 
- **Sample Data Row:** ` `
Generated Query: 
```sql
SELECT
  e."PYEMPCDE" AS "EMPLOYEE_CODE",
  e."PYEMPNAM" AS "EMPLOYEE_NAME",
  SUM( ( "a"."PYENDDTE" - "a"."PYFRMDTE" ) + 1 ) AS "TOTAL_LEAVE_DAYS_2024"
FROM orbhrm."PYLEVAPR" "a"
JOIN orbhrm."PYEMPMAS" e
  ON e."PYCOMCDE" = "a"."PYCOMCDE"
  AND e."PYEMPCDE" = "a"."PYEMPCDE"
WHERE
  "a"."PYFRMDTE" >= DATE '2024-01-01'
  AND "a"."PYENDDTE" <= DATE '2024-12-31'
GROUP BY
  e."PYEMPCDE",
  e."PYEMPNAM"
HAVING
  SUM( ( "a"."PYENDDTE" - "a"."PYFRMDTE" ) + 1 ) > 15;
```
- **Total Rows Returned:**  rows
- **Total Columns Returned:**  columns 
- **Sample Data Row:** ` `
CLI: 
```shell 
INFO:     127.0.0.1:63937 - "GET /api/v1/insights/?limit=10&offset=0 HTTP/1.1" 200 OK
2026-10-12 10:04:54 INFO     [app.modules.nl_query.intent.classifier] Intent decision | route=sql_query relation=new_topic source=verifier escalations=lightweight_timeout notes=- light=granite4.1:3b:timeout:12365ms verifier=openai/gpt-oss-20b:valid:17461ms prompt=intent-v4
2026-10-12 10:04:56 INFO     [app.modules.nl_query.context_builder] Table selection: 24 tables via fusion (document=30, heading=30, lexical=12) for: How many employees took more than 15 days of leave in 2024?
2026-10-12 10:04:57 INFO     [app.modules.nl_query.schema_graph] AGE path query for PYLEVDTL <-> ABSENT_APPROVAL_APPLICATION hit the 20-row limit — re-resolving by hop bound so the shortest path cannot be truncated away.
2026-10-12 10:04:57 INFO     [app.modules.nl_query.schema_graph] AGE path query for PYLEVDTL <-> PYCODMAS hit the 20-row limit — re-resolving by hop bound so the shortest path cannot be truncated away.
2026-10-12 10:04:57 INFO     [app.modules.nl_query.schema_graph] AGE path query for ABSENT_APPROVAL_APPLICATION <-> PYCODMAS hit the 20-row limit — re-resolving by hop bound so the shortest path cannot be truncated away.
2026-10-12 10:04:57 INFO     [app.modules.nl_query.schema_graph] AGE join paths deduplicated: 79 edge(s) -> 12 unique for tables ['PYLEVMST', 'PYLATDTL', 'PYLEVBAL', 'PYLEVDTL', 'PYLEVAPR', 'PYATNYER', 'PYLEVPRO', 'ABSENT_APPROVAL_APPLICATION', 'PYEMPMAS', 'PYLEVDEF', 'PYLFAMPR', 'PYCODMAS'].
2026-10-12 10:05:03 INFO     [app.modules.nl_query.knowledge_base.known_mistakes] Surfaced 3 known mistake(s) and 3 confirmed finding(s) for tables ['PYLEVMST', 'PYLATDTL', 'PYLEVBAL', 'PYLEVDTL', 'PYLEVAPR', 'PYATNYER', 'PYLEVPRO', 'ABSENT_APPROVAL_APPLICATION', 'PYEMPMAS', 'PYCODMAS', 'PYLEVDEF', 'PYLFAMPR'].
2026-10-12 10:05:03 INFO     [app.modules.nl_query.agent.nodes.sql_generator] Generating SQL via openai/gpt-oss-120b (retry=0, temperature=0.0, client=ChatOpenAI): How many employees took more than 15 days of leave in 2024?
2026-10-12 10:05:16 INFO     [app.modules.nl_query.agent.nodes.sql_generator] SQL generated — 463 chars in 352 chunks (prompt 79344 chars, finish='stop').
2026-10-12 10:05:16 INFO     [app.modules.nl_query.agent.nodes.syntax_validator] Syntax validation passed.
2026-10-12 10:07:05 INFO     [app.modules.nl_query.agent.nodes.semantic_critic] Semantic critic: pass.
2026-10-12 10:07:05 WARNING  [app.modules.nl_query.executor] Oracle SQL to execute:
SELECT "e"."PYEMPCDE" AS "EMPLOYEE_CODE", "e"."PYEMPNAM" AS "EMPLOYEE_NAME", SUM(("a"."PYENDDTE" - "a"."PYFRMDTE") + 1) AS "TOTAL_LEAVE_DAYS_2024" FROM "ORBHRM"."PYLEVAPR" "a" JOIN "ORBHRM"."PYEMPMAS" "e" ON "e"."PYCOMCDE" = "a"."PYCOMCDE" AND "e"."PYEMPCDE" = "a"."PYEMPCDE" WHERE "a"."PYFRMDTE" >= TO_DATE('2024-01-01', 'YYYY-MM-DD') AND "a"."PYENDDTE" <= TO_DATE('2024-12-31', 'YYYY-MM-DD') GROUP BY "e"."PYEMPCDE", "e"."PYEMPNAM" HAVING SUM(("a"."PYENDDTE" - "a"."PYFRMDTE") + 1) > 15
2026-10-12 10:07:06 INFO     [app.modules.nl_query.executor] Oracle query done in 1842ms — 83 rows.
```
#### **52. "Who took the most leave in 2023, and who took the least?"** - FAIL
```sql
WITH params AS (
    SELECT '200' AS company_code, DATE '2023-01-01' AS date_from, DATE '2023-12-31' AS date_to,
           'WORKING' AS leave_basis,
           'ALL'     AS leave_scope    -- 'ALL' incl. maternity/unpaid, or 'ENTITLED' (Excel "Total Leave")
    FROM dual
),
/* (a) One row per calendar day in the requested range. */
calendar AS (
    SELECT p.date_from + LEVEL - 1 AS cal_date
    FROM   params p
    CONNECT BY LEVEL <= p.date_to - p.date_from + 1
),
/* (b) Weekend days (PYWKNMAS: effective-dated weekend weekday names). */
weekend_days AS (
    SELECT DISTINCT c.cal_date
    FROM   calendar c CROSS JOIN params p
    JOIN   PYWKNMAS w
      ON   w.PYCOMCDE = p.company_code
     AND   NVL(w.STATUS, 'A') = 'A'
     AND   c.cal_date BETWEEN TRUNC(w.EFFDTFROM)
                          AND TRUNC(NVL(w.EFFDTTO, DATE '9999-12-31'))
     AND   TO_CHAR(c.cal_date, 'FMDAY', 'NLS_DATE_LANGUAGE=ENGLISH') = UPPER(TRIM(w.PYWEEKEND))
),
/* (c) Public/company holidays. */
holiday_days AS (
    SELECT DISTINCT TRUNC(h.PYHOLDTE) AS cal_date
    FROM   PYHOLTAB h CROSS JOIN params p
    WHERE  h.PYCOMCDE  = p.company_code
    AND    h.PYHOLDTE >= p.date_from
    AND    h.PYHOLDTE <  p.date_to + 1
),
/* (d) Shift for each day: company-wide schedule SC001. Most recently
       maintained row wins if two valid rows ever overlap. */
schedule_ranked AS (
    SELECT c.cal_date,
           s.PYSTRTIM, s.PYENDTIM, s.PYLATTIM,
           ROW_NUMBER() OVER (PARTITION BY c.cal_date
                              ORDER BY s.TIMSTAMP DESC, s.PYSTRDTE DESC) AS rn
    FROM   calendar c CROSS JOIN params p
    JOIN   PYATTSDL s
      ON   s.PYCOMCDE = p.company_code
     AND   s.PYSDLCDE = 'SC001'
     AND   s.PYVLDFLG = 'Y'
     AND   c.cal_date BETWEEN TRUNC(s.PYSTRDTE) AND TRUNC(s.PYENDDTE)
),
schedule AS (
    SELECT cal_date,
           cal_date + (TO_NUMBER(SUBSTR(PYSTRTIM, 1, 2)) * 60 + TO_NUMBER(SUBSTR(PYSTRTIM, 3, 2))) / 1440 AS shift_start,
           cal_date + (TO_NUMBER(SUBSTR(PYENDTIM, 1, 2)) * 60 + TO_NUMBER(SUBSTR(PYENDTIM, 3, 2))) / 1440 AS shift_end,
           cal_date + (TO_NUMBER(SUBSTR(PYLATTIM, 1, 2)) * 60 + TO_NUMBER(SUBSTR(PYLATTIM, 3, 2))) / 1440 AS late_after
    FROM   schedule_ranked
    WHERE  rn = 1
),
/* (e) Employment window per employee (exit statuses ST004/ST005/ST010). */
employees AS (
    SELECT e.PYEMPCDE                                   AS emp_code,
           TRUNC(e.PYJOINDT)                            AS join_date,
           CASE WHEN e.PYSTATUS IN ('ST004', 'ST005', 'ST010')
                THEN NVL(TRUNC(e.PYSTDATE), TRUNC(e.PYJOINDT) - 1)
                ELSE DATE '9999-12-31'
           END                                          AS exit_date
    FROM   PYEMPMAS e CROSS JOIN params p
    WHERE  e.PYCOMCDE = p.company_code
),
/* (f) Employee x day grid, limited to each person's employment window. */
emp_days AS (
    SELECT e.emp_code, c.cal_date
    FROM   employees e
    JOIN   calendar  c ON c.cal_date BETWEEN e.join_date AND e.exit_date
),
/* (g) Raw punches -> first/last punch per employee per day, all terminals. */
punches AS (
    SELECT SUBSTR(a.EMPLCODE, 1, 6) AS emp_code,
           TRUNC(a.LOGDTIME)        AS cal_date,
           MIN(a.LOGDTIME)          AS first_punch,
           MAX(a.LOGDTIME)          AS last_punch,
           COUNT(*)                 AS punch_count
    FROM   PYACSLOG a CROSS JOIN params p
    WHERE  a.COMPCODE  = p.company_code
    AND    a.LOGDTIME >= p.date_from
    AND    a.LOGDTIME <  p.date_to + 1
    GROUP  BY SUBSTR(a.EMPLCODE, 1, 6), TRUNC(a.LOGDTIME)
),
/* (h) Exception applications, any APPLY_STATUS (see rule 4 above). */
exception_days AS (
    SELECT DISTINCT x.EMPLOYEE_CODE AS emp_code, c.cal_date
    FROM   ABSENT_APPROVAL_APPLICATION x CROSS JOIN params p
    JOIN   calendar c ON c.cal_date BETWEEN TRUNC(x.ABSENT_FROM) AND TRUNC(x.ABSENT_TO)
    WHERE  x.COMPANY_CODE = p.company_code
),
/* (i) Movement register entries, dated by out-time. */
movement_days AS (
    SELECT DISTINCT m.PYEMPCDE AS emp_code, TRUNC(m.PYOUTTIM) AS cal_date
    FROM   PYMOVDTL m CROSS JOIN params p
    WHERE  m.PYCOMCDE  = p.company_code
    AND    m.PYOUTTIM >= p.date_from
    AND    m.PYOUTTIM <  p.date_to + 1
),
/* (j) Leave coverage per day, counted per category (a day can count twice
       when two leave rows overlap - it happened 12 times in 2023-2024). */
leave_days AS (
    SELECT l.PYEMPCDE AS emp_code,
           c.cal_date,
           SUM(CASE WHEN l.PYLEVCDE = 'LV001' THEN 1 ELSE 0 END) AS annual_cnt,
           SUM(CASE WHEN l.PYLEVCDE = 'LV003' THEN 1 ELSE 0 END) AS medical_cnt,
           SUM(CASE WHEN l.PYLEVCDE = 'LV013' THEN 1 ELSE 0 END) AS casual_cnt,
           SUM(CASE WHEN l.PYLEVCDE = 'LV002' THEN 1 ELSE 0 END) AS special_cnt
    FROM   PYLEVAPR l CROSS JOIN params p
    JOIN   calendar c ON c.cal_date BETWEEN TRUNC(l.PYSTRDTE) AND TRUNC(l.PYCLSDTE)
    WHERE  l.PYCOMCDE = p.company_code
    GROUP  BY l.PYEMPCDE, c.cal_date
),
/* (k) Assemble every input fact for each employee-day (flags as 0/1). */
day_raw AS (
    SELECT ed.emp_code,
           ed.cal_date,
           CASE WHEN wk.cal_date IS NOT NULL THEN 1 ELSE 0 END                         AS is_weekend,
           CASE WHEN hd.cal_date IS NOT NULL THEN 1 ELSE 0 END                         AS is_holiday,
           CASE WHEN wk.cal_date IS NULL AND hd.cal_date IS NULL THEN 1 ELSE 0 END     AS is_working_day,
           sc.shift_start,
           sc.shift_end,
           sc.late_after,
           ROUND((sc.shift_end - sc.shift_start) * 86400) / 3600                       AS scheduled_hours,
           pu.first_punch,
           pu.last_punch,
           NVL(pu.punch_count, 0)                                                      AS punch_count,
           CASE WHEN pu.first_punch IS NOT NULL THEN 1 ELSE 0 END                      AS has_punch,
           CASE WHEN xd.cal_date   IS NOT NULL THEN 1 ELSE 0 END                       AS has_exception,
           CASE WHEN md.cal_date   IS NOT NULL THEN 1 ELSE 0 END                       AS has_movement,
           CASE WHEN ld.cal_date   IS NOT NULL THEN 1 ELSE 0 END                       AS is_on_leave,
           NVL(ld.annual_cnt, 0)                                                       AS annual_cnt,
           NVL(ld.medical_cnt, 0)                                                      AS medical_cnt,
           NVL(ld.casual_cnt, 0)                                                       AS casual_cnt,
           NVL(ld.special_cnt, 0)                                                      AS special_cnt
    FROM   emp_days ed CROSS JOIN params p
    LEFT JOIN weekend_days   wk ON wk.cal_date = ed.cal_date
    LEFT JOIN holiday_days   hd ON hd.cal_date = ed.cal_date
    LEFT JOIN schedule       sc ON sc.cal_date = ed.cal_date
    LEFT JOIN punches        pu ON pu.emp_code  = ed.emp_code AND pu.cal_date  = ed.cal_date
    LEFT JOIN exception_days xd ON xd.emp_code = ed.emp_code AND xd.cal_date = ed.cal_date
    LEFT JOIN movement_days  md ON md.emp_code = ed.emp_code AND md.cal_date = ed.cal_date
    LEFT JOIN leave_days     ld ON ld.emp_code = ed.emp_code AND ld.cal_date = ed.cal_date
),
/* (l) Apply the business rules. Columns are aliased to the same names the
       procedure-based file uses (EMPLOYEE_CODE, ATTENDANCE_DATE, IS_LATE,
       ...) so the downstream query logic below is otherwise unchanged. */
day_facts AS (
    SELECT f.emp_code                                                        AS EMPLOYEE_CODE,
           f.cal_date                                                        AS ATTENDANCE_DATE,
           f.is_weekend                                                      AS IS_WEEKEND,
           f.is_holiday                                                      AS IS_HOLIDAY,
           f.is_working_day                                                  AS IS_WORKING_DAY,
           f.shift_start                                                     AS SHIFT_START,
           f.shift_end                                                       AS SHIFT_END,
           f.late_after                                                      AS LATE_AFTER,
           f.scheduled_hours                                                 AS SCHEDULED_HOURS,
           f.first_punch                                                     AS FIRST_PUNCH,
           f.last_punch                                                      AS LAST_PUNCH,
           f.punch_count                                                     AS PUNCH_COUNT,
           f.has_exception                                                   AS HAS_EXCEPTION,
           f.has_movement                                                    AS HAS_MOVEMENT,
           f.is_on_leave                                                     AS IS_ON_LEAVE,
           f.annual_cnt                                                      AS ANNUAL_LEAVE_CNT,
           f.medical_cnt                                                     AS MEDICAL_LEAVE_CNT,
           f.casual_cnt                                                      AS CASUAL_LEAVE_CNT,
           f.special_cnt                                                     AS SPECIAL_LEAVE_CNT,
           -- Rule 6: present
           CASE WHEN f.is_working_day = 1 AND (f.has_punch = 1 OR f.has_exception = 1)
                THEN 1 ELSE 0 END                                            AS IS_PRESENT,
           -- Rule 7: absent
           CASE WHEN f.is_working_day = 1 AND f.has_punch = 0
                 AND f.has_exception = 0 AND f.is_on_leave = 0
                THEN 1 ELSE 0 END                                            AS IS_ABSENT,
           -- Rule 8: late
           CASE WHEN f.is_working_day = 1 AND f.has_punch = 1
                 AND f.has_exception = 0 AND f.has_movement = 0
                 AND f.first_punch > f.late_after
                THEN 1 ELSE 0 END                                            AS IS_LATE,
           CASE WHEN f.is_working_day = 1 AND f.has_punch = 1
                 AND f.has_exception = 0 AND f.has_movement = 0
                 AND f.first_punch > f.late_after
                THEN ROUND((f.first_punch - f.shift_start) * 86400) / 3600
                ELSE 0 END                                                   AS LATE_HOURS,
           -- Rule 9: worked hours
           CASE WHEN f.is_working_day = 0 THEN 0
                WHEN f.has_exception = 1 OR (f.has_movement = 1 AND f.has_punch = 1)
                THEN ROUND((GREATEST(NVL(f.last_punch,  f.shift_end),   f.shift_end)
                          - LEAST   (NVL(f.first_punch, f.shift_start), f.shift_start)) * 86400) / 3600
                WHEN f.has_punch = 1
                THEN ROUND((f.last_punch - f.first_punch) * 86400) / 3600
                ELSE 0 END                                                   AS WORKED_HOURS,
           -- "Avg Hours Missed/Day" baseline: full shift on every day punched/excused,
           -- including weekends/holidays (source quirk, reproduced faithfully).
           CASE WHEN f.has_punch = 1 OR f.has_exception = 1
                THEN NVL(f.scheduled_hours, 0) ELSE 0 END                    AS EXPECTED_HOURS,
           -- Rule 10: stayed after 19:00 (= overtime day), any day of the week
           CASE WHEN f.has_punch = 1 AND f.last_punch > f.cal_date + 19/24
                THEN 1 ELSE 0 END                                            AS STAYED_AFTER_7PM,
           CASE WHEN f.has_punch = 1 AND f.last_punch > f.cal_date + 21/24
                THEN 1 ELSE 0 END                                            AS STAYED_AFTER_9PM,
           CASE WHEN f.has_punch = 1 AND f.last_punch > f.cal_date + 19/24
                THEN ROUND((f.last_punch - f.shift_end) * 86400) / 3600
                ELSE 0 END                                                   AS OVERTIME_HOURS
    FROM   day_raw f
),
leave_per_employee AS (
    SELECT d.EMPLOYEE_CODE,
           COUNT(*)                                                                   AS days_on_roll,
           SUM(CASE WHEN p.leave_basis = 'CALENDAR' OR d.IS_WORKING_DAY = 1
                    THEN CASE WHEN p.leave_scope = 'ENTITLED'
                              THEN d.ANNUAL_LEAVE_CNT + d.MEDICAL_LEAVE_CNT + d.CASUAL_LEAVE_CNT + d.SPECIAL_LEAVE_CNT
                              ELSE d.IS_ON_LEAVE END
                    ELSE 0 END)                                                       AS leave_days
    FROM   day_facts d CROSS JOIN params p
    GROUP  BY d.EMPLOYEE_CODE
),
full_period AS (
    -- day_facts only has rows inside the employment window, so a full-period
    -- employee has exactly (date_to - date_from + 1) rows
    SELECT l.*
    FROM   leave_per_employee l CROSS JOIN params p
    WHERE  l.days_on_roll = p.date_to - p.date_from + 1
),
ranked AS (
    SELECT f.*,
           RANK() OVER (ORDER BY f.leave_days DESC) AS rank_most,
           RANK() OVER (ORDER BY f.leave_days ASC)  AS rank_least
    FROM   full_period f
)
SELECT CASE WHEN r.rank_most = 1 THEN 'MOST' ELSE 'LEAST' END AS which_end,
       r.EMPLOYEE_CODE AS employee_code,
       e.PYEMPNAM      AS employee_name,
       r.leave_days
FROM   ranked r
CROSS  JOIN params p
JOIN   PYEMPMAS e ON e.PYCOMCDE = p.company_code AND e.PYEMPCDE = r.EMPLOYEE_CODE
WHERE  r.rank_most = 1 OR r.rank_least = 1
ORDER  BY which_end DESC, r.EMPLOYEE_CODE;
```
Most: Kaniz Fatema Mukti, 65 days (mostly maternity + unpaid leave — 44 days if restricted to the four entitled leave categories). Least: a 5-way tie at 0 days, including two employees who never use the biometric terminal.
- **Total Rows Returned:**  rows
- **Total Columns Returned:**  columns 
- **Sample Data Row:** ` `

Generated Query: 
```sql
WITH "totals" AS (
  SELECT
    e."PYEMPCDE" AS "employee_code",
    e."PYEMPNAM" AS "employee_name",
    SUM(("a"."PYENDDTE" - "a"."PYFRMDTE") + 1) AS "total_leave_days_2023"
  FROM orbhrm."PYLEVAPR" "a"
  JOIN orbhrm."PYEMPMAS" e
    ON e."PYCOMCDE" = "a"."PYCOMCDE"
   AND e."PYEMPCDE" = "a"."PYEMPCDE"
  WHERE "a"."PYFRMDTE" >= TO_DATE('2023-01-01','YYYY-MM-DD')
    AND "a"."PYENDDTE" <= TO_DATE('2023-12-31','YYYY-MM-DD')
  GROUP BY e."PYEMPCDE", e."PYEMPNAM"
)
SELECT
  "employee_code",
  "employee_name",
  "total_leave_days_2023",
  CASE
    WHEN "total_leave_days_2023" = (SELECT MAX("total_leave_days_2023") FROM "totals") THEN 'Most'
    WHEN "total_leave_days_2023" = (SELECT MIN("total_leave_days_2023") FROM "totals") THEN 'Least'
  END AS "rank_type"
FROM "totals"
WHERE "total_leave_days_2023" = (SELECT MAX("total_leave_days_2023") FROM "totals")
   OR "total_leave_days_2023" = (SELECT MIN("total_leave_days_2023") FROM "totals");
```
- **Total Rows Returned:**  rows
- **Total Columns Returned:**  columns 
- **Sample Data Row:** ` `
CLI: 
```shell 
INFO:     127.0.0.1:49671 - "GET /api/v1/notifications/unread-count HTTP/1.1" 200 OK
2026-10-12 10:13:38 INFO     [app.modules.nl_query.intent.classifier] Intent decision | route=sql_query relation=topic_switch source=verifier escalations=lightweight_timeout notes=- light=granite4.1:3b:timeout:12382ms verifier=openai/gpt-oss-20b:valid:9830ms prompt=intent-v4
INFO:     127.0.0.1:65243 - "GET /api/v1/nl-query/ea1c2e5e-cfd2-4395-a7f3-da73d2150dbd/suggestions?schema_name=orbhrm&limit=4 HTTP/1.1" 200 OK
INFO:     127.0.0.1:61516 - "GET /api/v1/insights/?limit=10&offset=0 HTTP/1.1" 200 OK
2026-10-12 10:13:49 INFO     [app.modules.nl_query.context_builder] Table selection: 24 tables via fusion (document=30, heading=30, lexical=12) for: Who took the most leave in 2023, and who took the least?
2026-10-12 10:13:50 INFO     [app.modules.nl_query.schema_graph] AGE path query for PYLEVDTL <-> ABSENT_APPROVAL_APPLICATION hit the 20-row limit — re-resolving by hop bound so the shortest path cannot be truncated away.
2026-10-12 10:13:50 INFO     [app.modules.nl_query.schema_graph] AGE path query for PYLEVDTL <-> PYCODMAS hit the 20-row limit — re-resolving by hop bound so the shortest path cannot be truncated away.
2026-10-12 10:13:50 INFO     [app.modules.nl_query.schema_graph] AGE path query for ABSENT_APPROVAL_APPLICATION <-> PYCODMAS hit the 20-row limit — re-resolving by hop bound so the shortest path cannot be truncated away.
2026-10-12 10:13:50 INFO     [app.modules.nl_query.schema_graph] AGE join paths deduplicated: 79 edge(s) -> 12 unique for tables ['PYLEVBAL', 'PYLEVMST', 'PYLEVPRO', 'PYLEVDEF', 'PYLEVAPR', 'PYLEVDTL', 'ABSENT_APPROVAL_APPLICATION', 'PYLFAMPR', 'PYEMPMAS', 'PYCODMAS', 'PYATNYER', 'PYLATDTL'].
2026-10-12 10:13:56 INFO     [app.modules.nl_query.knowledge_base.known_mistakes] Surfaced 3 known mistake(s) and 3 confirmed finding(s) for tables ['PYLEVBAL', 'PYLEVMST', 'PYLEVPRO', 'PYLEVAPR', 'PYLEVDTL', 'ABSENT_APPROVAL_APPLICATION', 'PYEMPMAS', 'PYCODMAS', 'PYATNYER', 'PYLATDTL', 'PYLEVDEF', 'PYLFAMPR'].
2026-10-12 10:13:57 INFO     [app.modules.nl_query.agent.nodes.sql_generator] Generating SQL via openai/gpt-oss-120b (retry=0, temperature=0.0, client=ChatOpenAI): Who took the most leave in 2023, and who took the least?
2026-10-12 10:14:15 INFO     [app.modules.nl_query.agent.nodes.sql_generator] SQL generated — 949 chars in 832 chunks (prompt 80709 chars, finish='stop').
2026-10-12 10:14:15 INFO     [app.modules.nl_query.agent.nodes.syntax_validator] Syntax validation passed.
2026-10-12 10:17:08 INFO     [app.modules.nl_query.agent.nodes.semantic_critic] Semantic critic: pass.
2026-10-12 10:17:08 WARNING  [app.modules.nl_query.executor] Oracle SQL to execute:
WITH "totals" AS (SELECT "e"."PYEMPCDE" AS "employee_code", "e"."PYEMPNAM" AS "employee_name", SUM(("a"."PYENDDTE" - "a"."PYFRMDTE") + 1) AS "total_leave_days_2023" FROM "ORBHRM"."PYLEVAPR" "a" JOIN "ORBHRM"."PYEMPMAS" "e" ON "e"."PYCOMCDE" = "a"."PYCOMCDE" AND "e"."PYEMPCDE" = "a"."PYEMPCDE" WHERE "a"."PYFRMDTE" >= TO_DATE('2023-01-01', 'YYYY-MM-DD') AND "a"."PYENDDTE" <= TO_DATE('2023-12-31', 'YYYY-MM-DD') GROUP BY "e"."PYEMPCDE", "e"."PYEMPNAM") SELECT "employee_code", "employee_name", "total_leave_days_2023", CASE WHEN "total_leave_days_2023" = (SELECT MAX("total_leave_days_2023") FROM "totals") THEN 'Most' WHEN "total_leave_days_2023" = (SELECT MIN("total_leave_days_2023") FROM "totals") THEN 'Least' END AS "rank_type" FROM "totals" WHERE "total_leave_days_2023" = (SELECT MAX("total_leave_days_2023") FROM "totals") OR "total_leave_days_2023" = (SELECT MIN("total_leave_days_2023") FROM "totals")
2026-10-12 10:17:09 INFO     [app.modules.nl_query.executor] Oracle query done in 166ms — 9 rows.
2026-10-12 10:17:24 WARNING  [app.modules.nl_query.agent.nodes.result_analyzer] Summary generation failed: Expecting value: line 1 column 1 (char 0)
```
#### **53. "Which employee had the most medical leave in 2024?"** - FAIL
```sql
WITH params AS (
    SELECT '200' AS company_code, DATE '2024-01-01' AS date_from, DATE '2024-12-31' AS date_to,
           'CALENDAR' AS leave_basis
    FROM dual
),
/* (a) One row per calendar day in the requested range. */
calendar AS (
    SELECT p.date_from + LEVEL - 1 AS cal_date
    FROM   params p
    CONNECT BY LEVEL <= p.date_to - p.date_from + 1
),
/* (b) Weekend days (PYWKNMAS: effective-dated weekend weekday names). */
weekend_days AS (
    SELECT DISTINCT c.cal_date
    FROM   calendar c CROSS JOIN params p
    JOIN   PYWKNMAS w
      ON   w.PYCOMCDE = p.company_code
     AND   NVL(w.STATUS, 'A') = 'A'
     AND   c.cal_date BETWEEN TRUNC(w.EFFDTFROM)
                          AND TRUNC(NVL(w.EFFDTTO, DATE '9999-12-31'))
     AND   TO_CHAR(c.cal_date, 'FMDAY', 'NLS_DATE_LANGUAGE=ENGLISH') = UPPER(TRIM(w.PYWEEKEND))
),
/* (c) Public/company holidays. */
holiday_days AS (
    SELECT DISTINCT TRUNC(h.PYHOLDTE) AS cal_date
    FROM   PYHOLTAB h CROSS JOIN params p
    WHERE  h.PYCOMCDE  = p.company_code
    AND    h.PYHOLDTE >= p.date_from
    AND    h.PYHOLDTE <  p.date_to + 1
),
/* (d) Shift for each day: company-wide schedule SC001. Most recently
       maintained row wins if two valid rows ever overlap. */
schedule_ranked AS (
    SELECT c.cal_date,
           s.PYSTRTIM, s.PYENDTIM, s.PYLATTIM,
           ROW_NUMBER() OVER (PARTITION BY c.cal_date
                              ORDER BY s.TIMSTAMP DESC, s.PYSTRDTE DESC) AS rn
    FROM   calendar c CROSS JOIN params p
    JOIN   PYATTSDL s
      ON   s.PYCOMCDE = p.company_code
     AND   s.PYSDLCDE = 'SC001'
     AND   s.PYVLDFLG = 'Y'
     AND   c.cal_date BETWEEN TRUNC(s.PYSTRDTE) AND TRUNC(s.PYENDDTE)
),
schedule AS (
    SELECT cal_date,
           cal_date + (TO_NUMBER(SUBSTR(PYSTRTIM, 1, 2)) * 60 + TO_NUMBER(SUBSTR(PYSTRTIM, 3, 2))) / 1440 AS shift_start,
           cal_date + (TO_NUMBER(SUBSTR(PYENDTIM, 1, 2)) * 60 + TO_NUMBER(SUBSTR(PYENDTIM, 3, 2))) / 1440 AS shift_end,
           cal_date + (TO_NUMBER(SUBSTR(PYLATTIM, 1, 2)) * 60 + TO_NUMBER(SUBSTR(PYLATTIM, 3, 2))) / 1440 AS late_after
    FROM   schedule_ranked
    WHERE  rn = 1
),
/* (e) Employment window per employee (exit statuses ST004/ST005/ST010). */
employees AS (
    SELECT e.PYEMPCDE                                   AS emp_code,
           TRUNC(e.PYJOINDT)                            AS join_date,
           CASE WHEN e.PYSTATUS IN ('ST004', 'ST005', 'ST010')
                THEN NVL(TRUNC(e.PYSTDATE), TRUNC(e.PYJOINDT) - 1)
                ELSE DATE '9999-12-31'
           END                                          AS exit_date
    FROM   PYEMPMAS e CROSS JOIN params p
    WHERE  e.PYCOMCDE = p.company_code
),
/* (f) Employee x day grid, limited to each person's employment window. */
emp_days AS (
    SELECT e.emp_code, c.cal_date
    FROM   employees e
    JOIN   calendar  c ON c.cal_date BETWEEN e.join_date AND e.exit_date
),
/* (g) Raw punches -> first/last punch per employee per day, all terminals. */
punches AS (
    SELECT SUBSTR(a.EMPLCODE, 1, 6) AS emp_code,
           TRUNC(a.LOGDTIME)        AS cal_date,
           MIN(a.LOGDTIME)          AS first_punch,
           MAX(a.LOGDTIME)          AS last_punch,
           COUNT(*)                 AS punch_count
    FROM   PYACSLOG a CROSS JOIN params p
    WHERE  a.COMPCODE  = p.company_code
    AND    a.LOGDTIME >= p.date_from
    AND    a.LOGDTIME <  p.date_to + 1
    GROUP  BY SUBSTR(a.EMPLCODE, 1, 6), TRUNC(a.LOGDTIME)
),
/* (h) Exception applications, any APPLY_STATUS (see rule 4 above). */
exception_days AS (
    SELECT DISTINCT x.EMPLOYEE_CODE AS emp_code, c.cal_date
    FROM   ABSENT_APPROVAL_APPLICATION x CROSS JOIN params p
    JOIN   calendar c ON c.cal_date BETWEEN TRUNC(x.ABSENT_FROM) AND TRUNC(x.ABSENT_TO)
    WHERE  x.COMPANY_CODE = p.company_code
),
/* (i) Movement register entries, dated by out-time. */
movement_days AS (
    SELECT DISTINCT m.PYEMPCDE AS emp_code, TRUNC(m.PYOUTTIM) AS cal_date
    FROM   PYMOVDTL m CROSS JOIN params p
    WHERE  m.PYCOMCDE  = p.company_code
    AND    m.PYOUTTIM >= p.date_from
    AND    m.PYOUTTIM <  p.date_to + 1
),
/* (j) Leave coverage per day, counted per category (a day can count twice
       when two leave rows overlap - it happened 12 times in 2023-2024). */
leave_days AS (
    SELECT l.PYEMPCDE AS emp_code,
           c.cal_date,
           SUM(CASE WHEN l.PYLEVCDE = 'LV001' THEN 1 ELSE 0 END) AS annual_cnt,
           SUM(CASE WHEN l.PYLEVCDE = 'LV003' THEN 1 ELSE 0 END) AS medical_cnt,
           SUM(CASE WHEN l.PYLEVCDE = 'LV013' THEN 1 ELSE 0 END) AS casual_cnt,
           SUM(CASE WHEN l.PYLEVCDE = 'LV002' THEN 1 ELSE 0 END) AS special_cnt
    FROM   PYLEVAPR l CROSS JOIN params p
    JOIN   calendar c ON c.cal_date BETWEEN TRUNC(l.PYSTRDTE) AND TRUNC(l.PYCLSDTE)
    WHERE  l.PYCOMCDE = p.company_code
    GROUP  BY l.PYEMPCDE, c.cal_date
),
/* (k) Assemble every input fact for each employee-day (flags as 0/1). */
day_raw AS (
    SELECT ed.emp_code,
           ed.cal_date,
           CASE WHEN wk.cal_date IS NOT NULL THEN 1 ELSE 0 END                         AS is_weekend,
           CASE WHEN hd.cal_date IS NOT NULL THEN 1 ELSE 0 END                         AS is_holiday,
           CASE WHEN wk.cal_date IS NULL AND hd.cal_date IS NULL THEN 1 ELSE 0 END     AS is_working_day,
           sc.shift_start,
           sc.shift_end,
           sc.late_after,
           ROUND((sc.shift_end - sc.shift_start) * 86400) / 3600                       AS scheduled_hours,
           pu.first_punch,
           pu.last_punch,
           NVL(pu.punch_count, 0)                                                      AS punch_count,
           CASE WHEN pu.first_punch IS NOT NULL THEN 1 ELSE 0 END                      AS has_punch,
           CASE WHEN xd.cal_date   IS NOT NULL THEN 1 ELSE 0 END                       AS has_exception,
           CASE WHEN md.cal_date   IS NOT NULL THEN 1 ELSE 0 END                       AS has_movement,
           CASE WHEN ld.cal_date   IS NOT NULL THEN 1 ELSE 0 END                       AS is_on_leave,
           NVL(ld.annual_cnt, 0)                                                       AS annual_cnt,
           NVL(ld.medical_cnt, 0)                                                      AS medical_cnt,
           NVL(ld.casual_cnt, 0)                                                       AS casual_cnt,
           NVL(ld.special_cnt, 0)                                                      AS special_cnt
    FROM   emp_days ed CROSS JOIN params p
    LEFT JOIN weekend_days   wk ON wk.cal_date = ed.cal_date
    LEFT JOIN holiday_days   hd ON hd.cal_date = ed.cal_date
    LEFT JOIN schedule       sc ON sc.cal_date = ed.cal_date
    LEFT JOIN punches        pu ON pu.emp_code  = ed.emp_code AND pu.cal_date  = ed.cal_date
    LEFT JOIN exception_days xd ON xd.emp_code = ed.emp_code AND xd.cal_date = ed.cal_date
    LEFT JOIN movement_days  md ON md.emp_code = ed.emp_code AND md.cal_date = ed.cal_date
    LEFT JOIN leave_days     ld ON ld.emp_code = ed.emp_code AND ld.cal_date = ed.cal_date
),
/* (l) Apply the business rules. Columns are aliased to the same names the
       procedure-based file uses (EMPLOYEE_CODE, ATTENDANCE_DATE, IS_LATE,
       ...) so the downstream query logic below is otherwise unchanged. */
day_facts AS (
    SELECT f.emp_code                                                        AS EMPLOYEE_CODE,
           f.cal_date                                                        AS ATTENDANCE_DATE,
           f.is_weekend                                                      AS IS_WEEKEND,
           f.is_holiday                                                      AS IS_HOLIDAY,
           f.is_working_day                                                  AS IS_WORKING_DAY,
           f.shift_start                                                     AS SHIFT_START,
           f.shift_end                                                       AS SHIFT_END,
           f.late_after                                                      AS LATE_AFTER,
           f.scheduled_hours                                                 AS SCHEDULED_HOURS,
           f.first_punch                                                     AS FIRST_PUNCH,
           f.last_punch                                                      AS LAST_PUNCH,
           f.punch_count                                                     AS PUNCH_COUNT,
           f.has_exception                                                   AS HAS_EXCEPTION,
           f.has_movement                                                    AS HAS_MOVEMENT,
           f.is_on_leave                                                     AS IS_ON_LEAVE,
           f.annual_cnt                                                      AS ANNUAL_LEAVE_CNT,
           f.medical_cnt                                                     AS MEDICAL_LEAVE_CNT,
           f.casual_cnt                                                      AS CASUAL_LEAVE_CNT,
           f.special_cnt                                                     AS SPECIAL_LEAVE_CNT,
           -- Rule 6: present
           CASE WHEN f.is_working_day = 1 AND (f.has_punch = 1 OR f.has_exception = 1)
                THEN 1 ELSE 0 END                                            AS IS_PRESENT,
           -- Rule 7: absent
           CASE WHEN f.is_working_day = 1 AND f.has_punch = 0
                 AND f.has_exception = 0 AND f.is_on_leave = 0
                THEN 1 ELSE 0 END                                            AS IS_ABSENT,
           -- Rule 8: late
           CASE WHEN f.is_working_day = 1 AND f.has_punch = 1
                 AND f.has_exception = 0 AND f.has_movement = 0
                 AND f.first_punch > f.late_after
                THEN 1 ELSE 0 END                                            AS IS_LATE,
           CASE WHEN f.is_working_day = 1 AND f.has_punch = 1
                 AND f.has_exception = 0 AND f.has_movement = 0
                 AND f.first_punch > f.late_after
                THEN ROUND((f.first_punch - f.shift_start) * 86400) / 3600
                ELSE 0 END                                                   AS LATE_HOURS,
           -- Rule 9: worked hours
           CASE WHEN f.is_working_day = 0 THEN 0
                WHEN f.has_exception = 1 OR (f.has_movement = 1 AND f.has_punch = 1)
                THEN ROUND((GREATEST(NVL(f.last_punch,  f.shift_end),   f.shift_end)
                          - LEAST   (NVL(f.first_punch, f.shift_start), f.shift_start)) * 86400) / 3600
                WHEN f.has_punch = 1
                THEN ROUND((f.last_punch - f.first_punch) * 86400) / 3600
                ELSE 0 END                                                   AS WORKED_HOURS,
           -- "Avg Hours Missed/Day" baseline: full shift on every day punched/excused,
           -- including weekends/holidays (source quirk, reproduced faithfully).
           CASE WHEN f.has_punch = 1 OR f.has_exception = 1
                THEN NVL(f.scheduled_hours, 0) ELSE 0 END                    AS EXPECTED_HOURS,
           -- Rule 10: stayed after 19:00 (= overtime day), any day of the week
           CASE WHEN f.has_punch = 1 AND f.last_punch > f.cal_date + 19/24
                THEN 1 ELSE 0 END                                            AS STAYED_AFTER_7PM,
           CASE WHEN f.has_punch = 1 AND f.last_punch > f.cal_date + 21/24
                THEN 1 ELSE 0 END                                            AS STAYED_AFTER_9PM,
           CASE WHEN f.has_punch = 1 AND f.last_punch > f.cal_date + 19/24
                THEN ROUND((f.last_punch - f.shift_end) * 86400) / 3600
                ELSE 0 END                                                   AS OVERTIME_HOURS
    FROM   day_raw f
),
medical AS (
    SELECT d.EMPLOYEE_CODE,
           SUM(CASE WHEN p.leave_basis = 'CALENDAR' OR d.IS_WORKING_DAY = 1
                    THEN d.MEDICAL_LEAVE_CNT ELSE 0 END) AS medical_leave_days
    FROM   day_facts d CROSS JOIN params p
    GROUP  BY d.EMPLOYEE_CODE
),
ranked AS (
    SELECT m.*, RANK() OVER (ORDER BY m.medical_leave_days DESC) AS rnk
    FROM   medical m
    WHERE  m.medical_leave_days > 0
)
SELECT r.EMPLOYEE_CODE AS employee_code, e.PYEMPNAM AS employee_name, r.medical_leave_days
FROM   ranked r
CROSS  JOIN params p
JOIN   PYEMPMAS e ON e.PYCOMCDE = p.company_code AND e.PYEMPCDE = r.EMPLOYEE_CODE
WHERE  r.rnk = 1
ORDER  BY r.EMPLOYEE_CODE;
```
Ahnaf Tahseen Prince, 23 days.
- **Total Rows Returned:**  rows
- **Total Columns Returned:**  columns 
- **Sample Data Row:** ` `

Generated Query: 
```sql
SELECT
  e."PYEMPCDE" AS "EMPLOYEE_CODE",
  e."PYEMPNAM" AS "EMPLOYEE_NAME",
  SUM(("a"."PYENDDTE" - "a"."PYFRMDTE") + 1) AS "TOTAL_MEDICAL_LEAVE_DAYS_2024"
FROM orbhrm."PYLEVAPR" "a"
JOIN orbhrm."PYEMPMAS" e
  ON e."PYCOMCDE" = "a"."PYCOMCDE"
  AND e."PYEMPCDE" = "a"."PYEMPCDE"
WHERE
  "a"."PYFRMDTE" >= TO_DATE('2024-01-01', 'YYYY-MM-DD')
  AND "a"."PYENDDTE" <= TO_DATE('2024-12-31', 'YYYY-MM-DD')
  AND "a"."PYLEVCDE" = UPPER('LV003')
GROUP BY
  e."PYEMPCDE",
  e."PYEMPNAM"
ORDER BY
  "TOTAL_MEDICAL_LEAVE_DAYS_2024" DESC
FETCH FIRST 1 ROWS ONLY
```
- **Total Rows Returned:**  rows
- **Total Columns Returned:**  columns 
- **Sample Data Row:** ` `
CLI: 
```shell 
2026-10-12 10:21:10 INFO     [app.modules.nl_query.knowledge_base.known_mistakes] Surfaced 3 known mistake(s) and 3 confirmed finding(s) for tables ['PYLEVMST', 'PYLEVBAL', 'PYLEVDTL', 'PYLEVAPR', 'PYLEVPRO', 'PYLATDTL', 'PYEMPMAS', 'ABSENT_APPROVAL_APPLICATION', 'PYATNLOG', 'PYATNYER', 'PYCODMAS', 'PYLEVDEF'].
2026-10-12 10:21:10 INFO     [app.modules.nl_query.agent.nodes.sql_generator] Generating SQL via openai/gpt-oss-120b (retry=0, temperature=0.0, client=ChatOpenAI): Which employee had the most medical leave in 2024?
2026-10-12 10:21:30 INFO     [app.modules.nl_query.agent.nodes.sql_generator] SQL generated — 589 chars in 344 chunks (prompt 82756 chars, finish='stop').
2026-10-12 10:21:30 WARNING  [app.modules.nl_query.agent.nodes.syntax_validator] Hallucinated column(s) detected (attempt 1): These columns don't exist in the schema: e.PYEMPNAME, e.PYEMPNAME. Double-check the DDL above — do not invent column names. | sql=SELECT
  e."PYEMPCDE" AS "EMPLOYEE_CODE",
  e."PYEMPNAME" AS "EMPLOYEE_NAME",
  SUM((
    "a"."PYENDDTE" - "a"."PYFRMDTE
2026-10-12 10:21:31 INFO     [app.modules.nl_query.knowledge_base.known_mistakes] Surfaced 3 known mistake(s) and 3 confirmed finding(s) for tables ['PYLEVMST', 'PYLEVBAL', 'PYLEVDTL', 'PYLEVAPR', 'PYLEVPRO', 'PYLATDTL', 'PYEMPMAS', 'ABSENT_APPROVAL_APPLICATION', 'PYATNLOG', 'PYATNYER', 'PYCODMAS', 'PYLEVDEF'].
2026-10-12 10:21:31 INFO     [app.modules.nl_query.agent.nodes.sql_generator] SQL retry 1/3 for: Which employee had the most medical leave in 2024? | error: These columns don't exist in the schema: e.PYEMPNAME, e.PYEMPNAME. Double-check the DDL above — do not invent column nam
2026-10-12 10:21:31 INFO     [app.modules.nl_query.agent.nodes.sql_generator] Generating SQL via openai/gpt-oss-120b (retry=1, temperature=0.0, client=ChatOpenAI): Which employee had the most medical leave in 2024?
2026-10-12 10:21:41 INFO     [app.modules.nl_query.agent.nodes.sql_generator] SQL generated — 548 chars in 390 chunks (prompt 128374 chars, finish='stop').
2026-10-12 10:21:41 INFO     [app.modules.nl_query.agent.nodes.syntax_validator] Syntax validation passed.
2026-10-12 10:22:01 INFO     [app.modules.nl_query.agent.nodes.semantic_critic] Semantic critic: FAIL (attempt 1/1) — GRAIN defect: GROUP BY includes employee name in addition to employee code, causing unnecessary split.
2026-10-12 10:22:03 INFO     [app.modules.nl_query.knowledge_base.known_mistakes] Surfaced 3 known mistake(s) and 3 confirmed finding(s) for tables ['PYLEVMST', 'PYLEVBAL', 'PYLEVDTL', 'PYLEVAPR', 'PYLEVPRO', 'PYLATDTL', 'PYEMPMAS', 'ABSENT_APPROVAL_APPLICATION', 'PYATNLOG', 'PYATNYER', 'PYCODMAS', 'PYLEVDEF'].
2026-10-12 10:22:03 INFO     [app.modules.nl_query.agent.nodes.sql_generator] Regenerating SQL with semantic-critic feedback.
2026-10-12 10:22:03 INFO     [app.modules.nl_query.agent.nodes.sql_generator] Generating SQL via openai/gpt-oss-120b (retry=1, temperature=0.0, client=ChatOpenAI): Which employee had the most medical leave in 2024?
2026-10-12 10:22:08 INFO     [app.modules.nl_query.agent.nodes.sql_generator] SQL generated — 551 chars in 395 chunks (prompt 128493 chars, finish='stop').
2026-10-12 10:22:08 INFO     [app.modules.nl_query.agent.nodes.syntax_validator] Syntax validation passed.
2026-10-12 10:22:25 INFO     [app.modules.nl_query.agent.nodes.semantic_critic] Semantic critic re-check: still failing (executing anyway) — GRAIN: GROUP BY includes employee name in addition to code, causing unnecessary split
2026-10-12 10:22:25 WARNING  [app.modules.nl_query.executor] Oracle SQL to execute:
SELECT "e"."PYEMPCDE" AS "EMPLOYEE_CODE", "e"."PYEMPNAM" AS "EMPLOYEE_NAME", SUM(("a"."PYENDDTE" - "a"."PYFRMDTE") + 1) AS "TOTAL_MEDICAL_LEAVE_DAYS_2024" FROM "ORBHRM"."PYLEVAPR" "a" JOIN "ORBHRM"."PYEMPMAS" "e" ON "e"."PYCOMCDE" = "a"."PYCOMCDE" AND "e"."PYEMPCDE" = "a"."PYEMPCDE" WHERE "a"."PYFRMDTE" >= TO_DATE('2024-01-01', 'YYYY-MM-DD') AND "a"."PYENDDTE" <= TO_DATE('2024-12-31', 'YYYY-MM-DD') AND "a"."PYLEVCDE" = UPPER('LV003') GROUP BY "e"."PYEMPCDE", "e"."PYEMPNAM" ORDER BY "TOTAL_MEDICAL_LEAVE_DAYS_2024" DESC FETCH FIRST 1 ROWS ONLY
2026-10-12 10:22:25 INFO     [app.modules.nl_query.executor] Oracle query done in 109ms — 1 rows.
```

#### **54. "How much leave did Mohammad Nazim Ullah take in 2024, broken down by leave type?"** - PASS
```sql
WITH params AS (
    SELECT '200' AS company_code, 'Nazim' AS employee_name,
           DATE '2024-01-01' AS date_from, DATE '2024-12-31' AS date_to,
           'CALENDAR' AS leave_basis
    FROM dual
),
/* (a) One row per calendar day in the requested range. */
calendar AS (
    SELECT p.date_from + LEVEL - 1 AS cal_date
    FROM   params p
    CONNECT BY LEVEL <= p.date_to - p.date_from + 1
),
/* (b) Weekend days (PYWKNMAS: effective-dated weekend weekday names). */
weekend_days AS (
    SELECT DISTINCT c.cal_date
    FROM   calendar c CROSS JOIN params p
    JOIN   PYWKNMAS w
      ON   w.PYCOMCDE = p.company_code
     AND   NVL(w.STATUS, 'A') = 'A'
     AND   c.cal_date BETWEEN TRUNC(w.EFFDTFROM)
                          AND TRUNC(NVL(w.EFFDTTO, DATE '9999-12-31'))
     AND   TO_CHAR(c.cal_date, 'FMDAY', 'NLS_DATE_LANGUAGE=ENGLISH') = UPPER(TRIM(w.PYWEEKEND))
),
/* (c) Public/company holidays. */
holiday_days AS (
    SELECT DISTINCT TRUNC(h.PYHOLDTE) AS cal_date
    FROM   PYHOLTAB h CROSS JOIN params p
    WHERE  h.PYCOMCDE  = p.company_code
    AND    h.PYHOLDTE >= p.date_from
    AND    h.PYHOLDTE <  p.date_to + 1
),
/* (d) Shift for each day: company-wide schedule SC001. Most recently
       maintained row wins if two valid rows ever overlap. */
schedule_ranked AS (
    SELECT c.cal_date,
           s.PYSTRTIM, s.PYENDTIM, s.PYLATTIM,
           ROW_NUMBER() OVER (PARTITION BY c.cal_date
                              ORDER BY s.TIMSTAMP DESC, s.PYSTRDTE DESC) AS rn
    FROM   calendar c CROSS JOIN params p
    JOIN   PYATTSDL s
      ON   s.PYCOMCDE = p.company_code
     AND   s.PYSDLCDE = 'SC001'
     AND   s.PYVLDFLG = 'Y'
     AND   c.cal_date BETWEEN TRUNC(s.PYSTRDTE) AND TRUNC(s.PYENDDTE)
),
schedule AS (
    SELECT cal_date,
           cal_date + (TO_NUMBER(SUBSTR(PYSTRTIM, 1, 2)) * 60 + TO_NUMBER(SUBSTR(PYSTRTIM, 3, 2))) / 1440 AS shift_start,
           cal_date + (TO_NUMBER(SUBSTR(PYENDTIM, 1, 2)) * 60 + TO_NUMBER(SUBSTR(PYENDTIM, 3, 2))) / 1440 AS shift_end,
           cal_date + (TO_NUMBER(SUBSTR(PYLATTIM, 1, 2)) * 60 + TO_NUMBER(SUBSTR(PYLATTIM, 3, 2))) / 1440 AS late_after
    FROM   schedule_ranked
    WHERE  rn = 1
),
/* (e) Employment window per employee (exit statuses ST004/ST005/ST010). */
employees AS (
    SELECT e.PYEMPCDE                                   AS emp_code,
           TRUNC(e.PYJOINDT)                            AS join_date,
           CASE WHEN e.PYSTATUS IN ('ST004', 'ST005', 'ST010')
                THEN NVL(TRUNC(e.PYSTDATE), TRUNC(e.PYJOINDT) - 1)
                ELSE DATE '9999-12-31'
           END                                          AS exit_date
    FROM   PYEMPMAS e CROSS JOIN params p
    WHERE  e.PYCOMCDE = p.company_code
),
/* (f) Employee x day grid, limited to each person's employment window. */
emp_days AS (
    SELECT e.emp_code, c.cal_date
    FROM   employees e
    JOIN   calendar  c ON c.cal_date BETWEEN e.join_date AND e.exit_date
),
/* (g) Raw punches -> first/last punch per employee per day, all terminals. */
punches AS (
    SELECT SUBSTR(a.EMPLCODE, 1, 6) AS emp_code,
           TRUNC(a.LOGDTIME)        AS cal_date,
           MIN(a.LOGDTIME)          AS first_punch,
           MAX(a.LOGDTIME)          AS last_punch,
           COUNT(*)                 AS punch_count
    FROM   PYACSLOG a CROSS JOIN params p
    WHERE  a.COMPCODE  = p.company_code
    AND    a.LOGDTIME >= p.date_from
    AND    a.LOGDTIME <  p.date_to + 1
    GROUP  BY SUBSTR(a.EMPLCODE, 1, 6), TRUNC(a.LOGDTIME)
),
/* (h) Exception applications, any APPLY_STATUS (see rule 4 above). */
exception_days AS (
    SELECT DISTINCT x.EMPLOYEE_CODE AS emp_code, c.cal_date
    FROM   ABSENT_APPROVAL_APPLICATION x CROSS JOIN params p
    JOIN   calendar c ON c.cal_date BETWEEN TRUNC(x.ABSENT_FROM) AND TRUNC(x.ABSENT_TO)
    WHERE  x.COMPANY_CODE = p.company_code
),
/* (i) Movement register entries, dated by out-time. */
movement_days AS (
    SELECT DISTINCT m.PYEMPCDE AS emp_code, TRUNC(m.PYOUTTIM) AS cal_date
    FROM   PYMOVDTL m CROSS JOIN params p
    WHERE  m.PYCOMCDE  = p.company_code
    AND    m.PYOUTTIM >= p.date_from
    AND    m.PYOUTTIM <  p.date_to + 1
),
/* (j) Leave coverage per day, counted per category (a day can count twice
       when two leave rows overlap - it happened 12 times in 2023-2024). */
leave_days AS (
    SELECT l.PYEMPCDE AS emp_code,
           c.cal_date,
           SUM(CASE WHEN l.PYLEVCDE = 'LV001' THEN 1 ELSE 0 END) AS annual_cnt,
           SUM(CASE WHEN l.PYLEVCDE = 'LV003' THEN 1 ELSE 0 END) AS medical_cnt,
           SUM(CASE WHEN l.PYLEVCDE = 'LV013' THEN 1 ELSE 0 END) AS casual_cnt,
           SUM(CASE WHEN l.PYLEVCDE = 'LV002' THEN 1 ELSE 0 END) AS special_cnt
    FROM   PYLEVAPR l CROSS JOIN params p
    JOIN   calendar c ON c.cal_date BETWEEN TRUNC(l.PYSTRDTE) AND TRUNC(l.PYCLSDTE)
    WHERE  l.PYCOMCDE = p.company_code
    GROUP  BY l.PYEMPCDE, c.cal_date
),
/* (k) Assemble every input fact for each employee-day (flags as 0/1). */
day_raw AS (
    SELECT ed.emp_code,
           ed.cal_date,
           CASE WHEN wk.cal_date IS NOT NULL THEN 1 ELSE 0 END                         AS is_weekend,
           CASE WHEN hd.cal_date IS NOT NULL THEN 1 ELSE 0 END                         AS is_holiday,
           CASE WHEN wk.cal_date IS NULL AND hd.cal_date IS NULL THEN 1 ELSE 0 END     AS is_working_day,
           sc.shift_start,
           sc.shift_end,
           sc.late_after,
           ROUND((sc.shift_end - sc.shift_start) * 86400) / 3600                       AS scheduled_hours,
           pu.first_punch,
           pu.last_punch,
           NVL(pu.punch_count, 0)                                                      AS punch_count,
           CASE WHEN pu.first_punch IS NOT NULL THEN 1 ELSE 0 END                      AS has_punch,
           CASE WHEN xd.cal_date   IS NOT NULL THEN 1 ELSE 0 END                       AS has_exception,
           CASE WHEN md.cal_date   IS NOT NULL THEN 1 ELSE 0 END                       AS has_movement,
           CASE WHEN ld.cal_date   IS NOT NULL THEN 1 ELSE 0 END                       AS is_on_leave,
           NVL(ld.annual_cnt, 0)                                                       AS annual_cnt,
           NVL(ld.medical_cnt, 0)                                                      AS medical_cnt,
           NVL(ld.casual_cnt, 0)                                                       AS casual_cnt,
           NVL(ld.special_cnt, 0)                                                      AS special_cnt
    FROM   emp_days ed CROSS JOIN params p
    LEFT JOIN weekend_days   wk ON wk.cal_date = ed.cal_date
    LEFT JOIN holiday_days   hd ON hd.cal_date = ed.cal_date
    LEFT JOIN schedule       sc ON sc.cal_date = ed.cal_date
    LEFT JOIN punches        pu ON pu.emp_code  = ed.emp_code AND pu.cal_date  = ed.cal_date
    LEFT JOIN exception_days xd ON xd.emp_code = ed.emp_code AND xd.cal_date = ed.cal_date
    LEFT JOIN movement_days  md ON md.emp_code = ed.emp_code AND md.cal_date = ed.cal_date
    LEFT JOIN leave_days     ld ON ld.emp_code = ed.emp_code AND ld.cal_date = ed.cal_date
),
/* (l) Apply the business rules. Columns are aliased to the same names the
       procedure-based file uses (EMPLOYEE_CODE, ATTENDANCE_DATE, IS_LATE,
       ...) so the downstream query logic below is otherwise unchanged. */
day_facts AS (
    SELECT f.emp_code                                                        AS EMPLOYEE_CODE,
           f.cal_date                                                        AS ATTENDANCE_DATE,
           f.is_weekend                                                      AS IS_WEEKEND,
           f.is_holiday                                                      AS IS_HOLIDAY,
           f.is_working_day                                                  AS IS_WORKING_DAY,
           f.shift_start                                                     AS SHIFT_START,
           f.shift_end                                                       AS SHIFT_END,
           f.late_after                                                      AS LATE_AFTER,
           f.scheduled_hours                                                 AS SCHEDULED_HOURS,
           f.first_punch                                                     AS FIRST_PUNCH,
           f.last_punch                                                      AS LAST_PUNCH,
           f.punch_count                                                     AS PUNCH_COUNT,
           f.has_exception                                                   AS HAS_EXCEPTION,
           f.has_movement                                                    AS HAS_MOVEMENT,
           f.is_on_leave                                                     AS IS_ON_LEAVE,
           f.annual_cnt                                                      AS ANNUAL_LEAVE_CNT,
           f.medical_cnt                                                     AS MEDICAL_LEAVE_CNT,
           f.casual_cnt                                                      AS CASUAL_LEAVE_CNT,
           f.special_cnt                                                     AS SPECIAL_LEAVE_CNT,
           -- Rule 6: present
           CASE WHEN f.is_working_day = 1 AND (f.has_punch = 1 OR f.has_exception = 1)
                THEN 1 ELSE 0 END                                            AS IS_PRESENT,
           -- Rule 7: absent
           CASE WHEN f.is_working_day = 1 AND f.has_punch = 0
                 AND f.has_exception = 0 AND f.is_on_leave = 0
                THEN 1 ELSE 0 END                                            AS IS_ABSENT,
           -- Rule 8: late
           CASE WHEN f.is_working_day = 1 AND f.has_punch = 1
                 AND f.has_exception = 0 AND f.has_movement = 0
                 AND f.first_punch > f.late_after
                THEN 1 ELSE 0 END                                            AS IS_LATE,
           CASE WHEN f.is_working_day = 1 AND f.has_punch = 1
                 AND f.has_exception = 0 AND f.has_movement = 0
                 AND f.first_punch > f.late_after
                THEN ROUND((f.first_punch - f.shift_start) * 86400) / 3600
                ELSE 0 END                                                   AS LATE_HOURS,
           -- Rule 9: worked hours
           CASE WHEN f.is_working_day = 0 THEN 0
                WHEN f.has_exception = 1 OR (f.has_movement = 1 AND f.has_punch = 1)
                THEN ROUND((GREATEST(NVL(f.last_punch,  f.shift_end),   f.shift_end)
                          - LEAST   (NVL(f.first_punch, f.shift_start), f.shift_start)) * 86400) / 3600
                WHEN f.has_punch = 1
                THEN ROUND((f.last_punch - f.first_punch) * 86400) / 3600
                ELSE 0 END                                                   AS WORKED_HOURS,
           -- "Avg Hours Missed/Day" baseline: full shift on every day punched/excused,
           -- including weekends/holidays (source quirk, reproduced faithfully).
           CASE WHEN f.has_punch = 1 OR f.has_exception = 1
                THEN NVL(f.scheduled_hours, 0) ELSE 0 END                    AS EXPECTED_HOURS,
           -- Rule 10: stayed after 19:00 (= overtime day), any day of the week
           CASE WHEN f.has_punch = 1 AND f.last_punch > f.cal_date + 19/24
                THEN 1 ELSE 0 END                                            AS STAYED_AFTER_7PM,
           CASE WHEN f.has_punch = 1 AND f.last_punch > f.cal_date + 21/24
                THEN 1 ELSE 0 END                                            AS STAYED_AFTER_9PM,
           CASE WHEN f.has_punch = 1 AND f.last_punch > f.cal_date + 19/24
                THEN ROUND((f.last_punch - f.shift_end) * 86400) / 3600
                ELSE 0 END                                                   AS OVERTIME_HOURS
    FROM   day_raw f
)
SELECT e.PYEMPCDE AS employee_code,
       e.PYEMPNAM AS employee_name,
       SUM(CASE WHEN p.leave_basis = 'CALENDAR' OR d.IS_WORKING_DAY = 1 THEN d.ANNUAL_LEAVE_CNT  ELSE 0 END) AS annual_leave,
       SUM(CASE WHEN p.leave_basis = 'CALENDAR' OR d.IS_WORKING_DAY = 1 THEN d.MEDICAL_LEAVE_CNT ELSE 0 END) AS medical_leave,
       SUM(CASE WHEN p.leave_basis = 'CALENDAR' OR d.IS_WORKING_DAY = 1 THEN d.CASUAL_LEAVE_CNT  ELSE 0 END) AS casual_leave,
       SUM(CASE WHEN p.leave_basis = 'CALENDAR' OR d.IS_WORKING_DAY = 1 THEN d.SPECIAL_LEAVE_CNT ELSE 0 END) AS special_leave,
       SUM(CASE WHEN d.IS_ON_LEAVE = 1
                 AND (p.leave_basis = 'CALENDAR' OR d.IS_WORKING_DAY = 1) THEN 1 ELSE 0 END)                 AS all_leave_days_incl_unpaid
FROM   PYEMPMAS e
CROSS  JOIN params p
JOIN   day_facts d ON d.EMPLOYEE_CODE = e.PYEMPCDE
WHERE  e.PYCOMCDE = p.company_code
AND    TRIM(p.employee_name) IS NOT NULL                    -- a blank name must not match everyone
AND    UPPER(e.PYEMPNAM) LIKE '%' || UPPER(TRIM(p.employee_name)) || '%'
GROUP  BY e.PYEMPCDE, e.PYEMPNAM;
```
Annual 6, Casual 2, total 8 days.
- **Total Rows Returned:**  rows
- **Total Columns Returned:**  columns 
- **Sample Data Row:** ` `

Generated Query: 
```sql
SELECT
  "a"."PYLEVTYP" AS "LEAVE_TYPE_CODE",
  SUM(("a"."PYENDDTE" - "a"."PYFRMDTE") + 1) AS "TOTAL_DAYS_TAKEN_2024"
FROM orbhrm."PYLEVAPR" "a"
JOIN orbhrm."PYEMPMAS" "e"
  ON "e"."PYCOMCDE" = "a"."PYCOMCDE"
  AND "e"."PYEMPCDE" = "a"."PYEMPCDE"
WHERE
  UPPER("e"."PYEMPNAM") LIKE '%MOHAMMAD%'
  AND UPPER("e"."PYEMPNAM") LIKE '%NAZIM%'
  AND UPPER("e"."PYEMPNAM") LIKE '%ULLAH%'
  AND "a"."PYFRMDTE" >= TO_DATE('2024-01-01', 'YYYY-MM-DD')
  AND "a"."PYENDDTE" <= TO_DATE('2024-12-31', 'YYYY-MM-DD')
GROUP BY
  "a"."PYLEVTYP"
ORDER BY
  "TOTAL_DAYS_TAKEN_2024" DESC;
```
- **Total Rows Returned:**  rows
- **Total Columns Returned:**  columns 
- **Sample Data Row:** ` `
CLI: 
```shell 
INFO:     127.0.0.1:57335 - "GET /api/v1/nl-query/ea1c2e5e-cfd2-4395-a7f3-da73d2150dbd/suggestions?schema_name=orbhrm&limit=4 HTTP/1.1" 200 OK
2026-10-12 10:25:28 INFO     [app.modules.nl_query.intent.classifier] Intent decision | route=sql_query relation=new_topic source=verifier escalations=lightweight_timeout notes=- light=granite4.1:3b:timeout:12366ms verifier=openai/gpt-oss-20b:valid:9341ms prompt=intent-v4
2026-10-12 10:25:30 INFO     [app.modules.nl_query.context_builder] Table selection: 24 tables via fusion (document=30, heading=30, lexical=12) for: How much leave did Mohammad Nazim Ullah take in 2024, broken down by leave type?
2026-10-12 10:25:32 INFO     [app.modules.nl_query.schema_graph] AGE path query for PYLEVDTL <-> PYCODMAS hit the 20-row limit — re-resolving by hop bound so the shortest path cannot be truncated away.
2026-10-12 10:25:33 INFO     [app.modules.nl_query.schema_graph] AGE join paths deduplicated: 88 edge(s) -> 12 unique for tables ['PYLEVMST', 'PYLEVBAL', 'PYLEVDTL', 'PYLEVAPR', 'PYLEVPRO', 'PYHEDASN', 'PYATNLOG', 'PYCODMAS', 'PYLEVDEF', 'PYLFADUE', 'PYLATDTL', 'PYTEMLAT'].
2026-10-12 10:25:36 INFO     [app.modules.nl_query.table_reranker] Re-rank promoted ['PYEMPMAS'] into the context for: How much leave did Mohammad Nazim Ullah take in 2024, broken down by l
2026-10-12 10:25:38 INFO     [app.modules.nl_query.knowledge_base.known_mistakes] Surfaced 3 known mistake(s) and 3 confirmed finding(s) for tables ['PYLEVMST', 'PYLEVBAL', 'PYLEVDTL', 'PYLEVAPR', 'PYLEVPRO', 'PYATNLOG', 'PYCODMAS', 'PYLFADUE', 'PYLATDTL', 'PYTEMLAT', 'PYEMPMAS', 'PYHEDASN'].
2026-10-12 10:25:38 INFO     [app.modules.nl_query.agent.nodes.sql_generator] Generating SQL via openai/gpt-oss-120b (retry=0, temperature=0.0, client=ChatOpenAI): How much leave did Mohammad Nazim Ullah take in 2024, broken down by leave type?
2026-10-12 10:25:46 INFO     [app.modules.nl_query.agent.nodes.sql_generator] SQL generated — 567 chars in 361 chunks (prompt 83342 chars, finish='stop').
2026-10-12 10:25:46 INFO     [app.modules.nl_query.agent.nodes.syntax_validator] Syntax validation passed.
2026-10-12 10:26:09 INFO     [app.modules.nl_query.agent.nodes.semantic_critic] Semantic critic: pass.
2026-10-12 10:26:09 WARNING  [app.modules.nl_query.executor] Oracle SQL to execute:
SELECT "a"."PYLEVTYP" AS "LEAVE_TYPE_CODE", SUM(("a"."PYENDDTE" - "a"."PYFRMDTE") + 1) AS "TOTAL_DAYS_TAKEN_2024" FROM "ORBHRM"."PYLEVAPR" "a" JOIN "ORBHRM"."PYEMPMAS" "e" ON "e"."PYCOMCDE" = "a"."PYCOMCDE" AND "e"."PYEMPCDE" = "a"."PYEMPCDE" WHERE UPPER("e"."PYEMPNAM") LIKE '%MOHAMMAD%' AND UPPER("e"."PYEMPNAM") LIKE '%NAZIM%' AND UPPER("e"."PYEMPNAM") LIKE '%ULLAH%' AND "a"."PYFRMDTE" >= TO_DATE('2024-01-01', 'YYYY-MM-DD') AND "a"."PYENDDTE" <= TO_DATE('2024-12-31', 'YYYY-MM-DD') GROUP BY "a"."PYLEVTYP" ORDER BY "TOTAL_DAYS_TAKEN_2024" DESC
2026-10-12 10:26:09 INFO     [app.modules.nl_query.executor] Oracle query done in 373ms — 2 rows.
2026-10-12 10:26:18 INFO     [app.core.security] Fetched 2 JWKS signing key(s) from Keycloak (kids=['JwFN7oDEhhVuzEa8_ySXGLhTuxEGPoX8xre0C8B2eQI', 'cN-URMwg2qjY8i5ewhaDUBv-jh-MqVRhzAOBYltszOA']).
```
#### **55. "How many employees are there in the HR department?"** - FAIL
```sql
WITH params AS (
    SELECT '200' AS company_code, 'HR' AS unit_name FROM dual
),
code_names AS (
    SELECT code, name
    FROM (SELECT cm.PYHDRCDE || cm.PYSOFCDE AS code, cm.PYCODDES AS name,
                 ROW_NUMBER() OVER (PARTITION BY cm.PYHDRCDE || cm.PYSOFCDE
                                    ORDER BY CASE WHEN cm.PYCOMCDE = '999' THEN 2 ELSE 1 END) AS rn
          FROM   PYCODMAS cm
          WHERE  cm.PYCOMCDE IN ('200', '999'))
    WHERE rn = 1
),
active_staff AS (
    SELECT e.PYEMPCDE, e.PYGRDCDE, e.PYDIVCDE,
           dv.name AS division_name, dp.name AS department_name
    FROM   PYEMPMAS e
    CROSS  JOIN params p
    LEFT   JOIN code_names dv ON dv.code = e.PYGRDCDE
    LEFT   JOIN code_names dp ON dp.code = e.PYDIVCDE
    WHERE  e.PYCOMCDE = p.company_code
    AND    e.PYSTATUS IN ('ST001', 'ST008')                      -- currently on the roll
)
SELECT CASE WHEN GROUPING(a.division_name) = 1   THEN '== TOTAL (all matched units) ==' ELSE a.division_name   END AS division_name,
       CASE WHEN GROUPING(a.department_name) = 1 THEN '== ALL =='                       ELSE a.department_name END AS department_name,
       COUNT(*)                                    AS active_employees
FROM   active_staff a
CROSS  JOIN params p
WHERE  REGEXP_REPLACE(UPPER(p.unit_name), '[^A-Z]', '') IS NOT NULL   -- unit text must contain letters
AND   (REGEXP_REPLACE(UPPER(a.division_name),   '[^A-Z]', '') LIKE '%' || REGEXP_REPLACE(UPPER(p.unit_name), '[^A-Z]', '') || '%'
    OR REGEXP_REPLACE(UPPER(a.department_name), '[^A-Z]', '') LIKE '%' || REGEXP_REPLACE(UPPER(p.unit_name), '[^A-Z]', '') || '%')
GROUP  BY GROUPING SETS ((a.division_name, a.department_name), ())
ORDER  BY division_name, department_name;
```
9 active employees across the two HR-named units (7 in division "H.R. & Admin" / department "H.R. & Admin", 2 in department "HR & ADMIN").
- **Total Rows Returned:**  rows
- **Total Columns Returned:**  columns 
- **Sample Data Row:** ` `

Generated Query: 
```sql
SELECT COUNT(*) AS "HR_EMPLOYEES"
FROM orbhrm."PYEMPMAS"
WHERE UPPER("PYDEPCDE") = UPPER('HR');
```
- **Total Rows Returned:**  rows
- **Total Columns Returned:**  columns 
- **Sample Data Row:** ` `

CLI: 
```shell 
INFO:     127.0.0.1:60407 - "GET /api/v1/notifications/unread-count HTTP/1.1" 200 OK
2026-10-12 10:32:38 INFO     [app.modules.nl_query.intent.classifier] Intent decision | route=sql_query relation=new_topic source=verifier escalations=lightweight_timeout notes=- light=granite4.1:3b:timeout:12687ms verifier=openai/gpt-oss-20b:valid:5321ms prompt=intent-v4
2026-10-12 10:32:50 INFO     [app.modules.nl_query.context_builder] Table selection: 24 tables via fusion (document=30, heading=30, lexical=12) for: How many employees are there in the HR department?
2026-10-12 10:32:51 INFO     [app.modules.nl_query.schema_graph] AGE path query for ABSENT_APPROVAL_APPLICATION <-> PYLEVDTL hit the 20-row limit — re-resolving by hop bound so the shortest path cannot be truncated away.
2026-10-12 10:32:51 INFO     [app.modules.nl_query.schema_graph] AGE join paths deduplicated: 99 edge(s) -> 12 unique for tables ['PYEMPMAS', 'PYGRWHDR', 'PYHEDDIF', 'ABSENT_APPROVAL_APPLICATION', 'PYATNYER', 'PYCSTALL', 'PYLEVBAL', 'PYATNLOG', 'PYGRWDTL', 'PYLEVDTL', 'PYLATDTL', 'PYADDMAS'].
2026-10-12 10:32:55 INFO     [app.modules.nl_query.knowledge_base.known_mistakes] Surfaced 3 known mistake(s) and 3 confirmed finding(s) for tables ['PYEMPMAS', 'PYGRWHDR', 'ABSENT_APPROVAL_APPLICATION', 'PYATNYER', 'PYCSTALL', 'PYLEVBAL', 'PYATNLOG', 'PYGRWDTL', 'PYLEVDTL', 'PYLATDTL', 'PYADDMAS', 'PYHEDDIF'].
2026-10-12 10:32:55 INFO     [app.modules.nl_query.agent.nodes.sql_generator] Generating SQL via openai/gpt-oss-120b (retry=0, temperature=0.0, client=ChatOpenAI): How many employees are there in the HR department?
2026-10-12 10:32:58 WARNING  [app.core.security] Token verification failed: ExpiredSignatureError: Signature has expired
INFO:     127.0.0.1:58521 - "GET /api/v1/notifications/unread-count HTTP/1.1" 401 Unauthorized
2026-10-12 10:33:01 INFO     [app.modules.nl_query.agent.nodes.sql_generator] SQL generated — 135 chars in 475 chunks (prompt 75449 chars, finish='stop').
2026-10-12 10:33:01 INFO     [app.modules.nl_query.agent.nodes.syntax_validator] Syntax validation passed.
2026-10-12 10:33:54 INFO     [app.modules.nl_query.agent.nodes.semantic_critic] Semantic critic: FAIL (attempt 1/1) — UNREQUESTED FILTER: filter on PYCOMCDE='200' not requested by question
2026-10-12 10:33:57 INFO     [app.modules.nl_query.knowledge_base.known_mistakes] Surfaced 3 known mistake(s) and 3 confirmed finding(s) for tables ['PYEMPMAS', 'PYGRWHDR', 'ABSENT_APPROVAL_APPLICATION', 'PYATNYER', 'PYCSTALL', 'PYLEVBAL', 'PYATNLOG', 'PYGRWDTL', 'PYLEVDTL', 'PYLATDTL', 'PYADDMAS', 'PYHEDDIF'].
2026-10-12 10:33:58 INFO     [app.modules.nl_query.agent.nodes.sql_generator] Regenerating SQL with semantic-critic feedback.
2026-10-12 10:33:58 INFO     [app.modules.nl_query.agent.nodes.sql_generator] Generating SQL via openai/gpt-oss-120b (retry=0, temperature=0.0, client=ChatOpenAI): How many employees are there in the HR department?
2026-10-12 10:34:04 INFO     [app.modules.nl_query.agent.nodes.sql_generator] SQL generated — 95 chars in 186 chunks (prompt 123072 chars, finish='stop').
2026-10-12 10:34:04 INFO     [app.modules.nl_query.agent.nodes.syntax_validator] Syntax validation passed.
2026-10-12 10:35:00 INFO     [app.modules.nl_query.agent.nodes.semantic_critic] Semantic critic re-check: still failing (executing anyway) — Missing filter for current employee status (e.g., PYCOMCDE='200'); Missing filter for active employee status (e.g., PYSTATUS decoded via PYCODMAS domain ST with PYDOPPRO='Y')
2026-10-12 10:35:00 WARNING  [app.modules.nl_query.executor] Oracle SQL to execute:
SELECT COUNT(*) AS "HR_EMPLOYEES" FROM "ORBHRM"."PYEMPMAS" WHERE UPPER("PYDEPCDE") = UPPER('HR')
2026-10-12 10:35:02 INFO     [app.modules.nl_query.executor] Oracle query done in 1802ms — 1 rows.
2026-10-12 10:35:05 INFO     [app.modules.nl_query.data_quality] Data-quality caveat(s) for executed SQL: ['PYEMPMAS.MOTHRNAM', 'PYEMPMAS.PYBASPAY', 'PYEMPMAS.PYMARTST', 'PYEMPMAS.PYSCQFLG', 'PYEMPMAS.PYSCQTYP']
```
#### **56. "How many employees got a promotion in July 2024, and who were they?"** - PASS
```sql
WITH params AS (
    SELECT '200' AS company_code, DATE '2024-07-01' AS date_from, DATE '2024-07-31' AS date_to FROM dual
),
code_names AS (
    SELECT code, name
    FROM (SELECT cm.PYHDRCDE || cm.PYSOFCDE AS code, cm.PYCODDES AS name,
                 ROW_NUMBER() OVER (PARTITION BY cm.PYHDRCDE || cm.PYSOFCDE
                                    ORDER BY CASE WHEN cm.PYCOMCDE = '999' THEN 2 ELSE 1 END) AS rn
          FROM   PYCODMAS cm
          WHERE  cm.PYCOMCDE IN ('200', '999'))
    WHERE rn = 1
),
promotions AS (
    SELECT DISTINCT g.PYEMPCDE, TRUNC(g.PYEFFDTE) AS effective_date,
           g.PYOLDDES, g.PYNEWDES, g.NEW_FUN_DESIG_NAME
    FROM   PYGRWHDR g CROSS JOIN params p
    WHERE  g.PYCOMCDE = p.company_code
    AND    g.PYDOCTYP = 'PR'
    AND    g.PYEFFDTE >= p.date_from
    AND    g.PYEFFDTE <  p.date_to + 1
)
SELECT pr.PYEMPCDE                                AS employee_code,
       e.PYEMPNAM                                 AS employee_name,
       pr.effective_date,
       od.name                                    AS old_designation,
       NVL(pr.NEW_FUN_DESIG_NAME, nd.name)        AS new_designation,
       COUNT(DISTINCT pr.PYEMPCDE) OVER ()        AS total_promoted      -- the headline number
FROM   promotions pr
CROSS  JOIN params p
JOIN   PYEMPMAS e      ON e.PYCOMCDE = p.company_code AND e.PYEMPCDE = pr.PYEMPCDE
LEFT   JOIN code_names od ON od.code = pr.PYOLDDES
LEFT   JOIN code_names nd ON nd.code = pr.PYNEWDES
ORDER  BY pr.PYEMPCDE;
```
24 employees, all effective 01-Jul-2024, read from `PYGRWHDR.PYDOCTYP='PR'` — the real promotion-history table (`PYHISMAS`/`PYADTTRL` are both empty).
- **Total Rows Returned:**  rows
- **Total Columns Returned:**  columns 
- **Sample Data Row:** ` `

Generated Query: 
```sql
SELECT
  "e"."PYEMPCDE" AS "EMPLOYEE_CODE",
  "e"."PYEMPNAM" AS "EMPLOYEE_NAME",
  "h"."PYDOCDTE" AS "PROMOTION_DATE",
  COUNT(*) OVER () AS "TOTAL_PROMOTIONS"
FROM orbhrm."PYGRWHDR" "h"
JOIN orbhrm."PYEMPMAS" "e"
  ON "h"."PYCOMCDE" = "e"."PYCOMCDE"
  AND "h"."PYEMPCDE" = "e"."PYEMPCDE"
WHERE
  UPPER("h"."PYDOCTYP") = UPPER('PR')
  AND EXTRACT(YEAR FROM "h"."PYDOCDTE") = 2024
  AND EXTRACT(MONTH FROM "h"."PYDOCDTE") = 7
ORDER BY
  "e"."PYEMPNAM"
```
- **Total Rows Returned:**  rows
- **Total Columns Returned:**  columns 
- **Sample Data Row:** ` `
CLI: 
```shell 
INFO:     127.0.0.1:57429 - "GET /api/v1/nl-query/ea1c2e5e-cfd2-4395-a7f3-da73d2150dbd/suggestions?schema_name=orbhrm&limit=4 HTTP/1.1" 200 OK
2026-10-12 10:36:21 INFO     [app.modules.nl_query.intent.classifier] Intent decision | route=sql_query relation=new_topic source=verifier escalations=lightweight_timeout notes=- light=granite4.1:3b:timeout:12579ms verifier=openai/gpt-oss-20b:valid:21505ms prompt=intent-v4
2026-10-12 10:36:22 INFO     [app.modules.nl_query.context_builder] Table selection: 24 tables via fusion (document=30, heading=30, lexical=12) for: How many employees got a promotion in July 2024, and who were they?
2026-10-12 10:36:23 INFO     [app.modules.nl_query.schema_graph] AGE join paths deduplicated: 99 edge(s) -> 11 unique for tables ['PYGRWHDR', 'PYEMPMAS', 'PYLEVBAL', 'PYLEVPRO', 'PYATNYER', 'PYCSTALL', 'PYBNSDTL', 'PYPROMAS', 'PYATNLOG', 'PYGRWDTL', 'PYLATDTL', 'PYFNDPRF'].
2026-10-12 10:36:26 INFO     [app.modules.nl_query.knowledge_base.known_mistakes] Surfaced 3 known mistake(s) and 3 confirmed finding(s) for tables ['PYGRWHDR', 'PYEMPMAS', 'PYLEVBAL', 'PYLEVPRO', 'PYATNYER', 'PYCSTALL', 'PYBNSDTL', 'PYATNLOG', 'PYGRWDTL', 'PYLATDTL', 'PYFNDPRF', 'PYPROMAS'].
2026-10-12 10:36:27 INFO     [app.modules.nl_query.agent.nodes.sql_generator] Generating SQL via openai/gpt-oss-120b (retry=0, temperature=0.0, client=ChatOpenAI): How many employees got a promotion in July 2024, and who were they?
2026-10-12 10:36:56 INFO     [app.modules.nl_query.agent.nodes.sql_generator] SQL generated — 450 chars in 284 chunks (prompt 66526 chars, finish='stop').
2026-10-12 10:36:56 INFO     [app.modules.nl_query.agent.nodes.syntax_validator] Syntax validation passed.
2026-10-12 10:38:00 INFO     [app.modules.nl_query.agent.nodes.semantic_critic] Semantic critic: pass.
2026-10-12 10:38:00 WARNING  [app.modules.nl_query.executor] Oracle SQL to execute:
SELECT "e"."PYEMPCDE" AS "EMPLOYEE_CODE", "e"."PYEMPNAM" AS "EMPLOYEE_NAME", "h"."PYDOCDTE" AS "PROMOTION_DATE", COUNT(*) OVER () AS "TOTAL_PROMOTIONS" FROM "ORBHRM"."PYGRWHDR" "h" JOIN "ORBHRM"."PYEMPMAS" "e" ON "h"."PYCOMCDE" = "e"."PYCOMCDE" AND "h"."PYEMPCDE" = "e"."PYEMPCDE" WHERE UPPER("h"."PYDOCTYP") = UPPER('PR') AND EXTRACT(YEAR FROM "h"."PYDOCDTE") = 2024 AND EXTRACT(MONTH FROM "h"."PYDOCDTE") = 7 ORDER BY "e"."PYEMPNAM"
2026-10-12 10:38:01 INFO     [app.modules.nl_query.executor] Oracle query done in 275ms — 24 rows.
2026-10-12 10:38:01 INFO     [app.modules.nl_query.data_quality] Data-quality caveat(s) for executed SQL: ['PYEMPMAS.MOTHRNAM', 'PYEMPMAS.PYBASPAY', 'PYEMPMAS.PYMARTST', 'PYEMPMAS.PYSCQFLG', 'PYEMPMAS.PYSCQTYP']
```
#### **57. "What was the opening and closing headcount in 2024?"** -  FAIL
```sql
WITH params AS (
    SELECT '200' AS company_code, DATE '2024-01-01' AS date_from, DATE '2024-12-31' AS date_to FROM dual
),
staff AS (
    SELECT TRUNC(e.PYJOINDT) AS join_date,
           CASE WHEN e.PYSTATUS IN ('ST004', 'ST005', 'ST010')
                THEN NVL(TRUNC(e.PYSTDATE), DATE '1900-01-01')   -- exited, date unknown -> treat as long gone
           END AS exit_date                                    -- NULL = still employed
    FROM   PYEMPMAS e CROSS JOIN params p
    WHERE  e.PYCOMCDE = p.company_code
)
SELECT SUM(CASE WHEN s.join_date <= p.date_from
                 AND (s.exit_date IS NULL OR s.exit_date >= p.date_from) THEN 1 ELSE 0 END) AS opening_headcount,
       SUM(CASE WHEN s.join_date >  p.date_from AND s.join_date <= p.date_to  THEN 1 ELSE 0 END) AS joiners,
       SUM(CASE WHEN s.exit_date >= p.date_from AND s.exit_date <  p.date_to  THEN 1 ELSE 0 END) AS leavers_before_last_day,
       SUM(CASE WHEN s.join_date <= p.date_to
                 AND (s.exit_date IS NULL OR s.exit_date >= p.date_to)   THEN 1 ELSE 0 END) AS closing_headcount
FROM   staff s CROSS JOIN params p;
```
Opening 152, closing 161 (+37 joiners, -28 leavers).
- **Total Rows Returned:**  rows
- **Total Columns Returned:**  columns 
- **Sample Data Row:** ` `

Generated Query: 
```sql
SELECT
  (SELECT COUNT(*) FROM orbhrm."PYEMPMAS"
   WHERE "PYCOMCDE" = '200'
     AND "PYJOINDT" <= DATE '2024-01-01') AS "OPENING_HEADCOUNT_2024",
  (SELECT COUNT(*) FROM orbhrm."PYEMPMAS"
   WHERE "PYCOMCDE" = '200'
     AND "PYJOINDT" <= DATE '2024-12-31') AS "CLOSING_HEADCOUNT_2024"
FROM dual;
```
- **Total Rows Returned:**  rows
- **Total Columns Returned:**  columns 
- **Sample Data Row:** ` `

CLI: 
```shell 
INFO:     127.0.0.1:64757 - "GET /api/v1/insights/?limit=10&offset=0 HTTP/1.1" 200 OK
2026-10-12 10:39:51 INFO     [app.modules.nl_query.intent.classifier] Intent decision | route=sql_query relation=new_topic source=verifier escalations=lightweight_timeout notes=- light=granite4.1:3b:timeout:12828ms verifier=openai/gpt-oss-20b:valid:7568ms prompt=intent-v4
2026-10-12 10:39:53 INFO     [app.modules.nl_query.context_builder] Table selection: 24 tables via fusion (document=30, heading=30, lexical=12) for: What was the opening and closing headcount in 2024?
2026-10-12 10:39:54 INFO     [app.modules.nl_query.schema_graph] AGE join paths deduplicated: 63 edge(s) -> 9 unique for tables ['PYLEVBAL', 'PYHOLOPN', 'PYLEVPRO', 'PYEMPMAS', 'PYVRTRNS', 'PYLATDTL', 'PYHEDDIF', 'PYPCYCLE', 'PYLEVMST', 'PYLFADTL', 'PYATNLOG', 'PYERRLOG'].
INFO:     127.0.0.1:52638 - "GET /api/v1/nl-query/ea1c2e5e-cfd2-4395-a7f3-da73d2150dbd/suggestions?schema_name=orbhrm&limit=4 HTTP/1.1" 200 OK
2026-10-12 10:40:00 INFO     [app.modules.nl_query.table_reranker] Re-rank promoted ['PYGRWHDR'] into the context for: What was the opening and closing headcount in 2024?
2026-10-12 10:40:03 INFO     [app.modules.nl_query.knowledge_base.known_mistakes] Surfaced 3 known mistake(s) and 3 confirmed finding(s) for tables ['PYLEVBAL', 'PYLEVPRO', 'PYEMPMAS', 'PYVRTRNS', 'PYLATDTL', 'PYLEVMST', 'PYLFADTL', 'PYATNLOG', 'PYERRLOG', 'PYGRWHDR', 'PYHOLOPN', 'PYHEDDIF'].
2026-10-12 10:40:03 INFO     [app.modules.nl_query.agent.nodes.sql_generator] Generating SQL via openai/gpt-oss-120b (retry=0, temperature=0.0, client=ChatOpenAI): What was the opening and closing headcount in 2024?
2026-10-12 10:40:29 INFO     [app.modules.nl_query.agent.nodes.sql_generator] SQL generated — 618 chars in 451 chunks (prompt 68864 chars, finish='stop').
2026-10-12 10:40:29 INFO     [app.modules.nl_query.agent.nodes.syntax_validator] Syntax validation passed.
2026-10-12 10:41:26 INFO     [app.modules.nl_query.agent.nodes.semantic_critic] Semantic critic: FAIL (attempt 1/1) — UNREQUESTED FILTER: the query filters on employee status codes (ST001, ST002, ST003, ST008, ST009, ST011) even though the question did not specify any status requirement.
2026-10-12 10:41:28 INFO     [app.modules.nl_query.knowledge_base.known_mistakes] Surfaced 3 known mistake(s) and 3 confirmed finding(s) for tables ['PYLEVBAL', 'PYLEVPRO', 'PYEMPMAS', 'PYVRTRNS', 'PYLATDTL', 'PYLEVMST', 'PYLFADTL', 'PYATNLOG', 'PYERRLOG', 'PYGRWHDR', 'PYHOLOPN', 'PYHEDDIF'].
2026-10-12 10:41:28 INFO     [app.modules.nl_query.agent.nodes.sql_generator] Regenerating SQL with semantic-critic feedback.
2026-10-12 10:41:28 INFO     [app.modules.nl_query.agent.nodes.sql_generator] Generating SQL via openai/gpt-oss-120b (retry=0, temperature=0.0, client=ChatOpenAI): What was the opening and closing headcount in 2024?
2026-10-12 10:41:46 INFO     [app.modules.nl_query.agent.nodes.sql_generator] SQL generated — 298 chars in 407 chunks (prompt 112390 chars, finish='stop').
2026-10-12 10:41:46 INFO     [app.modules.nl_query.agent.nodes.syntax_validator] Syntax validation passed.
2026-10-12 10:42:39 INFO     [app.modules.nl_query.agent.nodes.semantic_critic] Semantic critic re-check: still failing (executing anyway) — UNREQUESTED FILTER: company code filter not requested
2026-10-12 10:42:39 WARNING  [app.modules.nl_query.executor] Oracle SQL to execute:
SELECT (SELECT COUNT(*) FROM "ORBHRM"."PYEMPMAS" WHERE "PYCOMCDE" = '200' AND "PYJOINDT" <= TO_DATE('2024-01-01', 'YYYY-MM-DD')) AS "OPENING_HEADCOUNT_2024", (SELECT COUNT(*) FROM "ORBHRM"."PYEMPMAS" WHERE "PYCOMCDE" = '200' AND "PYJOINDT" <= TO_DATE('2024-12-31', 'YYYY-MM-DD')) AS "CLOSING_HEADCOUNT_2024" FROM DUAL
2026-10-12 10:42:39 INFO     [app.modules.nl_query.executor] Oracle query done in 138ms — 1 rows.
2026-10-12 10:42:40 INFO     [app.modules.nl_query.data_quality] Data-quality caveat(s) for executed SQL: ['PYEMPMAS.MOTHRNAM', 'PYEMPMAS.PYBASPAY', 'PYEMPMAS.PYMARTST', 'PYEMPMAS.PYSCQFLG', 'PYEMPMAS.PYSCQTYP']
```
#### **58. "How many employees left the organization in 2024?"** -  FAIL
```sql
WITH params AS (
    SELECT '200' AS company_code, DATE '2024-01-01' AS date_from, DATE '2024-12-31' AS date_to FROM dual
),
leavers AS (
    SELECT e.PYEMPCDE, e.PYEMPNAM, e.PYSTATUS, TRUNC(e.PYSTDATE) AS exit_date
    FROM   PYEMPMAS e CROSS JOIN params p
    WHERE  e.PYCOMCDE = p.company_code
    AND    e.PYSTATUS IN ('ST004', 'ST005')                      -- resigned / terminated
    AND    e.PYSTDATE >= p.date_from
    AND    e.PYSTDATE <  p.date_to + 1
)
SELECT l.PYEMPCDE                                AS employee_code,
       l.PYEMPNAM                                AS employee_name,
       CASE l.PYSTATUS WHEN 'ST004' THEN 'Resigned' WHEN 'ST005' THEN 'Terminated' END AS exit_type,
       l.exit_date,
       COUNT(*) OVER ()                          AS total_leavers
FROM   leavers l
ORDER  BY l.exit_date, l.PYEMPCDE;
```
28 employees (27 resigned/terminated with a matching `PYGRWHDR` document; one, code 111000, has a status change but no document on file).
- **Total Rows Returned:**  rows
- **Total Columns Returned:**  columns 
- **Sample Data Row:** ` `

Generated Query: 
```sql
SELECT
  COUNT(DISTINCT "h"."PYEMPCDE") AS "EMPLOYEES_LEFT_2024"
FROM
  orbhrm."PYGRWHDR" "h"
WHERE
  UPPER("h"."PYDOCTYP") = UPPER('RS')
  AND "h"."PYCOMCDE" = '200'
  AND "h"."PYRSGNDT" >= TO_DATE('2024-01-01', 'YYYY-MM-DD')
  AND "h"."PYRSGNDT" <= TO_DATE('2024-12-31', 'YYYY-MM-DD')
```
- **Total Rows Returned:**  rows
- **Total Columns Returned:**  columns 
- **Sample Data Row:** ` `

CLI: 
```shell 
INFO:     127.0.0.1:49824 - "GET /api/v1/nl-query/ea1c2e5e-cfd2-4395-a7f3-da73d2150dbd/suggestions?schema_name=orbhrm&limit=4 HTTP/1.1" 200 OK
2026-10-12 10:59:23 INFO     [app.modules.nl_query.knowledge_base.known_mistakes] Surfaced 3 known mistake(s) and 3 confirmed finding(s) for tables ['PYEMPMAS', 'PYLEVBAL', 'PYLEVMST', 'PYLEVPRO', 'PYATNLOG', 'ABSENT_APPROVAL_APPLICATION', 'PYATNYER', 'PYLEVDTL', 'PYLATDTL', 'PYGRWHDR', 'PYDLYATN', 'PYLEVAPR'].
2026-10-12 10:59:24 INFO     [app.modules.nl_query.agent.nodes.sql_generator] Generating SQL via openai/gpt-oss-120b (retry=0, temperature=0.0, client=ChatOpenAI): How many employees left the organization in 2024?
2026-10-12 10:59:41 INFO     [app.modules.nl_query.agent.nodes.sql_generator] SQL generated — 220 chars in 1175 chunks (prompt 75841 chars, finish='stop').
2026-10-12 10:59:41 INFO     [app.modules.nl_query.agent.nodes.syntax_validator] Syntax validation passed.
2026-10-12 10:59:41 INFO     [app.modules.nl_query.agent.nodes.semantic_critic] Filter carry-over: ['PYRSGDTE = %Y-%M-%D, 2024-01-01, 2024-12-31'] dropped on a follow-up - requesting a rewrite.
2026-10-12 10:59:41 INFO     [app.modules.nl_query.agent.nodes.semantic_critic] Semantic critic: FAIL (attempt 1/1) — Dropped filter: PYRSGDTE = %Y-%M-%D, 2024-01-01, 2024-12-31
2026-10-12 10:59:43 INFO     [app.modules.nl_query.knowledge_base.known_mistakes] Surfaced 3 known mistake(s) and 3 confirmed finding(s) for tables ['PYEMPMAS', 'PYLEVBAL', 'PYLEVMST', 'PYLEVPRO', 'PYATNLOG', 'ABSENT_APPROVAL_APPLICATION', 'PYATNYER', 'PYLEVDTL', 'PYLATDTL', 'PYGRWHDR', 'PYDLYATN', 'PYLEVAPR'].
2026-10-12 10:59:43 INFO     [app.modules.nl_query.agent.nodes.sql_generator] Regenerating SQL with semantic-critic feedback.
2026-10-12 10:59:43 INFO     [app.modules.nl_query.agent.nodes.sql_generator] Generating SQL via openai/gpt-oss-120b (retry=0, temperature=0.0, client=ChatOpenAI): How many employees left the organization in 2024?
2026-10-12 11:00:42 INFO     [app.modules.nl_query.agent.nodes.sql_generator] SQL generated — 199 chars in 1095 chunks (prompt 120998 chars, finish='stop').
2026-10-12 11:00:42 INFO     [app.modules.nl_query.agent.nodes.syntax_validator] Syntax validation passed.
2026-10-12 11:01:16 INFO     [app.modules.nl_query.agent.nodes.semantic_critic] Semantic critic: pass.
2026-10-12 11:01:16 INFO     [app.modules.nl_query.agent.nodes.semantic_critic] Semantic critic re-check: revision CONFIRMED fixed (1 finding(s)).
2026-10-12 11:01:16 INFO     [app.modules.nl_query.knowledge_base.known_mistakes] Recorded 1 confirmed critic finding(s) for ea1c2e5e-cfd2-4395-a7f3-da73d2150dbd/orbhrm.
2026-10-12 11:01:16 WARNING  [app.modules.nl_query.executor] Oracle SQL to execute:
SELECT COUNT(DISTINCT "PYEMPCDE") AS "EMPLOYEES_LEFT_2024" FROM "ORBHRM"."PYGRWHDR" WHERE UPPER("PYDOCTYP") = UPPER('RS') AND "PYRSGDTE" >= TO_DATE('2024-01-01', 'YYYY-MM-DD') AND "PYRSGDTE" <= TO_DATE('2024-12-31', 'YYYY-MM-DD')
2026-10-12 11:01:16 ERROR    [app.modules.nl_query.agent.nodes.sql_executor] SQL execution failed: Oracle SQL execution error: ORA-00904: "PYRSGDTE": invalid identifier
Help: https://docs.oracle.com/error-help/db/ora-00904/
SQL that failed:
SELECT COUNT(DISTINCT "PYEMPCDE") AS "EMPLOYEES_LEFT_2024" FROM "ORBHRM"."PYGRWHDR" WHERE UPPER("PYDOCTYP") = UPPER('RS') AND "PYRSGDTE" >= TO_DATE('2024-01-01', 'YYYY-MM-DD') AND "PYRSGDTE" <= TO_DATE('2024-12-31', 'YYYY-MM-DD') | sql=SELECT
  COUNT(DISTINCT "PYEMPCDE") AS "EMPLOYEES_LEFT_2024"
FROM orbhrm."PYGRWHDR"
WHERE
  UPPER("PYDOCTYP") = UPPER('RS')
  AND "PYRSGDTE" >= TO_DATE('2024-01-01', 'YYYY-MM-DD')
  AND "PYRSGDTE" <= 
2026-10-12 11:01:19 INFO     [app.modules.nl_query.knowledge_base.known_mistakes] Surfaced 3 known mistake(s) and 3 confirmed finding(s) for tables ['PYEMPMAS', 'PYLEVBAL', 'PYLEVMST', 'PYLEVPRO', 'PYATNLOG', 'ABSENT_APPROVAL_APPLICATION', 'PYATNYER', 'PYLEVDTL', 'PYLATDTL', 'PYGRWHDR', 'PYDLYATN', 'PYLEVAPR'].
2026-10-12 11:01:19 INFO     [app.modules.nl_query.agent.nodes.sql_generator] SQL exec-retry 1/2 for: How many employees left the organization in 2024? | db error: Execution error: Oracle SQL execution error: ORA-00904: "PYRSGDTE": invalid identifier
Help: https://docs.oracle.com/err
2026-10-12 11:01:19 INFO     [app.modules.nl_query.agent.nodes.sql_generator] Regenerating SQL with semantic-critic feedback.
2026-10-12 11:01:19 INFO     [app.modules.nl_query.agent.nodes.sql_generator] Generating SQL via openai/gpt-oss-120b (retry=0, temperature=0.0, client=ChatOpenAI): How many employees left the organization in 2024?
2026-10-12 11:01:25 INFO     [app.modules.nl_query.agent.nodes.sql_generator] SQL generated — 286 chars in 274 chunks (prompt 122128 chars, finish='stop').
2026-10-12 11:01:25 INFO     [app.modules.nl_query.agent.nodes.syntax_validator] Syntax validation passed.
2026-10-12 11:01:25 WARNING  [app.modules.nl_query.executor] Oracle SQL to execute:
SELECT COUNT(DISTINCT "h"."PYEMPCDE") AS "EMPLOYEES_LEFT_2024" FROM "ORBHRM"."PYGRWHDR" "h" WHERE UPPER("h"."PYDOCTYP") = UPPER('RS') AND "h"."PYCOMCDE" = '200' AND "h"."PYRSGNDT" >= TO_DATE('2024-01-01', 'YYYY-MM-DD') AND "h"."PYRSGNDT" <= TO_DATE('2024-12-31', 'YYYY-MM-DD')
2026-10-12 11:01:25 INFO     [app.modules.nl_query.executor] Oracle query done in 400ms — 1 rows.
2026-10-12 11:01:27 WARNING  [app.modules.nl_query.executor] Oracle SQL to execute:
SELECT COUNT(CASE WHEN "h"."PYRSGNDT" >= TO_DATE('2024-01-01', 'YYYY-MM-DD') AND "h"."PYRSGNDT" <= TO_DATE('2024-12-31', 'YYYY-MM-DD') THEN 1 END) AS "in_period", COUNT(*) AS "total" FROM "ORBHRM"."PYGRWHDR" "h"
2026-10-12 11:01:27 INFO     [app.modules.nl_query.executor] Oracle query done in 318ms — 1 rows.
2026-10-12 11:01:27 INFO     [app.modules.nl_query.agent.nodes.result_analyzer] Zero aggregate with no rows in the filtered period (table holds 3598 rows overall).
```
#### **59. "What was our attrition rate in 2024?"** -  FAIL
```sql
WITH params AS (
    SELECT '200' AS company_code, DATE '2024-01-01' AS date_from, DATE '2024-12-31' AS date_to FROM dual
),
staff AS (
    SELECT TRUNC(e.PYJOINDT) AS join_date,
           CASE WHEN e.PYSTATUS IN ('ST004', 'ST005', 'ST010')
                THEN NVL(TRUNC(e.PYSTDATE), DATE '1900-01-01') END AS exit_date,
           e.PYSTATUS
    FROM   PYEMPMAS e CROSS JOIN params p
    WHERE  e.PYCOMCDE = p.company_code
),
counts AS (
    SELECT SUM(CASE WHEN s.join_date <= p.date_from
                     AND (s.exit_date IS NULL OR s.exit_date >= p.date_from) THEN 1 ELSE 0 END) AS opening_hc,
           SUM(CASE WHEN s.join_date <= p.date_to
                     AND (s.exit_date IS NULL OR s.exit_date >= p.date_to)   THEN 1 ELSE 0 END) AS closing_hc,
           SUM(CASE WHEN s.PYSTATUS IN ('ST004', 'ST005')
                     AND s.exit_date BETWEEN p.date_from AND p.date_to      THEN 1 ELSE 0 END) AS leavers
    FROM   staff s CROSS JOIN params p
)
SELECT c.opening_hc, c.closing_hc, c.leavers,
       ROUND(c.leavers / ((c.opening_hc + c.closing_hc) / 2) * 100, 2) AS attrition_rate_pct
FROM   counts c;
```
17.89% (28 leavers / average of opening and closing headcount).
- **Total Rows Returned:**  rows
- **Total Columns Returned:**  columns 
- **Sample Data Row:** ` `

Generated Query: 
```sql
SELECT
  LEFT_COUNT AS "EMPLOYEES_LEFT_2024",
  START_COUNT AS "EMPLOYEES_AT_START_2024",
  CASE
    WHEN START_COUNT = 0 THEN 0
    ELSE ROUND((LEFT_COUNT / START_COUNT) * 100, 2)
  END AS "ATTRITION_RATE_PERCENT"
FROM (
  SELECT
    (SELECT COUNT(DISTINCT "h"."PYEMPCDE")
       FROM orbhrm."PYGRWHDR" "h"
      WHERE UPPER("h"."PYDOCTYP") = UPPER('RS')
        AND "h"."PYCOMCDE" = '200'
        AND "h"."PYRSGNDT" >= DATE '2024-01-01'
        AND "h"."PYRSGNDT" <= DATE '2024-12-31') AS LEFT_COUNT,
    (SELECT COUNT(DISTINCT "e"."PYEMPCDE")
       FROM orbhrm."PYEMPMAS" "e"
       JOIN orbhrm."PYCODMAS" "s"
         ON "s"."PYHDRCDE" = 'ST'
        AND "s"."PYHDRCDE" || "s"."PYSOFCDE" = "e"."PYSTATUS"
        AND "s"."PYCOMCDE" = '999'
        AND "s"."PYDOPPRO" = 'Y'
      WHERE "e"."PYCOMCDE" = '200'
        AND "e"."PYJOINDT" <= DATE '2023-12-31') AS START_COUNT
  FROM dual
) ;
```
- **Total Rows Returned:**  rows
- **Total Columns Returned:**  columns 
- **Sample Data Row:** ` `
CLI: 
```shell 
INFO:     127.0.0.1:65422 - "GET /api/v1/notifications/unread-count HTTP/1.1" 200 OK
2026-10-12 11:19:18 INFO     [app.modules.nl_query.intent.classifier] Intent decision | route=sql_query relation=refinement source=verifier escalations=lightweight_timeout notes=- light=granite4.1:3b:timeout:12549ms verifier=openai/gpt-oss-20b:valid:10967ms prompt=intent-v4
2026-10-12 11:19:18 INFO     [app.modules.nl_query.agent.nodes.table_selector] Retrieval uses the topic question for a refinement turn.
2026-10-12 11:19:29 INFO     [app.modules.nl_query.context_builder] Table selection: 24 tables via fusion (document=30, heading=30, lexical=12) for: Query the HR database that you are connected to to calculate the attrition rate 
2026-10-12 11:19:31 INFO     [app.modules.nl_query.context_builder] Table selection: 24 tables via fusion (document=30, heading=30, lexical=12) for: What was our attrition rate in 2024?
Query the HR database that you are connecte
2026-10-12 11:19:32 INFO     [app.modules.nl_query.schema_graph] AGE path query for PYLEVDTL <-> PYCODMAS hit the 20-row limit — re-resolving by hop bound so the shortest path cannot be truncated away.
2026-10-12 11:19:32 INFO     [app.modules.nl_query.schema_graph] AGE join paths deduplicated: 129 edge(s) -> 15 unique for tables ['PYLEVBAL', 'PYERRLOG', 'PYGRWHDR', 'PYATNLOG', 'PYLEVPRO', 'PYLEVMST', 'PYGRWDTL', 'PYLEVDTL', 'PYLATDTL', 'PYLFADUE', 'PYDLYATN', 'PYCODMAS'].
2026-10-12 11:19:34 INFO     [app.modules.nl_query.table_reranker] Re-rank promoted ['PYEMPMAS'] into the context for: What was our attrition rate in 2024?
Query the HR database that you ar
2026-10-12 11:19:36 INFO     [app.modules.nl_query.knowledge_base.known_mistakes] Surfaced 3 known mistake(s) and 3 confirmed finding(s) for tables ['PYLEVBAL', 'PYERRLOG', 'PYGRWHDR', 'PYATNLOG', 'PYLEVPRO', 'PYGRWDTL', 'PYLEVDTL', 'PYLATDTL', 'PYLFADUE', 'PYDLYATN', 'PYCODMAS', 'PYEMPMAS'].
2026-10-12 11:19:37 INFO     [app.modules.nl_query.agent.nodes.sql_generator] Generating SQL via openai/gpt-oss-120b (retry=0, temperature=0.0, client=ChatOpenAI): Query the HR database that you are connected to to calculate the attrition rate 
2026-10-12 11:19:39 INFO     [app.modules.nl_query.agent.nodes.sql_generator] SQL generated — 892 chars in 465 chunks (prompt 79015 chars, finish='stop').
2026-10-12 11:19:39 INFO     [app.modules.nl_query.agent.nodes.syntax_validator] Syntax validation passed.
INFO:     127.0.0.1:57271 - "GET /api/v1/notifications/unread-count HTTP/1.1" 200 OK
INFO:     127.0.0.1:56310 - "GET /api/v1/notifications/unread-count HTTP/1.1" 200 OK
2026-10-12 11:21:03 INFO     [app.modules.nl_query.agent.nodes.semantic_critic] Semantic critic: pass.
2026-10-12 11:21:03 WARNING  [app.modules.nl_query.executor] Oracle SQL to execute:
SELECT "LEFT_COUNT" AS "EMPLOYEES_LEFT_2024", "START_COUNT" AS "EMPLOYEES_AT_START_2024", CASE WHEN "START_COUNT" = 0 THEN 0 ELSE ROUND(("LEFT_COUNT" / "START_COUNT") * 100, 2) END AS "ATTRITION_RATE_PERCENT" FROM (SELECT (SELECT COUNT(DISTINCT "h"."PYEMPCDE") FROM "ORBHRM"."PYGRWHDR" "h" WHERE UPPER("h"."PYDOCTYP") = UPPER('RS') AND "h"."PYCOMCDE" = '200' AND "h"."PYRSGNDT" >= TO_DATE('2024-01-01', 'YYYY-MM-DD') AND "h"."PYRSGNDT" <= TO_DATE('2024-12-31', 'YYYY-MM-DD')) AS "LEFT_COUNT", (SELECT COUNT(DISTINCT "e"."PYEMPCDE") FROM "ORBHRM"."PYEMPMAS" "e" JOIN "ORBHRM"."PYCODMAS" "s" ON "s"."PYHDRCDE" = 'ST' AND "s"."PYHDRCDE" || "s"."PYSOFCDE" = "e"."PYSTATUS" AND "s"."PYCOMCDE" = '999' AND "s"."PYDOPPRO" = 'Y' WHERE "e"."PYCOMCDE" = '200' AND "e"."PYJOINDT" <= TO_DATE('2023-12-31', 'YYYY-MM-DD')) AS "START_COUNT" FROM DUAL)
2026-10-12 11:21:04 INFO     [app.modules.nl_query.executor] Oracle query done in 530ms — 1 rows.
```
---

## Tier 7 — Ad-Hoc HR Queries (Gratuity/PF, Training, Salary Hold, Tax, Leave Policy)

Every query below uses bind-style parameters (`:employee_name`, `:year`, `:rule_code`)
exactly as they were originally written, rather than literal example values — that is a
deliberate difference from Tiers 1-6, which should be read as "fill in the parameter," not
as a broken query.

#### **60. "What gratuity eligibility tier and payout multiplier does a named employee qualify for, based on their years of confirmed service?"** - PASS
```sql
-- ============================================================================
-- Gratuity eligibility tier + payout multiplier for a named employee.
--
-- How it works:
--   1. Resolve the typed name to an employee code and confirm/probation status.
--   2. Compute years of service from PYJOINDT (date joined) to today.
--   3. Match that tenure against PYASBECL's DURSLBFR/DURSLBTO (duration slab
--      "from"/"to" in years) to find which eligibility class applies.
--   4. Return the multiplier (MLTPLFAC) and employer contribution % (ERPERCNT)
--      for that class.
-- ============================================================================
WITH target_employee AS (
    -- Resolve the HR-typed name to the internal employee code.
    SELECT
        PYEMPCDE,
        PYEMPNAM,
        PYJOINDT,
        PYCONFLG,                              -- 'C' = confirmed, 'P' = probational
        PYEMPTYP,
        -- Years of confirmed service, computed from join date to today.
        -- MONTHS_BETWEEN/12 gives fractional years; ROUND to whole years since
        -- PYASBECL's slabs are defined in whole-year bands.
        ROUND(MONTHS_BETWEEN(SYSDATE, PYJOINDT) / 12) AS years_of_service
    FROM PYEMPMAS
    WHERE PYCOMCDE = '200'
      AND UPPER(TRIM(PYEMPNAM)) = UPPER(:employee_name)   -- e.g. 'FARHANA AKTER'
)
SELECT
    te.PYEMPNAM                        AS employee_name,
    te.years_of_service,
    te.PYCONFLG                        AS confirmation_status,
    ecl.PYCLSDES                       AS eligibility_tier_description,
    ecl.MLTPLFAC                       AS payout_multiplier,
    ecl.ERPERCNT                       AS employer_contribution_pct
FROM target_employee te
JOIN PYASBECL ecl
    -- Match on confirmed-vs-probational status and the tenure band the
    -- employee's years of service falls into.
    ON  ecl.PYCONFLG = te.PYCONFLG
    AND te.years_of_service BETWEEN ecl.DURSLBFR AND ecl.DURSLBTO;
```
- **Total Rows Returned:**  rows
- **Total Columns Returned:**  columns 
- **Sample Data Row:** ` `
Generated Query: 
```sql
SELECT
  a."PYCLSCDE" AS "GRATUITY_TIER_CODE",
  a."PYCLSDES" AS "GRATUITY_TIER_DESCRIPTION",
  a."MLTPLFAC" AS "PAYOUT_MULTIPLIER"
FROM orbhrm."PYEMPMAS" e
JOIN orbhrm."PYASBECL" a
  ON a."PYMINPRD" <= FLOOR((SYSDATE - e."PYJOCODE") / 365)
     AND a."PYMAXPRD" >= FLOOR((SYSDATE - e."PYJOCODE") / 365)
WHERE e."PYCOMCDE" = '200'
  AND UPPER(e."PYEMPNAM") LIKE '%NAHID%'
  AND UPPER(e."PYEMPNAM") LIKE '%CHOWDHURY%'
```
- **Total Rows Returned:**  rows
- **Total Columns Returned:**  columns 
- **Sample Data Row:** ` `
CLI: 
```shell 
INFO:     127.0.0.1:59920 - "GET /api/v1/insights/?limit=10&offset=0 HTTP/1.1" 200 OK
2026-10-12 11:25:51 INFO     [app.modules.nl_query.intent.classifier] Intent decision | route=sql_query relation=correction source=verifier escalations=lightweight_timeout notes=- light=granite4.1:3b:timeout:12511ms verifier=openai/gpt-oss-20b:valid:7891ms prompt=intent-v4
2026-10-12 11:25:52 INFO     [app.modules.nl_query.agent.nodes.table_selector] Retrieval uses the topic question for a correction turn.
2026-10-12 11:26:03 INFO     [app.modules.nl_query.context_builder] Table selection: 24 tables via fusion (document=30, heading=30, lexical=12) for: What gratuity eligibility tier and payout multiplier does Nahid Chowdhury qualif
2026-10-12 11:26:05 INFO     [app.modules.nl_query.context_builder] Table selection: 24 tables via fusion (document=30, heading=30, lexical=12) for: What was our attrition rate in 2024?
What gratuity eligibility tier and payout m
2026-10-12 11:26:06 INFO     [app.modules.nl_query.schema_graph] AGE join paths deduplicated: 42 edge(s) -> 7 unique for tables ['PYASBECL', 'PYLFADUE', 'PYCODMAS', 'PYSUMOTH', 'PYBNSDTL', 'PYHEDASN', 'PYPSCMAS', 'PYLEVMST', 'PYPROMAS', 'PYLFADTL', 'PYTXDSMS', 'PYLEVPRO'].
2026-10-12 11:26:14 INFO     [app.modules.nl_query.table_reranker] Re-rank promoted ['PYEMPMAS', 'PYGRWHDR', 'PYPCYCLE'] into the context for: What was our attrition rate in 2024?
What gratuity eligibility tier an
2026-10-12 11:26:15 INFO     [app.modules.nl_query.knowledge_base.known_mistakes] Surfaced 3 known mistake(s) and 3 confirmed finding(s) for tables ['PYLFADUE', 'PYCODMAS', 'PYSUMOTH', 'PYBNSDTL', 'PYLEVMST', 'PYLFADTL', 'PYLEVPRO', 'PYEMPMAS', 'PYGRWHDR', 'PYASBECL', 'PYPCYCLE', 'PYHEDASN'].
2026-10-12 11:26:15 INFO     [app.modules.nl_query.agent.nodes.sql_generator] Generating SQL via openai/gpt-oss-120b (retry=0, temperature=0.0, client=ChatOpenAI): What gratuity eligibility tier and payout multiplier does Nahid Chowdhury qualif
2026-10-12 11:26:22 INFO     [app.modules.nl_query.agent.nodes.sql_generator] SQL generated — 506 chars in 1449 chunks (prompt 68824 chars, finish='stop').
2026-10-12 11:26:22 INFO     [app.modules.nl_query.agent.nodes.syntax_validator] Syntax validation passed.
2026-10-12 11:26:44 INFO     [app.modules.nl_query.agent.nodes.semantic_critic] Semantic critic: FAIL (attempt 1/1) — unrequested filter: tier.PYCOMCDE = '200'
2026-10-12 11:26:46 INFO     [app.modules.nl_query.knowledge_base.known_mistakes] Surfaced 3 known mistake(s) and 3 confirmed finding(s) for tables ['PYLFADUE', 'PYCODMAS', 'PYSUMOTH', 'PYBNSDTL', 'PYLEVMST', 'PYLFADTL', 'PYLEVPRO', 'PYEMPMAS', 'PYGRWHDR', 'PYASBECL', 'PYPCYCLE', 'PYHEDASN'].
2026-10-12 11:26:46 INFO     [app.modules.nl_query.agent.nodes.sql_generator] Regenerating SQL with semantic-critic feedback.
2026-10-12 11:26:46 INFO     [app.modules.nl_query.agent.nodes.sql_generator] Generating SQL via openai/gpt-oss-120b (retry=0, temperature=0.0, client=ChatOpenAI): What gratuity eligibility tier and payout multiplier does Nahid Chowdhury qualif
2026-10-12 11:26:50 INFO     [app.modules.nl_query.agent.nodes.sql_generator] SQL generated — 416 chars in 697 chunks (prompt 112780 chars, finish='stop').
2026-10-12 11:26:50 INFO     [app.modules.nl_query.agent.nodes.syntax_validator] Syntax validation passed.
2026-10-12 11:26:50 WARNING  [app.modules.nl_query.executor] Oracle SQL to execute:
SELECT "a"."PYCLSCDE" AS "GRATUITY_TIER_CODE", "a"."PYCLSDES" AS "GRATUITY_TIER_DESCRIPTION", "a"."MLTPLFAC" AS "PAYOUT_MULTIPLIER" FROM "ORBHRM"."PYEMPMAS" "e" JOIN "ORBHRM"."PYASBECL" "a" ON "a"."PYMINPRD" <= FLOOR((SYSDATE - "e"."PYJOCODE") / 365) AND "a"."PYMAXPRD" >= FLOOR((SYSDATE - "e"."PYJOCODE") / 365) WHERE "e"."PYCOMCDE" = '200' AND UPPER("e"."PYEMPNAM") LIKE '%NAHID%' AND UPPER("e"."PYEMPNAM") LIKE '%CHOWDHURY%'
2026-10-12 11:26:50 INFO     [app.modules.nl_query.executor] Oracle query done in 159ms — 4 rows.
2026-10-12 11:27:02 INFO     [app.core.security] Fetched 2 JWKS signing key(s) from Keycloak (kids=['JwFN7oDEhhVuzEa8_ySXGLhTuxEGPoX8xre0C8B2eQI', 'cN-URMwg2qjY8i5ewhaDUBv-jh-MqVRhzAOBYltszOA']).
```
#### **61. "Do contract employees get a different Provident Fund contribution rate than permanent staff?"**
```sql
-- ============================================================================
-- Employer PF contribution % by employee type (confirmed/permanent vs.
-- contractual) — answers "do contractors get the same PF benefit as
-- permanent staff."
-- ============================================================================
SELECT
    PYCLSDES              AS eligibility_class,
    PYCONFLG               AS confirmation_status,     -- C = confirmed, P = probational
    PYEMPTYP                AS employee_type_code,
    ERPERCNT                AS employer_contribution_pct
FROM PYASBECL
WHERE PYCOMCDE = '200'
  AND PYERDDCD IN ('ER016', 'DD014')   -- employer/employee PF contribution codes specifically
ORDER BY ERPERCNT DESC;
```
- **Total Rows Returned:**  rows
- **Total Columns Returned:**  columns 
- **Sample Data Row:** ` `

Generated Query: 
```sql
SELECT
  ty."PYCODDES" AS "EMPLOYEE_TYPE",
  ROUND(AVG(pf."TOTPFAMT"), 2) AS "AVG_PF_CONTRIBUTION"
FROM orbhrm."PYEMPMAS" e
JOIN orbhrm."PYFNDPRF" pf
  ON e."PYEMPCDE" = pf."PYEMPCDE"
  AND e."PYCOMCDE" = pf."PYCOMCDE"
JOIN orbhrm."PYCODMAS" ty
  ON ty."PYHDRCDE" = 'TY'
  AND ty."PYCOMCDE" = '999'
  AND ty."PYHDRCDE" || ty."PYSOFCDE" = e."PYEMPTYP"
WHERE pf."EANMONTH" = '00'
GROUP BY ty."PYCODDES"
ORDER BY ty."PYCODDES";
```
- **Total Rows Returned:**  rows
- **Total Columns Returned:**  columns 
- **Sample Data Row:** ` `
CLI: 
```shell 
INFO:     127.0.0.1:53550 - "GET /api/v1/notifications/unread-count HTTP/1.1" 200 OK
2026-10-12 11:29:12 INFO     [app.modules.nl_query.intent.classifier] Intent decision | route=sql_query relation=new_topic source=verifier escalations=lightweight_timeout notes=- light=granite4.1:3b:timeout:12528ms verifier=openai/gpt-oss-20b:valid:11097ms prompt=intent-v4
2026-10-12 11:29:13 INFO     [app.modules.nl_query.context_builder] Table selection: 24 tables via fusion (document=30, heading=30, lexical=12) for: Do contract employees get a different Provident Fund contribution rate than perm
2026-10-12 11:29:14 INFO     [app.modules.nl_query.schema_graph] AGE join paths deduplicated: 100 edge(s) -> 10 unique for tables ['PYFNDPRF', 'PYEMPMAS', 'PYSUMATN_LOG', 'PYLATDTL', 'PYGRWHDR', 'PYATNYER', 'PYLEVBAL', 'PYASBECL', 'PYDLYATN', 'PYATNLOG', 'PYATTSFT', 'PYCSTALL'].
2026-10-12 11:29:21 INFO     [app.modules.nl_query.table_reranker] Re-rank promoted ['PYCODMAS'] into the context for: Do contract employees get a different Provident Fund contribution rate
2026-10-12 11:29:23 INFO     [app.modules.nl_query.knowledge_base.known_mistakes] Surfaced 3 known mistake(s) and 3 confirmed finding(s) for tables ['PYFNDPRF', 'PYEMPMAS', 'PYSUMATN_LOG', 'PYLATDTL', 'PYGRWHDR', 'PYATNYER', 'PYLEVBAL', 'PYDLYATN', 'PYATNLOG', 'PYATTSFT', 'PYCSTALL', 'PYCODMAS'].
2026-10-12 11:29:23 INFO     [app.modules.nl_query.agent.nodes.sql_generator] Generating SQL via openai/gpt-oss-120b (retry=0, temperature=0.0, client=ChatOpenAI): Do contract employees get a different Provident Fund contribution rate than perm
2026-10-12 11:29:46 INFO     [app.modules.nl_query.agent.nodes.sql_generator] SQL generated — 424 chars in 624 chunks (prompt 74689 chars, finish='stop').
2026-10-12 11:29:46 INFO     [app.modules.nl_query.agent.nodes.syntax_validator] Syntax validation passed.
2026-10-12 11:31:00 INFO     [app.modules.nl_query.agent.nodes.semantic_critic] Semantic critic: pass.
2026-10-12 11:31:00 WARNING  [app.modules.nl_query.executor] Oracle SQL to execute:
SELECT "ty"."PYCODDES" AS "EMPLOYEE_TYPE", ROUND(AVG("pf"."TOTPFAMT"), 2) AS "AVG_PF_CONTRIBUTION" FROM "ORBHRM"."PYEMPMAS" "e" JOIN "ORBHRM"."PYFNDPRF" "pf" ON "e"."PYEMPCDE" = "pf"."PYEMPCDE" AND "e"."PYCOMCDE" = "pf"."PYCOMCDE" JOIN "ORBHRM"."PYCODMAS" "ty" ON "ty"."PYHDRCDE" = 'TY' AND "ty"."PYCOMCDE" = '999' AND "ty"."PYHDRCDE" || "ty"."PYSOFCDE" = "e"."PYEMPTYP" WHERE "pf"."EANMONTH" = '00' GROUP BY "ty"."PYCODDES" ORDER BY "ty"."PYCODDES"
2026-10-12 11:31:00 INFO     [app.modules.nl_query.executor] Oracle query done in 317ms — 1 rows.
```
#### **62. "What training has a named employee done, and has he been sent abroad for anything?"** - PASS
```sql
-- ============================================================================
-- Full training/course history for a named employee, oldest first, with
-- an explicit flag for overseas training since that's a common HR ask
-- ("who have we invested in sending abroad").
-- ============================================================================
WITH target_employee AS (
    SELECT PYEMPCDE, PYEMPNAM
    FROM PYEMPMAS
    WHERE PYCOMCDE = '200'
      AND UPPER(TRIM(PYEMPNAM)) = UPPER(:employee_name)
)
SELECT
    te.PYEMPNAM                            AS employee_name,
    tr.PYCRSTYP                            AS course_type,        -- T=Training, O=Overseas/OJT, W=Workshop
    tr.PYCRSDES                            AS course_code,
    tr.PYCRSPLC                            AS location,
    tr.PYSTRDTE                            AS start_date,
    tr.PYENDDTE                            AS end_date,
    tr.PYOBTMRK || '/' || tr.PYTOTMRK      AS marks,               -- e.g. '85/100', NULL if not assessed
    CASE
        WHEN UPPER(tr.PYCRSPLC) NOT LIKE '%DHAKA%'
         AND tr.PYCRSPLC IS NOT NULL
        THEN 'Yes'
        ELSE 'No'
    END                                     AS looks_like_overseas_or_out_of_town
FROM target_employee te
JOIN PYTRNBAK tr
    ON tr.PYEMPCDE = te.PYEMPCDE
ORDER BY tr.PYSTRDTE;
```
- **Total Rows Returned:**  rows
- **Total Columns Returned:**  columns 
- **Sample Data Row:** ` `

Generated Query: 
```sql
SELECT
  "t"."PYCRSDES" AS "TRAINING_DESCRIPTION",
  "t"."PYSTRDTE" AS "TRAINING_START_DATE",
  "t"."PYENDDTE" AS "TRAINING_END_DATE",
  "t"."PYCRSORG" AS "TRAINING_PROVIDER",
  "t"."PYCRSTYP" AS "TRAINING_TYPE",
  "m"."PYCLIEN1" AS "ABROAD_CLIENT_CODE_1",
  "m"."PYCLIEN2" AS "ABROAD_CLIENT_CODE_2",
  "m"."PYCLIEN3" AS "ABROAD_CLIENT_CODE_3",
  "m"."PYAPPDTE" AS "MOVEMENT_DATE",
  "m"."PYOUTTIM" AS "OUT_TIME",
  "m"."PYINTIME" AS "IN_TIME",
  "m"."PYREASON" AS "MOVEMENT_REASON"
FROM orbhrm."PYTRNBAK" "t"
JOIN orbhrm."PYEMPMAS" "e"
  ON "e"."PYCOMCDE" = "t"."PYCOMCDE" AND "e"."PYEMPCDE" = "t"."PYEMPCDE"
LEFT JOIN orbhrm."PYMOVDTL" "m"
  ON "m"."PYCOMCDE" = "e"."PYCOMCDE" AND "m"."PYEMPCDE" = "e"."PYEMPCDE"
WHERE
  UPPER("e"."PYEMPNAM") LIKE '%SERAJUL%'
  AND UPPER("e"."PYEMPNAM") LIKE '%ISLAM%'
  AND UPPER("e"."PYEMPNAM") LIKE '%MD.%' /* matches the prefix “Mr. Md.” style name */
ORDER BY
  "t"."PYSTRDTE" ASC,
  "m"."PYAPPDTE" ASC
```
- **Total Rows Returned:**  rows
- **Total Columns Returned:**  columns 
- **Sample Data Row:** ` `

CLI: 
```shell 
INFO:     127.0.0.1:56951 - "GET /api/v1/nl-query/ea1c2e5e-cfd2-4395-a7f3-da73d2150dbd/suggestions?schema_name=orbhrm&limit=4 HTTP/1.1" 200 OK
2026-10-12 11:36:26 INFO     [app.modules.nl_query.intent.classifier] Intent decision | route=sql_query relation=new_topic source=verifier escalations=lightweight_timeout notes=- light=granite4.1:3b:timeout:12597ms verifier=openai/gpt-oss-20b:valid:6409ms prompt=intent-v4
INFO:     127.0.0.1:62489 - "GET /api/v1/notifications/unread-count HTTP/1.1" 200 OK
2026-10-12 11:36:38 INFO     [app.modules.nl_query.context_builder] Table selection: 24 tables via fusion (document=30, heading=30, lexical=7) for: What training has Mr. Md. Serajul Islam done, and has he been sent abroad for an
2026-10-12 11:36:38 INFO     [app.modules.nl_query.schema_graph] AGE path query for PYCODMAS <-> ABSENT_APPROVAL_APPLICATION hit the 20-row limit — re-resolving by hop bound so the shortest path cannot be truncated away.
2026-10-12 11:36:38 INFO     [app.modules.nl_query.schema_graph] AGE join paths deduplicated: 72 edge(s) -> 10 unique for tables ['PYTRNBAK', 'PYCODMAS', 'PYTEMLAT', 'ABSENT_APPROVAL_APPLICATION', 'PYPRFMAS', 'PYEXTCUR', 'PYHEDASN', 'PYLFADUE', 'PYMOVDTL', 'PYATNYER', 'PYPROMAS', 'PYLEVMST'].
2026-10-12 11:36:43 INFO     [app.modules.nl_query.table_reranker] Re-rank promoted ['PYEMPMAS'] into the context for: What training has Mr. Md. Serajul Islam done, and has he been sent abr
2026-10-12 11:36:46 INFO     [app.modules.nl_query.knowledge_base.known_mistakes] Surfaced 3 known mistake(s) and 3 confirmed finding(s) for tables ['PYCODMAS', 'PYTEMLAT', 'ABSENT_APPROVAL_APPLICATION', 'PYPRFMAS', 'PYEXTCUR', 'PYLFADUE', 'PYMOVDTL', 'PYATNYER', 'PYLEVMST', 'PYEMPMAS', 'PYTRNBAK', 'PYHEDASN'].
2026-10-12 11:36:46 INFO     [app.modules.nl_query.agent.nodes.sql_generator] Generating SQL via openai/gpt-oss-120b (retry=0, temperature=0.0, client=ChatOpenAI): What training has Mr. Md. Serajul Islam done, and has he been sent abroad for an
2026-10-12 11:36:53 INFO     [app.modules.nl_query.agent.nodes.sql_generator] SQL generated — 946 chars in 59 chunks (prompt 71574 chars, finish='stop').
2026-10-12 11:36:53 INFO     [app.modules.nl_query.agent.nodes.syntax_validator] Syntax validation passed.
INFO:     127.0.0.1:63095 - "GET /api/v1/notifications/unread-count HTTP/1.1" 200 OK
INFO:     127.0.0.1:51732 - "GET /api/v1/notifications/unread-count HTTP/1.1" 200 OK
INFO:     127.0.0.1:59987 - "GET /api/v1/notifications/unread-count HTTP/1.1" 200 OK
INFO:     127.0.0.1:54894 - "GET /api/v1/notifications/unread-count HTTP/1.1" 200 OK
2026-10-12 11:40:59 INFO     [app.modules.nl_query.agent.nodes.semantic_critic] Semantic critic: pass.
2026-10-12 11:40:59 WARNING  [app.modules.nl_query.executor] Oracle SQL to execute:
SELECT "t"."PYCRSDES" AS "TRAINING_DESCRIPTION", "t"."PYSTRDTE" AS "TRAINING_START_DATE", "t"."PYENDDTE" AS "TRAINING_END_DATE", "t"."PYCRSORG" AS "TRAINING_PROVIDER", "t"."PYCRSTYP" AS "TRAINING_TYPE", "m"."PYCLIEN1" AS "ABROAD_CLIENT_CODE_1", "m"."PYCLIEN2" AS "ABROAD_CLIENT_CODE_2", "m"."PYCLIEN3" AS "ABROAD_CLIENT_CODE_3", "m"."PYAPPDTE" AS "MOVEMENT_DATE", "m"."PYOUTTIM" AS "OUT_TIME", "m"."PYINTIME" AS "IN_TIME", "m"."PYREASON" AS "MOVEMENT_REASON" FROM "ORBHRM"."PYTRNBAK" "t" JOIN "ORBHRM"."PYEMPMAS" "e" ON "e"."PYCOMCDE" = "t"."PYCOMCDE" AND "e"."PYEMPCDE" = "t"."PYEMPCDE" LEFT JOIN "ORBHRM"."PYMOVDTL" "m" ON "m"."PYCOMCDE" = "e"."PYCOMCDE" AND "m"."PYEMPCDE" = "e"."PYEMPCDE" WHERE UPPER("e"."PYEMPNAM") LIKE '%SERAJUL%' AND UPPER("e"."PYEMPNAM") LIKE '%ISLAM%' AND UPPER("e"."PYEMPNAM") LIKE '%MD.%' /* matches the prefix “Mr. Md.” style name */ ORDER BY "t"."PYSTRDTE" ASC, "m"."PYAPPDTE" ASC
2026-10-12 11:41:00 INFO     [app.modules.nl_query.executor] Oracle query done in 506ms — 6 rows.
```
#### **63. "Which employees have never had any formal training on record?"** -  Doesn't Apply
```sql
-- ============================================================================
-- Active employees with zero rows in the training history table.
-- LEFT JOIN + IS NULL is the standard "find the ones with no match" pattern.
-- ============================================================================
SELECT
    e.PYEMPCDE          AS employee_code,
    e.PYEMPNAM           AS employee_name,
    e.PYJOINDT            AS date_joined
FROM PYEMPMAS e
LEFT JOIN PYTRNBAK tr
    ON tr.PYEMPCDE = e.PYEMPCDE
WHERE e.PYCOMCDE = '200'
  AND e.PYSTATUS = 'A'          -- active employees only; confirm 'A' is the right active-status code
  AND tr.PYEMPCDE IS NULL
ORDER BY e.PYJOINDT;             -- longest-tenured with no training first — usually the more urgent gap
```
- **Total Rows Returned:**  rows
- **Total Columns Returned:**  columns 
- **Sample Data Row:** ` `

Generated Query: 
```sql

```
- **Total Rows Returned:**  rows
- **Total Columns Returned:**  columns 
- **Sample Data Row:** ` `

CLI: 
```shell 

```
#### **64. "Is a named employee's salary currently on hold, and since when?"**
```sql
-- ============================================================================
-- Current salary-hold status for a named employee.
-- A hold is "currently active" if today falls in [PYEFFDTE, PYEXPDTE], where
-- a NULL PYEXPDTE means the hold is open-ended (never explicitly closed).
-- ============================================================================
WITH target_employee AS (
    SELECT PYEMPCDE, PYEMPNAM
    FROM PYEMPMAS
    WHERE PYCOMCDE = '200'
      AND UPPER(TRIM(PYEMPNAM)) = UPPER(:employee_name)
)
SELECT
    te.PYEMPNAM             AS employee_name,
    sh.PYHOLFLG               AS hold_type,        -- H = full hold, S = a variant (see caveat below)
    sh.PYEFFDTE                AS held_since,
    sh.PYEXPDTE                  AS held_until,      -- NULL = still open
    CASE WHEN sh.PYEXPDTE IS NULL THEN 'Yes — open-ended' ELSE 'No — has an end date' END
                                    AS is_indefinite_hold
FROM target_employee te
JOIN PYSALHLD sh
    ON sh.PYEMPCDE = te.PYEMPCDE
WHERE sh.PYEFFDTE <= SYSDATE
  AND (sh.PYEXPDTE IS NULL OR sh.PYEXPDTE >= SYSDATE)
ORDER BY sh.PYEFFDTE DESC;
```
- **Total Rows Returned:**  rows
- **Total Columns Returned:**  columns 
- **Sample Data Row:** ` `

Generated Query: 
```sql

```
- **Total Rows Returned:**  rows
- **Total Columns Returned:**  columns 
- **Sample Data Row:** ` `

CLI: 
```shell 

```
#### **65. "How many employees company-wide currently have their salary on hold?"** -  Test Query might be Wrong
```sql
-- ============================================================================
-- Headcount currently under an active salary hold, company-wide.
-- ============================================================================
SELECT COUNT(DISTINCT PYEMPCDE) AS employees_currently_on_hold
FROM PYSALHLD
WHERE PYEFFDTE <= SYSDATE
  AND (PYEXPDTE IS NULL OR PYEXPDTE >= SYSDATE);
```
- **Total Rows Returned:**  rows
- **Total Columns Returned:**  columns 
- **Sample Data Row:** ` `

Generated Query: 
```sql
SELECT
  COUNT(DISTINCT "e"."PYEMPCDE") AS "EMPLOYEES_WITH_SALARY_HOLD"
FROM orbhrm."PYSALHLD" "h"
JOIN orbhrm."PYEMPMAS" "e"
  ON "e"."PYCOMCDE" = "h"."PYCOMCDE" AND "e"."PYEMPCDE" = "h"."PYEMPCDE"
WHERE
  "e"."PYCOMCDE" = '200'
  AND UPPER("e"."PYSTATUS") IN (
    UPPER('ST001'),
    UPPER('ST002'),
    UPPER('ST003'),
    UPPER('ST008'),
    UPPER('ST009'),
    UPPER('ST011')
  )
```
- **Total Rows Returned:**  rows
- **Total Columns Returned:**  columns 
- **Sample Data Row:** ` `

CLI: 
```shell 
INFO:     127.0.0.1:53412 - "GET /api/v1/insights/?limit=10&offset=0 HTTP/1.1" 200 OK
INFO:     127.0.0.1:65020 - "GET /api/v1/nl-query/ea1c2e5e-cfd2-4395-a7f3-da73d2150dbd/suggestions?schema_name=orbhrm&limit=4 HTTP/1.1" 200 OK
2026-10-12 11:46:26 INFO     [app.modules.nl_query.intent.classifier] Intent decision | route=sql_query relation=new_topic source=verifier escalations=lightweight_timeout notes=- light=granite4.1:3b:timeout:12522ms verifier=openai/gpt-oss-20b:valid:5311ms prompt=intent-v4
2026-10-12 11:46:37 INFO     [app.modules.nl_query.context_builder] Table selection: 24 tables via fusion (document=30, heading=30, lexical=12) for: How many employees company-wide currently have their salary on hold?
2026-10-12 11:46:38 INFO     [app.modules.nl_query.schema_graph] AGE path query for ABSENT_APPROVAL_APPLICATION <-> PYLEVDTL hit the 20-row limit — re-resolving by hop bound so the shortest path cannot be truncated away.
2026-10-12 11:46:39 INFO     [app.modules.nl_query.schema_graph] AGE join paths deduplicated: 98 edge(s) -> 13 unique for tables ['PYLEVMST', 'PYEMPMAS', 'PYLEVBAL', 'PYERRLOG', 'ABSENT_APPROVAL_APPLICATION', 'PYGRWHDR', 'PYVRTRNS', 'PYLEVPRO', 'PYSALHLD', 'PYLEVDTL', 'PYATNLOG', 'PYLATDTL'].
2026-10-12 11:46:44 INFO     [app.modules.nl_query.knowledge_base.known_mistakes] Surfaced 3 known mistake(s) and 3 confirmed finding(s) for tables ['PYLEVMST', 'PYEMPMAS', 'PYLEVBAL', 'PYERRLOG', 'ABSENT_APPROVAL_APPLICATION', 'PYGRWHDR', 'PYVRTRNS', 'PYLEVPRO', 'PYLEVDTL', 'PYATNLOG', 'PYLATDTL', 'PYSALHLD'].
2026-10-12 11:46:44 INFO     [app.modules.nl_query.agent.nodes.sql_generator] Generating SQL via openai/gpt-oss-120b (retry=0, temperature=0.0, client=ChatOpenAI): How many employees company-wide currently have their salary on hold?
2026-10-12 11:46:50 INFO     [app.modules.nl_query.agent.nodes.sql_generator] SQL generated — 388 chars in 50 chunks (prompt 74340 chars, finish='stop').
2026-10-12 11:46:50 INFO     [app.modules.nl_query.agent.nodes.syntax_validator] Syntax validation passed.
2026-10-12 11:51:35 INFO     [app.core.datasource_pool] Closed connection pool for datasource ea1c2e5e-cfd2-4395-a7f3-da73d2150dbd
2026-10-12 11:51:35 INFO     [app.core.datasource_pool] Idle-pool reaper closed 1 unused datasource pool(s).
2026-10-12 11:53:59 INFO     [app.modules.nl_query.agent.nodes.semantic_critic] Semantic critic: pass.
2026-10-12 11:53:59 WARNING  [app.modules.nl_query.executor] Oracle SQL to execute:
SELECT COUNT(DISTINCT "e"."PYEMPCDE") AS "EMPLOYEES_WITH_SALARY_HOLD" FROM "ORBHRM"."PYSALHLD" "h" JOIN "ORBHRM"."PYEMPMAS" "e" ON "e"."PYCOMCDE" = "h"."PYCOMCDE" AND "e"."PYEMPCDE" = "h"."PYEMPCDE" WHERE "e"."PYCOMCDE" = '200' AND UPPER("e"."PYSTATUS") IN (UPPER('ST001'), UPPER('ST002'), UPPER('ST003'), UPPER('ST008'), UPPER('ST009'), UPPER('ST011'))
2026-10-12 11:53:59 INFO     [app.core.datasource_pool] Opened new oracle connection pool for datasource ea1c2e5e-cfd2-4395-a7f3-da73d2150dbd (min=1, max=10)
2026-10-12 11:54:00 INFO     [app.modules.nl_query.executor] Oracle query done in 358ms — 1 rows.
```
- **Total Rows Returned:**  rows
- **Total Columns Returned:**  columns 
- **Sample Data Row:** ` `
#### **66. "What tax bracket is a named employee in, based on their pay?"** -  FAIL
```sql
-- ============================================================================
-- APPROXIMATE tax bracket lookup for a named employee, using PYBASPAY
-- (base pay, annualized) as a stand-in for actual taxable income.
--
-- IMPORTANT CAVEAT: this ignores allowances, exemptions (PYTXDSMS/PYTXDSPB),
-- and investment rebates (PYTXREBT) that would move an employee's *real*
-- taxable income up or down relative to base pay alone. Treat this as a
-- rough estimate, not the number to hand to Finance for an actual filing.
-- ============================================================================
WITH target_employee AS (
    SELECT
        PYEMPCDE,
        PYEMPNAM,
        PYEMPSEX,                          -- slab table is gender-conditional
        PYEMPDOB,
        PYBASPAY * 12 AS approx_annual_income   -- crude annualization of monthly base pay
    FROM PYEMPMAS
    WHERE PYCOMCDE = '200'
      AND UPPER(TRIM(PYEMPNAM)) = UPPER(:employee_name)
),
employee_age AS (
    SELECT te.*, TRUNC(MONTHS_BETWEEN(SYSDATE, te.PYEMPDOB) / 12) AS age
    FROM target_employee te
)
SELECT
    ea.PYEMPNAM                AS employee_name,
    ea.approx_annual_income,
    slab.PYSERIAL               AS slab_number,
    slab.PYLWERSL                 AS slab_lower_bound,
    slab.PYUPERSL                   AS slab_upper_bound,
    slab.PYSLPPER                     AS tax_percent_in_this_slab
FROM employee_age ea
JOIN PYTXSLST slab
    ON  slab.PYTAXSEX = ea.PYEMPSEX
    -- Prefer the age-conditional senior-citizen slab set if the employee
    -- qualifies (age >= the slab's threshold); otherwise fall through to
    -- the standard slab set (PYTAXAGE IS NULL).
    AND (slab.PYTAXAGE IS NULL OR ea.age >= slab.PYTAXAGE)
    AND slab.PYEFFDTE <= SYSDATE
    AND (slab.PYEXPDTE IS NULL OR slab.PYEXPDTE >= SYSDATE)
    AND ea.approx_annual_income BETWEEN slab.PYLWERSL AND slab.PYUPERSL
ORDER BY slab.PYSERIAL;
```
- **Total Rows Returned:**  rows
- **Total Columns Returned:**  columns 
- **Sample Data Row:** ` `

Generated Query: 
```sql
SELECT
  e."PYEMPCDE",
  e."PYEMPNAM",
  sl."PYLWERSL" AS "LOWER_INCOME_LIMIT",
  sl."PYUPERSL" AS "UPPER_INCOME_LIMIT",
  sl."PYSLPPER" AS "TAX_PERCENTAGE"
FROM orbhrm."PYEMPMAS" e
JOIN (
  SELECT
    "PYEMPCDE",
    SUM(CASE WHEN UPPER("PYTAXSTS") = UPPER('Y') THEN "PYTAXAMT" ELSE 0 END) AS taxable_income
  FROM orbhrm."PYTAXDTL"
  WHERE
    "PYCOMCDE" = '200'
  GROUP BY
    "PYEMPCDE"
) ti
  ON ti."PYEMPCDE" = e."PYEMPCDE"
JOIN orbhrm."PYTXSLST" sl
  ON ti.taxable_income BETWEEN sl."PYLWERSL" AND sl."PYUPERSL"
  AND sl."PYCOMCDE" = '200'
  AND SYSDATE BETWEEN sl."PYEFFDTE" AND sl."PYEXPDTE"
WHERE
  UPPER(e."PYEMPNAM") LIKE '%NAHID%' AND UPPER(e."PYEMPNAM") LIKE '%CHOWDHURY%'
FETCH FIRST 1 ROWS ONLY
```
- **Total Rows Returned:**  rows
- **Total Columns Returned:**  columns 
- **Sample Data Row:** ` `
CLI: 
```shell 

```
#### **67. "How much tax did the company remit to the tax authority in a given year?"**
```sql
-- ============================================================================
-- Total tax remitted to the tax authority for a given calendar/salary year.
-- Company-level, not per-employee — PYTXPMTR has no PYEMPCDE column.
-- ============================================================================
SELECT
    S_TAXYAR             AS salary_year,
    COUNT(*)               AS number_of_payments,
    SUM(TXPDAMNT)             AS total_tax_paid
FROM PYTXPMTR
WHERE S_TAXYAR = :year          -- e.g. 2024
GROUP BY S_TAXYAR;
```
- **Total Rows Returned:**  rows
- **Total Columns Returned:**  columns 
- **Sample Data Row:** ` `

Generated Query: 
```sql
SELECT
  e."PYEMPCDE",
  e."PYEMPNAM",
  sl."PYLWERSL" AS "LOWER_INCOME_LIMIT",
  sl."PYUPERSL" AS "UPPER_INCOME_LIMIT",
  sl."PYSLPPER" AS "TAX_PERCENTAGE"
FROM orbhrm."PYEMPMAS" e
JOIN (
  SELECT
    "PYEMPCDE",
    SUM(CASE WHEN UPPER("PYTAXSTS") = UPPER('Y') THEN "PYTAXAMT" ELSE 0 END) AS taxable_income
  FROM orbhrm."PYTAXDTL"
  WHERE "PYCOMCDE" = '200'
  GROUP BY "PYEMPCDE"
) ti ON ti."PYEMPCDE" = e."PYEMPCDE"
JOIN orbhrm."PYTXSLST" sl
  ON ti.taxable_income BETWEEN sl."PYLWERSL" AND sl."PYUPERSL"
  AND sl."PYCOMCDE" = '200'
  AND SYSDATE BETWEEN sl."PYEFFDTE" AND sl."PYEXPDTE"
WHERE UPPER(e."PYEMPNAM") LIKE '%NAHID%'
  AND UPPER(e."PYEMPNAM") LIKE '%CHOWDHURY%'
FETCH FIRST 1 ROW ONLY
```
- **Total Rows Returned:**  rows
- **Total Columns Returned:**  columns 
- **Sample Data Row:** ` `

CLI: 
```shell 
INFO:     127.0.0.1:54233 - "GET /api/v1/nl-query/ea1c2e5e-cfd2-4395-a7f3-da73d2150dbd/suggestions?schema_name=orbhrm&limit=4 HTTP/1.1" 200 OK
2026-10-12 12:02:40 INFO     [app.modules.nl_query.intent.classifier] Intent decision | route=sql_query relation=new_topic source=verifier escalations=lightweight_timeout notes=- light=granite4.1:3b:timeout:12519ms verifier=openai/gpt-oss-20b:valid:5878ms prompt=intent-v4
2026-10-12 12:02:51 INFO     [app.modules.nl_query.context_builder] Table selection: 24 tables via fusion (document=30, heading=30, lexical=12) for: What tax bracket is Nahid Chowdhury in, based on their pay?
2026-10-12 12:02:52 INFO     [app.modules.nl_query.schema_graph] AGE join paths deduplicated: 20 edge(s) -> 5 unique for tables ['PYTAXDTL', 'PYTXSLST', 'PYTXEMHS', 'PYTXAMST', 'PYTXDSPB', 'PYTXDSMS', 'PYCODMAS', 'PYTXPMTR', 'PYTXREBT', 'PYCMPDEF', 'PYBNSDTL', 'PYCSTALL'].
2026-10-12 12:02:54 INFO     [app.modules.nl_query.table_reranker] Re-rank promoted ['PYEMPMAS'] into the context for: What tax bracket is Nahid Chowdhury in, based on their pay?
2026-10-12 12:02:56 INFO     [app.modules.nl_query.knowledge_base.known_mistakes] Surfaced 3 known mistake(s) and 3 confirmed finding(s) for tables ['PYTAXDTL', 'PYTXEMHS', 'PYCODMAS', 'PYBNSDTL', 'PYCSTALL', 'PYEMPMAS', 'PYTXSLST', 'PYTXAMST', 'PYTXDSPB', 'PYTXDSMS', 'PYTXPMTR', 'PYTXREBT'].
2026-10-12 12:02:57 INFO     [app.modules.nl_query.agent.nodes.sql_generator] Generating SQL via openai/gpt-oss-120b (retry=0, temperature=0.0, client=ChatOpenAI): What tax bracket is Nahid Chowdhury in, based on their pay?
2026-10-12 12:03:03 INFO     [app.modules.nl_query.agent.nodes.sql_generator] SQL generated — 484 chars in 112 chunks (prompt 59351 chars, finish='stop').
2026-10-12 12:03:03 INFO     [app.modules.nl_query.agent.nodes.syntax_validator] Syntax validation passed.
INFO:     127.0.0.1:59121 - "GET /api/v1/notifications/unread-count HTTP/1.1" 200 OK
INFO:     127.0.0.1:57660 - "GET /api/v1/chat/conversations?limit=21 HTTP/1.1" 200 OK
INFO:     127.0.0.1:58730 - "GET /api/v1/nl-query/ea1c2e5e-cfd2-4395-a7f3-da73d2150dbd/suggestions?schema_name=orbhrm&limit=4 HTTP/1.1" 200 OK
INFO:     127.0.0.1:62690 - "GET /api/v1/insights/?limit=10&offset=0 HTTP/1.1" 200 OK
2026-10-12 12:03:57 INFO     [app.modules.nl_query.agent.nodes.semantic_critic] Semantic critic: FAIL (attempt 1/1) — Unrequested filter: join to PYCODMAS st with status and company code conditions not requested by question.
2026-10-12 12:04:00 INFO     [app.modules.nl_query.knowledge_base.known_mistakes] Surfaced 3 known mistake(s) and 3 confirmed finding(s) for tables ['PYTAXDTL', 'PYTXEMHS', 'PYCODMAS', 'PYBNSDTL', 'PYCSTALL', 'PYEMPMAS', 'PYTXSLST', 'PYTXAMST', 'PYTXDSPB', 'PYTXDSMS', 'PYTXPMTR', 'PYTXREBT'].
2026-10-12 12:04:00 INFO     [app.modules.nl_query.agent.nodes.sql_generator] Regenerating SQL with semantic-critic feedback.
2026-10-12 12:04:00 INFO     [app.modules.nl_query.agent.nodes.sql_generator] Generating SQL via openai/gpt-oss-120b (retry=0, temperature=0.0, client=ChatOpenAI): What tax bracket is Nahid Chowdhury in, based on their pay?
2026-10-12 12:04:08 INFO     [app.modules.nl_query.agent.nodes.sql_generator] SQL generated — 723 chars in 194 chunks (prompt 91321 chars, finish='stop').
2026-10-12 12:04:08 INFO     [app.modules.nl_query.agent.nodes.syntax_validator] Syntax validation passed.
2026-10-12 12:04:33 INFO     [app.modules.nl_query.agent.nodes.semantic_critic] Semantic critic: pass.
2026-10-12 12:04:33 INFO     [app.modules.nl_query.agent.nodes.semantic_critic] Semantic critic re-check: revision CONFIRMED fixed (1 finding(s)).
2026-10-12 12:04:33 INFO     [app.modules.nl_query.knowledge_base.known_mistakes] Recorded 1 confirmed critic finding(s) for ea1c2e5e-cfd2-4395-a7f3-da73d2150dbd/orbhrm.
2026-10-12 12:04:33 WARNING  [app.modules.nl_query.executor] Oracle SQL to execute:
SELECT "s"."PYSLPPER" AS "TAX_PERCENTAGE", "s"."PYLWERSL" AS "LOWER_INCOME_BOUND", "s"."PYUPERSL" AS "UPPER_INCOME_BOUND" FROM "ORBHRM"."PYEMPMAS" "e" JOIN (SELECT "t"."PYEMPCDE", MAX("t"."PYTAXYAR") AS "LATEST_YEAR", MAX("t"."PYTAXMON") AS "LATEST_MONTH" FROM "ORBHRM"."PYTXEMHS" "t" GROUP BY "t"."PYEMPCDE") "latest" ON "latest"."PYEMPCDE" = "e"."PYEMPCDE" JOIN "ORBHRM"."PYTXEMHS" "tx" ON "tx"."PYEMPCDE" = "e"."PYEMPCDE" AND "tx"."PYTAXYAR" = "latest"."LATEST_YEAR" AND "tx"."PYTAXMON" = "latest"."LATEST_MONTH" JOIN "ORBHRM"."PYTXSLST" "s" ON "tx"."PYTXPYAM" BETWEEN "s"."PYLWERSL" AND "s"."PYUPERSL" WHERE UPPER("e"."PYEMPNAM") LIKE '%NAHID%' AND UPPER("e"."PYEMPNAM") LIKE '%CHOWDHURY%'
2026-10-12 12:04:37 INFO     [app.modules.nl_query.executor] Oracle query done in 4025ms — 0 rows.
2026-10-12 12:04:37 INFO     [app.modules.nl_query.agent.nodes.sql_executor] Joined query returned 0 rows — retrying once with a join hint (attempt 1/1).
2026-10-12 12:04:39 INFO     [app.modules.nl_query.knowledge_base.known_mistakes] Surfaced 3 known mistake(s) and 3 confirmed finding(s) for tables ['PYTAXDTL', 'PYTXEMHS', 'PYCODMAS', 'PYBNSDTL', 'PYCSTALL', 'PYEMPMAS', 'PYTXSLST', 'PYTXAMST', 'PYTXDSPB', 'PYTXDSMS', 'PYTXPMTR', 'PYTXREBT'].
2026-10-12 12:04:40 INFO     [app.modules.nl_query.agent.nodes.sql_generator] Regenerating after an empty joined result for: What tax bracket is Nahid Chowdhury in, based on their pay?
2026-10-12 12:04:40 INFO     [app.modules.nl_query.agent.nodes.sql_generator] Regenerating SQL with semantic-critic feedback.
2026-10-12 12:04:40 INFO     [app.modules.nl_query.agent.nodes.sql_generator] Generating SQL via openai/gpt-oss-120b (retry=0, temperature=0.0, client=ChatOpenAI): What tax bracket is Nahid Chowdhury in, based on their pay?
2026-10-12 12:04:45 INFO     [app.modules.nl_query.agent.nodes.sql_generator] SQL generated — 586 chars in 291 chunks (prompt 91993 chars, finish='stop').
2026-10-12 12:04:45 WARNING  [app.modules.nl_query.agent.nodes.syntax_validator] Hallucinated column(s) detected (attempt 1): These columns don't exist in the schema: h.PYTXYAR, h.PYTXYAR, s.PYTXYAR. Double-check the DDL above — do not invent column names. | sql=SELECT
  e."PYEMPCDE" AS "EMPLOYEE_CODE",
  e."PYEMPNAM" AS "EMPLOYEE_NAME",
  s."PYLWERSL" AS "INCOME_LOWER_BOUND",
  s
2026-10-12 12:04:47 INFO     [app.modules.nl_query.knowledge_base.known_mistakes] Surfaced 3 known mistake(s) and 3 confirmed finding(s) for tables ['PYTAXDTL', 'PYTXEMHS', 'PYCODMAS', 'PYBNSDTL', 'PYCSTALL', 'PYEMPMAS', 'PYTXSLST', 'PYTXAMST', 'PYTXDSPB', 'PYTXDSMS', 'PYTXPMTR', 'PYTXREBT'].
2026-10-12 12:04:47 INFO     [app.modules.nl_query.agent.nodes.sql_generator] SQL retry 1/3 for: What tax bracket is Nahid Chowdhury in, based on their pay? | error: These columns don't exist in the schema: h.PYTXYAR, h.PYTXYAR, s.PYTXYAR. Double-check the DDL above — do not invent col
2026-10-12 12:04:47 INFO     [app.modules.nl_query.agent.nodes.sql_generator] Regenerating after an empty joined result for: What tax bracket is Nahid Chowdhury in, based on their pay?
2026-10-12 12:04:47 INFO     [app.modules.nl_query.agent.nodes.sql_generator] Regenerating SQL with semantic-critic feedback.
2026-10-12 12:04:47 INFO     [app.modules.nl_query.agent.nodes.sql_generator] Generating SQL via openai/gpt-oss-120b (retry=1, temperature=0.0, client=ChatOpenAI): What tax bracket is Nahid Chowdhury in, based on their pay?
2026-10-12 12:04:53 INFO     [app.modules.nl_query.agent.nodes.sql_generator] SQL generated — 581 chars in 424 chunks (prompt 92235 chars, finish='stop').
2026-10-12 12:04:53 WARNING  [app.modules.nl_query.agent.nodes.syntax_validator] Hallucinated column(s) detected (attempt 2): These columns don't exist in the schema: h.PYTXYAR, s.PYTAXYAR, s.S_TAXMON. Double-check the DDL above — do not invent column names. | sql=SELECT
  s."PYSLPPER" AS "TAX_BRACKET_PERCENT",
  s."PYLWERSL" AS "LOWER_INCOME_BOUND",
  s."PYUPERSL" AS "UPPER_INCOME_
2026-10-12 12:04:55 INFO     [app.modules.nl_query.knowledge_base.known_mistakes] Surfaced 3 known mistake(s) and 3 confirmed finding(s) for tables ['PYTAXDTL', 'PYTXEMHS', 'PYCODMAS', 'PYBNSDTL', 'PYCSTALL', 'PYEMPMAS', 'PYTXSLST', 'PYTXAMST', 'PYTXDSPB', 'PYTXDSMS', 'PYTXPMTR', 'PYTXREBT'].
2026-10-12 12:04:56 INFO     [app.modules.nl_query.agent.nodes.sql_generator] SQL retry 2/3 for: What tax bracket is Nahid Chowdhury in, based on their pay? | error: These columns don't exist in the schema: h.PYTXYAR, s.PYTAXYAR, s.S_TAXMON. Double-check the DDL above — do not invent c
2026-10-12 12:04:56 INFO     [app.modules.nl_query.agent.nodes.sql_generator] Regenerating after an empty joined result for: What tax bracket is Nahid Chowdhury in, based on their pay?
2026-10-12 12:04:56 INFO     [app.modules.nl_query.agent.nodes.sql_generator] Regenerating SQL with semantic-critic feedback.
2026-10-12 12:04:56 INFO     [app.modules.nl_query.agent.nodes.sql_generator] Generating SQL via openai/gpt-oss-120b (retry=2, temperature=0.0, client=ChatOpenAI): What tax bracket is Nahid Chowdhury in, based on their pay?
2026-10-12 12:05:03 INFO     [app.modules.nl_query.agent.nodes.sql_generator] SQL generated — 699 chars in 397 chunks (prompt 92237 chars, finish='stop').
2026-10-12 12:05:03 INFO     [app.modules.nl_query.agent.nodes.syntax_validator] Syntax validation passed.
2026-10-12 12:05:03 WARNING  [app.modules.nl_query.executor] Oracle SQL to execute:
SELECT "e"."PYEMPCDE", "e"."PYEMPNAM", "sl"."PYLWERSL" AS "LOWER_INCOME_LIMIT", "sl"."PYUPERSL" AS "UPPER_INCOME_LIMIT", "sl"."PYSLPPER" AS "TAX_PERCENTAGE" FROM "ORBHRM"."PYEMPMAS" "e" JOIN (SELECT "PYEMPCDE", SUM(CASE WHEN UPPER("PYTAXSTS") = UPPER('Y') THEN "PYTAXAMT" ELSE 0 END) AS "taxable_income" FROM "ORBHRM"."PYTAXDTL" WHERE "PYCOMCDE" = '200' GROUP BY "PYEMPCDE") "ti" ON "ti"."PYEMPCDE" = "e"."PYEMPCDE" JOIN "ORBHRM"."PYTXSLST" "sl" ON "ti"."taxable_income" BETWEEN "sl"."PYLWERSL" AND "sl"."PYUPERSL" AND "sl"."PYCOMCDE" = '200' AND SYSDATE BETWEEN "sl"."PYEFFDTE" AND "sl"."PYEXPDTE" WHERE UPPER("e"."PYEMPNAM") LIKE '%NAHID%' AND UPPER("e"."PYEMPNAM") LIKE '%CHOWDHURY%' FETCH FIRST 1 ROWS ONLY
2026-10-12 12:05:04 INFO     [app.modules.nl_query.executor] Oracle query done in 1456ms — 0 rows.
```
#### **68. "What leave types is a named employee even eligible to apply for, under their assigned leave rule?"** - PASS
```sql
-- ============================================================================
-- Leave types permitted under a named employee's assigned leave rule.
-- PYEMPMAS.PYLEVRUL is the rule code; PYLEVDEF lists which leave codes
-- (PYLEVCDE) are valid under each rule.
-- ============================================================================
WITH target_employee AS (
    SELECT PYEMPCDE, PYEMPNAM, PYLEVRUL
    FROM PYEMPMAS
    WHERE PYCOMCDE = '200'
      AND UPPER(TRIM(PYEMPNAM)) = UPPER(:employee_name)
)
SELECT
    te.PYEMPNAM              AS employee_name,
    te.PYLEVRUL                AS leave_rule_code,
    def.PYLEVCDE                 AS permitted_leave_code,     -- e.g. 'LV001' — raw code, see caveat
    def.PYNEGCHK                   AS blocks_negative_balance,
    def.PYLNKLEV                     AS falls_back_to_leave_code
FROM target_employee te
JOIN PYLEVDEF def
    ON def.RULECODE = te.PYLEVRUL
   AND def.COMPCODE = '200'
ORDER BY def.PYLEVCDE;
```
- **Total Rows Returned:**  rows
- **Total Columns Returned:**  columns 
- **Sample Data Row:** ` `

Generated Query: 
```sql
SELECT
  d."PYLEVCDE" AS "LEAVE_CODE",
  cm."PYCODDES" AS "LEAVE_DESCRIPTION"
FROM orbhrm."PYEMPMAS" e
JOIN orbhrm."PYLEVDEF" d
  ON d."RULECODE" = e."PYLEVRUL"
  AND d."COMPCODE" = e."PYCOMCDE"
JOIN orbhrm."PYCODMAS" cm
  ON cm."PYHDRCDE" = 'LV'
  AND cm."PYCOMCDE" = '999'
  AND cm."PYHDRCDE" || cm."PYSOFCDE" = d."PYLEVCDE"
WHERE
  UPPER(e."PYEMPNAM") LIKE '%NAHID%'
  AND UPPER(e."PYEMPNAM") LIKE '%CHOWDHURY%'
```
- **Total Rows Returned:**  rows
- **Total Columns Returned:**  columns 
- **Sample Data Row:** ` `

CLI: 
```shell 
INFO:     127.0.0.1:65293 - "GET /api/v1/chat/conversations?limit=21 HTTP/1.1" 200 OK
2026-10-12 12:08:02 INFO     [app.modules.nl_query.intent.classifier] Intent decision | route=sql_query relation=new_topic source=verifier escalations=lightweight_timeout notes=- light=granite4.1:3b:timeout:12839ms verifier=openai/gpt-oss-20b:valid:3200ms prompt=intent-v4
2026-10-12 12:08:04 INFO     [app.modules.nl_query.context_builder] Table selection: 24 tables via fusion (document=30, heading=30, lexical=12) for: What leave types is Nahid Chowdhury even eligible to apply for, under their assi
2026-10-12 12:08:05 INFO     [app.modules.nl_query.schema_graph] AGE path query for PYLEVDTL <-> ABSENT_APPROVAL_APPLICATION hit the 20-row limit — re-resolving by hop bound so the shortest path cannot be truncated away.
2026-10-12 12:08:05 INFO     [app.modules.nl_query.schema_graph] AGE path query for PYLEVDTL <-> PYCODMAS hit the 20-row limit — re-resolving by hop bound so the shortest path cannot be truncated away.
2026-10-12 12:08:06 INFO     [app.modules.nl_query.schema_graph] AGE path query for ABSENT_APPROVAL_APPLICATION <-> PYCODMAS hit the 20-row limit — re-resolving by hop bound so the shortest path cannot be truncated away.
2026-10-12 12:08:06 INFO     [app.modules.nl_query.schema_graph] AGE join paths deduplicated: 54 edge(s) -> 11 unique for tables ['PYLEVDEF', 'PYLEVDTL', 'PYLEVMST', 'PYLEVAPR', 'ABSENT_APPROVAL_APPLICATION', 'PYLEVBAL', 'PYLEVPRO', 'PYLEVSTP', 'PYASBECL', 'PYCODMAS', 'PYHEDASN', 'PYLFADUE'].
2026-10-12 12:08:13 INFO     [app.modules.nl_query.table_reranker] Re-rank promoted ['PYEMPMAS'] into the context for: What leave types is Nahid Chowdhury even eligible to apply for, under 
2026-10-12 12:08:13 INFO     [app.modules.code_domains.retrieval] Value grounding: 2 code domain(s) ['LV@0.348', 'LT@0.338'], 0 resolved term(s) [], appended tables []
2026-10-12 12:08:15 INFO     [app.modules.nl_query.knowledge_base.known_mistakes] Surfaced 3 known mistake(s) and 3 confirmed finding(s) for tables ['PYLEVDTL', 'PYLEVMST', 'PYLEVAPR', 'ABSENT_APPROVAL_APPLICATION', 'PYLEVBAL', 'PYLEVPRO', 'PYCODMAS', 'PYLFADUE', 'PYEMPMAS', 'PYLEVDEF', 'PYLEVSTP', 'PYASBECL'].
2026-10-12 12:08:15 INFO     [app.modules.nl_query.agent.nodes.sql_generator] Generating SQL via openai/gpt-oss-120b (retry=0, temperature=0.0, client=ChatOpenAI): What leave types is Nahid Chowdhury even eligible to apply for, under their assi
2026-10-12 12:08:33 INFO     [app.modules.nl_query.agent.nodes.sql_generator] SQL generated — 480 chars in 298 chunks (prompt 76689 chars, finish='stop').
2026-10-12 12:08:33 INFO     [app.modules.nl_query.agent.nodes.syntax_validator] Syntax validation passed.
2026-10-12 12:09:23 INFO     [app.modules.nl_query.agent.nodes.semantic_critic] Semantic critic: FAIL (attempt 1/1) — Unrequested filter: company code '200' not mentioned in question
2026-10-12 12:09:25 INFO     [app.modules.nl_query.knowledge_base.known_mistakes] Surfaced 3 known mistake(s) and 3 confirmed finding(s) for tables ['PYLEVDTL', 'PYLEVMST', 'PYLEVAPR', 'ABSENT_APPROVAL_APPLICATION', 'PYLEVBAL', 'PYLEVPRO', 'PYCODMAS', 'PYLFADUE', 'PYEMPMAS', 'PYLEVDEF', 'PYLEVSTP', 'PYASBECL'].
2026-10-12 12:09:26 INFO     [app.modules.nl_query.agent.nodes.sql_generator] Regenerating SQL with semantic-critic feedback.
2026-10-12 12:09:26 INFO     [app.modules.nl_query.agent.nodes.sql_generator] Generating SQL via openai/gpt-oss-120b (retry=0, temperature=0.0, client=ChatOpenAI): What leave types is Nahid Chowdhury even eligible to apply for, under their assi
2026-10-12 12:09:42 INFO     [app.modules.nl_query.agent.nodes.sql_generator] SQL generated — 352 chars in 548 chunks (prompt 113276 chars, finish='stop').
2026-10-12 12:09:42 INFO     [app.modules.nl_query.agent.nodes.syntax_validator] Syntax validation passed.
2026-10-12 12:09:55 INFO     [app.modules.nl_query.agent.nodes.semantic_critic] Semantic critic: pass.
2026-10-12 12:09:55 INFO     [app.modules.nl_query.agent.nodes.semantic_critic] Semantic critic re-check: revision CONFIRMED fixed (1 finding(s)).
2026-10-12 12:09:55 INFO     [app.modules.nl_query.knowledge_base.known_mistakes] Recorded 1 confirmed critic finding(s) for ea1c2e5e-cfd2-4395-a7f3-da73d2150dbd/orbhrm.
2026-10-12 12:09:55 WARNING  [app.modules.nl_query.executor] Oracle SQL to execute:
SELECT "d"."PYLEVCDE" AS "LEAVE_CODE", "lt"."PYCODDES" AS "LEAVE_DESCRIPTION" FROM "ORBHRM"."PYEMPMAS" "e" JOIN "ORBHRM"."PYLEVDEF" "d" ON "d"."RULECODE" = "e"."PYLEVRUL" JOIN "ORBHRM"."PYCODMAS" "lt" ON "lt"."PYHDRCDE" = 'LT' AND "lt"."PYHDRCDE" || "lt"."PYSOFCDE" = "d"."PYLEVCDE" WHERE UPPER("e"."PYEMPNAM") LIKE '%NAHID%' AND UPPER("e"."PYEMPNAM") LIKE '%CHOWDHURY%'
2026-10-12 12:09:56 INFO     [app.modules.nl_query.executor] Oracle query done in 582ms — 0 rows.
2026-10-12 12:09:56 INFO     [app.modules.nl_query.agent.nodes.sql_executor] Joined query returned 0 rows — retrying once with a join hint (attempt 1/1).
2026-10-12 12:09:58 INFO     [app.modules.nl_query.knowledge_base.known_mistakes] Surfaced 3 known mistake(s) and 3 confirmed finding(s) for tables ['PYLEVDTL', 'PYLEVMST', 'PYLEVAPR', 'ABSENT_APPROVAL_APPLICATION', 'PYLEVBAL', 'PYLEVPRO', 'PYCODMAS', 'PYLFADUE', 'PYEMPMAS', 'PYLEVDEF', 'PYLEVSTP', 'PYASBECL'].
2026-10-12 12:09:58 INFO     [app.modules.nl_query.agent.nodes.sql_generator] Regenerating after an empty joined result for: What leave types is Nahid Chowdhury even eligible to apply for, under their assi
2026-10-12 12:09:58 INFO     [app.modules.nl_query.agent.nodes.sql_generator] Regenerating SQL with semantic-critic feedback.
2026-10-12 12:09:58 INFO     [app.modules.nl_query.agent.nodes.sql_generator] Generating SQL via openai/gpt-oss-120b (retry=0, temperature=0.0, client=ChatOpenAI): What leave types is Nahid Chowdhury even eligible to apply for, under their assi
2026-10-12 12:10:15 INFO     [app.modules.nl_query.agent.nodes.sql_generator] SQL generated — 414 chars in 418 chunks (prompt 114021 chars, finish='stop').
2026-10-12 12:10:16 INFO     [app.modules.nl_query.agent.nodes.syntax_validator] Syntax validation passed.
2026-10-12 12:10:16 WARNING  [app.modules.nl_query.executor] Oracle SQL to execute:
SELECT "d"."PYLEVCDE" AS "LEAVE_CODE", "cm"."PYCODDES" AS "LEAVE_DESCRIPTION" FROM "ORBHRM"."PYEMPMAS" "e" JOIN "ORBHRM"."PYLEVDEF" "d" ON "d"."RULECODE" = "e"."PYLEVRUL" AND "d"."COMPCODE" = "e"."PYCOMCDE" JOIN "ORBHRM"."PYCODMAS" "cm" ON "cm"."PYHDRCDE" = 'LV' AND "cm"."PYCOMCDE" = '999' AND "cm"."PYHDRCDE" || "cm"."PYSOFCDE" = "d"."PYLEVCDE" WHERE UPPER("e"."PYEMPNAM") LIKE '%NAHID%' AND UPPER("e"."PYEMPNAM") LIKE '%CHOWDHURY%'
2026-10-12 12:10:16 INFO     [app.modules.nl_query.executor] Oracle query done in 281ms — 4 rows.
```