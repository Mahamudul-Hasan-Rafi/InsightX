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

KNOWLEDGE = {
    "tpcds": {"syntax": TPCDS_SYNTAX, "business_rules": TPCDS_BUSINESS_RULES,
              "rules": TPCDS_RULES, "lookups": TPCDS_LOOKUPS},
    "job":   {"syntax": JOB_SYNTAX, "business_rules": JOB_BUSINESS_RULES,
              "rules": JOB_RULES, "lookups": JOB_LOOKUPS},
}
