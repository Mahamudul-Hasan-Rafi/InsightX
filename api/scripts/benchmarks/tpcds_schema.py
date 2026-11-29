"""
scripts/benchmarks/tpcds_schema.py
───────────────────────────────────
Static key metadata for TPC-DS, taken from the TPC-DS specification's table
definitions (each table's primary key, and every column documented as a
foreign key to a dimension table).

Why this lives in code rather than being discovered:
  dsdgen output carries NO constraints, so nothing about keys can be read back
  from the generated data. The specification is the authority for which
  column references which table, so the relationship list below is the
  "declared FK" ground truth a real warehouse would have documented. It is
  used twice:
    1. load_tpcds.py adds the PRIMARY KEYs after the bulk load (cheap, and the
       planner needs them for sane join plans on the reference queries);
    2. register_datasources.py stores every FK below as a `manual`
       relationship in table_relationships, which is a TRUSTED method for the
       knowledge-graph join paths (see nl_query trusted graph), exactly as an
       admin would enter them in the M2 Data Dictionary.

FOREIGN KEYS ARE NOT CREATED AS DATABASE CONSTRAINTS. dsdgen deliberately
produces some dangling references (e.g. returns whose customer key is NULL or
outside the customer range), so `ALTER TABLE ... ADD FOREIGN KEY` would fail
on real benchmark data. The relationships only need to exist as metadata.

Role-playing dimensions are kept as separate edges (e.g. catalog_sales has
three date keys: sold, shipped, and none of them is "the" date). That is
realistic — the pipeline must pick the right one from the question — and is
part of what the benchmark measures.
"""

from __future__ import annotations

# ── Primary keys (spec §2) ────────────────────────────────────────────────────
# Fact tables have composite keys: the line item within a ticket/order.
PRIMARY_KEYS: dict[str, tuple[str, ...]] = {
    "call_center":            ("cc_call_center_sk",),
    "catalog_page":           ("cp_catalog_page_sk",),
    "catalog_returns":        ("cr_item_sk", "cr_order_number"),
    "catalog_sales":          ("cs_item_sk", "cs_order_number"),
    "customer":               ("c_customer_sk",),
    "customer_address":       ("ca_address_sk",),
    "customer_demographics":  ("cd_demo_sk",),
    "date_dim":               ("d_date_sk",),
    "household_demographics": ("hd_demo_sk",),
    "income_band":            ("ib_income_band_sk",),
    "inventory":              ("inv_date_sk", "inv_item_sk", "inv_warehouse_sk"),
    "item":                   ("i_item_sk",),
    "promotion":              ("p_promo_sk",),
    "reason":                 ("r_reason_sk",),
    "ship_mode":              ("sm_ship_mode_sk",),
    "store":                  ("s_store_sk",),
    "store_returns":          ("sr_item_sk", "sr_ticket_number"),
    "store_sales":            ("ss_item_sk", "ss_ticket_number"),
    "time_dim":               ("t_time_sk",),
    "warehouse":              ("w_warehouse_sk",),
    "web_page":               ("wp_web_page_sk",),
    "web_returns":            ("wr_item_sk", "wr_order_number"),
    "web_sales":              ("ws_item_sk", "ws_order_number"),
    "web_site":               ("web_site_sk",),
}

# Dimension → its surrogate-key column. Lets the FK list below be written as
# (from_table, from_column, to_table) and stay readable.
_DIM_KEY: dict[str, str] = {t: cols[0] for t, cols in PRIMARY_KEYS.items() if len(cols) == 1}


def _fk(from_table: str, from_column: str, to_table: str) -> tuple[str, str, str, str]:
    """(from_table, from_column, to_table, to_column) with the dim's surrogate key."""
    return (from_table, from_column, to_table, _DIM_KEY[to_table])


# ── Foreign keys (spec §2, "Foreign Key" column of every table definition) ──
FOREIGN_KEYS: list[tuple[str, str, str, str]] = [
    # store channel
    _fk("store_sales", "ss_sold_date_sk", "date_dim"),
    _fk("store_sales", "ss_sold_time_sk", "time_dim"),
    _fk("store_sales", "ss_item_sk", "item"),
    _fk("store_sales", "ss_customer_sk", "customer"),
    _fk("store_sales", "ss_cdemo_sk", "customer_demographics"),
    _fk("store_sales", "ss_hdemo_sk", "household_demographics"),
    _fk("store_sales", "ss_addr_sk", "customer_address"),
    _fk("store_sales", "ss_store_sk", "store"),
    _fk("store_sales", "ss_promo_sk", "promotion"),
    _fk("store_returns", "sr_returned_date_sk", "date_dim"),
    _fk("store_returns", "sr_return_time_sk", "time_dim"),
    _fk("store_returns", "sr_item_sk", "item"),
    _fk("store_returns", "sr_customer_sk", "customer"),
    _fk("store_returns", "sr_cdemo_sk", "customer_demographics"),
    _fk("store_returns", "sr_hdemo_sk", "household_demographics"),
    _fk("store_returns", "sr_addr_sk", "customer_address"),
    _fk("store_returns", "sr_store_sk", "store"),
    _fk("store_returns", "sr_reason_sk", "reason"),
    # catalog channel
    _fk("catalog_sales", "cs_sold_date_sk", "date_dim"),
    _fk("catalog_sales", "cs_sold_time_sk", "time_dim"),
    _fk("catalog_sales", "cs_ship_date_sk", "date_dim"),
    _fk("catalog_sales", "cs_bill_customer_sk", "customer"),
    _fk("catalog_sales", "cs_bill_cdemo_sk", "customer_demographics"),
    _fk("catalog_sales", "cs_bill_hdemo_sk", "household_demographics"),
    _fk("catalog_sales", "cs_bill_addr_sk", "customer_address"),
    _fk("catalog_sales", "cs_ship_customer_sk", "customer"),
    _fk("catalog_sales", "cs_ship_cdemo_sk", "customer_demographics"),
    _fk("catalog_sales", "cs_ship_hdemo_sk", "household_demographics"),
    _fk("catalog_sales", "cs_ship_addr_sk", "customer_address"),
    _fk("catalog_sales", "cs_call_center_sk", "call_center"),
    _fk("catalog_sales", "cs_catalog_page_sk", "catalog_page"),
    _fk("catalog_sales", "cs_ship_mode_sk", "ship_mode"),
    _fk("catalog_sales", "cs_warehouse_sk", "warehouse"),
    _fk("catalog_sales", "cs_item_sk", "item"),
    _fk("catalog_sales", "cs_promo_sk", "promotion"),
    _fk("catalog_returns", "cr_returned_date_sk", "date_dim"),
    _fk("catalog_returns", "cr_returned_time_sk", "time_dim"),
    _fk("catalog_returns", "cr_item_sk", "item"),
    _fk("catalog_returns", "cr_refunded_customer_sk", "customer"),
    _fk("catalog_returns", "cr_refunded_cdemo_sk", "customer_demographics"),
    _fk("catalog_returns", "cr_refunded_hdemo_sk", "household_demographics"),
    _fk("catalog_returns", "cr_refunded_addr_sk", "customer_address"),
    _fk("catalog_returns", "cr_returning_customer_sk", "customer"),
    _fk("catalog_returns", "cr_returning_cdemo_sk", "customer_demographics"),
    _fk("catalog_returns", "cr_returning_hdemo_sk", "household_demographics"),
    _fk("catalog_returns", "cr_returning_addr_sk", "customer_address"),
    _fk("catalog_returns", "cr_call_center_sk", "call_center"),
    _fk("catalog_returns", "cr_catalog_page_sk", "catalog_page"),
    _fk("catalog_returns", "cr_ship_mode_sk", "ship_mode"),
    _fk("catalog_returns", "cr_warehouse_sk", "warehouse"),
    _fk("catalog_returns", "cr_reason_sk", "reason"),
    # web channel
    _fk("web_sales", "ws_sold_date_sk", "date_dim"),
    _fk("web_sales", "ws_sold_time_sk", "time_dim"),
    _fk("web_sales", "ws_ship_date_sk", "date_dim"),
    _fk("web_sales", "ws_item_sk", "item"),
    _fk("web_sales", "ws_bill_customer_sk", "customer"),
    _fk("web_sales", "ws_bill_cdemo_sk", "customer_demographics"),
    _fk("web_sales", "ws_bill_hdemo_sk", "household_demographics"),
    _fk("web_sales", "ws_bill_addr_sk", "customer_address"),
    _fk("web_sales", "ws_ship_customer_sk", "customer"),
    _fk("web_sales", "ws_ship_cdemo_sk", "customer_demographics"),
    _fk("web_sales", "ws_ship_hdemo_sk", "household_demographics"),
    _fk("web_sales", "ws_ship_addr_sk", "customer_address"),
    _fk("web_sales", "ws_web_page_sk", "web_page"),
    _fk("web_sales", "ws_web_site_sk", "web_site"),
    _fk("web_sales", "ws_ship_mode_sk", "ship_mode"),
    _fk("web_sales", "ws_warehouse_sk", "warehouse"),
    _fk("web_sales", "ws_promo_sk", "promotion"),
    _fk("web_returns", "wr_returned_date_sk", "date_dim"),
    _fk("web_returns", "wr_returned_time_sk", "time_dim"),
    _fk("web_returns", "wr_item_sk", "item"),
    _fk("web_returns", "wr_refunded_customer_sk", "customer"),
    _fk("web_returns", "wr_refunded_cdemo_sk", "customer_demographics"),
    _fk("web_returns", "wr_refunded_hdemo_sk", "household_demographics"),
    _fk("web_returns", "wr_refunded_addr_sk", "customer_address"),
    _fk("web_returns", "wr_returning_customer_sk", "customer"),
    _fk("web_returns", "wr_returning_cdemo_sk", "customer_demographics"),
    _fk("web_returns", "wr_returning_hdemo_sk", "household_demographics"),
    _fk("web_returns", "wr_returning_addr_sk", "customer_address"),
    _fk("web_returns", "wr_web_page_sk", "web_page"),
    _fk("web_returns", "wr_reason_sk", "reason"),
    # inventory
    _fk("inventory", "inv_date_sk", "date_dim"),
    _fk("inventory", "inv_item_sk", "item"),
    _fk("inventory", "inv_warehouse_sk", "warehouse"),
    # dimension → dimension
    _fk("customer", "c_current_cdemo_sk", "customer_demographics"),
    _fk("customer", "c_current_hdemo_sk", "household_demographics"),
    _fk("customer", "c_current_addr_sk", "customer_address"),
    _fk("customer", "c_first_shipto_date_sk", "date_dim"),
    _fk("customer", "c_first_sales_date_sk", "date_dim"),
    _fk("household_demographics", "hd_income_band_sk", "income_band"),
    _fk("store", "s_closed_date_sk", "date_dim"),
    _fk("call_center", "cc_closed_date_sk", "date_dim"),
    _fk("call_center", "cc_open_date_sk", "date_dim"),
    _fk("catalog_page", "cp_start_date_sk", "date_dim"),
    _fk("catalog_page", "cp_end_date_sk", "date_dim"),
    _fk("web_page", "wp_creation_date_sk", "date_dim"),
    _fk("web_page", "wp_access_date_sk", "date_dim"),
    _fk("web_page", "wp_customer_sk", "customer"),
    _fk("web_site", "web_open_date_sk", "date_dim"),
    _fk("web_site", "web_close_date_sk", "date_dim"),
    _fk("promotion", "p_start_date_sk", "date_dim"),
    _fk("promotion", "p_end_date_sk", "date_dim"),
    _fk("promotion", "p_item_sk", "item"),
]

# Sales ↔ returns: a return line references the sale line it reverses through
# BOTH (item, ticket/order). A relationship row holds one column pair for the
# join graph, so each is stored ONCE (on the order/ticket column) with a
# `join_condition` that states both columns — the same composite-key pattern
# scripts/seed_orbhrm_join_rules.py uses, so the prompt never shows a join on
# the order number alone (which would multiply every multi-line order).
# (from_table, from_column, to_table, to_column, join_condition)
COMPOSITE_RELATIONSHIPS: list[tuple[str, str, str, str, str]] = [
    ("store_returns", "sr_ticket_number", "store_sales", "ss_ticket_number",
     "store_returns.sr_item_sk = store_sales.ss_item_sk "
     "AND store_returns.sr_ticket_number = store_sales.ss_ticket_number"),
    ("catalog_returns", "cr_order_number", "catalog_sales", "cs_order_number",
     "catalog_returns.cr_item_sk = catalog_sales.cs_item_sk "
     "AND catalog_returns.cr_order_number = catalog_sales.cs_order_number"),
    ("web_returns", "wr_order_number", "web_sales", "ws_order_number",
     "web_returns.wr_item_sk = web_sales.ws_item_sk "
     "AND web_returns.wr_order_number = web_sales.ws_order_number"),
]
