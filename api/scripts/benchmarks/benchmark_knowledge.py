"""
scripts/benchmarks/benchmark_knowledge.py
──────────────────────────────────────────
The curated datasource knowledge for the two benchmark schemas — the same
three kinds of onboarding knowledge the ORBHRM registrations carry, so the
benchmark measures a CONFIGURED InsightX datasource, not a bare one:

  DIALECT        datasource_dialects row: `syntax_notes` (appended to the
                 engine's SQL notes) + `business_rules` (its own prompt section).
                 ORBHRM equivalent: scripts/seed_orbhrm_dialect.py.
  QUERY RULES    m3_query_rules rows: titled conventions with trigger tables,
                 injected when a selected table triggers them.
                 ORBHRM equivalent: the 20 rules on "HR Test DB Dump".
  LOOKUP TABLES  m3_code_lookup_sources declarations (flat id → label tables);
                 every row is annotated by the product's own row generator and
                 embedded, so question-time grounding can surface the exact
                 stored label ('top 250 rank', 'production companies').

WHERE THIS KNOWLEDGE COMES FROM — AND WHAT IT DELIBERATELY IS NOT
  Every statement below is a SCHEMA CONVENTION documented by the benchmark
  itself (the TPC-DS specification's table/column definitions; the IMDB/JOB
  schema and its lookup tables) or a measured fact about the loaded data
  (e.g. movie_info_idx.info contains non-numeric text, so casting it fails).
  It is what a data steward would write when onboarding these schemas.
  It is NOT derived from the eval questions. Rules may list a lookup
  table's vocabulary (info_type names, company_type kinds), the way ORBHRM's
  code domains list its codes, but no rule names a test case's filter
  combination, threshold, keyword, LIKE fragment, country code or year, and
  none contains a test case's reference SQL. Illustrative literals in the
  text were chosen so that they appear in no eval question. Conventions a question relies on
  (e.g. "the sale date, not the ship date") are stated once for the whole
  schema, the way ORBHRM's "Employed during a period" rule is.
"""

from __future__ import annotations

# ═════════════════════════════════════════════════════════════════════════════
# TPC-DS (bench_tpcds)
# ═════════════════════════════════════════════════════════════════════════════

TPCDS_SYNTAX = """\
  - PostgreSQL. Every table lives in schema bench_tpcds; always qualify it
    (bench_tpcds.store_sales). Identifiers are lowercase and unquoted.
  - Every column carries its table's prefix: ss_ store_sales, sr_ store_returns,
    cs_ catalog_sales, cr_ catalog_returns, ws_ web_sales, wr_ web_returns,
    inv_ inventory, d_ date_dim, t_ time_dim, i_ item, c_ customer,
    ca_ customer_address, cd_ customer_demographics, hd_ household_demographics,
    ib_ income_band, s_ store, w_ warehouse, sm_ ship_mode, p_ promotion,
    r_ reason, cc_ call_center, cp_ catalog_page, wp_ web_page, web_ web_site.
  - Money columns are NUMERIC(7,2). The only calendar column is
    date_dim.d_date (DATE); fact tables hold integer surrogate keys (*_sk),
    never dates or times.
  - Text values are stored with their original capitalisation ('Music',
    'Advanced Degree', 'U'); compare with = on the stored spelling."""

TPCDS_BUSINESS_RULES = """\
HOW THIS RETAIL WAREHOUSE IS BUILT (TPC-DS)
Three sales channels, each with a sales fact and a returns fact:
store (store_sales / store_returns), catalog (catalog_sales / catalog_returns)
and web (web_sales / web_returns), plus inventory. Every other table is a
dimension reached through a *_sk surrogate key.

THE MISTAKES THAT PRODUCE A WRONG NUMBER HERE
1. Filtering dates on a fact table. Facts have no date column: join the fact's
   date key to date_dim.d_date_sk and filter date_dim (d_year, d_moy 1-12,
   d_qoy 1-4, d_date, d_day_name, d_month_seq).
2. Using the wrong date key. Facts carry several date keys (sold, shipped,
   returned); use the one the question's event names, the sale date when it
   just says "sales in <period>".
3. Joining a return to its sale on one column. A return line reverses one
   sale line and matches it on BOTH the item and the ticket/order number.
4. Treating a surrogate key as an identifier. *_sk columns are for joins;
   when a question asks for an "item ID", "customer ID" or "store ID", show
   i_item_id / c_customer_id / s_store_id. One i_item_id can have several
   i_item_sk versions, so aggregate "per item ID" by i_item_id.
5. Mixing unit and line amounts. *_sales_price, *_list_price,
   *_wholesale_cost and *_coupon_amt are per-unit or per-line as named;
   *_ext_* columns are line totals (quantity × unit amount). Use exactly the
   measure the question names."""

TPCDS_RULES: list[dict] = [
    {
        "title": "Which date key a fact uses",
        "scope": "tables",
        "trigger_tables": ["store_sales", "store_returns", "catalog_sales", "catalog_returns",
                           "web_sales", "web_returns", "inventory"],
        "required_tables": ["date_dim"],
        "priority": 10,
        "rule_text": (
            "Date keys per fact (all reference date_dim.d_date_sk): store_sales.ss_sold_date_sk; "
            "store_returns.sr_returned_date_sk; catalog_sales.cs_sold_date_sk (sale) and "
            "cs_ship_date_sk (shipment); catalog_returns.cr_returned_date_sk; web_sales.ws_sold_date_sk "
            "(sale) and ws_ship_date_sk (shipment); web_returns.wr_returned_date_sk; inventory.inv_date_sk "
            "(the day the stock level was recorded). A question about when something was sold uses the "
            "sold key; about shipping uses the ship key; about returns uses the returned key."
        ),
    },
    {
        "title": "Time of day",
        "scope": "tables",
        "trigger_tables": ["time_dim"],
        "priority": 15,
        "rule_text": (
            "time_dim holds one row per second of the day: t_hour is 0-23 (24-hour clock), t_minute 0-59, "
            "t_second 0-59. Facts reference it through *_sold_time_sk / *_return_time_sk = t_time_sk. "
            "A clock interval becomes conditions on t_hour and t_minute."
        ),
    },
    {
        "title": "Billing, shipping, refunded and returning parties",
        "scope": "tables",
        "trigger_tables": ["catalog_sales", "web_sales", "catalog_returns", "web_returns"],
        "priority": 20,
        "rule_text": (
            "Catalog and web facts name two parties. Sales: *_bill_customer_sk / *_bill_addr_sk / "
            "*_bill_cdemo_sk / *_bill_hdemo_sk describe who was billed (the buyer); *_ship_* describe "
            "the recipient. Returns: *_refunded_* is who got the refund, *_returning_* who sent the item "
            "back. Use the party the question names; 'billing customer' or 'bought' means bill_*, "
            "'shipped to' means ship_*."
        ),
    },
    {
        "title": "A customer's current profile vs the sale's snapshot",
        "scope": "tables",
        "trigger_tables": ["customer", "customer_address", "customer_demographics",
                           "household_demographics"],
        "priority": 25,
        "rule_text": (
            "customer.c_current_addr_sk, c_current_cdemo_sk and c_current_hdemo_sk are the customer's "
            "CURRENT address and demographics. Sales facts also carry their own *_addr_sk / *_cdemo_sk / "
            "*_hdemo_sk recorded at the time of the sale. When the question says the customer's current "
            "address/profile, go through customer.c_current_*; when it describes the sale itself (the "
            "demographic profile on the sale), use the fact's own key."
        ),
    },
    {
        "title": "Households and income bands",
        "scope": "tables",
        "trigger_tables": ["household_demographics", "income_band"],
        "priority": 30,
        "rule_text": (
            "household_demographics.hd_dep_count is the number of dependents, hd_vehicle_count the "
            "number of vehicles, hd_buy_potential a text band. hd_income_band_sk references "
            "income_band, whose ib_lower_bound and ib_upper_bound give the yearly income range."
        ),
    },
    {
        "title": "Item attributes",
        "scope": "tables",
        "trigger_tables": ["item"],
        "priority": 35,
        "rule_text": (
            "item describes a product version: i_item_sk is the surrogate key, i_item_id the business "
            "item ID (shared by all versions of the same item). Product hierarchy: i_category -> "
            "i_class -> i_brand, each with an *_id integer twin (i_category_id, i_class_id, "
            "i_brand_id). i_manufact_id / i_manufact identify the manufacturer, i_manager_id the "
            "responsible manager, i_current_price the current list price."
        ),
    },
    {
        "title": "Calendar month sequence",
        "scope": "tables",
        "trigger_tables": ["date_dim"],
        "priority": 40,
        "rule_text": (
            "date_dim.d_month_seq numbers calendar months consecutively (one value per month), and "
            "d_week_seq numbers weeks. Use them for 'N consecutive months/weeks' ranges; use d_year, "
            "d_moy and d_qoy for named calendar periods."
        ),
    },
]

# Flat lookup tables a steward would declare (id -> label).
TPCDS_LOOKUPS = ["reason", "ship_mode"]

# ═════════════════════════════════════════════════════════════════════════════
# JOB / IMDB (bench_imdb)
# ═════════════════════════════════════════════════════════════════════════════

JOB_SYNTAX = """\
  - PostgreSQL. Every table lives in schema bench_imdb; always qualify it
    (bench_imdb.title). Identifiers are lowercase and unquoted; `name` and
    `title` are TABLE names here.
  - Every text column is TEXT/VARCHAR. LIKE is case-sensitive; write the
    pattern exactly as the question gives it.
  - movie_info.info, movie_info_idx.info and person_info.info are TEXT and
    are NOT all numeric (ratings sit next to malformed values such as
    '201010.0.3'), so CAST(... AS NUMERIC) fails at run time. Compare them
    to quoted literals as text, exactly as stated in the question."""

JOB_BUSINESS_RULES = """\
HOW THIS MOVIE DATABASE IS BUILT (IMDB, as used by the Join Order Benchmark)
title is every production (movies, TV series, episodes, video games, ...);
the kind is title.kind_id -> kind_type.kind. Facts about a title are rows
of link tables keyed by movie_id: movie_info / movie_info_idx (typed values),
movie_keyword (-> keyword), movie_companies (-> company_name, company_type),
cast_info (-> name, role_type, char_name), movie_link (-> another title,
link_type), complete_cast (-> comp_cast_type), aka_title (alternative titles).
People are `name`; their alternative names are aka_name.person_id.

THE MISTAKES THAT PRODUCE A WRONG ANSWER HERE
1. Reading a typed value without its type. movie_info, movie_info_idx and
   person_info store (movie_id or person_id, info_type_id, info): the
   meaning of a row is info_type.info ('rating', 'votes', 'genres',
   'countries', 'release dates', 'budget', 'top 250 rank', ...). Join
   info_type and filter info_type.info by name — never guess an info_type_id.
   Two different types for the same movie need two info joins with two
   info_type aliases.
2. Casting info to a number (see the dialect note) — it raises an error.
3. Filtering kind_type when the question does not name a kind. Only add
   kind_type.kind = '<kind>' when the question says 'movie', 'tv series',
   'episode', etc.
4. Confusing credit text with roles. role_type.role is the kind of cast
   credit ('actor', 'actress', 'producer', 'writer', ...); cast_info.note
   and movie_companies.note hold the free-text credit detail ('(archive
   footage)', '(TV)'). Filter the one the question names.
5. Country codes are stored bracketed and lowercase: company_name.
   country_code = '[gb]', '[fr]', ..."""

JOB_RULES: list[dict] = [
    {
        "title": "Typed info tables",
        "scope": "tables",
        "trigger_tables": ["movie_info", "movie_info_idx", "person_info"],
        "required_tables": ["info_type"],
        "priority": 10,
        "rule_text": (
            "movie_info.info_type_id, movie_info_idx.info_type_id and person_info.info_type_id reference "
            "info_type.id; info_type.info names the type. movie_info_idx holds ranking-style values "
            "(rating, votes, votes distribution, top 250 rank, bottom 10 rank); movie_info holds "
            "descriptive values (genres, countries, languages, release dates, budget, runtimes, ...). "
            "Filter a type with JOIN info_type it ON it.id = mi.info_type_id AND it.info = '<type>'; "
            "use a separate info_type alias per typed value."
        ),
    },
    {
        "title": "Cast credits",
        "scope": "tables",
        "trigger_tables": ["cast_info"],
        "priority": 20,
        "rule_text": (
            "cast_info is one credit of a person on a title: person_id -> name.id, movie_id -> title.id, "
            "role_id -> role_type.id (role_type.role: actor, actress, producer, writer, director, ...), "
            "person_role_id -> char_name.id (the character played, may be NULL), note = credit detail. "
            "name.gender is 'm' or 'f'. A person's alternative names are aka_name rows with "
            "aka_name.person_id = name.id."
        ),
    },
    {
        "title": "Company credits",
        "scope": "tables",
        "trigger_tables": ["movie_companies"],
        "priority": 25,
        "rule_text": (
            "movie_companies links a title to a company: movie_id -> title.id, company_id -> "
            "company_name.id, company_type_id -> company_type.id (company_type.kind: production "
            "companies, distributors, special effects companies, miscellaneous companies). "
            "movie_companies.note is the credit text (may be NULL). company_name.country_code is the "
            "company's country in brackets, e.g. '[gb]'."
        ),
    },
    {
        "title": "Movie links",
        "scope": "tables",
        "trigger_tables": ["movie_link"],
        "required_tables": ["link_type"],
        "priority": 30,
        "rule_text": (
            "movie_link connects two titles: movie_id is the title the link belongs to, linked_movie_id "
            "the other title, link_type_id -> link_type.link (e.g. remake of, version of, "
            "references, spoofs). Join title twice (one alias per "
            "side) when both titles are needed."
        ),
    },
    {
        "title": "Complete cast records",
        "scope": "tables",
        "trigger_tables": ["complete_cast"],
        "required_tables": ["comp_cast_type"],
        "priority": 35,
        "rule_text": (
            "complete_cast records how complete a title's cast/crew listing is: subject_id -> "
            "comp_cast_type.id (what is listed: cast or crew) and status_id -> comp_cast_type.id (how "
            "complete: complete, complete+verified). Join comp_cast_type twice, once per column."
        ),
    },
    {
        "title": "Keywords",
        "scope": "tables",
        "trigger_tables": ["movie_keyword", "keyword"],
        "priority": 40,
        "rule_text": (
            "movie_keyword links a title to a keyword: movie_id -> title.id, keyword_id -> keyword.id. "
            "keyword.keyword values are lowercase, hyphen-separated tags."
        ),
    },
]

# The six flat lookup tables of the IMDB schema (id -> label).
JOB_LOOKUPS = ["info_type", "kind_type", "role_type", "company_type", "comp_cast_type", "link_type"]

# ═════════════════════════════════════════════════════════════════════════════
# BIRD dev databases (bench_bird_<db>)
# Source: BIRD's official database_description/*.csv (the documentation BIRD
# ships for every system) and the stored data formats. Per-question "evidence"
# is NOT used here — it travels with each question, as in BIRD's own setting.
# ═════════════════════════════════════════════════════════════════════════════

BIRD_FINANCIAL_SYNTAX = """\
  - PostgreSQL. Every table lives in schema bench_bird_financial; always
    qualify it. Identifiers are lowercase. The table "order" is a reserved
    word: always write bench_bird_financial."order".
  - Dates are stored as ISO TEXT 'YYYY-MM-DD' (account.date, loan.date,
    trans.date, card.issued, client.birth_date). Compare them as strings
    ('1996-01-01') or CAST(col AS DATE) for date arithmetic.
  - district's attribute columns are named a2 ... a16 (see the column
    annotations for what each one holds)."""

BIRD_FINANCIAL_RULES_TEXT = """\
HOW THIS BANK DATABASE IS BUILT (BIRD financial — a Czech bank)
client and account are many-to-many through disp (one row per client's right
on an account). account.district_id is the branch's district; client.district_id
is where the client lives; both reference district. loan, "order" (permanent
payment orders) and trans belong to an account; card belongs to a disp row.
Code values are Czech (meanings are in the column annotations)."""

BIRD_FINANCIAL_RULES: list[dict] = [
    {"title": "Clients, accounts and dispositions", "scope": "tables",
     "trigger_tables": ["disp", "client", "account"], "priority": 10,
     "rule_text": ("disp links a client to an account: disp.client_id -> client.client_id, "
                   "disp.account_id -> account.account_id. disp.type is the client's right on the account: "
                   "'OWNER' owns it, 'DISPONENT' may use it. Only an account's owner can issue permanent "
                   "orders or apply for loans. Join client to account through disp.")},
    {"title": "District attributes", "scope": "tables", "trigger_tables": ["district"], "priority": 20,
     "rule_text": ("district columns: a2 district name, a3 region, a4 number of inhabitants, a5-a8 number "
                   "of municipalities by size, a10 ratio of urban inhabitants, a11 average salary, a12 "
                   "unemployment rate 1995, a13 unemployment rate 1996, a14 entrepreneurs per 1000 "
                   "inhabitants, a15 crimes committed 1995, a16 crimes committed 1996.")},
    {"title": "Cards", "scope": "tables", "trigger_tables": ["card"], "priority": 30,
     "rule_text": ("card.disp_id -> disp.disp_id (a card is issued to a client's disposition, not directly "
                   "to an account). card.type is the card class (junior, classic, gold).")},
    {"title": "Transactions", "scope": "tables", "trigger_tables": ["trans"], "priority": 40,
     "rule_text": ("trans is one transaction on an account: trans.type is the direction (credit or "
                   "withdrawal), trans.operation the mode, trans.k_symbol the purpose (Czech codes; see the "
                   "column annotations). trans.amount is the amount, trans.balance the account balance "
                   "AFTER the transaction.")},
]

BIRD_F1_SYNTAX = """\
  - PostgreSQL. Every table lives in schema bench_bird_formula_1; always
    qualify it. Identifiers are LOWERCASE: BIRD's camelCase names are stored
    as driverid, raceid, circuitid, constructorid, positionorder, fastestlaptime,
    statusid, laptimes, pitstops, driverstandings, constructorstandings, ...
  - Dates are ISO TEXT 'YYYY-MM-DD' (races.date, drivers.dob). Lap and
    qualifying times are TEXT like '1:27.452' (minutes:seconds.milliseconds);
    use the *milliseconds integer columns for arithmetic where they exist."""

BIRD_F1_RULES_TEXT = """\
HOW THIS FORMULA 1 DATABASE IS BUILT (BIRD formula_1)
races (year, round, name, date) take place at circuits (name, location,
country). For each race: results (one row per driver), qualifying (q1/q2/q3
times), laptimes (per lap), pitstops, and the cumulative driverstandings /
constructorstandings after that race. drivers and constructors are the
participants; status describes how a result ended (results.statusid)."""

BIRD_F1_RULES: list[dict] = [
    {"title": "Race results and finishing", "scope": "tables", "trigger_tables": ["results"], "priority": 10,
     "rule_text": ("results.time is present only when the driver finished the race. Only the winner's time "
                   "is an absolute race time ('H:MM:SS.mmm'); every other finisher's time is the gap to the "
                   "winner ('+S.mmm'). results.milliseconds is the actual finishing time. results.position "
                   "is the finishing position (NULL when not classified); positionorder is always set. "
                   "results.statusid -> status.statusid explains how the race ended for that driver.")},
    {"title": "Qualifying periods", "scope": "tables", "trigger_tables": ["qualifying"], "priority": 20,
     "rule_text": ("qualifying has one row per driver per race with q1, q2, q3 lap times. Every driver "
                   "sets q1; only the top 15 of q1 have q2; only the top 10 of q2 have q3. The five slowest "
                   "in q1 are eliminated in the first period (q2 is NULL for them); the five outside the "
                   "top 10 in q2 are eliminated in the second period.")},
    {"title": "Circuits and races", "scope": "tables", "trigger_tables": ["races", "circuits"], "priority": 30,
     "rule_text": ("races.circuitid -> circuits.circuitid. circuits.name is the circuit's full name, "
                   "circuits.location its city/place and circuits.country its country. races.name is the "
                   "Grand Prix name, races.year its season, races.url / circuits.url / drivers.url the "
                   "introduction web pages.")},
    {"title": "Standings", "scope": "tables", "trigger_tables": ["driverstandings", "constructorstandings"],
     "priority": 40,
     "rule_text": ("driverstandings / constructorstandings hold the cumulative championship standing AFTER "
                   "each race (raceid): points, position and wins so far in that season.")},
]

BIRD_DEBIT_SYNTAX = """\
  - PostgreSQL. Every table lives in schema bench_bird_debit_card_specializing;
    always qualify it. Identifiers are LOWERCASE (customerid, gasstationid,
    productid, chainid, transactionid, ...).
  - yearmonth.date is TEXT 'YYYYMM' (e.g. '201309'): its first 4 characters
    are the year and the last 2 the month. transactions_1k.date is ISO TEXT
    'YYYY-MM-DD'; transactions_1k.time is TEXT 'HH:MM:SS'."""

BIRD_DEBIT_RULES_TEXT = """\
HOW THIS FUEL-CARD DATABASE IS BUILT (BIRD debit_card_specializing)
customers (segment, currency) have monthly consumption totals in yearmonth
(one row per customer per month) and individual card transactions in
transactions_1k, made at gasstations (country, chain segment) for products."""

BIRD_DEBIT_RULES: list[dict] = [
    {"title": "Monthly consumption", "scope": "tables", "trigger_tables": ["yearmonth"], "priority": 10,
     "rule_text": ("yearmonth holds one row per customer per month: customerid -> customers.customerid, "
                   "date 'YYYYMM' text, consumption = that month's total consumption. Filter a year with "
                   "SUBSTRING(date FROM 1 FOR 4) or a month range on the text value.")},
    {"title": "Transactions", "scope": "tables", "trigger_tables": ["transactions_1k"], "priority": 20,
     "rule_text": ("transactions_1k is one card transaction: customerid -> customers, gasstationid -> "
                   "gasstations, productid -> products. amount is the quantity and price the unit price; "
                   "the total price of a transaction is amount * price.")},
    {"title": "Two different segments", "scope": "tables", "trigger_tables": ["customers", "gasstations"],
     "priority": 30,
     "rule_text": ("customers.segment is the CLIENT segment; gasstations.segment is the gas-station CHAIN "
                   "segment. They are unrelated vocabularies — use the one the question's noun refers to. "
                   "customers.currency is the currency the customer pays in.")},
]

KNOWLEDGE = {
    "tpcds": {"syntax": TPCDS_SYNTAX, "business_rules": TPCDS_BUSINESS_RULES,
              "rules": TPCDS_RULES, "lookups": TPCDS_LOOKUPS},
    "job":   {"syntax": JOB_SYNTAX, "business_rules": JOB_BUSINESS_RULES,
              "rules": JOB_RULES, "lookups": JOB_LOOKUPS},
    "bird_financial": {"syntax": BIRD_FINANCIAL_SYNTAX, "business_rules": BIRD_FINANCIAL_RULES_TEXT,
                       "rules": BIRD_FINANCIAL_RULES, "lookups": []},
    "bird_formula_1": {"syntax": BIRD_F1_SYNTAX, "business_rules": BIRD_F1_RULES_TEXT,
                       "rules": BIRD_F1_RULES, "lookups": ["status"]},
    "bird_debit_card_specializing": {"syntax": BIRD_DEBIT_SYNTAX, "business_rules": BIRD_DEBIT_RULES_TEXT,
                                     "rules": BIRD_DEBIT_RULES, "lookups": ["products"]},
}
