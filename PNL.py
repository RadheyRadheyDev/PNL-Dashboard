"""
D2C Profitability — calculation engine.

Pure pandas. No Streamlit imports, so this module can be unit-tested, imported
from a notebook, or driven by a scheduled job without pulling in a web server.

Pipeline (mirrors the React reference implementation exactly):

    Stage 1  normalise ......... trim ids, strip -Cancel, canonicalise status
    Stage 2  explode ........... comma-separated SKU/Qty pairs -> one row per line
    Stage 3  cost ............. join deduped cost master, qty x cost per line
    Stage 4  freight .......... sum every charge line per order
    Stage 5  margin ........... GMV -> CM1 -> CM2 -> CM3, delivered-only revenue

Every function tolerates the messy inputs described in the handoff spec §3
without raising: padded ids, mixed-case statuses, ragged SKU/Qty pairs,
duplicate cost rows, missing freight, absent columns.
"""

from __future__ import annotations

import json
import re
from collections.abc import Iterable
from typing import Any

import numpy as np
import pandas as pd
import requests

__all__ = [
    "clean_and_merge", "attach_meta_spend", "campaign_pnl", "state_pnl",
    "build_totals", "fetch_meta_campaigns", "demo_meta_campaigns",
    "format_inr", "format_pct", "format_ratio", "PNL_COLUMNS", "ORGANIC",
    "read_any", "sniff_format", "diagnose_sources", "COST_SCHEMA",
    "detect_profile", "profile_schema", "blocked_metrics", "zone_pnl",
    "group_pnl", "group_tab", "has_geography", "PROFILES", "ZIRON_SCHEMA",
    "BLOCKED_METRICS", "SHIPPING_SCOPE", "ZONE_UNKNOWN", "STATE_UNKNOWN",
    "fetch_meta_regions", "region_spend_map", "canonical_state",
    "load_credentials", "mask_account", "ENV_FILENAME", "TOKEN_KEY", "ACCOUNT_KEY",
    "reconcile_dispatch_window", "view_health", "SHIPPED_STATUSES",
    "SHIPROCKET_SCHEMA", "column_index", "META_GST_RATE",
    "build_id_recovery",
    "brand_column", "brand_options", "filter_brands", "BRAND_ALIASES",
    "shipping_partner_column", "shipping_partner_options",
    "filter_shipping_partner", "SHIPPING_PARTNER_ALIASES",
    "SHIPPING_PARTNER_UNASSIGNED",
    "period_pnl", "PERIOD_UNDATED",
    "parse_accounts", "fetch_meta_campaigns_multi", "fetch_meta_regions_multi",
    "load_shopify_credentials", "fetch_shopify_orders",
    "SHOPIFY_DOMAIN_KEY", "SHOPIFY_TOKEN_KEY", "SHOPIFY_API_VERSION",
]

# ---------------------------------------------------------------------------
# Constants
# ---------------------------------------------------------------------------

ORGANIC = "ORGANIC"
ORGANIC_LABEL = "Organic / Non-Campaign"

# Orders the courier never saw have no billing zone. Named rather than left
# blank so it groups as one visible bucket instead of vanishing.
ZONE_UNKNOWN = "No shipping record"

# Orders with no row in the geography export. Named rather than left blank so
# the bucket is visible and countable instead of quietly dropping out of a tab.
STATE_UNKNOWN = "No state on file"

GRAPH_API_VERSION = "v19.0"
GRAPH_BASE = "https://graph.facebook.com"

# SETTLED — the divisor is 1.0. The original spec claimed the Graph API returns
# `spend` in paise, so this was 100.0. That was wrong, and it was the dangerous
# kind of wrong: it understates marketing spend 100x, which makes every campaign
# look wildly profitable — a failure that reads like good news.
#
# Evidence, from the account's own Ads Manager export
# (Ziron-Jewels-Campaigns-1-Aug-2026-10-Aug-2026.csv):
#
#   campaign "earring Campaign 07/04"  Amount spent (INR) 4,059.22
#                                      Results 105, Cost per results 38.6592381
#                                      Impressions 262,098
#
#   38.6592381 x 105 = 4,059.22 exactly, so Amount spent is in the same unit as
#   cost-per-result. Rs 38.66 per purchase and a Rs 15.49 CPM are ordinary for
#   Indian D2C jewellery. Divided by 100 they become Rs 0.39 per purchase and a
#   Rs 0.15 CPM, which no ad auction on earth produces.
#
# The React reference still divides by 100 and must be changed to match, or the
# two products will disagree by two orders of magnitude (spec §9).
META_SPEND_DIVISOR = 1.0

# GST on advertising services, added back to Meta's reported spend.
#
# Meta's API reports spend NET of tax — the ₹10,000 shown in Ads Manager arrives
# on the invoice as ₹11,800. A P&L that subtracts the net figure understates
# what actually left the bank by 18% of every rupee of ad spend, which on a
# thin-margin book is the difference between profit and loss.
#
# Overridable per session from the sidebar: the rate changes, some accounts are
# billed differently, and a business claiming input tax credit on this GST
# should set it to 0 (see _spend_of).
META_GST_RATE = 0.18

# Canonical order lifecycle (spec §4.1).
STATUS_CANCELLED = "Cancelled"
STATUS_PENDING = "Pending"
STATUS_IN_TRANSIT = "In Transit"
STATUS_DELIVERED = "Delivered"
STATUS_RETURNED = "Returned"
STATUS_RTO = "RTO"
# Split out of In Transit so the last mile is visible on its own. A parcel out
# for delivery is one scan from resolving — it will be Delivered or it will
# start an RTO within a day or two — whereas "In Transit" can mean a week in a
# hub. Merged, the two hid which of those a stalled book was full of.
STATUS_OUT_FOR_DELIVERY = "Out For Delivery"
# A parcel the carrier admits it cannot find. It has an AWB, it was picked up,
# freight was charged, and it will neither arrive nor come back — so it is not
# Pending (nothing is waiting to happen) and not RTO (nothing returned). It gets
# its own status and its own column because it is a distinct way to lose money
# and it was previously falling through the map into Not Dispatched.
STATUS_LOST = "Shipment Lost"

CANONICAL_STATUSES = [
    STATUS_CANCELLED, STATUS_PENDING, STATUS_IN_TRANSIT,
    STATUS_OUT_FOR_DELIVERY, STATUS_DELIVERED, STATUS_RETURNED, STATUS_RTO,
    STATUS_LOST,
]

# --- The two revenue lines ---------------------------------------------------
# GMV — Gross Merchandise Value — is the value of everything that LEFT THE
# WAREHOUSE: delivered, returned, gone to RTO, or still moving. It is what the
# business put at risk.
#
# NMV — Net Merchandise Value — is the value of what was actually DELIVERED. It
# is the money that stayed. RTO and Returned orders are in GMV and not in NMV,
# which is precisely the gap this dashboard exists to make visible.
#
# Cancelled and Pending are in neither: nothing shipped, so nothing was risked.
SHIPPED_STATUSES = frozenset({
    STATUS_IN_TRANSIT, STATUS_OUT_FOR_DELIVERY, STATUS_DELIVERED,
    STATUS_RETURNED, STATUS_RTO,
    # Lost counts as shipped: the parcel left, the freight was paid, and the
    # stock is gone. It belongs in GMV and it keeps its freight; what it never
    # earns is NMV.
    STATUS_LOST,
})

# Normalised key -> canonical status. Keys are lowercase with all separators
# and whitespace collapsed away, so "delivered ", "DELIVERED" and "de-livered"
# all land on the same entry.
_STATUS_LOOKUP = {
    "cancelled": STATUS_CANCELLED, "canceled": STATUS_CANCELLED,
    "cancel": STATUS_CANCELLED, "cancelledbyuser": STATUS_CANCELLED,
    "pending": STATUS_PENDING, "notdispatched": STATUS_PENDING,
    "nondispatched": STATUS_PENDING, "yettodispatch": STATUS_PENDING,
    "readytoship": STATUS_PENDING, "new": STATUS_PENDING,
    "intransit": STATUS_IN_TRANSIT, "transit": STATUS_IN_TRANSIT,
    "shipped": STATUS_IN_TRANSIT, "outfordelivery": STATUS_OUT_FOR_DELIVERY,
    "ofd": STATUS_IN_TRANSIT, "dispatched": STATUS_IN_TRANSIT,
    "delivered": STATUS_DELIVERED, "complete": STATUS_DELIVERED,
    "completed": STATUS_DELIVERED,
    "returned": STATUS_RETURNED, "return": STATUS_RETURNED,
    "customerreturn": STATUS_RETURNED, "refunded": STATUS_RETURNED,
    "rto": STATUS_RTO, "rtodelivered": STATUS_RTO, "rtointransit": STATUS_RTO,
    "returntoorigin": STATUS_RTO, "rtoinitiated": STATUS_RTO,
}

# --- ZIRON status resolution (spec §4.2) -----------------------------------
# Two sources disagree about what happened to an order, and they are not equal
# in authority. The courier's Shipment_Status is a record of a parcel that
# physically moved; smartbiz's Order Status is a workflow field that is often
# never updated afterwards — 356 orders still reading PENDING have in fact been
# delivered or returned. So shipping wins wherever it exists, and Order Status
# is consulted only for the 3,249 orders the courier has never seen.
_SHIPMENT_STATUS_MAP = {
    "delivered": STATUS_DELIVERED,
    "rtodelivered": STATUS_RTO,
    "rtointransit": STATUS_RTO,
    "undelivered": STATUS_RETURNED,
    "pickuppending": STATUS_PENDING,
    "ordercancelled": STATUS_CANCELLED,
    # iCarry's spellings for the same journeys. "Returned to Origin" IS an RTO —
    # the merchant asked for every RTO wording to land in RTO, and leaving these
    # under "Returned" emptied the RTO Orders column on a book that is ~40% RTO.
    # No money moves either way: both earn ₹0 NMV and both carry freight. What
    # was wrong was the reporting.
    "returnedtoorigin": STATUS_RTO,
    "returntoorigin": STATUS_RTO,
    "pendingreturn": STATUS_RTO,
    "rtoreceived": STATUS_RTO,
    "outfordelivery": STATUS_OUT_FOR_DELIVERY,
    "shipped": STATUS_IN_TRANSIT,
    "intransit": STATUS_IN_TRANSIT,
    # Booked with the aggregator, no courier assigned yet: it has not moved.
    "unassigned": STATUS_PENDING,
    "canceled": STATUS_CANCELLED,
    "cancelled": STATUS_CANCELLED,

    # --- the pickup ladder ------------------------------------------------
    # The dividing line is whether the parcel has physically left the seller's
    # hands. Everything up to and including the courier turning up is Not
    # Dispatched; once pickup is COMPLETED the parcel is in the network.
    "new": STATUS_PENDING,
    "booked": STATUS_PENDING,
    "pickupinitiated": STATUS_PENDING,
    "outforpickup": STATUS_PENDING,
    "pickupcompleted": STATUS_IN_TRANSIT,
    # Shiprocket's own spelling for the same not-yet-dispatched state.
    "neworder": STATUS_PENDING,

    # Was falling through the map into Pending, which said "nothing has happened
    # yet" about a parcel that had shipped and been paid for.
    "shipmentlost": STATUS_LOST,
    "lost": STATUS_LOST,
    "lostintransit": STATUS_LOST,
    "shipmentlostintransit": STATUS_LOST,

    # Shiprocket's NDR (non-delivery report) on an RTO leg — still an RTO, the
    # parcel is coming back via a failed-delivery attempt rather than straight
    # transit.
    "rtondr": STATUS_RTO,
}

# Fallback for orders with no shipping row at all.
#
# REJECTED -> Cancelled is a decision taken on evidence, not on the label: 465
# of the 472 REJECTED orders (98.5%) were never assigned an AWB, and the 7 that
# were get their answer from the shipping file anyway. Had REJECTED meant "COD
# refused after dispatch" those orders would carry AWBs and RTO rows. They do
# not, so this is a rejection before the parcel ever moved.
#
# PENDING stays Pending rather than being quietly written off, even though 80.5%
# of them are more than 30 days old with no AWB. Reclassifying 1,605 orders as
# Cancelled would lift the delivery rate from 4.1% to 8.9% on an inference the
# export never actually states. The staleness is surfaced in the UI instead.
_ORDER_STATUS_FALLBACK = {
    "cancelled": STATUS_CANCELLED,
    "rejected": STATUS_CANCELLED,
    "pending": STATUS_PENDING,
    "accepted": STATUS_PENDING,
    "new": STATUS_PENDING,
    "booked": STATUS_PENDING,
    "pickuppending": STATUS_PENDING,
    "pickupinitiated": STATUS_PENDING,
    "outforpickup": STATUS_PENDING,
    "pickupcompleted": STATUS_IN_TRANSIT,
    "shipmentlost": STATUS_LOST,
    "shipped": STATUS_IN_TRANSIT,
    "completed": STATUS_DELIVERED,
    # --- Shopify ------------------------------------------------------------
    # Shopify writes TWO status columns and neither speaks SmartBiz's language:
    # Financial Status (paid / pending / refunded / voided / …) and Fulfillment
    # Status (fulfilled / unfulfilled / partial / restocked). Both land here
    # because either may be the column a given export carries.
    #
    # "fulfilled" is read as In Transit, not Delivered. It means the MERCHANT
    # marked it shipped; only the courier knows whether it arrived, and this map
    # is consulted only when no courier record exists — exactly the case where
    # believing the merchant would mint revenue out of a checkout flag.
    "voided": STATUS_CANCELLED,
    "expired": STATUS_CANCELLED,
    "refunded": STATUS_CANCELLED,
    "partiallyrefunded": STATUS_CANCELLED,
    "restocked": STATUS_CANCELLED,
    "paid": STATUS_PENDING,
    "authorized": STATUS_PENDING,
    "partiallypaid": STATUS_PENDING,
    "unfulfilled": STATUS_PENDING,
    "unpaid": STATUS_PENDING,
    "fulfilled": STATUS_IN_TRANSIT,
    "partial": STATUS_IN_TRANSIT,
}

# The handoff contradicts itself on one order, and the contradiction is worth a
# rule rather than a fudge.
#
# Spec §4.2 maps COMPLETED -> Delivered. Spec §5 requires Orders Delivered = 120
# and GMV = ₹83,480.20. Both cannot hold: there is exactly one COMPLETED order
# (6846038718927403, ₹1,798.00, ordered 2026-08-18) and it has no courier record
# at all. Honour §4.2 and you get 121 orders and ₹85,278.20; honour §5 and you
# get 120 and ₹83,480.20.
#
# §5 is the tighter contract and it is also the defensible one, because of this
# asymmetry: Delivered is the only status that recognises revenue. Every other
# fallback (SHIPPED -> In Transit, REJECTED -> Cancelled) assigns a status worth
# ₹0, so a wrong guess costs nothing but a funnel count. Letting a merchant
# workflow flag mint ₹1,798 of GMV with no AWB, no freight and no courier
# confirmation is a different kind of claim entirely — and with shipping data
# covering only 10.7% of the book, it is the thin end of exactly the wedge this
# whole profile exists to block.
#
# So: the fallback may assign any status EXCEPT Delivered. Set this True to
# follow §4.2 literally instead; it moves GMV by ₹1,798.00 and nothing else.
ZIRON_FALLBACK_MAY_DELIVER = False

# Exact column order for both P&L tabs (spec §4.7). The first entry is
# substituted per tab: "Campaign Name" or "State".
PNL_COLUMNS = [
    "Orders Placed", "Orders Volume Contribution %",
    "Cancelled Orders", "Cancellation %",
    "Confirmed Orders", "Not Dispatched", "Orders Delivered",
    "RTO Orders", "RTO %",
    # The unresolved middle of the funnel, split out so a stalled book shows
    # WHERE it is stalled. With Cancelled, Not Dispatched, Delivered and RTO
    # these account for every order placed, so the row adds up.
    "In Transit", "Out For Delivery", "Undelivered", "Shipment Lost",
    "GMV", "NMV", "ROAS (GMV)", "COGS", "COGS %",
    "Logistic Spend", "Marketing Spend", "Profit", "Profit %",
]

GRAND_TOTAL = "Grand Total"

# --- Metrics a profile cannot honestly compute (spec §4.3) ------------------
# The ZIRON orders export has no product identifier of any kind — no SKU, no
# line-item table, nothing that says WHICH items an order contained. Total Items
# gives a unit count and no more. Without that, cost cannot be attributed to an
# order, so COGS and CM1 are not computable.
#
# The temptation is to default cost to zero, which yields a CM1 exactly equal to
# GMV. That number looks completely reasonable and is entirely fabricated, and
# preventing precisely that is the reason this layer exists. Blocked metrics are
# emitted as NaN so they render as an em dash everywhere and export as an empty
# cell — never as a plausible zero.
BLOCKED_METRICS: dict[str, frozenset] = {
    "ziron": frozenset({"COGS", "CM1"}),
    # Same shape as ziron: the Shopify orders export carries no product
    # identity the engine reads, so cost still comes from the fulfilment file.
    "shopify": frozenset({"COGS", "CM1"}),
}

COST_BLOCKED = frozenset({"COGS", "CM1"})

# Below this share of priced line references the UI adds a caveat to the COGS
# figure. It is a NOTE, not a gate — see the note on judgement below.
LOW_COST_COVERAGE = 0.60

# ---------------------------------------------------------------------------
# On judgement about the user's data
# ---------------------------------------------------------------------------
# This engine does not decide whether the numbers it is given are plausible.
# Costs that all read ₹100, a margin that looks high, a value that seems off for
# the category — none of that is the engine's call. The person supplying the
# file knows what they buy stock for; the code does not, and a dashboard that
# withholds a figure because it privately disagrees with an input is worse than
# useless. Supplied data is taken at face value, always.
#
# What DOES still block is arithmetic impossibility, which is a different thing
# from disagreement: with no product identifier there is no quantity to cost,
# and with no matching price there is no number to multiply. In those cases
# there is nothing to compute, so an em dash is the only honest output.
#
# The dividing line, stated once:
#     "I cannot compute this"        -> block, show an em dash
#     "I would not have chosen this" -> compute it, and say what it rests on

# Which orders carry logistic cost.
#   "all"       every non-cancelled order, RTO included (default)
#   "delivered" delivered orders only
# "all" is the default deliberately. A 68.9% RTO rate means most freight is
# spent on parcels that travelled out and came back earning nothing; charging
# it only to deliveries would flatter exactly the campaigns that deserve the
# closest scrutiny. On the real export: "all" = ₹35,258.88, "delivered" =
# ₹10,995.90 — the ₹24,262.98 gap is real money that someone paid.
SHIPPING_SCOPE = "all"


# ---------------------------------------------------------------------------
# Tolerant file reading
# ---------------------------------------------------------------------------
# Operational exports lie about what they are. Two of the three real ZIRON files
# were XLSX archives named ".csv"; pandas then dies on the header row with
# "utf-8 codec can't decode bytes in position 15-16", which reads like a data
# problem and is actually a format problem. Extensions are never trusted here -
# the first bytes decide.

_XLSX_MAGIC = b"PK\x03\x04"
_XLS_MAGIC = b"\xd0\xcf\x11\xe0"
_UTF16_BOMS = (b"\xff\xfe", b"\xfe\xff")

# Tried in order. utf-8-sig comes FIRST because plain utf-8 happily decodes a
# byte-order mark into a literal ﻿ and welds it onto the first header, so
# 'Order ID' silently becomes '﻿Order ID' and never matches anything.
# utf-8-sig is identical to utf-8 when no BOM is present, so nothing is lost.
# cp1252 is what Excel writes on a Western Windows locale; latin-1 cannot fail,
# so it is the terminal fallback rather than a crash.
_ENCODINGS = ["utf-8-sig", "cp1252", "latin-1"]


def _looks_tabular(frame: pd.DataFrame) -> bool:
    """
    Reject a parse that technically succeeded but produced nonsense.

    latin-1 decodes any byte sequence, so binary junk comes back as a
    single column whose name is full of control characters. Without this
    guard the caller gets a plausible-looking empty dataframe instead of
    an error telling them the file is not a spreadsheet.
    """
    if frame.shape[1] == 0:
        return False
    headers = [str(c) for c in frame.columns]
    for header in headers:
        if "�" in header:                       # replacement char: mis-decoded
            return False
        if any(ord(ch) < 32 and ch not in "\t" for ch in header):
            return False
    if frame.shape[1] == 1 and frame.empty:
        return False
    return True


def sniff_format(payload: bytes) -> str:
    """'xlsx' | 'xls' | 'utf-16' | 'text' — decided by the first bytes, not the name."""
    head = payload[:8]
    if head.startswith(_XLSX_MAGIC):
        return "xlsx"
    if head.startswith(_XLS_MAGIC):
        return "xls"
    if head.startswith(_UTF16_BOMS):
        return "utf-16"
    return "text"


def read_any(payload: bytes, name: str = "") -> tuple[pd.DataFrame, str]:
    """
    Read a tabular file from bytes whatever it actually is.

    Returns (dataframe, description) where the description says what was found —
    'Excel workbook (sheet: data)', 'CSV · cp1252' — so the UI can tell the user
    when a file was not what its name claimed.

    Raises ValueError with an actionable message when nothing works.
    """
    import io

    fmt = sniff_format(payload)

    if fmt in ("xlsx", "xls"):
        engine = "openpyxl" if fmt == "xlsx" else None
        try:
            book = pd.ExcelFile(io.BytesIO(payload), engine=engine)
        except ImportError as exc:
            raise ValueError(
                f"{name or 'This file'} is an Excel workbook, but the reader is "
                f"missing: {exc}. Run: pip install openpyxl"
            ) from exc
        except Exception as exc:                                # noqa: BLE001
            raise ValueError(
                f"{name or 'This file'} looks like an Excel workbook but could "
                f"not be opened: {exc}"
            ) from exc

        sheet = book.sheet_names[0]
        # Prefer a sheet that actually holds data over an empty first tab.
        for candidate in book.sheet_names:
            probe = book.parse(candidate, nrows=1, dtype=object)
            if len(probe.columns) > 1:
                sheet = candidate
                break
        frame = book.parse(sheet, dtype=object)
        note = f"Excel workbook (sheet: {sheet})"
        if name.lower().endswith(".csv"):
            note += " — named .csv but is really XLSX"
        return _tidy(frame), note

    encodings = ["utf-16"] + _ENCODINGS if fmt == "utf-16" else _ENCODINGS
    last_error: Exception | None = None
    for encoding in encodings:
        for sep in (None, ",", ";", "\t", "|"):
            try:
                frame = pd.read_csv(
                    io.BytesIO(payload),
                    dtype=object,
                    encoding=encoding,
                    sep=sep,
                    engine="python" if sep is None else "c",
                    skip_blank_lines=True,
                )
            except (UnicodeDecodeError, pd.errors.ParserError) as exc:
                last_error = exc
                continue
            except Exception as exc:                            # noqa: BLE001
                last_error = exc
                continue
            if not _looks_tabular(frame):
                continue
            if len(frame.columns) > 1 or sep is not None:
                label = "CSV" if sep in (None, ",") else f"delimited ('{sep}')"
                suffix = "" if encoding == "utf-8-sig" else f" · {encoding}"
                return _tidy(frame), f"{label}{suffix}"

    raise ValueError(
        f"{name or 'This file'} could not be read as CSV or Excel. "
        f"Last error: {last_error}. If it opens in Excel, re-save it as "
        f"'CSV UTF-8 (Comma delimited)'."
    )


def _tidy(frame: pd.DataFrame) -> pd.DataFrame:
    """Strip header whitespace, drop phantom unnamed columns and blank rows."""
    frame = frame.rename(columns=lambda c: str(c).strip())
    phantom = [
        c for c in frame.columns
        if (c.startswith("Unnamed:") or c == "") and frame[c].isna().all()
    ]
    if phantom:
        frame = frame.drop(columns=phantom)
    return frame.dropna(how="all").reset_index(drop=True)


# ---------------------------------------------------------------------------
# Schema diagnostics
# ---------------------------------------------------------------------------
# What each source must provide, and the header spellings accepted for it.
# Matching is case/space/underscore-insensitive on top of these aliases.

# The SKU cost master's shape is identical across every aggregator — nothing
# else reads it, so it has never needed a per-profile alias table. Shared
# globally rather than nested under any one profile's schema.
COST_SCHEMA: dict[str, tuple] = {
    "SKU":        ("SKU", "Sku", "sku", "Product"),
    "Cost Price": ("Cost Price", "CostPrice", "cost_price", "Cost", "Unit Cost"),
}

# The ZIRON export is a different shape from a classic four-file orders +
# fulfilment + cost + freight layout: three files instead of four, delivery
# truth in the shipping file, no product identifier and no geography. It gets
# its own alias table.
#
# There is deliberately no "fship" entry — ZIRON has no fulfilment export — and
# deliberately no "cost" entry: the cost master exists but is unusable (32 rows,
# a flat ₹100, keys that are baskets and UUIDs rather than SKUs), and with COGS
# blocked it plays no part in the arithmetic. Requiring a file the pipeline
# never reads would be theatre.
ZIRON_SCHEMA: dict[str, dict[str, tuple]] = {
    "orders": {
        "Order ID":           ("Order ID(Text)", "Order ID", "OrderId", "order_id"),
        "Order Date":         ("Order Date", "OrderDate", "order_date", "Date"),
        "Campaign ID":        ("Campaign ID", "CampaignId", "campaign_id", "Campaign"),
        "Order Status":       ("Order Status", "OrderStatus", "order_status"),
        "Total Order Amount": ("Total Order Amount", "TotalOrderAmount",
                               "total_order_amount", "Order Amount", "Total Amount"),
    },
    "shipping": {
        "OrderId":               ("OrderId", "Order ID(Text)", "Order ID", "order_id"),
        "Total_Freight_Charges": ("Total_Freight_Charges", "Total Freight Charges",
                                  "Freight", "Charges"),
        "Shipment_Status":       ("Shipment_Status", "Shipment Status", "shipment_status"),
        "Zone_Name":             ("Zone_Name", "Zone Name", "zone_name", "Zone"),
        # Dispatch date. Never filtered on — the dashboard filters on Order Date
        # and only on Order Date, because that is the day the ad spend was
        # incurred. This is carried purely so the page can EXPLAIN the gap
        # between itself and a courier report, which is windowed on this date
        # instead. See reconcile_dispatch_window().
        "AWB_Assigned_Date":     ("AWB_Assigned_Date", "AWB Assigned Date",
                                  "awb_assigned_date", "Dispatch Date",
                                  "Manifest Date", "Pickup Date"),
    },
    # The fulfilment export. Entirely optional: the ZIRON orders and shipping
    # exports carry no City, State or Pincode, but a separate "AllOrders"-style
    # export does, and it joins on the same order ids.
    #
    # Every role here is optional (see OPTIONAL_ROLES) because the profile must
    # work without this file at all — the second tab simply falls back to Zone.
    "fship": {
        "Order ID": ("Order_Id", "Order ID(Text)", "Order ID", "OrderId", "order_id"),
        "State":    ("State", "state", "Ship State", "Receiver State", "Delivery State"),
        "City":     ("City", "city", "Ship City", "Receiver City"),
        # Product identity, when the export happens to carry it. This is what
        # closes blocker B1 — it is the only place in the ZIRON set that says
        # WHICH items an order held.
        "SKU":      ("SKU", "Sku", "sku", "Product sku", "Product_Name", "Item"),
        "Qty":      ("Quantity", "Qty", "qty", "Units", "Total Quantity"),
        # Order value, and the source of NMV. This reverses an earlier rule that
        # kept revenue with the orders export: the seller reconciles NMV against
        # this column, so this column is what the dashboard reports. It is the
        # VALUE only — the row set and the order DATE still come from the orders
        # export, so a shipment the orders export never recorded is still not
        # revenue, and an order still belongs to the month it was PLACED (this
        # file's Order_Date runs a day later on 98% of orders, which would move
        # a day's worth of revenue across every month boundary).
        "TOV":      ("Total_Order_Value", "Total Order Value", "Order Value",
                     "Order_Value", "order_value", "Invoice Value"),
        # Fulfilment outcome. Read as a MIDDLE tier between the courier and the
        # merchant workflow flag — see the status chain in clean_and_merge. It
        # exists because the fulfilment export marks 62 orders "Order Cancelled"
        # that the orders export still shows as PENDING, and a cancellation is a
        # fact the merchant asked to be believed from either file.
        "Status":   ("Status", "status", "Shipment_Status", "Shipment Status",
                     "Fulfilment Status", "Fulfillment Status", "Delivery Status"),
        # Fallback dispatch date for orders the courier file does not carry.
        # Deliberately NOT "Order_Date": this export's Order_Date disagrees with
        # the orders export on all 450 rows and is always later — it records
        # when the order reached fulfilment, not when the customer placed it.
        "Pickup Date": ("Pickup_Date", "Pickup Date", "pickup_date",
                        "Manifest Date", "Dispatch Date"),
    },
}

# --- Shiprocket: same Smartbiz orders spine as Fship, one shipment sheet -----
# Smartbiz is the orders export, exactly as it is for Fship — same
# "Order ID(Text)", "Order Date", "Campaign ID", "Order Status", "Total Order
# Amount" columns, so the orders schema is reused unchanged. The Shiprocket
# export is the shipment side: one sheet carries status, geography, SKU and
# freight together, so there is no separate Freight slot.
#
# A seller with no Smartbiz export of their own still works: if clean_and_merge
# is handed an empty orders frame under this profile, it reads the Shiprocket
# sheet twice — once as a fallback order spine, once as the fulfilment/freight
# source — and every order reads Organic for lack of a campaign id. See the
# shiprocket branch there.
#
# One row per order-LINE, not per order: a multi-SKU order repeats its
# order-level fields (Order Total, Freight Total Amount, COD Charges) on
# every line, so they are collapsed with max rather than summed, never
# double-counted across a multi-line order.
SHIPROCKET_SCHEMA: dict[str, dict[str, tuple]] = {
    "orders": dict(ZIRON_SCHEMA["orders"]) | {
        # Smartbiz's own "Order Date" is tried first — same rule every other
        # profile follows. The other two are the fallback-only case, where
        # there is no Smartbiz export and the Shiprocket sheet is read twice
        # (see clean_and_merge): "Channel Created At" is when the customer
        # placed the order, matching the ad click; "Shiprocket Created At"
        # (when the order reached the courier, up to two days later) is the
        # last resort.
        "Order Date": ZIRON_SCHEMA["orders"]["Order Date"]
                      + ("Channel Created At", "Shiprocket Created At"),
    },
    "fship": {
        "Order ID": ("Order ID",),
        "State":    ("Address State",),
        "City":     ("Address City",),
        "Status":   ("Status",),
        "TOV":      ("Order Total",),
        # Freight Total Amount + COD Charges + WhatsApp Tracking Charges +
        # WhatsApp Tracking Tax, summed in _prepare_shiprocket_logistics
        # before this role is ever read.
        "Freight":  ("_shiprocket_logistics",),
        "SKU":      ("Master SKU",),
        "Qty":      ("Product Quantity",),
    },
}

# --- Shopify: the same Fship pair, a different order spine -------------------
# Fulfilment and Freight are byte-identical to the Fship (ziron) profile — the
# aggregator has not changed, only where the orders come from. Everything below
# is about the ORDERS export, which differs from SmartBiz in four ways that all
# need handling and are handled in _shopify_orders():
#
#   1. One row per LINE ITEM, with the order-level columns filled only on the
#      first row of each order. Read raw, most rows look like an order with no
#      id and no total.
#   2. Two identifiers, and only the seller knows which one reached Fship:
#      "Name" (#25239) and "Id" (6936076452024). The join is picked by which
#      one actually matches, not by assumption.
#   3. Two status columns, Financial and Fulfillment, neither using SmartBiz's
#      vocabulary. Both are in _ORDER_STATUS_FALLBACK.
#   4. NO campaign id. Shopify's standard export has nowhere to put one. It
#      arrives instead through the optional "Total sales by UTM campaign name"
#      report — see _shopify_campaigns() — and without that report the Campaign
#      tab has a single Organic row, which is honest rather than useful.
SHOPIFY_SCHEMA: dict[str, dict[str, tuple]] = {
    "orders": {
        # "Order ID(Text)" first: _shopify_orders writes the chosen identifier
        # into that name, so the rest of the pipeline sees the same role it
        # sees under SmartBiz. The raw columns follow as a fallback.
        "Order ID": ("Order ID(Text)", "Name", "Order name", "Id", "Order ID",
                     "order_id"),
        "Order Date": ("Created at", "Created At", "created_at", "Paid at",
                       "Processed At", "Order Date"),
        # Present only when the UTM report has been merged in; absent from a
        # plain Shopify export, which is the normal case.
        "Campaign ID": ("Campaign ID", "UTM campaign name", "utm_campaign",
                        "Campaign"),
        "Order Status": ("Financial Status", "financial_status",
                         "Fulfillment Status", "fulfillment_status", "Status"),
        "Total Order Amount": ("Total", "Total Price", "total_price",
                               "Total Order Amount", "Subtotal"),
    },
    "fship": dict(ZIRON_SCHEMA["fship"]),
    "shipping": dict(ZIRON_SCHEMA["shipping"]),
}


PROFILES: dict[str, dict] = {
    # Keyed "ziron" for continuity with existing data folders and tests; the
    # LABEL names the aggregator, because this dashboard serves several sellers
    # and the shape belongs to Fship, not to any one brand.
    "ziron": {
        "label": "Fship / 4-file",
        "schema": ZIRON_SCHEMA,
        "blocked": BLOCKED_METRICS["ziron"],
        "group_key": "zone",
        "group_label": "Zone",
        "tab_title": "Zone P&L",
        "description": "Four files: Orders, Fulfilment, SKU costs, Freight. "
                       "Order value comes from the orders export; delivery "
                       "outcome from the courier export, then the fulfilment "
                       "export, then Order Status.",
    },
    "shopify": {
        "label": "Shopify + Fship / 4-file",
        "schema": SHOPIFY_SCHEMA,
        "blocked": BLOCKED_METRICS["shopify"],
        "group_key": "zone",
        "group_label": "Zone",
        "tab_title": "Zone P&L",
        "description": "Shopify orders export + the same two Fship exports + "
                       "SKU costs. Shopify carries no campaign id of its "
                       "own, so every order reads Organic — no UTM report "
                       "slot is offered here.",
    },
    "shiprocket": {
        "label": "Shiprocket / 3-file",
        "schema": SHIPROCKET_SCHEMA,
        "blocked": BLOCKED_METRICS["ziron"],
        "group_key": "state",
        "group_label": "State",
        "tab_title": "State P&L",
        "description": "Three files: Orders, Shiprocket export, SKU costs. "
                       "The Shiprocket export carries status, state, SKU, "
                       "order value and freight together, so there is no "
                       "Freight slot. One row per order-line rather than "
                       "per order, so multi-SKU orders are collapsed "
                       "rather than double-counted.",
    },
}

# Columns whose absence degrades a view but does not break the waterfall.
#
# Scoped per profile rather than shared, because the same (source, role) pair
# means different things in each. Under ziron the whole fulfilment file is
# optional geography, so its absence is routine and costs only the State tab.
OPTIONAL_ROLES: dict[str, set[tuple[str, str]]] = {
    "shopify": {
        ("orders", "Order Date"),
        ("orders", "Campaign ID"),      # Shopify has none; falls back to ORGANIC
        ("shipping", "Zone_Name"),
        ("fship", "Order ID"),
        ("fship", "State"),
        ("fship", "City"),
        ("fship", "SKU"),
        ("fship", "Qty"),
        ("fship", "TOV"),
        ("fship", "Status"),
        ("fship", "Pickup Date"),
        ("shipping", "AWB_Assigned_Date"),
    },
    "ziron": {
        ("orders", "Order Date"),
        ("shipping", "Zone_Name"),
        ("fship", "Order ID"),
        ("fship", "State"),
        ("fship", "City"),
        ("fship", "SKU"),
        ("fship", "Qty"),
        ("fship", "TOV"),
        ("fship", "Status"),
        ("fship", "Pickup Date"),
        ("shipping", "AWB_Assigned_Date"),
    },
    # Under shiprocket the whole shipping slot is absent — freight lives in
    # the fulfilment file — so nothing about it may raise the red panel.
    # City, SKU and Qty are optional for the same reason they are under
    # ziron: they cost a breakdown, not the waterfall.
    "shiprocket": {
        ("orders", "Order Date"),
        ("fship", "City"),
        ("fship", "SKU"),
        ("fship", "Qty"),
        ("fship", "TOV"),
    },
}


# --- Brand / shop selection --------------------------------------------------
# One orders export can hold several brands. The logistics files are not brand
# tagged at all — they join on order id — so filtering the ORDERS spine is what
# separates the books: drop a brand's orders and its shipments are orphaned and
# never reach the merge.
#
# That is why this filter runs BEFORE clean_and_merge rather than after. Filter
# afterwards and every health counter — shipping coverage, cost basis, the
# repaired-id counts — would describe all brands while the table showed one.
BRAND_ALIASES = ("Shop Name", "Shop_Name", "ShopName", "shop name", "Brand",
                 "Brand Name", "Store Name", "Store_Name", "Seller Name", "@E")


def brand_column(orders_df: pd.DataFrame | None) -> str | None:
    """
    The column holding the brand — by header, or by spreadsheet position E.

    Position is guarded, and it has to be. Column E is "Shop Name" in this
    seller's export and something else entirely in the next one; an unguarded
    fallback happily returned "Total Order Amount" and offered a brand list of
    999 / 1499 / 500. So a positional hit must LOOK like a brand: mostly
    non-numeric, and a small number of distinct values against many rows. A
    named column is trusted without question — only a guess has to earn it.
    """
    if orders_df is None or orders_df.empty:
        return None
    named = [a for a in BRAND_ALIASES if not a.startswith("@")]
    found = _pick_column(orders_df, *named)
    if found is not None:
        return found

    guess = _pick_column(orders_df, *[a for a in BRAND_ALIASES
                                      if a.startswith("@")])
    if guess is None:
        return None
    values = orders_df[guess].astype("string").str.strip().replace("", pd.NA).dropna()
    if values.empty:
        return None
    numeric = _to_number(values).notna().mean()
    if numeric > 0.5:
        return None                      # a money or id column, not a brand
    if values.nunique() > max(20, len(orders_df) * 0.2):
        return None                      # too many values to be a brand list
    return guess


def brand_options(orders_df: pd.DataFrame | None) -> list[str]:
    """
    Distinct brands, sorted, blanks dropped, case variants collapsed.

    'Field Care' and 'FIELD CARE' are one brand — filter_brands already treats
    them as one, so listing both would offer a choice that does nothing. The
    most frequent spelling wins, since that is the one the merchant recognises.
    """
    col = brand_column(orders_df)
    if col is None:
        return []
    values = (orders_df[col].astype("string").str.strip()
              .replace("", pd.NA).dropna())
    if values.empty:
        return []
    counts = values.value_counts()
    best: dict[str, str] = {}
    for spelling in counts.index:                 # most frequent first
        best.setdefault(str(spelling).casefold(), str(spelling))
    return sorted(best.values())


def filter_brands(orders_df: pd.DataFrame | None,
                  selected: Iterable[str] | None) -> pd.DataFrame:
    """
    Keep only the selected brands' orders. An empty or None selection is 'all'.

    Matching is on the trimmed string, case-insensitively: an export that writes
    'Field Care' on one row and 'FIELD CARE' on another is one brand, and
    splitting it would quietly halve that brand's book.
    """
    if orders_df is None or orders_df.empty:
        return pd.DataFrame() if orders_df is None else orders_df
    wanted = {str(s).strip().casefold() for s in (selected or []) if str(s).strip()}
    if not wanted:
        return orders_df
    col = brand_column(orders_df)
    if col is None:
        return orders_df
    keep = (orders_df[col].astype("string").str.strip().str.casefold()
            .isin(wanted).fillna(False))
    return orders_df[keep]


# --- Shipping partner selection -----------------------------------------------
# One Smartbiz "Shop" can split its shipments across several couriers — the
# shape that surfaced the Shiprocket preset's real failure mode: a brand
# filtered to one Shop still mixes orders Shiprocket actually carried with
# orders Smartbiz never assigned a courier to at all. "Not in the fulfilment
# file" then reads as Cancelled for both, which is wrong for the second group.
# Scoping to a Shipping Partner, the same way Brand scopes to a Shop, fixes it
# at the source instead of teaching the status chain a new exception — and
# the fix is useful beyond Shiprocket, for any seller running two couriers.
SHIPPING_PARTNER_ALIASES = ("Shipping Partner", "Shipping_Partner",
                            "shipping partner", "ShippingPartner", "Courier",
                            "Courier Partner", "Courier_Partner")

# A blank cell means Smartbiz never recorded a courier for that order — a
# fact worth its own bucket, named rather than silently dropped or silently
# kept, the same reasoning ZONE_UNKNOWN and STATE_UNKNOWN already follow.
SHIPPING_PARTNER_UNASSIGNED = "(unassigned)"


def shipping_partner_column(orders_df: pd.DataFrame | None) -> str | None:
    """The column holding the shipping partner, by header only — no positional guess."""
    if orders_df is None or orders_df.empty:
        return None
    return _pick_column(orders_df, *SHIPPING_PARTNER_ALIASES)


def shipping_partner_options(orders_df: pd.DataFrame | None) -> list[str]:
    """
    Distinct shipping partners, sorted, case variants collapsed, plus
    SHIPPING_PARTNER_UNASSIGNED appended last when any row has no partner
    recorded — a selectable option, not a silent inclusion or exclusion.
    """
    col = shipping_partner_column(orders_df)
    if col is None:
        return []
    raw = orders_df[col].astype("string").str.strip()
    values = raw.replace("", pd.NA).dropna()
    has_blank = bool((raw.isna() | raw.eq("")).any())
    if values.empty and not has_blank:
        return []
    counts = values.value_counts()
    best: dict[str, str] = {}
    for spelling in counts.index:                 # most frequent first
        best.setdefault(str(spelling).casefold(), str(spelling))
    options = sorted(best.values())
    if has_blank:
        options.append(SHIPPING_PARTNER_UNASSIGNED)
    return options


def filter_shipping_partner(orders_df: pd.DataFrame | None,
                            selected: Iterable[str] | None) -> pd.DataFrame:
    """
    Keep only the selected shipping partners' orders.

    An empty or None selection is 'all', so a seller who has never touched
    this filter sees exactly what they did before it existed.
    SHIPPING_PARTNER_UNASSIGNED in `selected` keeps rows with no partner
    recorded — it is matched on blankness, never on the literal string.
    """
    if orders_df is None or orders_df.empty:
        return pd.DataFrame() if orders_df is None else orders_df
    selected = list(selected or [])
    wanted = {str(s).strip().casefold() for s in selected
             if str(s).strip() and s != SHIPPING_PARTNER_UNASSIGNED}
    want_unassigned = SHIPPING_PARTNER_UNASSIGNED in selected
    if not wanted and not want_unassigned:
        return orders_df
    col = shipping_partner_column(orders_df)
    if col is None:
        return orders_df
    values = orders_df[col].astype("string").str.strip()
    keep = values.str.casefold().isin(wanted).fillna(False)
    if want_unassigned:
        keep = keep | values.isna() | values.eq("")
    return orders_df[keep]


def _norm_columns(frame: pd.DataFrame | None) -> set[str]:
    """Column names with case, spaces, dashes, dots and underscores collapsed."""
    if frame is None or len(getattr(frame, "columns", [])) == 0:
        return set()
    return {_SEPARATORS.sub("", str(c).lower()) for c in frame.columns}


def detect_profile(frames: dict[str, pd.DataFrame]) -> str:
    """
    Decided on columns present, never on filenames.

    Filenames are worthless here — the real ZIRON exports arrive named
    `smartbiz_orders.csv` and `shipping_rate.csv` while actually being XLSX
    archives of a different shape. Only the headers tell the truth.

    ZIRON when the orders frame carries `Order ID(Text)`, or when it carries
    `Total Order Amount` and no usable fulfilment frame came with it.

    SHIPROCKET when the fulfilment frame alone — there is no orders file to
    look at — carries both `Master SKU` and `Freight Total Amount`.

    Falls back to ZIRON — the most permissive remaining shape — when nothing
    more specific matches. Detection here is a convenience, not a contract;
    the sidebar override exists for whenever it guesses wrong, and the chosen
    profile is displayed rather than hidden.
    """
    orders = _norm_columns(frames.get("orders"))
    fship = frames.get("fship")
    shipping = frames.get("shipping")
    has_fship = fship is not None and len(fship) > 0 and len(fship.columns) > 1
    has_shipping = (shipping is not None and len(shipping) > 0
                    and len(shipping.columns) > 1)

    # SHIPROCKET has no orders export of its own to detect from — the sheet
    # goes in the fulfilment slot alone. Master SKU and Freight Total Amount
    # together are the signal; no other aggregator's fulfilment file emits
    # both headers.
    if has_fship and not has_shipping:
        fcols = _norm_columns(fship)
        if {"mastersku", "freighttotalamount"} <= fcols:
            return "shiprocket"

    return "ziron"


def profile_schema(profile: str) -> dict[str, dict[str, tuple]]:
    """The alias table for a profile — the single source of truth for its aliases."""
    return PROFILES.get(profile, PROFILES["ziron"])["schema"]


def blocked_metrics(profile: str) -> frozenset:
    """
    The profile's DEFAULT blocked set, used when no data has been assessed yet.

    Prefer the assessment on a built frame — `clean_and_merge` decides what is
    actually computable from what was actually supplied, and records it in
    `.attrs["health"]["blocked"]`. This static map is only the starting point.
    """
    return PROFILES.get(profile, PROFILES["ziron"])["blocked"]


def assess_cost_basis(lines: pd.DataFrame, cost_master: pd.DataFrame,
                      profile: str = "ziron") -> dict:
    """
    Decide whether COGS can be computed honestly from what was supplied.

    This replaces a hardcoded per-profile answer, which had a specific failure:
    the ZIRON profile declared COGS permanently uncomputable, so when a
    fulfilment export carrying SKU and Quantity was finally uploaded — closing
    blocker B1 — the dashboard went on insisting no product identifier existed.
    A blocked metric has to be a statement about the data in front of it.

    Only arithmetic impossibility blocks. Whether the supplied costs look
    plausible is not assessed and never will be — see the note on judgement
    above. Two failure codes, so the UI can name what is missing:

        B1  no product identity at all — no SKU, so nothing to cost
        B2  identities exist but not one of them found a price, so there is no
            number to multiply
        OK  costable

    Returns a dict with `computable`, `code`, `reason`, `fix`, and the counts
    behind the verdict. `uniform` and `coverage` are reported for the UI to
    caveat with; neither of them blocks.
    """
    out = {
        "profile": profile, "computable": True, "code": "OK",
        "reason": "", "fix": "",
        "sku_refs": int(len(lines)) if lines is not None else 0,
        "cost_rows": int(len(cost_master)) if cost_master is not None else 0,
        "matched_refs": 0, "coverage": 0.0, "distinct_costs": 0,
        "uniform": False, "unpriced_refs": 0, "low_coverage": False,
    }
    if lines is None or lines.empty:
        out.update(
            computable=False, code="B1",
            reason="no product identifier — nothing in this export says WHICH "
                   "items an order held, so cost cannot be attributed to it",
            fix="an order line-item export with order_id × sku × qty. An "
                "AllOrders-style fulfilment file with SKU and Quantity columns "
                "is enough.",
        )
        return out

    priced = lines["cost_price"].notna() & (lines["cost_price"] > 0) \
        if "cost_price" in lines.columns else pd.Series(False, index=lines.index)
    out["matched_refs"] = int(priced.sum())
    out["coverage"] = float(priced.mean()) if len(lines) else 0.0
    costs = (lines.loc[priced, "cost_price"] if "cost_price" in lines.columns
             else pd.Series(dtype="float64"))
    out["distinct_costs"] = int(costs.nunique())

    out["uniform"] = bool(out["distinct_costs"] <= 1)
    out["unpriced_refs"] = int(len(lines) - out["matched_refs"])
    out["low_coverage"] = bool(out["coverage"] < LOW_COST_COVERAGE)

    if out["matched_refs"] == 0:
        out.update(
            computable=False, code="B2",
            reason=f"product identities are present ({len(lines):,} line refs) "
                   "but not one of them found a price — the cost master does "
                   "not join to these SKUs, so there is no number to multiply",
            fix="a cost master keyed on the same SKU strings the fulfilment "
                "export uses.",
        )
        return out

    # Anything else is computable. A single repeated cost, a high margin, an
    # unusual-looking value: all taken as given. The UI notes what the figure
    # rests on; it does not withhold it.
    return out


def diagnose_sources(
    frames: dict[str, pd.DataFrame], profile: str = "ziron"
) -> dict[str, dict]:
    """
    Report, per source, which required columns resolved and which are missing.

    Exists so a schema mismatch produces a specific message naming the header
    that is absent, instead of a dashboard quietly full of zeros. Reads the same
    alias table the pipeline reads, so the panel and the numbers can never
    disagree about whether a column was found.
    """
    report: dict[str, dict] = {}
    optional = OPTIONAL_ROLES.get(profile, OPTIONAL_ROLES["ziron"])
    for source, roles in profile_schema(profile).items():
        frame = frames.get(source)
        if frame is None or frame.empty:
            # An absent source still has to respect the optional list. Dumping
            # every role into `missing` would fire the red "required columns not
            # found" panel for a ziron user who simply has no geography file —
            # which is the normal case, not a broken upload.
            report[source] = {
                "present": {},
                "missing": [r for r in roles if (source, r) not in optional],
                "optional_missing": [r for r in roles if (source, r) in optional],
                "columns": [], "empty": True,
            }
            continue

        present, missing, optional_missing = {}, [], []
        for role, aliases in roles.items():
            found = _pick_column(frame, *aliases)
            if found:
                present[role] = found
            elif (source, role) in optional:
                optional_missing.append(role)
            else:
                missing.append(role)

        report[source] = {
            "present": present,
            "missing": missing,
            "optional_missing": optional_missing,
            "columns": [str(c) for c in frame.columns],
            "empty": False,
        }
    return report


# ---------------------------------------------------------------------------
# Formatting helpers (Indian digit grouping without relying on locale)
# ---------------------------------------------------------------------------

def _indian_group(n: int) -> str:
    """12345678 -> '1,23,45,678'. Locale-free: en_IN is absent on most systems."""
    s = str(abs(int(n)))
    if len(s) <= 3:
        head, tail = "", s
    else:
        head, tail = s[:-3], s[-3:]
        parts = []
        while len(head) > 2:
            parts.insert(0, head[-2:])
            head = head[:-2]
        if head:
            parts.insert(0, head)
        head = ",".join(parts)
    grouped = f"{head},{tail}" if head else tail
    return f"-{grouped}" if n < 0 else grouped


def format_inr(value: Any, dash: str = "—") -> str:
    """₹12,34,567 — Indian grouping, no decimals."""
    if value is None or (isinstance(value, float) and not np.isfinite(value)) or pd.isna(value):
        return dash
    return f"₹{_indian_group(round(float(value)))}"


def format_pct(value: Any, dash: str = "—") -> str:
    """One decimal place plus a percent sign."""
    if value is None or (isinstance(value, float) and not np.isfinite(value)) or pd.isna(value):
        return dash
    return f"{float(value):.1f}%"


def format_ratio(value: Any, dash: str = "—") -> str:
    """2.41x — used for ROAS in the KPI strip."""
    if value is None or (isinstance(value, float) and not np.isfinite(value)) or pd.isna(value):
        return dash
    return f"{float(value):.2f}x"


# ---------------------------------------------------------------------------
# Stage 1 — normalisation
# ---------------------------------------------------------------------------

_CANCEL_SUFFIX = re.compile(r"[-_\s]*cancel(?:led|ed)?\s*$", re.IGNORECASE)
_SEPARATORS = re.compile(r"[-_.\s]+")


def _clean_id(series: pd.Series) -> pd.Series:
    """
    Trim an identifier and keep it a string. Never let pandas infer a number.

    Also strips a leading '#' — Shopify's own display-name convention
    ("#38395"), which a Smartbiz-shaped export built from a Shopify order
    book carries straight through. No other aggregator's id ever starts with
    '#', so stripping it here, in the one primitive every id — order spine,
    fulfilment, freight — passes through, costs nothing for anyone else and
    is what lets a Shopify-sourced order join a Fship-style fulfilment file
    that references the same order without the hash.
    """
    return (
        series.astype("string")
        .str.strip()
        .str.lstrip("#")
        .fillna("")
    )


def _strip_cancel_suffix(series: pd.Series) -> pd.Series:
    """'SB104201-Cancel' -> 'SB104201'. Case-insensitive, also handles '_cancelled'."""
    return series.str.replace(_CANCEL_SUFFIX, "", regex=True).str.strip()


_SLASH_DATE = re.compile(r"^\s*\d{1,2}/\d{1,2}/\d{4}\b")


def _parse_order_date(series: pd.Series) -> pd.Series:
    """
    Parse an Order Date column whose format is not known in advance.

    pandas' `dayfirst` flag is global, and forcing it on is unsafe: it
    silently flips the already-unambiguous ISO dates every other profile's
    orders export uses — "2026-07-02" becomes 7 February, not 2 July —
    confirmed the hard way when forcing it broke three working acceptance
    checks. So the format is detected per value instead. A Shopify-sourced
    export writes "29/10/2026, 09:50:58" (day/month/year, genuinely
    ambiguous for any day <=12); only that slash-separated shape gets
    dayfirst=True. Everything else — ISO, Shopify's own "+0000" timestamps —
    parses exactly as it always has.
    """
    text = series.astype("string")
    slash_shaped = text.str.match(_SLASH_DATE).fillna(False)
    # Each subset parsed with only its own values in scope, never the whole
    # column — pandas warns ("dayfirst=False was specified") whenever a
    # slash-shaped value reaches the default pass at all, even one this
    # branching never uses the result of, and that warning is noise the
    # caller has already resolved by routing format-correctly below.
    default_parsed = pd.to_datetime(text.where(~slash_shaped), errors="coerce")
    if not slash_shaped.any():
        return default_parsed
    dayfirst_parsed = pd.to_datetime(text.where(slash_shaped), errors="coerce",
                                     dayfirst=True)
    return default_parsed.mask(slash_shaped, dayfirst_parsed)


def normalize_status(value: Any) -> str:
    """
    Canonicalise a raw status string (spec §4.1).

    Trims, lowercases, and collapses '-', '_', '.' and whitespace before lookup,
    so 'delivered ', 'Not Dispatched' and 'RTO-Delivered' all resolve.
    Unrecognised values fall back to Pending rather than being dropped, so no
    order silently vanishes from the funnel.
    """
    if value is None or (isinstance(value, float) and np.isnan(value)):
        return STATUS_PENDING
    key = _SEPARATORS.sub("", str(value).strip().lower())
    if not key:
        return STATUS_PENDING
    if key in _STATUS_LOOKUP:
        return _STATUS_LOOKUP[key]
    # Substring fallback catches carrier-specific spellings such as
    # "rto_delivered_at_origin" or "delivered-to-customer".
    for token, canonical in (
        ("rto", STATUS_RTO), ("return", STATUS_RETURNED),
        ("cancel", STATUS_CANCELLED), ("deliver", STATUS_DELIVERED),
        ("transit", STATUS_IN_TRANSIT), ("dispatch", STATUS_PENDING),
    ):
        if token in key:
            return canonical
    return STATUS_PENDING


def _normalize_campaign(series: pd.Series) -> pd.Series:
    """Blank, whitespace, '(not set)', 'null' or 'nan' -> ORGANIC (spec §4.2.2)."""
    s = series.astype("string").str.strip()
    blank = (
        s.isna()
        | (s == "")
        | s.str.lower().isin(["(not set)", "not set", "none", "null", "nan", "organic", "-"])
    )
    return s.mask(blank, ORGANIC).fillna(ORGANIC)


def _normalize_place(series: pd.Series) -> pd.Series:
    """
    Tidy a place name so case variants group together.

    Trims, collapses runs of whitespace, and title-cases, so 'MAHARASHTRA',
    'maharashtra' and ' Maharashtra ' become one row rather than three.

    It deliberately stops there. Spelling variants ('TAMILNADU' against 'Tamil
    Nadu') are a different problem, and silently merging them would mean
    guessing at which names refer to the same place — so they stay separate and
    visible instead.
    """
    cleaned = (
        series.astype("string")
        .str.strip()
        .str.replace(r"\s+", " ", regex=True)
    )
    return cleaned.mask(cleaned.eq(""), pd.NA).str.title()


def _to_number(series: pd.Series) -> pd.Series:
    """
    Currency/quantity text -> float. Unparseable becomes NaN, never a silent 0.

    Always plain float64, never a nullable Int64/Float64. pandas 3's
    `pd.to_numeric` on a `string`-dtype input returns Int64 when every value
    happens to be a whole number (no paise means no NaN to force a float) and
    Float64 otherwise — two columns of money that should be the same dtype
    then silently are not. The split is latent until two such columns meet in
    one expression: `ful_tov.where(usable, tov)` raised "cannot safely cast
    non-equivalent float64 to int64" the moment a geography export's
    Total_Order_Value (all whole rupees) was compared against the orders
    export's Total Order Amount (has paise) — a real crash on the real ZIRON
    data, not a hypothetical one. The explicit cast forces one dtype always,
    so no downstream arithmetic or `.where()` can ever meet this mismatch.
    """
    if pd.api.types.is_numeric_dtype(series):
        return series.astype("float64")
    cleaned = (
        series.astype("string")
        .str.replace(r"[₹$€£,\s]", "", regex=True)
        .str.replace(r"^\((.*)\)$", r"-\1", regex=True)
        .str.replace("−", "-", regex=False)
    )
    return pd.to_numeric(cleaned, errors="coerce").astype("float64")


def column_index(letter: str) -> int:
    """Excel column letter -> 0-based index. 'A'->0, 'D'->3, 'R'->17, 'AA'->26."""
    n = 0
    for ch in str(letter).strip().upper():
        if not ("A" <= ch <= "Z"):
            raise ValueError(f"not a column letter: {letter!r}")
        n = n * 26 + (ord(ch) - 64)
    return n - 1


def _pick_column(df: pd.DataFrame, *candidates: str) -> str | None:
    """
    Locate a column tolerantly: exact, then case/space/underscore-insensitive,
    then — only if nothing matched — by SPREADSHEET POSITION.

    A candidate written "@D" means "column D of the sheet", counting from A.
    Positional addressing exists because some aggregator exports are specified
    to us by column letter rather than by header (iCarry: status in R, freight
    in N, value in M, id in F, state in D), and because a few of them ship
    headers that are blank, duplicated, or localised.

    Position is tried LAST and never first. A header that matches by name is
    always preferred, so inserting a column upstream degrades gracefully:
    named roles keep working, and only genuinely unnamed ones shift. The health
    panel reports which roles were resolved positionally so a silent shift is
    visible rather than merely wrong.
    """
    named = [c for c in candidates if not str(c).startswith("@")]
    for c in named:
        if c in df.columns:
            return c
    normalised = {_SEPARATORS.sub("", str(c).lower()): c for c in df.columns}
    for c in named:
        key = _SEPARATORS.sub("", c.lower())
        if key in normalised:
            return normalised[key]

    for c in candidates:
        if not str(c).startswith("@"):
            continue
        try:
            idx = column_index(str(c)[1:])
        except ValueError:
            continue
        if 0 <= idx < len(df.columns):
            return df.columns[idx]
    return None


# ---------------------------------------------------------------------------
# Stage 2-3 — explode SKU/Qty pairs and attach cost
# ---------------------------------------------------------------------------

def _dedupe_cost_master(sku_cost_df: pd.DataFrame) -> pd.DataFrame:
    """
    One row per SKU, first occurrence wins (spec §3).

    SKUs are trimmed and uppercased so ' GIFT-WRAP ' and 'gift-wrap' collapse
    onto the same key instead of quietly failing to match.
    """
    if sku_cost_df is None or sku_cost_df.empty:
        return pd.DataFrame({"sku": pd.Series(dtype="string"),
                             "cost_price": pd.Series(dtype="float64")})

    sku_col = _pick_column(sku_cost_df, *COST_SCHEMA["SKU"])
    cost_col = _pick_column(sku_cost_df, *COST_SCHEMA["Cost Price"])
    if sku_col is None or cost_col is None:
        return pd.DataFrame({"sku": pd.Series(dtype="string"),
                             "cost_price": pd.Series(dtype="float64")})

    out = pd.DataFrame({
        "sku": sku_cost_df[sku_col].astype("string").str.strip().str.upper(),
        "cost_price": _to_number(sku_cost_df[cost_col]).fillna(0.0),
    })
    out = out[out["sku"].notna() & (out["sku"] != "")]
    return out.drop_duplicates(subset="sku", keep="first").reset_index(drop=True)


# A fulfilment export sometimes writes a product's internal UUID into the SKU
# column instead of its code. It only ever happens on a VOIDED booking - the
# "Order Cancelled" row of an order that was re-booked and then shipped for
# real - and it defeats the re-booking guard below, because that guard collapses
# a repeat by SKU and a UUID never matches the code on the live row. One earring
# then costs as two.
#
# In the export this was found in: 43 such lines, every one on "Order
# Cancelled", every one with no AWB, and every one sitting on an order that also
# carries a real-SKU line - 40 of the 43 even name that line's code in
# Product_Name. So a UUID line is always a duplicate booking, never the only
# record of a sale. It is dropped, unless it is the LAST line an order has, in
# which case it is kept so the order cannot go silently zero-cost.
_UUID_SKU = (r"[0-9A-Fa-f]{8}-[0-9A-Fa-f]{4}-[0-9A-Fa-f]{4}"
             r"-[0-9A-Fa-f]{4}-[0-9A-Fa-f]{12}")


def _explode_lines(fship: pd.DataFrame) -> pd.DataFrame:
    """
    One row per (order, SKU) line.

    SKU and Qty arrive as parallel comma-separated lists. They are paired
    positionally; when Qty is shorter, ragged or unparseable, the missing
    quantity defaults to 1 rather than dropping the line (spec §4.2.3).
    """
    def _cell(value: Any) -> str:
        """
        A possibly-missing cell as a plain string.

        `str(value or "")` looks equivalent and is not: `bool(pd.NA)` RAISES
        rather than returning False, so a single blank SKU in an otherwise good
        export took the whole page down with
        `TypeError: boolean value of NA is ambiguous`. NaN was fine, pd.NA was
        not, which is why this survived every earlier export — pandas only
        produces pd.NA for nullable dtypes, and a file has to have a genuinely
        empty product cell to hit it.
        """
        if value is None or value is pd.NA:
            return ""
        try:
            if pd.isna(value):
                return ""
        except (TypeError, ValueError):
            pass                      # arrays and odd types are not missing
        return str(value)

    records: list[dict] = []
    for row_no, (order_id, raw_sku, raw_qty) in enumerate(zip(
        fship["order_id"], fship["_raw_sku"], fship["_raw_qty"]
    )):
        skus = [s.strip().upper() for s in _cell(raw_sku).split(",") if s.strip()]
        qty_tokens = [q.strip() for q in _cell(raw_qty).split(",")]
        if not skus:
            continue
        for i, sku in enumerate(skus):
            qty = 1
            if i < len(qty_tokens):
                try:
                    parsed = int(float(qty_tokens[i]))
                    qty = parsed if parsed > 0 else 1
                except (TypeError, ValueError):
                    qty = 1
            records.append({"order_id": order_id, "sku": sku, "qty": qty,
                            "_row": row_no})

    if not records:
        return pd.DataFrame({
            "order_id": pd.Series(dtype="string"),
            "sku": pd.Series(dtype="string"),
            "qty": pd.Series(dtype="int64"),
            "_uuid_sku": pd.Series(dtype="bool"),
        })

    frame = pd.DataFrame.from_records(records)

    # ---- one shipment ATTEMPT is not one more unit -------------------------
    # A fulfilment export writes one row per shipment booking, not per line
    # item. A re-booked order therefore repeats its whole contents:
    #
    #   5536796238524139  PL-31-BLACK-8  Qty 1  ₹999  Delivered        AWB ...
    #   5536796238524139  PL-31-BLACK-8  Qty 1  ₹999  Order Cancelled  no AWB
    #
    # One shoe, ₹999, two courier attempts. Summing the rows costed it as two
    # shoes — 20 delivered orders came out as 22 units and COGS read ₹20,900
    # instead of ₹19,000. The order value on both rows is the SAME ₹999, which
    # is the giveaway: it is the order's value repeated, not two sales.
    #
    # So quantities are SUMMED WITHIN a row — a cell reading "RING, RING" is
    # genuinely two rings in one shipment — and the MAX is taken ACROSS rows,
    # which keeps a real Qty=2 while collapsing a repeated booking. Summing
    # across rows overstates cost; deduplicating outright would lose a genuine
    # multi-quantity line.
    per_row = frame.groupby(["order_id", "sku", "_row"], as_index=False).agg(
        qty=("qty", "sum")
    )
    out = per_row.groupby(["order_id", "sku"], as_index=False).agg(
        qty=("qty", "max")
    )

    # Marked, not dropped here, so clean_and_merge can count what it removes.
    out["_uuid_sku"] = (out["sku"].astype("string")
                        .str.fullmatch(_UUID_SKU).fillna(False).astype(bool))
    # Keep-if-last. An order made ONLY of UUID lines keeps them: better a line
    # priced against a UUID (and reported as an uncosted SKU) than an order that
    # silently costs nothing.
    out["_uuid_sku"] &= out["order_id"].isin(
        out.loc[~out["_uuid_sku"], "order_id"].unique()
    )
    return out


# ---------------------------------------------------------------------------
# Stage 1-5 — the whole clean & merge
# ---------------------------------------------------------------------------

def _prepare_shiprocket_logistics(df: pd.DataFrame) -> pd.DataFrame:
    """
    Sum Shiprocket's four separate charge columns into one Freight column.

    Freight Total Amount, COD Charges and the two WhatsApp tracking columns
    are each billed separately; Logistic Spend is their sum. Computed once,
    on the raw sheet, so the rest of the pipeline can read a single "Freight"
    role exactly like every other profile — Shipping Charges is deliberately
    left out, it is ₹0 on every row of the reference export.
    """
    df = df.copy()
    total = pd.Series(0.0, index=df.index)
    for name in ("Freight Total Amount", "COD Charges",
                 "WhatsApp Tracking Charges", "WhatsApp Tracking Tax"):
        col = _pick_column(df, name)
        if col is not None:
            total = total + _to_number(df[col]).fillna(0.0)
    df["_shiprocket_logistics"] = total
    return df


def _shopify_orders(orders_df: pd.DataFrame,
                    match_ids: set | None = None) -> tuple[pd.DataFrame, dict]:
    """
    Turn a raw Shopify orders export into one row per order, with a join key
    that actually matches the fulfilment file.

    Two problems, both fatal if ignored.

    ONE ROW PER LINE ITEM. Shopify fills the order-level columns only on an
    order's first row; every continuation row has a blank Name, blank Total,
    blank Created at. Read as-is, a 5,000-line export looks like a few hundred
    real orders and several thousand empty ones. The id is forward-filled and
    the rows collapsed, taking each column's first non-null value.

    TWO IDENTIFIERS. "Name" is #25239, "Id" is 6936076452024, and which of them
    reached Fship depends on how the seller's integration was set up. Guessing
    produces a book where nothing joins and every order reads Cancelled — the
    loudest possible wrong answer, but still a wrong answer. So when the
    fulfilment file's ids are available, BOTH are scored against them and the
    better one wins. With no ids to score against, Name wins by default, being
    what a merchant usually sends a courier.

    Returns (frame, report). The report names the column chosen and how many
    ids each candidate matched, so the sidebar can show the decision.
    """
    report = {"join_column": None, "join_matches": {}, "line_item_rows": 0}
    if orders_df is None or orders_df.empty:
        return orders_df, report

    out = orders_df.copy()
    name_col = _pick_column(out, "Name", "Order name", "order_name")
    id_col = _pick_column(out, "Id", "ID", "order_id_shopify")
    if name_col is None and id_col is None:
        return out, report

    anchor = name_col or id_col
    filled = out[anchor].astype("string").str.strip().replace("", pd.NA).ffill()
    report["line_item_rows"] = int(len(out) - filled.nunique())
    out["_shopify_anchor"] = filled
    out = out[out["_shopify_anchor"].notna()]
    # first() takes the first NON-NULL per column, which is exactly the
    # order-level value Shopify wrote on the order's opening row.
    out = out.groupby("_shopify_anchor", sort=False, as_index=False).first()

    def _candidate(col):
        if col is None:
            return None
        # "#25239" -> "25239". Fship stores digits; the hash is Shopify's own
        # display convention and never survives an integration.
        return (out[col].astype("string").str.strip()
                .str.lstrip("#").str.strip())

    cands = {c: _candidate(c) for c in (name_col, id_col) if c is not None}
    scores = {}
    for col, values in cands.items():
        scores[col] = (int(values.isin(match_ids).sum()) if match_ids
                       else -1)
    report["join_matches"] = dict(scores)

    if match_ids and max(scores.values()) > 0:
        chosen = max(scores, key=lambda c: scores[c])
    else:
        chosen = name_col or id_col
    report["join_column"] = chosen
    out["Order ID(Text)"] = cands[chosen]
    return out.drop(columns=["_shopify_anchor"]), report


def _shopify_campaigns(campaign_df: pd.DataFrame) -> dict:
    """
    Shopify's "Total sales by UTM campaign name" report -> {order id: campaign}.

    The report is one row per (order, campaign that touched it). An order
    influenced by three campaigns gets three rows, and exactly one of them
    carries `Orders (last click) = 1` — Shopify has already done the
    attribution, so there is no tie to break here. On the real export all 5,094
    orders had exactly one winner and none had zero.

    Both identifiers are mapped, the numeric Order ID and the #-stripped Order
    name, because whichever one _shopify_orders picked as the join key has to
    find its campaign here.
    """
    out: dict[str, str] = {}
    if campaign_df is None or campaign_df.empty:
        return out
    camp = _pick_column(campaign_df, "UTM campaign name", "utm_campaign",
                        "Campaign ID", "Campaign")
    oid = _pick_column(campaign_df, "Order ID", "order_id")
    oname = _pick_column(campaign_df, "Order name", "order_name", "Name")
    won = _pick_column(campaign_df, "Orders (last click)", "Orders")
    if camp is None or (oid is None and oname is None):
        return out

    df = campaign_df.copy()
    if won is not None:
        winners = _to_number(df[won]).fillna(0) > 0
        # A report with no winning row at all is more likely a different export
        # than a book of zero orders, so fall back to every row rather than
        # returning nothing.
        if winners.any():
            df = df[winners]
    values = df[camp].astype("string").str.strip()
    df = df[values.notna() & values.ne("") & values.str.lower().ne("nan")]
    if df.empty:
        return out
    values = _normalize_campaign(df[camp])
    for col in (oid, oname):
        if col is None:
            continue
        keys = (df[col].astype("string").str.strip().str.lstrip("#").str.strip())
        for k, v in zip(keys, values):
            if k and str(k).lower() != "nan":
                out[str(k)] = v
    return out


def clean_and_merge(
    orders_df: pd.DataFrame,
    fship_df: pd.DataFrame,
    sku_cost_df: pd.DataFrame,
    shipping_df: pd.DataFrame,
    profile: str = "ziron",
    shipping_scope: str | None = None,
    campaign_df: pd.DataFrame | None = None,
) -> pd.DataFrame:
    """
    Collapse the operational files into one row per order.

    Returns columns:
        order_id, order_date, campaign_id, payment_mode, status,
        tov, gmv, cogs, freight, city, state, zone, units, cm1, cm2

    `profile` selects which shape the inputs are in — ziron (Fship, three
    files: order value from the orders export, delivery outcome from the
    shipping export falling back to Order Status, no product identifier or
    geography of its own, so COGS and CM1 come back as NaN — see
    BLOCKED_METRICS), shopify, or shiprocket. See PROFILES for the full set.

    Delivered-only revenue rules from spec §4.4 are applied here, so `gmv` is
    already zero for anything that did not deliver, while `freight` survives
    according to `shipping_scope` ("all" or "delivered").

    The dataframe carries a `.attrs["health"]` dict with ingest diagnostics.
    """
    orders_df = pd.DataFrame() if orders_df is None else orders_df.copy()
    fship_df = pd.DataFrame() if fship_df is None else fship_df.copy()
    shipping_df = pd.DataFrame() if shipping_df is None else shipping_df.copy()

    profile = profile if profile in PROFILES else "ziron"
    schema = profile_schema(profile)
    # shiprocket runs the whole ziron pipeline — orders spine, courier-then-
    # fulfilment-then-workflow status chain, blocked-cost handling, State
    # tab. Its one structural difference is that one sheet carries fulfilment
    # AND freight together (no separate shipping file), handled at the
    # points marked `single_sheet` below rather than by forking the function.
    shiprocket = profile == "shiprocket"
    single_sheet = shiprocket
    shopify = profile == "shopify"
    # Shopify differs only in where the ORDERS come from; the fulfilment and
    # courier handling, the status chain and the value rules are Fship's.
    ziron = profile in ("ziron", "shopify", "shiprocket")
    # `blocked` is decided further down, once the cost data has been seen —
    # see assess_cost_basis. A blocked metric is a statement about the data
    # supplied, not a fixed property of the profile.

    scope = str(shipping_scope or SHIPPING_SCOPE).strip().lower()
    if scope not in ("all", "delivered"):
        scope = "all"

    # Under ziron the fulfilment slot is a secondary source: geography, product
    # identity, and — since the merchant asked for cancellations to be read from
    # both reports — fulfilment status.
    #
    # What is still deliberately NOT read from it is order value. The orders
    # export settled revenue; letting a third file quietly overrule it is how a
    # dashboard starts disagreeing with itself. Status IS read, as a ranked tier
    # below the courier — and it may recognise a delivery, because it reports
    # the carrier's own scans rather than a checkout flag. See the status chain
    # further down.
    geo_df = pd.DataFrame()
    fship_ignored = False
    if ziron:
        geo_df = fship_df
        fship_ignored = not fship_df.empty
        fship_df = pd.DataFrame()

    # Shiprocket bills freight, COD and WhatsApp tracking as four separate
    # columns; Logistic Spend is their sum. Computed once here so the single
    # "Freight" role the single_sheet pipeline reads can point at one column,
    # exactly like every other profile's Freight role.
    if shiprocket and not geo_df.empty:
        geo_df = _prepare_shiprocket_logistics(geo_df)

    # Normally a Smartbiz export fills the "orders" slot, exactly as it does
    # under Fship and iCarry. A seller with no Smartbiz export of their own
    # still works: when the slot arrives empty, the Shiprocket sheet is read
    # twice — once below as the fulfilment/freight source (via geo_df), and
    # here as a fallback orders spine, since it is the only file there is.
    if shiprocket and orders_df.empty and not geo_df.empty:
        orders_df = geo_df.copy()

    # ---- orders spine -----------------------------------------------------
    # Aliases come from the profile's schema so the diagnostics panel and the
    # pipeline can never disagree about whether a column was found.
    o_roles = schema["orders"]
    shopify_report: dict = {}
    if shopify:
        # Scored against the fulfilment file's own ids, so the join key is
        # chosen by evidence rather than by assumption. Done before any role is
        # read, because it is what creates the "Order ID(Text)" column the
        # Order ID role points at.
        # geo_df, not fship_df: a few lines above, the ziron branch moved the
        # fulfilment frame into geo_df and emptied fship_df. Reading the wrong
        # one scores every candidate zero, silently falls back to Name, and
        # produces a book where nothing joins.
        _f_ids = set()
        _ful = geo_df if (geo_df is not None and not geo_df.empty) else fship_df
        if _ful is not None and not _ful.empty and "fship" in schema:
            _fc = _pick_column(_ful, *schema["fship"]["Order ID"])
            if _fc is not None:
                _f_ids = set(_ful[_fc].astype("string").str.strip()
                             .dropna().tolist())
        orders_df, shopify_report = _shopify_orders(orders_df, _f_ids)
    o_id = _pick_column(orders_df, *o_roles["Order ID"])
    o_date = _pick_column(orders_df, *o_roles["Order Date"])
    o_camp = _pick_column(orders_df, *o_roles["Campaign ID"])
    o_pay = _pick_column(orders_df, "Payment Mode", "PaymentMode", "payment_mode",
                         "Payment Method")
    o_status = (_pick_column(orders_df, *o_roles["Order Status"])
                if "Order Status" in o_roles else None)
    o_tov = (_pick_column(orders_df, *o_roles["Total Order Amount"])
             if "Total Order Amount" in o_roles else None)

    if o_id is None:
        spine: dict[str, Any] = {
            "order_id": pd.Series(dtype="string"),
            "order_date": pd.Series(dtype="datetime64[ns]"),
            "campaign_id": pd.Series(dtype="string"),
            "payment_mode": pd.Series(dtype="string"),
        }
        if ziron:
            spine["_fallback_status"] = pd.Series(dtype="string")
            spine["_order_tov"] = pd.Series(dtype="float64")
        orders = pd.DataFrame(spine)
        duplicate_orders = 0
    else:
        spine = {
            "order_id": _clean_id(orders_df[o_id]),
            "order_date": _parse_order_date(orders_df[o_date])
            if o_date else pd.NaT,
            "campaign_id": _normalize_campaign(orders_df[o_camp])
            if o_camp else ORGANIC,
            "payment_mode": orders_df[o_pay].astype("string").str.strip()
            if o_pay else pd.NA,
        }
        if ziron:
            # Order Status is the fallback only; the courier overrules it.
            spine["_fallback_status"] = (
                orders_df[o_status].map(_normalize_order_status)
                if o_status else STATUS_PENDING
            )
            # Total Order Amount, never Taxable Amount — the latter exceeds it
            # on 90 rows, so it is not a tax-exclusive version of the same
            # figure and cannot be used as a revenue proxy.
            spine["_order_tov"] = (
                _to_number(orders_df[o_tov]).fillna(0.0) if o_tov else 0.0
            )
        orders = pd.DataFrame(spine)
        orders = orders[orders["order_id"] != ""]
        # A repeated order in the SPINE would be counted twice in Orders Placed
        # and would double its own revenue. Dropped, but counted rather than
        # silently swallowed — a duplicated orders export is a real thing that
        # happens when two date ranges are concatenated by hand.
        duplicate_orders = int(orders["order_id"].duplicated().sum())
        orders = orders.drop_duplicates(subset="order_id", keep="first")

    # ---- repairing ids Excel destroyed ------------------------------------
    # A 16-digit order id has more significant digits than a float64 can hold.
    # Open the export in Excel, save it, and the id in the FILE becomes
    # "1.02619E+15" — the trailing digits are gone, not hidden. Every join then
    # misses, and a page of real orders shows almost no revenue against full ad
    # spend, which reads as "every campaign is losing money".
    #
    # The orders spine is the reference: an id that survived intact there can be
    # matched back from its mangled rendering elsewhere, and only when exactly
    # one candidate exists. A wrong join is worse than a missed one — it would
    # move one order's revenue and freight onto another.
    #
    # This is a repair, not a fix. The fix is exporting without Excel touching
    # the column, and the health panel says so.
    id_recovery = build_id_recovery(orders["order_id"]) if len(orders) else {}
    ids_repaired = 0

    def _join_id(series: pd.Series) -> pd.Series:
        """Clean, strip any -Cancel suffix, then undo Excel where possible."""
        nonlocal ids_repaired
        cleaned = _strip_cancel_suffix(_clean_id(series))
        repaired, n = _repair_ids(cleaned, id_recovery)
        ids_repaired += n
        return repaired

    # ---- fship: status, value, geography ----------------------------------
    # Every surviving profile (ziron, shopify, shiprocket) sets `ziron = True`
    # above and already emptied `fship_df` into `geo_df` before this point, so
    # this slot is always empty — status/geography/SKU come from `geo_df`
    # instead (see "explode lines" and "geography" further down). Kept as an
    # always-empty placeholder so the merge chain downstream is unchanged.
    fship = pd.DataFrame({
        "order_id": pd.Series(dtype="string"),
        "_raw_sku": pd.Series(dtype="string"),
        "_raw_qty": pd.Series(dtype="string"),
        "status": pd.Series(dtype="string"),
        "tov": pd.Series(dtype="float64"),
        "city": pd.Series(dtype="string"),
        "state": pd.Series(dtype="string"),
    })

    # ---- explode lines and cost them --------------------------------------
    # Under ziron the SKU/Qty columns come from the fulfilment export when it
    # has them — it is the only file in the ZIRON set that says WHICH items an
    # order held.
    lines_source = fship
    if ziron and not geo_df.empty and "fship" in schema:
        g_roles = schema["fship"]
        l_id = _pick_column(geo_df, *g_roles["Order ID"])
        l_sku = _pick_column(geo_df, *g_roles["SKU"]) if "SKU" in g_roles else None
        l_qty = _pick_column(geo_df, *g_roles["Qty"]) if "Qty" in g_roles else None
        if l_id is not None and l_sku is not None:
            lines_source = pd.DataFrame({
                "order_id": _join_id(geo_df[l_id]),
                "_raw_sku": geo_df[l_sku].astype("string"),
                "_raw_qty": (geo_df[l_qty].astype("string") if l_qty
                             else pd.Series("1", index=geo_df.index, dtype="string")),
            })
            lines_source = lines_source[lines_source["order_id"] != ""]

    lines = _explode_lines(lines_source)

    # Voided-booking lines whose SKU is a UUID (see _explode_lines). Counted
    # before they go, so the health panel names what was removed rather than
    # quietly shrinking COGS.
    _uuid_line = (lines["_uuid_sku"].astype(bool) if "_uuid_sku" in lines
                  else pd.Series(False, index=lines.index))
    uuid_lines_dropped = int(_uuid_line.sum())
    uuid_units_dropped = int(lines.loc[_uuid_line, "qty"].sum()) if uuid_lines_dropped else 0
    uuid_orders_affected = int(lines.loc[_uuid_line, "order_id"].nunique()) if uuid_lines_dropped else 0
    lines = (lines.loc[~_uuid_line]
             .drop(columns=["_uuid_sku"], errors="ignore")
             .reset_index(drop=True))

    cost_master = _dedupe_cost_master(sku_cost_df)
    lines = lines.merge(cost_master, on="sku", how="left")
    cost_misses = int(lines["cost_price"].isna().sum())
    missing_skus = sorted(lines.loc[lines["cost_price"].isna(), "sku"].unique().tolist())

    # Assessed before the NaN fill, so "no price found" stays distinguishable
    # from "priced at zero".
    cost_basis = assess_cost_basis(lines, cost_master, profile)
    blocked = frozenset() if cost_basis["computable"] else COST_BLOCKED

    # Kept per order so the banners can be recomputed for whatever slice of the
    # book is currently on screen — see view_health().
    lines["_unpriced"] = lines["cost_price"].isna() | (lines["cost_price"] <= 0)
    lines["cost_price"] = lines["cost_price"].fillna(0.0)
    lines["line_cogs"] = lines["qty"] * lines["cost_price"]

    per_order_cogs = lines.groupby("order_id", as_index=False).agg(
        cogs=("line_cogs", "sum"), units=("qty", "sum"),
        sku_refs=("sku", "size"), unpriced_refs=("_unpriced", "sum"),
    )

    # ---- one fship row per order ------------------------------------------
    # An order can appear on several fship rows; the TOV is the order-level
    # value repeated, so take the max rather than summing it into a phantom.
    if fship.empty:
        per_order_fship = pd.DataFrame({
            "order_id": pd.Series(dtype="string"),
            "status": pd.Series(dtype="string"),
            "tov": pd.Series(dtype="float64"),
            "city": pd.Series(dtype="string"),
            "state": pd.Series(dtype="string"),
        })
    else:
        per_order_fship = fship.groupby("order_id", as_index=False).agg(
            status=("status", _worst_status),
            tov=("tov", "max"),
            city=("city", "first"),
            state=("state", "first"),
        )

    # ---- freight ----------------------------------------------------------
    # Under icarry and shiprocket there is no shipping slot at all: the
    # aggregator bills in the same sheet it reports fulfilment in, so the
    # freight frame IS the fulfilment frame and the schema's shipping roles do
    # not exist. Everything downstream of this block is identical either way.
    s_roles = schema.get("shipping", {})
    freight_df = geo_df if single_sheet else shipping_df
    freight_rejected = ""
    if single_sheet:
        f_roles = schema["fship"]
        s_id = _pick_column(freight_df, *f_roles["Order ID"])
        s_amt = (_pick_column(freight_df, *f_roles["Freight"])
                 if "Freight" in f_roles else None)
        s_status = s_zone = None

        # ---- guard: a positionally-resolved money column must look like money
        #
        # Column N is freight in the iCarry sheet. In a ZIRON AllOrders export
        # column N is PINCODE. Nothing in the alias list catches that — a
        # pincode is numeric, non-null and positive — so picking the wrong
        # profile would charge roughly ₹1,10,000 of "freight" to every order and
        # produce a page of confident, catastrophic nonsense.
        #
        # The check is a comparison, not a pattern: real freight is a fraction
        # of what the order was worth. A column whose typical value exceeds the
        # typical ORDER VALUE is not a shipping charge, whatever it is. That
        # holds for pincodes, phone numbers, invoice numbers and timestamps
        # alike, and it needs no list of things to exclude.
        #
        # Only applied when the column was found by POSITION. A column actually
        # headed "Logistic Charges" is taken at its word — the merchant's data
        # is accepted, and only a blind guess has to earn its place.
        if s_amt is not None and not freight_df.empty:
            named = {_SEPARATORS.sub("", str(a).lower())
                     for a in f_roles["Freight"] if not str(a).startswith("@")}
            by_position = _SEPARATORS.sub("", str(s_amt).lower()) not in named
            v_col = (_pick_column(freight_df, *f_roles["TOV"])
                     if "TOV" in f_roles else None)
            if by_position and v_col is not None:
                amounts = _to_number(freight_df[s_amt])
                values = _to_number(freight_df[v_col])
                amounts = amounts[amounts > 0]
                values = values[values > 0]
                if len(amounts) and len(values) and \
                        amounts.median() > values.median():
                    freight_rejected = (
                        f"column {s_amt!r} was matched by position, but its "
                        f"typical value (₹{amounts.median():,.0f}) exceeds the "
                        f"typical order value (₹{values.median():,.0f}), so it "
                        f"is not a shipping charge. Logistic Spend is ₹0 until "
                        f"the right column is supplied — check the profile is "
                        f"correct and that the sheet still has charges in N."
                    )
                    s_amt = None
    else:
        s_id = _pick_column(shipping_df, *s_roles["OrderId"])
        s_amt = _pick_column(shipping_df, *s_roles["Total_Freight_Charges"])
        s_status = (_pick_column(shipping_df, *s_roles["Shipment_Status"])
                    if "Shipment_Status" in s_roles else None)
        s_zone = (_pick_column(shipping_df, *s_roles["Zone_Name"])
                  if "Zone_Name" in s_roles else None)

    freight_rows_deduped = 0
    if s_id is None or s_amt is None or freight_df.empty:
        per_order_freight = pd.DataFrame({
            "order_id": pd.Series(dtype="string"),
            "freight": pd.Series(dtype="float64"),
        })
    else:
        # The AWB is the unit a courier bills on, so it is also the unit that
        # tells a genuine second leg apart from a repeated row. Two rows with
        # DIFFERENT AWBs are two real charges; two rows with the SAME AWB are
        # one charge exported twice.
        s_awb = (_pick_column(freight_df, "AWB_No", "AWB No", "AWB", "awb_no",
                              "Tracking Number", "Waybill")
                 if not single_sheet else None)
        freight = pd.DataFrame({
            "order_id": _join_id(freight_df[s_id]),
            "freight": _to_number(freight_df[s_amt]).fillna(0.0),
            "_awb": (freight_df[s_awb].astype("string").str.strip()
                     if s_awb is not None else pd.NA),
        })
        freight = freight[freight["order_id"] != ""]

        freight_rows_deduped = 0
        if s_awb is not None:
            real = freight["_awb"].notna() & freight["_awb"].ne("") \
                & freight["_awb"].str.lower().ne("nan")
            keyed, unkeyed = freight[real], freight[~real]
            before = len(keyed)
            keyed = keyed.drop_duplicates(subset=["order_id", "_awb"], keep="first")
            freight_rows_deduped = before - len(keyed)
            freight = pd.concat([keyed, unkeyed], ignore_index=True)

        # ziron SUMS across AWBs: its courier file writes one row per shipment
        # leg, so a re-shipped order legitimately carries two AWBs and two real
        # charges. Three orders in the reference export are like that, with
        # different AWBs and different amounts.
        #
        # icarry and shiprocket take the MAX instead, because each file is one
        # row per order (shiprocket: one row per order-LINE, but the charge
        # columns are order-level values repeated on every line) and the
        # charge is the order's whole freight. Summing a repeated row there
        # would silently double that order's logistics cost.
        per_order_freight = freight.groupby("order_id", as_index=False).agg(
            freight=("freight", "max" if single_sheet else "sum")
        )

    # ---- ziron: delivery outcome and billing zone from the courier ---------
    # `s_id` above may have been resolved against the FULFILMENT frame (icarry
    # reads freight from there), so it must never be used to index shipping_df.
    # Doing so raised KeyError: 'Client Order Id' — an iCarry column name looked
    # up in a courier file — whenever an icarry upload also had something in the
    # shipping slot, which the bundled-sample fallback made routine.
    #
    # icarry has no courier source at all, so the block is skipped outright
    # rather than guarded on shipping_df being empty.
    s_awb_date = (_pick_column(shipping_df, *s_roles["AWB_Assigned_Date"])
                  if "AWB_Assigned_Date" in s_roles else None)
    courier_id = None if single_sheet else s_id

    if ziron and courier_id is not None and not shipping_df.empty:
        s_id = courier_id
        ship = pd.DataFrame({
            "order_id": _join_id(shipping_df[s_id]),
            "ship_status": (shipping_df[s_status].map(_normalize_shipment_status)
                            if s_status else pd.NA),
            "zone": (shipping_df[s_zone].astype("string").str.strip()
                     if s_zone else pd.NA),
            # Earliest leg: a re-shipped order was dispatched when it first left.
            "dispatch_date": (pd.to_datetime(shipping_df[s_awb_date], errors="coerce")
                              if s_awb_date else pd.NaT),
        })
        ship = ship[ship["order_id"] != ""]
        per_order_ship = ship.groupby("order_id", as_index=False).agg(
            ship_status=("ship_status", _shipment_outcome),
            zone=("zone", "first"),
            dispatch_date=("dispatch_date", "min"),
        )
    else:
        per_order_ship = pd.DataFrame({
            "order_id": pd.Series(dtype="string"),
            "ship_status": pd.Series(dtype="string"),
            "zone": pd.Series(dtype="string"),
            "dispatch_date": pd.Series(dtype="datetime64[ns]"),
        })

    # ---- ziron: optional geography ----------------------------------------
    _empty_geo = pd.DataFrame({
        "order_id": pd.Series(dtype="string"),
        "geo_state": pd.Series(dtype="string"),
        "geo_city": pd.Series(dtype="string"),
    })
    per_order_geo = _empty_geo
    if ziron and not geo_df.empty and "fship" in schema:
        g_roles = schema["fship"]
        g_id = _pick_column(geo_df, *g_roles["Order ID"])
        g_state = _pick_column(geo_df, *g_roles["State"])
        g_city = _pick_column(geo_df, *g_roles["City"])
        if g_id is not None and g_state is not None:
            geo = pd.DataFrame({
                "order_id": _join_id(geo_df[g_id]),
                "geo_state": _normalize_place(geo_df[g_state]),
                "geo_city": (_normalize_place(geo_df[g_city])
                             if g_city else pd.Series(pd.NA, index=geo_df.index)),
            })
            geo = geo[(geo["order_id"] != "")
                      & geo["geo_state"].notna() & (geo["geo_state"] != "")]
            if not geo.empty:
                per_order_geo = geo.groupby("order_id", as_index=False).agg(
                    geo_state=("geo_state", "first"),
                    geo_city=("geo_city", "first"),
                )

    # ---- ziron: fulfilment outcome (middle tier) --------------------------
    # Read from the same file as geography, but kept in its own frame and its
    # own merge because the two have different join populations: geography is
    # dropped for rows with no State, and a row with no State can still carry a
    # perfectly good "Order Cancelled".
    #
    # Note this uses the SHIPMENT vocabulary, not the order-status vocabulary.
    # The fulfilment export speaks the courier's language — "RTO Delivered",
    # "RTO In Transit", "Order Cancelled", "Undelivered" — so both RTO spellings
    # fold into RTO exactly as they do on the courier file.
    per_order_ful = pd.DataFrame({
        "order_id": pd.Series(dtype="string"),
        "ful_status": pd.Series(dtype="string"),
        "ful_dispatch": pd.Series(dtype="datetime64[ns]"),
        "ful_tov": pd.Series(dtype="float64"),
        # Presence, not status. An order can appear in the sheet with a blank
        # Status, and "the warehouse has a record of this" is a different fact
        # from "the warehouse says it was delivered" — the cancellation rule
        # turns on the first one.
        "ful_seen": pd.Series(dtype="bool"),
    })
    fship_duplicate_orders = 0
    positional_roles: list[str] = []
    if ziron and not geo_df.empty and "fship" in schema:
        f_roles = schema["fship"]
        f_id = _pick_column(geo_df, *f_roles["Order ID"])
        f_status = (_pick_column(geo_df, *f_roles["Status"])
                    if "Status" in f_roles else None)
        f_pick = (_pick_column(geo_df, *f_roles["Pickup Date"])
                  if "Pickup Date" in f_roles else None)
        # Order value from the aggregator's own sheet (iCarry column M). Used
        # only where the orders export has nothing — see the coalesce below.
        f_tov = (_pick_column(geo_df, *f_roles["TOV"])
                 if "TOV" in f_roles else None)

        # Record which roles had to fall back to a column letter, so a shifted
        # sheet is visible in the health panel instead of merely wrong.
        f_sku_seen = (_pick_column(geo_df, *f_roles["SKU"])
                      if "SKU" in f_roles else None)
        for role, found in (("Order ID", f_id), ("Status", f_status),
                            ("TOV", f_tov), ("SKU", f_sku_seen)):
            aliases = f_roles.get(role, ())
            named = {_SEPARATORS.sub("", str(a).lower())
                     for a in aliases if not str(a).startswith("@")}
            if found is not None and _SEPARATORS.sub("", str(found).lower()) not in named:
                positional_roles.append(role)

        if f_id is not None and (f_status is not None or f_pick is not None
                                 or f_tov is not None):
            ful = pd.DataFrame({
                "order_id": _join_id(geo_df[f_id]),
                "ful_status": (geo_df[f_status].map(_normalize_shipment_status)
                               if f_status else pd.NA),
                "ful_dispatch": (pd.to_datetime(geo_df[f_pick], errors="coerce")
                                 if f_pick else pd.NaT),
                "ful_tov": (_to_number(geo_df[f_tov]) if f_tov else np.nan),
            })
            # Only the empty id is dropped now. A row with no status, no
            # pickup date and no value still PROVES the warehouse has a record
            # of the order, and under the new cancellation rule that presence
            # is itself load-bearing — filtering it out would report the order
            # as absent and cancel it.
            ful = ful[ful["order_id"] != ""]
            fship_duplicate_orders = int(len(ful) - ful["order_id"].nunique())
            if not ful.empty:
                # _shipment_outcome, not _worst_status: several fulfilment rows
                # for one order are legs of one journey, so a cancelled label
                # must not mask a delivered sibling. Same reasoning, same
                # function, as the courier collapse above.
                per_order_ful = ful.groupby("order_id", as_index=False).agg(
                    ful_status=("ful_status", _shipment_outcome),
                    ful_seen=("order_id", "size"),
                    ful_dispatch=("ful_dispatch", "min"),
                    # max, never sum: an order value repeated across rows is one
                    # order's value, and summing it mints revenue that was never
                    # booked. Same rule the sample profile's TOV already follows.
                    ful_tov=("ful_tov", "max"),
                )
                per_order_ful["ful_seen"] = per_order_ful["ful_seen"] > 0

    # ---- assemble ---------------------------------------------------------
    # Every merge is a left join onto the orders spine and every right-hand
    # frame is already one row per order, so the row count cannot grow. The
    # three re-shipped ZIRON orders were collapsed above rather than being
    # allowed to fan 3,638 orders into 3,641 rows.
    df = (
        orders
        .merge(per_order_fship, on="order_id", how="left")
        .merge(per_order_cogs, on="order_id", how="left")
        .merge(per_order_freight, on="order_id", how="left")
        .merge(per_order_ship, on="order_id", how="left")
        .merge(per_order_geo, on="order_id", how="left")
        .merge(per_order_ful, on="order_id", how="left")
    )

    resolved_by_fulfilment = 0
    fulfilment_cancelled = 0
    orders_absent_from_fulfilment = 0
    cancel_overruled_by_courier = 0
    if ziron:
        # ---- the status chain -------------------------------------------
        # Three sources, ranked by how completely each covers the book:
        #
        #   1. fulfilment (fship Status)                — every order that shipped
        #   2. courier  (shipping_rate Shipment_Status) — the orders since INVOICED
        #   3. orders   (smartbiz Order Status)         — a workflow flag
        #
        # The fulfilment sheet leads on the merchant's instruction: "Check all
        # order ID with fulfilment sheet then decide order status."
        #
        # Measured before the swap, so the cost of it is known rather than
        # assumed: on the real export the two shipment sources both cover 9,019
        # orders and DISAGREE ON ONE (Out For Delivery vs Undelivered), and every
        # order in the courier file is also in the fulfilment file. So the
        # re-rank is close to free — what it buys is a single, statable rule.
        has_ful = df["ful_status"].notna()
        # Coverage: does the courier have a record at all? Reported to the user
        # and unchanged by which source we happen to believe first.
        seen_by_courier = df["ship_status"].notna()
        # Precedence: is the courier the source we actually take? Only where
        # fulfilment has nothing to say.
        has_ship = seen_by_courier & (~has_ful)

        ful = df["ful_status"]
        fallback = df["_fallback_status"]
        if not ZIRON_FALLBACK_MAY_DELIVER:
            # The no-minting rule: a source with no shipment evidence behind it
            # may assign any status EXCEPT Delivered, because Delivered is the
            # only status that recognises revenue. Every other outcome is worth
            # ₹0, so a wrong guess there costs a funnel count and nothing more.
            #
            # Demoted to In Transit rather than dropped, so the order stays in
            # the funnel and in the confirmed denominator — it simply earns no
            # NMV.
            #
            # It applies to the ORDERS EXPORT'S flag only, and not to the
            # fulfilment report.
            #
            # That distinction was originally drawn in the wrong place. The
            # fulfilment export was treated as evidence-free because it carries
            # no AWB of its own — but it speaks the COURIER's vocabulary
            # ("Delivered", "RTO Delivered", "Returned to Origin"), which means
            # it is reporting what the carrier told the aggregator, not what an
            # operator typed into a workflow field. It is a shipment record with
            # a missing column, not a guess.
            #
            # Demoting it had a severe practical cost: a courier billing export
            # covers only the orders that have been INVOICED, while the
            # fulfilment export covers everything shipped. On a real seller that
            # gap left 2 delivered orders out of 110 — every genuinely delivered
            # order downgraded to In Transit, NMV near zero, and every campaign
            # apparently at a loss.
            #
            # The orders export's own `Order Status` is still demoted, under
            # every profile: that one IS a workflow flag, set at checkout and
            # frequently never revisited.
            fallback = fallback.mask(fallback.eq(STATUS_DELIVERED), STATUS_IN_TRANSIT)

        df["status"] = ful.where(
            has_ful, df["ship_status"].where(has_ship, fallback)
        )

        # One exception to fulfilment leading, and it is the same principle the
        # multi-leg collapse already applies inside the fulfilment file: a
        # cancellation says something about the LABEL, not about the parcel. So
        # where fulfilment says "Order Cancelled" but the courier has a record
        # of the thing physically moving, the movement wins.
        #
        # Applied across files for exactly the reason it is applied within one:
        # otherwise a voided line raised after delivery deletes a real sale, its
        # revenue and the freight already paid on it. On this export the two
        # sources disagree on ONE order in 9,019, so this is a guard against a
        # rare and expensive case rather than a routine correction.
        _label_voided = (
            has_ful & ful.eq(STATUS_CANCELLED)
            & df["ship_status"].notna()
            & df["ship_status"].isin(SHIPPED_STATUSES)
        )
        cancel_overruled_by_courier = int(_label_voided.sum())
        df["status"] = df["status"].mask(_label_voided, df["ship_status"])

        # ---- absent from the fulfilment sheet means cancelled -------------
        # The merchant's rule: "In Cancelled, consider orders whose Order ID is
        # not in Fulfilment Sheet, and Order Cancelled status in Fulfilment
        # Sheet." An order the warehouse never saw is not a backlog — it never
        # became a shipment at all.
        #
        # The second half of that rule needs no code: an order whose only
        # fulfilment row says "Order Cancelled" already collapses to Cancelled.
        # What the collapse deliberately does NOT do is let a cancelled row mask
        # a live sibling — 44 orders here carry BOTH a voided line and a real
        # outcome (21 Delivered, 23 RTO Delivered), and reading the rule
        # literally would have deleted 21 genuine deliveries along with their
        # revenue and the freight already paid on them. Those keep their outcome.
        # Guarded on the sheet existing at all. With no fulfilment file every
        # order is "absent", and cancelling the entire book because a slot was
        # left empty would be the worst possible failure mode.
        _have_ful_sheet = bool(df["ful_seen"].fillna(False).any())
        absent_from_fulfilment = (
            ~df["ful_seen"].fillna(False).astype(bool) if _have_ful_sheet
            else pd.Series(False, index=df.index)
        )
        orders_absent_from_fulfilment = int(absent_from_fulfilment.sum())
        df["status"] = df["status"].mask(absent_from_fulfilment, STATUS_CANCELLED)

        # Order value. The fulfilment export's own Total_Order_Value is what
        # the seller reconciles NMV against, so it is authoritative wherever it
        # carries a figure; the orders export fills in behind it.
        #
        # This reverses an earlier rule that kept revenue with the orders export
        # on the grounds that a second file should not re-price a settled
        # number. What that rule missed is that the two files are not describing
        # the same thing: the orders export holds the amount at checkout, the
        # fulfilment export holds the amount actually invoiced and shipped, and
        # it is the second one the seller is paid on.
        #
        # Two things are deliberately NOT taken from that file, because they
        # would MOVE revenue rather than price it:
        #   the ROW SET — an order the orders export never recorded is not
        #     revenue this dashboard recognises, whatever the courier shipped;
        #   the DATE — this export's Order_Date runs one day later than the
        #     placed date on 98% of orders, so grouping on it would push a
        #     day's worth of revenue across every month boundary.
        # Both still come from the orders export, joined on order id.
        df["tov"] = df["_order_tov"]
        tov_from_fulfilment = 0
        tov_disagreements = 0
        tov_delta = 0.0
        if "ful_tov" in df.columns:
            usable = df["ful_tov"].notna() & (df["ful_tov"] > 0)
            # Measured BEFORE the swap, so the health panel reports what moved
            # instead of the two files being silently reconciled.
            both = usable & df["_order_tov"].notna() & (df["_order_tov"] > 0)
            _apart = both & ((df["_order_tov"] - df["ful_tov"]).abs() > 0.01)
            tov_disagreements = int(_apart.sum())
            tov_delta = float(
                (df.loc[_apart, "ful_tov"] - df.loc[_apart, "_order_tov"]).sum()
            )
            df["tov"] = df["ful_tov"].where(usable, df["tov"])
            tov_from_fulfilment = int(usable.sum())

        resolved_by_fulfilment = int(
            (has_ful & df["ship_status"].isna()).sum()
        )
        # Cancellations the fulfilment report CONTRIBUTED, not the ones it
        # merely agreed with. On the real export 62 orders are marked "Order
        # Cancelled" there, but 18 of them were already Cancelled through the
        # orders export. Reporting 62 would overstate what this tier added by
        # more than a third; 44 is the number of orders that actually moved.
        _ful_cancel = (has_ful & df["ful_status"].eq(STATUS_CANCELLED)
                       & ~df["_fallback_status"].eq(STATUS_CANCELLED)
                       # ...and the cancellation actually stuck. Where the
                       # courier overruled it the order is Delivered or RTO, and
                       # flagging it as a fulfilment cancellation would have the
                       # health panel contradict the funnel.
                       & df["status"].eq(STATUS_CANCELLED))
        fulfilment_cancelled = int(_ful_cancel.sum())
        # Kept per order so a filtered view can recount it. Without this the
        # banner mixed scopes in a single sentence: "N orders in this view were
        # resolved by fulfilment, of which 44 were cancelled" — where N followed
        # the date filter and 44 described the whole book.
        df["cancelled_by_fulfilment"] = _ful_cancel.fillna(False).astype(bool)
        fallback_delivered_demoted = (
            0 if ZIRON_FALLBACK_MAY_DELIVER
            else int((
                # Only the orders export's workflow flag is demoted now, so only
                # it can be counted here.
                (~has_ship) & (~has_ful)
                & df["_fallback_status"].eq(STATUS_DELIVERED)
            ).sum())
        )
    else:
        has_ship = df["status"].notna()
        seen_by_courier = has_ship
        fallback_delivered_demoted = 0
        tov_from_fulfilment = 0
        tov_disagreements = 0
        tov_delta = 0.0
        df["cancelled_by_fulfilment"] = False

    # ---- are these even the same seller's files? --------------------------
    # A wrong-seller upload has a distinctive shape: the logistics files agree
    # with each other and with nothing in the orders file. A stale export or a
    # date mismatch breaks each join independently; only a different order book
    # lines up like this. Worth naming, because the page it produces — ₹0 NMV,
    # 0% shipping coverage, every campaign at a loss — otherwise reads as a
    # catastrophic quarter rather than as the wrong file in a slot.
    _spine_ids = set(orders["order_id"]) if len(orders) else set()
    _ship_ids = set(per_order_ship["order_id"]) if len(per_order_ship) else set()
    _ful_ids = set(per_order_ful["order_id"]) if len(per_order_ful) else set()
    _geo_ids = set(per_order_geo["order_id"]) if len(per_order_geo) else set()
    _other = _ful_ids | _geo_ids
    foreign_book = bool(
        _spine_ids and _ship_ids and _other
        and not (_ship_ids & _spine_ids)
        and not (_other & _spine_ids)
        and len(_ship_ids & _other) >= max(1, int(0.5 * min(len(_ship_ids),
                                                            len(_other))))
    )

    orders_matched_shipping = int(
        (seen_by_courier if ziron else has_ship).sum()
    )
    orders_without_fship = int((~(seen_by_courier if ziron else has_ship)).sum())
    # Retained as columns so a filtered view can recount both tiers. Without
    # these, view_health() would have to re-derive "which source answered for
    # this order" from a frame that no longer carries the source columns, and
    # would silently attribute every fulfilment resolution to the workflow flag.
    df["matched_shipping"] = (
        (seen_by_courier if ziron else has_ship).fillna(False).astype(bool)
    )
    df["matched_fulfilment"] = (
        has_ful.fillna(False).astype(bool) if ziron
        else pd.Series(False, index=df.index)
    )
    df["resolved_by_fulfilment"] = (
        (has_ful & ~seen_by_courier).fillna(False).astype(bool) if ziron
        else pd.Series(False, index=df.index)
    )

    if ziron:
        # Geography, when a file supplied it. Overwrites the always-NA columns
        # the empty fulfilment path left behind.
        df["state"] = df["geo_state"]
        df["city"] = df["geo_city"]

    # Dispatch date: the courier's AWB date, falling back to the fulfilment
    # file's pickup date. Informational only — nothing filters or groups on it.
    # It exists so the page can say WHY its delivered count differs from a
    # courier report, which is windowed on this date rather than on Order Date.
    if "dispatch_date" not in df.columns:
        df["dispatch_date"] = pd.NaT
    if "ful_dispatch" in df.columns:
        df["dispatch_date"] = df["dispatch_date"].fillna(df["ful_dispatch"])
        df = df.drop(columns=["ful_dispatch"])

    df["status"] = df["status"].fillna(STATUS_PENDING)
    df["tov"] = df["tov"].fillna(0.0).astype("float64")
    df["cogs"] = df["cogs"].fillna(0.0).astype("float64")
    df["units"] = df["units"].fillna(0).astype("int64")
    df["sku_refs"] = df["sku_refs"].fillna(0).astype("int64") if "sku_refs" in df.columns else 0
    df["unpriced_refs"] = (df["unpriced_refs"].fillna(0).astype("int64")
                           if "unpriced_refs" in df.columns else 0)
    df["freight"] = df["freight"].fillna(0.0).astype("float64")
    df["city"] = df["city"].fillna("Unknown")
    df["state"] = df["state"].fillna(STATE_UNKNOWN if ziron else "Unknown")
    df["zone"] = df["zone"].fillna(ZONE_UNKNOWN)
    # Shopify's campaign ids arrive in their own file, so they are applied here
    # rather than read off the orders export. An order the report does not cover
    # keeps whatever it had, which is Organic — the report only ever ADDS
    # attribution, it never takes any away.
    shopify_campaigns_applied = 0
    if shopify and campaign_df is not None and not campaign_df.empty:
        _map = _shopify_campaigns(campaign_df)
        if _map:
            _hit = df["order_id"].astype("string").map(_map)
            shopify_campaigns_applied = int(_hit.notna().sum())
            df["campaign_id"] = _hit.where(_hit.notna(), df["campaign_id"])
    df["campaign_id"] = df["campaign_id"].fillna(ORGANIC)

    # ---- spec §4.4 money math --------------------------------------------
    delivered = df["status"].eq(STATUS_DELIVERED)
    cancelled = df["status"].eq(STATUS_CANCELLED)

    # NMV: delivered only — the money that stayed.
    # GMV: everything that shipped — the money that was put at risk.
    shipped = df["status"].isin(SHIPPED_STATUSES)
    df["gmv"] = np.where(delivered, df["tov"], 0.0)          # NMV (see note above)
    df["shipped_gmv"] = np.where(shipped, df["tov"], 0.0)    # GMV
    df["cogs"] = np.where(delivered, df["cogs"], 0.0)
    df["freight"] = (
        np.where(delivered, df["freight"], 0.0) if scope == "delivered"
        else np.where(cancelled, 0.0, df["freight"])
    )
    df["cm1"] = df["gmv"] - df["cogs"]
    df["cm2"] = df["cm1"] - df["freight"]

    # ---- blocked metrics (spec §4.3) --------------------------------------
    # NaN, not zero. A zero here would propagate into a CM1 that equals GMV and
    # a Profit that silently ignores product cost, both of which look right.
    if "COGS" in blocked:
        df["cogs"] = np.nan
    if "CM1" in blocked:
        df["cm1"] = np.nan
        # CM2 still means something without COGS, so it is recomputed from GMV
        # rather than inherited from a NaN CM1. It must be labelled
        # "CM2 (excl. COGS)" wherever it is shown.
        df["cm2"] = df["gmv"] - df["freight"]

    stale_pending = 0
    if ziron and df["order_date"].notna().any():
        latest = df["order_date"].max()
        stale_pending = int((
            df["status"].eq(STATUS_PENDING)
            & (~has_ship)
            & ((latest - df["order_date"]).dt.days > 30)
        ).sum())

    booked_revenue = float(df["tov"].sum())
    delivered_revenue = float(df["gmv"].sum())

    # Geography coverage. Both numbers matter and they are wildly different:
    # on the real export a geography file joins 432 of 3,638 orders (11.9%) but
    # carries 98.2% of GMV, because the orders it misses are the ones that never
    # shipped and earned nothing. Reporting only the order count would make a
    # perfectly good State tab look broken.
    has_state = df["state"].ne(STATE_UNKNOWN) & df["state"].ne("Unknown")
    orders_with_state = int(has_state.sum())
    state_gmv = float(df.loc[has_state, "gmv"].sum())

    df = df.drop(columns=[c for c in ("ship_status", "ful_status", "ful_tov",
                                      "ful_seen",
                                      "_fallback_status", "_order_tov",
                                      "geo_state", "geo_city")
                          if c in df.columns])

    df.attrs["health"] = {
        "profile": profile,
        "profile_label": PROFILES[profile]["label"],
        "shipping_scope": scope,
        "blocked": sorted(blocked),
        "cost_basis": cost_basis,
        "orders_ingested": len(df),
        "fship_rows": len(fship),
        "fship_ignored": fship_ignored,
        "sku_refs_exploded": len(lines),
        "cost_misses": cost_misses,
        "missing_skus": missing_skus[:20],
        # Phantom product lines removed: a re-booking whose SKU cell held a
        # UUID, which slipped past the same-SKU collapse and costed one item
        # as two.
        "uuid_sku_lines_dropped": uuid_lines_dropped,
        "uuid_sku_units_dropped": uuid_units_dropped,
        "uuid_sku_orders": uuid_orders_affected,
        "orders_without_fship": orders_without_fship,
        "orders_matched_shipping": orders_matched_shipping,
        "orders_resolved_by_fulfilment": resolved_by_fulfilment,
        "orders_resolved_by_fallback": orders_without_fship - resolved_by_fulfilment,
        "fulfilment_cancelled": fulfilment_cancelled,
        "orders_absent_from_fulfilment": orders_absent_from_fulfilment,
        "cancel_overruled_by_courier": cancel_overruled_by_courier,
        "fallback_delivered_demoted": fallback_delivered_demoted,
        # iCarry diagnostics. Zero and harmless under every other profile.
        "fship_duplicate_orders": fship_duplicate_orders,
        "positional_roles": sorted(set(positional_roles)),
        "tov_from_fulfilment": tov_from_fulfilment,
        "tov_disagreements": tov_disagreements,
        # Shopify diagnostics. Zero and harmless under every other profile.
        "shopify_join_column": shopify_report.get("join_column"),
        "shopify_join_matches": shopify_report.get("join_matches", {}),
        "shopify_line_item_rows": shopify_report.get("line_item_rows", 0),
        "shopify_campaigns_applied": shopify_campaigns_applied,
        # Signed: how much the fulfilment file's own value adds to (or takes
        # off) the orders export, across the orders where the two disagree.
        "tov_delta": tov_delta,
        "freight_from_fulfilment": bool(single_sheet),
        "freight_rejected": freight_rejected,
        # Excel damage: how many joins were rescued, and how many order ids in
        # the SPINE are themselves mangled and therefore unrescuable.
        # Double-count guards. Each names rows that were collapsed rather than
        # summed, so a repeated export shows up as a number instead of as
        # inflated cost.
        "duplicate_orders": duplicate_orders,
        "freight_rows_deduped": freight_rows_deduped,
        "ids_repaired": ids_repaired,
        "ids_mangled_in_orders": int(
            orders["order_id"].astype("string").str.match(_SCI_NOTATION).sum()
        ) if len(orders) else 0,
        # The signature of a wrong-seller upload: the two logistics files agree
        # with EACH OTHER and with nothing in the orders file. A bad export or a
        # date mismatch would break both joins independently; only files
        # belonging to a different order book line up like this.
        "foreign_book": foreign_book,
        # What the join could reach even if the ids DID line up. A logistics
        # export covering 38 shipments against 1,043 orders is a second, quieter
        # problem that survives fixing the first one.
        "foreign_book_coverage": (
            (len(_ship_ids | _other) / len(_spine_ids)) if _spine_ids else 0.0
        ),
        "shipping_coverage_pct": (orders_matched_shipping / len(df) * 100.0) if len(df) else 0.0,
        "freight_rows": 0 if shipping_df.empty else len(shipping_df),
        "orders_with_freight": int((df["freight"] > 0).sum()),
        "booked_revenue": booked_revenue,
        "delivered_revenue": delivered_revenue,
        "delivered_revenue_pct": (delivered_revenue / booked_revenue * 100.0)
                                 if booked_revenue else 0.0,
        "stale_pending": stale_pending,
        "geography_available": bool(ziron and orders_with_state > 0),
        "orders_with_state": orders_with_state,
        "state_coverage_pct": (orders_with_state / len(df) * 100.0) if len(df) else 0.0,
        "state_gmv": state_gmv,
        "state_gmv_pct": (state_gmv / delivered_revenue * 100.0) if delivered_revenue else 0.0,
        "distinct_states": int(df.loc[has_state, "state"].nunique()),
        "campaigns_in_orders": int(
            df.loc[df["campaign_id"].ne(ORGANIC), "campaign_id"].nunique()
        ) if len(df) else 0,
        "status_mix": df["status"].value_counts().to_dict(),
    }
    return df.reset_index(drop=True)


def reconcile_dispatch_window(order_df: pd.DataFrame, start, end) -> dict:
    """
    Explain the gap between this page and a courier report over the same dates.

    They disagree for a reason that is easy to mistake for a bug. This dashboard
    filters on **Order Date** — the day the customer placed the order, and so the
    day the ad spend that won it was incurred. A courier report is windowed on
    **dispatch date**, the day the parcel left. An order placed on 31 July and
    shipped on 2 August is inside the courier's "1–10 August" and outside this
    page's, so the two delivered counts differ and both are right.

    On the real export that is 23 orders: the courier file shows 120 delivered
    across 122 AWB rows (two orders were re-shipped), all dispatched 1–10 August,
    while 23 of those 120 were ordered in late July. Filtering this page to 1–10
    August by order date therefore shows 97, not 120.

    Returns counts for whatever slice is on screen, so nothing is hardcoded:
      dispatched_in_window   orders that LEFT inside the window
      ordered_outside        ...of which were ORDERED outside it
      delivered_outside      ...of those, how many were delivered
      nmv_outside            the revenue they carry
    Every value is 0 when no dispatch date is available, which is the signal to
    say nothing rather than to print an empty explanation.
    """
    empty = {"dispatched_in_window": 0, "ordered_outside": 0,
             "delivered_outside": 0, "nmv_outside": 0.0, "available": False}
    if order_df is None or order_df.empty or start is None or end is None:
        return empty
    if "dispatch_date" not in order_df.columns:
        return empty

    disp = pd.to_datetime(order_df["dispatch_date"], errors="coerce")
    if not disp.notna().any():
        return empty

    lo, hi = pd.Timestamp(start).normalize(), pd.Timestamp(end).normalize()
    in_window = disp.notna() & disp.dt.normalize().between(lo, hi)

    ordered = pd.to_datetime(order_df["order_date"], errors="coerce")
    outside = in_window & ~(ordered.notna() & ordered.dt.normalize().between(lo, hi))
    delivered = outside & order_df["status"].eq(STATUS_DELIVERED)

    return {
        "dispatched_in_window": int(in_window.sum()),
        "ordered_outside": int(outside.sum()),
        "delivered_outside": int(delivered.sum()),
        "nmv_outside": float(order_df.loc[delivered, "gmv"].sum())
                       if "gmv" in order_df.columns else 0.0,
        "available": True,
    }


_SCI_NOTATION = re.compile(r"^\s*\d(?:\.\d+)?[eE][+-]?\d+\s*$")


def _excel_rendering(value: Any, sig: int | None = None) -> str | None:
    """
    How Excel would print this number once it decided it was a float.

    A 16-digit order id exceeds the 15 significant digits a float64 can hold, so
    opening the export in Excel converts it to 1.02619E+15 and SAVING re-writes
    that rendering into the CSV. The trailing digits are gone from the file.
    """
    text = str(value).strip()
    if not text:
        return None
    try:
        number = float(text)
    except (TypeError, ValueError):
        return None
    if sig is None:
        if _SCI_NOTATION.match(text):
            # "1.20E+17" kept three digits and nothing more.
            mantissa = re.split("[eE]", text)[0]
            sig = len(mantissa.replace(".", "").replace("-", "").lstrip("0")) or 1
        else:
            # A plain integer that Excel rounded keeps every digit it shows and
            # zeroes the rest: 120240718549190744 -> 120240718549190000, which
            # still carries 14 significant digits. Matching it at a fixed 6
            # would collide with every campaign sharing a prefix and be refused
            # as ambiguous, which is how a repairable id went unrepaired.
            digits = text.lstrip("-").replace(".", "").lstrip("0")
            sig = len(digits.rstrip("0")) or 1
    return f"{number:.{max(sig, 1) - 1}E}"


def build_id_recovery(spine_ids: Iterable[str]) -> dict[str, str]:
    """
    Map an Excel-mangled id back to the full-precision id it came from.

    Only UNAMBIGUOUS recoveries are returned. If two real order ids would print
    identically, neither is in the map: a wrong join silently attributes one
    order's revenue and freight to another, which is worse than no join at all.

    On the export that motivated this, 436 of 562 shipment ids recovered, with
    zero collisions, taking the join from 54 orders to 436.
    """
    buckets: dict[str, list[str]] = {}
    for raw in spine_ids:
        text = str(raw).strip()
        if not text or _SCI_NOTATION.match(text):
            continue                      # already damaged; cannot be a target
        # Excel's damage varies by column width and format: an id may come back
        # as 1.20E+17 (3 digits kept) or as 120240718549190000 (15 kept). Index
        # every precision in between, and let the ambiguity check decide which
        # ones are safe to use.
        for sig in range(3, 16):
            key = _excel_rendering(text, sig)
            if key:
                buckets.setdefault(key, []).append(text)
    return {key: names[0] for key, names in buckets.items()
            if len(set(names)) == 1}


def _repair_ids(series: pd.Series, recovery: dict[str, str]) -> tuple[pd.Series, int]:
    """Replace scientific-notation ids with their recovered full-precision form."""
    if not recovery or series.empty:
        return series, 0
    text = series.astype("string").fillna("")
    damaged = text.str.match(_SCI_NOTATION)
    if not damaged.any():
        return series, 0
    mapped = text.where(~damaged, text.map(
        lambda v: recovery.get(_excel_rendering(v) or "", v)))
    return mapped.astype("string"), int((mapped != text).sum())


def _worst_status(series: pd.Series) -> str:
    """
    Collapse several fship rows for one order to a single status.

    Ranked deliberately rather than taking .first(), which would make the answer
    depend on row order in the export. Terminal negatives win over Delivered so
    a cancelled or returned leg is never masked by a delivered sibling row.
    """
    priority = [STATUS_CANCELLED, STATUS_RTO, STATUS_RETURNED,
                STATUS_DELIVERED, STATUS_LOST, STATUS_OUT_FOR_DELIVERY,
                STATUS_IN_TRANSIT, STATUS_PENDING]
    present = set(series.dropna())
    for status in priority:
        if status in present:
            return status
    return STATUS_PENDING


def _normalize_shipment_status(value: Any) -> Any:
    """
    Courier Shipment_Status -> canonical status, or NA when the cell is blank.

    NA rather than Pending matters: a blank here means the courier said nothing,
    which must fall through to Order Status. Defaulting it to Pending would
    silently discard the fallback.
    """
    if value is None or (isinstance(value, float) and np.isnan(value)):
        return pd.NA
    key = _SEPARATORS.sub("", str(value).strip().lower())
    if not key:
        return pd.NA
    if key in _SHIPMENT_STATUS_MAP:
        return _SHIPMENT_STATUS_MAP[key]
    return normalize_status(value)


def _normalize_order_status(value: Any) -> str:
    """
    smartbiz Order Status -> canonical status, for orders with no courier record.

    Consulted only as a fallback. Note REJECTED is not in the generic lookup and
    would otherwise fall through to Pending, quietly parking 465 dead orders in
    the live book.
    """
    if value is None or (isinstance(value, float) and np.isnan(value)):
        return STATUS_PENDING
    key = _SEPARATORS.sub("", str(value).strip().lower())
    if key in _ORDER_STATUS_FALLBACK:
        return _ORDER_STATUS_FALLBACK[key]
    return normalize_status(value)


def _shipment_outcome(series: pd.Series) -> Any:
    """
    Collapse an order's shipping legs to one outcome, by rank rather than order.

    This is NOT _worst_status, and the difference is deliberate. _worst_status
    ranks Cancelled first because several fulfilment rows describe ONE shipment,
    where a cancelled line should not be masked by a delivered sibling. Shipping
    rows are different: they are sequential attempts, one per AWB, and a voided
    label followed by a successful re-ship means the parcel arrived.

    The real export contains exactly that case. Order 8177068590802229 has AWB
    20635533409444 "Order Cancelled" at ₹0 and AWB 37355841942864 "Delivered" at
    ₹89. The customer has the goods. Ranking Cancelled first would drop it from
    Orders Delivered (120 -> 119), from GMV (₹83,480.20 -> ₹82,981.20) and from
    delivered freight (₹10,995.90 -> ₹10,906.90).

    So Cancelled ranks LAST here: it is the weakest signal a shipping row can
    carry, because a cancelled label says something about the label, not the
    order. RTO still outranks Delivered — a parcel that came back came back,
    whatever an earlier leg reported.
    """
    priority = [STATUS_RTO, STATUS_RETURNED, STATUS_DELIVERED, STATUS_LOST,
                STATUS_OUT_FOR_DELIVERY, STATUS_IN_TRANSIT, STATUS_PENDING,
                STATUS_CANCELLED]
    present = {s for s in series.dropna()}
    for status in priority:
        if status in present:
            return status
    return pd.NA


# ---------------------------------------------------------------------------
# Meta spend + state proration (spec §4.5, §4.6)
# ---------------------------------------------------------------------------

def attach_meta_spend(order_df: pd.DataFrame, meta_df: pd.DataFrame | None) -> pd.DataFrame:
    """
    Join campaign name and spend, then push spend down to individual orders in
    proportion to each order's delivered revenue within its campaign.

    Allocating at order level makes both tabs reconcile by construction: summing
    `allocated_spend` by campaign returns the campaign's full spend, and summing
    the same column by state gives the geographic split (spec §4.6). No separate
    proration pass, and no chance of the two tabs disagreeing.

    Fallback: when a campaign has spend but zero delivered revenue, proportional
    allocation is undefined (0/0). Spend is then split equally across that
    campaign's orders, so the money still lands somewhere and totals still tie.
    """
    df = order_df.copy()

    if meta_df is None or len(meta_df) == 0:
        df["campaign_name"] = np.where(
            df["campaign_id"].eq(ORGANIC), ORGANIC_LABEL, df["campaign_id"]
        )
        df["campaign_spend"] = 0.0
        df["allocated_spend"] = 0.0
        return df

    meta = meta_df.copy()
    meta["campaign_id"] = meta["campaign_id"].astype("string").str.strip()
    meta["campaign_spend"] = _to_number(meta["campaign_spend"]).fillna(0.0)
    meta["campaign_name"] = meta["campaign_name"].astype("string").str.strip()
    meta = meta.drop_duplicates(subset="campaign_id", keep="first")

    # ---- campaign ids Excel rounded off ----------------------------------
    # A Meta campaign id is 18 digits; float64 holds 15. Excel therefore turns
    # 120240718549190744 into 120240718549190000, or into 1.20E+17 outright.
    #
    # This does two kinds of damage at once, and the second is easy to miss:
    # the mangled id matches no Meta campaign, so Marketing Spend is ₹0 — and
    # it also SPLITS one campaign across several P&L rows, because
    # ...190744 and ...190000 group separately. One real campaign appeared
    # three times on a live page, each row with a fraction of the orders.
    #
    # Meta's own campaign list is the reference here, exactly as the orders
    # spine is for order ids. Only unambiguous recoveries are applied.
    campaign_recovery = build_id_recovery(meta["campaign_id"].dropna())
    campaigns_repaired = 0
    repaired_ids: list[str] = []
    if campaign_recovery:
        original = df["campaign_id"].astype("string").fillna(ORGANIC)
        rounded = original.map(
            lambda v: campaign_recovery.get(_excel_rendering(v) or "", v)
            if v and v != ORGANIC else v
        ).astype("string")
        changed = rounded.ne(original).fillna(False)
        campaigns_repaired = int(changed.sum())
        repaired_ids = sorted(set(original[changed].dropna()))[:20]
        df["campaign_id"] = rounded

    df = df.merge(
        meta[["campaign_id", "campaign_name", "campaign_spend"]],
        on="campaign_id", how="left",
    )

    # ---- fallback: the order carries a campaign NAME, not an id ----------
    # Some Shopify-sourced exports populate the Campaign ID field with a
    # human-readable campaign name instead of Meta's numeric id — the id
    # merge above then matches nothing for that order, even though Meta's
    # own campaign_name for the very same campaign is sitting right there.
    # Tried only for rows the id merge missed, and matched case-insensitively
    # and trimmed, since a name is typed/exported with far less discipline
    # than an id. The order's campaign_id is rewritten to Meta's canonical
    # id on a hit, so it groups with every other order of that campaign on
    # the Campaign tab rather than forming its own stray row — the same
    # rewrite-then-regroup the Excel-id repair above already does.
    organic = df["campaign_id"].eq(ORGANIC)
    unmatched_by_id = df["campaign_spend"].isna() & ~organic
    campaigns_matched_by_name = 0
    if unmatched_by_id.any():
        by_name = (
            meta[["campaign_id", "campaign_name", "campaign_spend"]]
            .assign(_name_key=meta["campaign_name"].str.strip().str.casefold())
            .query("_name_key != ''")
            .drop_duplicates(subset="_name_key", keep="first")
            .set_index("_name_key")
        )
        candidate_key = (df.loc[unmatched_by_id, "campaign_id"]
                         .astype("string").str.strip().str.casefold())
        hit = candidate_key.isin(by_name.index)
        matched_idx = candidate_key[hit].index
        if len(matched_idx):
            resolved = by_name.loc[candidate_key[hit].to_numpy()]
            df.loc[matched_idx, "campaign_id"] = resolved["campaign_id"].to_numpy()
            df.loc[matched_idx, "campaign_name"] = resolved["campaign_name"].to_numpy()
            df.loc[matched_idx, "campaign_spend"] = resolved["campaign_spend"].to_numpy()
            campaigns_matched_by_name = len(matched_idx)

    # Organic never carries spend, whatever the sheet says (spec §4.6).
    df["campaign_spend"] = df["campaign_spend"].fillna(0.0)
    df.loc[organic, "campaign_spend"] = 0.0
    df["campaign_name"] = df["campaign_name"].fillna(df["campaign_id"])
    df.loc[organic, "campaign_name"] = ORGANIC_LABEL

    # Proportional allocation by delivered revenue share.
    campaign_gmv = df.groupby("campaign_id")["gmv"].transform("sum")
    campaign_orders = df.groupby("campaign_id")["order_id"].transform("size")

    share = np.where(
        campaign_gmv > 0,
        df["gmv"] / campaign_gmv.replace(0, np.nan),
        1.0 / campaign_orders,          # zero-revenue campaign: split evenly
    )
    df["allocated_spend"] = (df["campaign_spend"] * pd.Series(share).fillna(0.0)).astype("float64")
    df.loc[organic, "allocated_spend"] = 0.0
    # `.merge()` does not carry attrs across, and health carries the blocked-set
    # verdict. Losing it here would silently fall the P&L tables back to the
    # profile default and re-block a COGS that is genuinely computable.
    #
    # The campaign-id repair count is folded in AFTER this restore, not before:
    # writing it earlier put it on a frame the merge then discarded, so the
    # banner never fired on a page where 200+ orders had been repaired.
    df.attrs = dict(order_df.attrs)
    if campaigns_repaired or campaigns_matched_by_name:
        health = dict(df.attrs.get("health") or {})
        if campaigns_repaired:
            health["campaigns_repaired"] = campaigns_repaired
            health["campaigns_repaired_ids"] = repaired_ids
        if campaigns_matched_by_name:
            health["campaigns_matched_by_name"] = campaigns_matched_by_name
        df.attrs["health"] = health
    return df


# ---------------------------------------------------------------------------
# P&L tables (spec §4.3, §4.7)
# ---------------------------------------------------------------------------

def _aggregate(
    df: pd.DataFrame, key: str, label: str, blocked: frozenset = frozenset()
) -> pd.DataFrame:
    """
    Shared funnel + money aggregation for both tabs.

    `blocked` names columns this profile cannot compute. They stay in the table
    so the 15-column contract holds, but their values are NaN so every renderer
    shows an em dash and every export writes an empty cell.
    """
    total_placed = len(df)

    # Internal naming, stated once because it is a trap: the column `gmv` holds
    # DELIVERED revenue and is displayed as **NMV**. `shipped_gmv` holds
    # shipped revenue and is displayed as **GMV**. The internal name predates
    # the NMV/GMV split and is left alone so the margin maths and the original
    # acceptance tests keep referring to the same thing.
    if "shipped_gmv" not in df.columns:
        df = df.assign(shipped_gmv=df["gmv"])

    grouped = df.groupby(key, dropna=False).agg(
        orders_placed=("order_id", "size"),
        cancelled=("status", lambda s: int((s == STATUS_CANCELLED).sum())),
        not_dispatched=("status", lambda s: int((s == STATUS_PENDING).sum())),
        delivered=("status", lambda s: int((s == STATUS_DELIVERED).sum())),
        rto=("status", lambda s: int((s == STATUS_RTO).sum())),
        in_transit=("status", lambda s: int((s == STATUS_IN_TRANSIT).sum())),
        out_for_delivery=("status",
                          lambda s: int((s == STATUS_OUT_FOR_DELIVERY).sum())),
        # Labelled "Undelivered" because that is the word the courier and
        # fulfilment exports use. Internally it stays STATUS_RETURNED, a name
        # that predates these profiles and is left alone so the money maths and
        # the original acceptance tests keep referring to one thing.
        undelivered=("status", lambda s: int((s == STATUS_RETURNED).sum())),
        # Its own column rather than folded into Undelivered: an undelivered
        # parcel comes back and can be re-shipped, a lost one is gone with the
        # stock. Same money treatment, different operational answer.
        lost=("status", lambda s: int((s == STATUS_LOST).sum())),
        gmv=("gmv", "sum"),                      # -> NMV, delivered revenue
        shipped_gmv=("shipped_gmv", "sum"),      # -> GMV, shipped revenue
        cogs=("cogs", "sum"),
        freight=("freight", "sum"),
        marketing=("allocated_spend", "sum"),
    ).reset_index()

    grouped = grouped.rename(columns={key: label})
    grouped["confirmed"] = grouped["orders_placed"] - grouped["cancelled"]
    grouped["profit"] = grouped["gmv"] - grouped["cogs"] - grouped["freight"] - grouped["marketing"]

    grouped["contribution"] = np.where(
        total_placed > 0, grouped["orders_placed"] / total_placed * 100.0, np.nan
    )
    # Margin over NMV: profit is only earned on what was actually delivered.
    grouped["profit_pct"] = np.where(
        grouped["gmv"] > 0, grouped["profit"] / grouped["gmv"] * 100.0, 0.0
    )
    # ROAS (GMV) = shipped revenue per rupee of ad spend. Note it is deliberately
    # gross: it answers "how much did the ads put in motion", not "how much did
    # I keep" — a campaign can post a healthy ROAS and still lose money once RTO
    # freight and product cost land. Profit and Profit % carry that part.
    # Undefined without spend, so NaN rather than zero and the table shows "—".
    grouped["roas"] = np.where(
        grouped["marketing"] > 0,
        grouped["shipped_gmv"] / grouped["marketing"].replace(0, np.nan),
        np.nan,
    )

    # --- the three rate columns -------------------------------------------
    # Each takes the denominator its own question implies, and each matches the
    # figure already quoted elsewhere on the page. Getting these consistent
    # matters more than getting them uniform: a single denominator for all
    # three would make at least two of them mean nothing.
    #
    #   Cancellation %  over ORDERS PLACED. Cancelling is a decision taken on
    #                   the whole book, so the book is the denominator.
    #   RTO %           over DISPATCHED. A parcel can only come back if it
    #                   went out; dividing by orders that never shipped
    #                   understates the return problem, which is the mistake
    #                   the KPI strip was corrected for earlier.
    #   COGS %          over NMV. Cost is recognised on delivered orders only,
    #                   so the revenue it sits against is delivered revenue —
    #                   the same base as CM1 %, CM2 % and Profit %.
    grouped["dispatched"] = (grouped["delivered"] + grouped["rto"]
                             + grouped["in_transit"]
                             + grouped["out_for_delivery"]
                             + grouped["undelivered"])
    grouped["cancel_pct"] = np.where(
        grouped["orders_placed"] > 0,
        grouped["cancelled"] / grouped["orders_placed"] * 100.0, np.nan
    )
    grouped["rto_pct"] = np.where(
        grouped["dispatched"] > 0,
        grouped["rto"] / grouped["dispatched"] * 100.0, np.nan
    )
    # NaN, never 0, when COGS is blocked or NMV is zero — a 0.0% here would
    # read as "this campaign has no product cost", which is the exact
    # fabrication the blocking layer exists to prevent.
    grouped["cogs_pct"] = np.where(
        grouped["gmv"] > 0, grouped["cogs"] / grouped["gmv"] * 100.0, np.nan
    )

    out = pd.DataFrame({
        label: grouped[label],
        "Orders Placed": grouped["orders_placed"].astype("int64"),
        "Orders Volume Contribution %": grouped["contribution"],
        "Cancelled Orders": grouped["cancelled"].astype("int64"),
        "Cancellation %": grouped["cancel_pct"],
        "Confirmed Orders": grouped["confirmed"].astype("int64"),
        "Not Dispatched": grouped["not_dispatched"].astype("int64"),
        "Orders Delivered": grouped["delivered"].astype("int64"),
        "RTO Orders": grouped["rto"].astype("int64"),
        "RTO %": grouped["rto_pct"],
        "In Transit": grouped["in_transit"].astype("int64"),
        "Out For Delivery": grouped["out_for_delivery"].astype("int64"),
        "Undelivered": grouped["undelivered"].astype("int64"),
        "Shipment Lost": grouped["lost"].astype("int64"),
        "GMV": grouped["shipped_gmv"],
        "NMV": grouped["gmv"],
        "ROAS (GMV)": grouped["roas"],
        "COGS": grouped["cogs"],
        "COGS %": grouped["cogs_pct"],
        "Logistic Spend": grouped["freight"],
        "Marketing Spend": grouped["marketing"],
        "Profit": grouped["profit"],
        "Profit %": grouped["profit_pct"],
    })

    # Blank the blocked columns last, after Profit has been computed. Under the
    # ziron profile the underlying cogs series is already NaN, so it summed to
    # zero above and Profit is correctly "GMV − Logistic − Marketing"; what is
    # suppressed here is only the displayed cost, which is genuinely unknown.
    for column in blocked:
        if column in out.columns:
            out[column] = np.nan
    # A blocked cost has no cost RATIO either. groupby.sum() turns an all-NaN
    # COGS into 0.0 before the ratio is taken, so COGS % came out a confident
    # 0.0% on a row whose COGS reads "—". Blank it explicitly.
    if "COGS" in blocked and "COGS %" in out.columns:
        out["COGS %"] = np.nan

    out = out.sort_values("Profit", ascending=False, kind="mergesort").reset_index(drop=True)
    return _append_grand_total(out, label, blocked)


def _append_grand_total(
    table: pd.DataFrame, label: str, blocked: frozenset = frozenset()
) -> pd.DataFrame:
    """Totals row. Ratios are recomputed from the totals, never summed."""
    if table.empty:
        return table

    gmv = float(table["GMV"].sum())          # shipped revenue
    nmv = float(table["NMV"].sum())          # delivered revenue
    marketing = float(table["Marketing Spend"].sum())
    profit = float(table["Profit"].sum())
    _dispatched_total = int(
        table["Orders Delivered"].sum() + table["RTO Orders"].sum()
        + table["In Transit"].sum() + table["Out For Delivery"].sum()
        + table["Undelivered"].sum()
    )
    # NaN-preserving: a blocked COGS must stay blocked in the totals row, not
    # sum to a plausible ₹0 and a 0.0% cost ratio.
    _cogs_total = (np.nan if table["COGS"].isna().all()
                   else float(table["COGS"].sum()))

    total = {
        label: GRAND_TOTAL,
        "Orders Placed": int(table["Orders Placed"].sum()),
        "Orders Volume Contribution %": 100.0,
        "Cancelled Orders": int(table["Cancelled Orders"].sum()),
        # Recomputed from the totals, never averaged from the rows: a mean of
        # per-row rates lets a two-order campaign shout as loudly as a
        # two-hundred-order one.
        "Cancellation %": (
            int(table["Cancelled Orders"].sum())
            / int(table["Orders Placed"].sum()) * 100.0
            if int(table["Orders Placed"].sum()) else np.nan
        ),
        "Confirmed Orders": int(table["Confirmed Orders"].sum()),
        "Not Dispatched": int(table["Not Dispatched"].sum()),
        "Orders Delivered": int(table["Orders Delivered"].sum()),
        "RTO Orders": int(table["RTO Orders"].sum()),
        "RTO %": (
            int(table["RTO Orders"].sum()) / _dispatched_total * 100.0
            if _dispatched_total else np.nan
        ),
        "In Transit": int(table["In Transit"].sum()),
        "Out For Delivery": int(table["Out For Delivery"].sum()),
        "Undelivered": int(table["Undelivered"].sum()),
        "Shipment Lost": int(table["Shipment Lost"].sum()),
        "GMV": gmv,
        "NMV": nmv,
        # Recomputed from the totals, never averaged from the rows.
        "ROAS (GMV)": (gmv / marketing) if marketing > 0 else np.nan,
        "COGS": _cogs_total,
        "COGS %": ((_cogs_total / nmv * 100.0)
                   if nmv > 0 and not pd.isna(_cogs_total) else np.nan),
        "Logistic Spend": float(table["Logistic Spend"].sum()),
        "Marketing Spend": marketing,
        "Profit": profit,
        # Margin is over NMV: profit is only earned on what was delivered.
        "Profit %": (profit / nmv * 100.0) if nmv > 0 else 0.0,
    }
    # .sum() on an all-NaN column returns 0.0, which would put a confident ₹0
    # in the totals row for a cost nobody can compute. Force it back to NaN.
    for column in blocked:
        if column in table.columns:
            total[column] = np.nan
    # A blocked cost has no cost ratio either — the em dash must carry through.
    if "COGS" in blocked:
        total["COGS %"] = np.nan
    return pd.concat([table, pd.DataFrame([total])], ignore_index=True)


def campaign_pnl(order_df: pd.DataFrame, profile: str = "ziron",
                 blocked: frozenset | None = None) -> pd.DataFrame:
    """Campaign P&L — spec §4.7 column order, sorted by Profit desc, total appended."""
    df = order_df.copy()
    if "allocated_spend" not in df.columns:
        df["allocated_spend"] = 0.0
    if "campaign_name" not in df.columns:
        df["campaign_name"] = np.where(
            df["campaign_id"].eq(ORGANIC), ORGANIC_LABEL, df["campaign_id"]
        )
    if df.empty:
        return pd.DataFrame(columns=["Campaign Name"] + PNL_COLUMNS)
    return _aggregate(df, "campaign_name", "Campaign Name",
                      _blocked_for(order_df, profile, blocked))


# Meta's region names and courier export state names disagree on a handful of
# Indian states. These are renames and spelling conventions for the SAME place,
# not guesses about which places are similar — an unrecognised region is left
# alone and reported as unmatched rather than being forced onto a neighbour.
_REGION_ALIASES = {
    "Orissa": "Odisha",
    "Pondicherry": "Puducherry",
    "Uttaranchal": "Uttarakhand",
    "National Capital Territory Of Delhi": "Delhi",
    "Nct Of Delhi": "Delhi",
    "New Delhi": "Delhi",
    "Jammu And Kashmir": "Jammu & Kashmir",
    "Dadra And Nagar Haveli": "Dadra & Nagar Haveli",
    "Daman And Diu": "Daman & Diu",
    "Andaman And Nicobar Islands": "Andaman & Nicobar Islands",
    "Tamilnadu": "Tamil Nadu",
}


def canonical_state(value: Any) -> str:
    """Title-case a place name and apply the known Indian state aliases."""
    if value is None or (isinstance(value, float) and np.isnan(value)):
        return ""
    raw = re.sub(r"\s+", " ", str(value).strip())
    # The bucket labels are sentences, not place names. Title-casing them turns
    # "No state on file" into "No State On File", which looks like a typo.
    if raw.lower() in (STATE_UNKNOWN.lower(), ZONE_UNKNOWN.lower(), "unknown"):
        return raw
    name = raw.title()
    return _REGION_ALIASES.get(name, name)


def region_spend_map(region_df: pd.DataFrame | None) -> dict[str, float]:
    """Collapse a region breakdown to {canonical state: spend}."""
    if region_df is None or len(region_df) == 0 or "state" not in region_df.columns:
        return {}
    frame = pd.DataFrame({
        "state": region_df["state"].map(canonical_state),
        "spend": _to_number(region_df["region_spend"]).fillna(0.0),
    })
    frame = frame[frame["state"] != ""]
    if frame.empty:
        return {}
    return frame.groupby("state")["spend"].sum().to_dict()


# --- The State tab's own column set -----------------------------------------
# Deliberately shorter than Campaign, and carrying TWO profit lines instead of
# one, because the question this tab answers is "did this state pay for itself"
# and the seller reads that in two steps:
#
#     Gross Profit = NMV - Logistic Spend - Marketing Spend
#     Net Profit   = Gross Profit - COGS
#
# Net Profit is the same number the Campaign tab calls Profit. The identity is
# exact by construction, not by a second calculation: Profit is already
# NMV - COGS - Logistic - Marketing, so subtracting COGS from Gross Profit lands
# on it to the paisa. Nothing here is recomputed - the tab is a PROJECTION of
# the full P&L, which is what keeps it reconciling with Campaign.
#
# Sale is read as NMV, not GMV: cost, freight and spend are all recognised
# against delivered revenue everywhere else on the page, and mixing a shipped
# top line with delivered costs would overstate every margin below it.
STATE_COLUMNS = [
    "State", "Orders Placed",
    "Cancelled Orders", "Cancellation %", "Confirmed Orders",
    "Orders Delivered", "RTO Orders", "RTO %",
    "NMV", "Logistic Spend", "Marketing Spend",
    "Gross Profit", "COGS", "Net Profit", "Profit %",
]


def _state_view(table: pd.DataFrame) -> pd.DataFrame:
    """Project the full P&L table onto STATE_COLUMNS, Grand Total included."""
    if table is None or table.empty:
        return pd.DataFrame(columns=STATE_COLUMNS)
    out = table.copy()
    # Additive in every column it touches, so deriving it row-wise is also
    # correct for the Grand Total row - no separate totals path to drift.
    out["Gross Profit"] = (out["NMV"] - out["Logistic Spend"]
                           - out["Marketing Spend"])
    out = out.rename(columns={"Profit": "Net Profit"})
    view = out[STATE_COLUMNS].copy()
    view.attrs = dict(table.attrs)      # region_reconciliation survives
    return view


def state_pnl(order_df: pd.DataFrame, profile: str = "ziron",
              region_spend: dict[str, float] | None = None,
              blocked: frozenset | None = None) -> pd.DataFrame:
    """
    State P&L.

    Without `region_spend`, Marketing Spend is the prorated share of campaign
    spend — an allocation, and the only option when Meta reports no geography.

    With `region_spend`, Marketing Spend is Meta's own per-region figure: a
    measurement, not an allocation. The two tabs then decompose the same total
    along different axes and are no longer guaranteed to tie to the last paisa,
    because Meta may not attribute every rupee to a region. That gap is real and
    is reported in `.attrs["region_reconciliation"]` rather than papered over by
    scaling the numbers until they agree.

    Regions Meta reports that match no order state are appended as their own
    rows with zero orders. Money spent somewhere that produced nothing is the
    single most useful thing this tab can tell you, and dropping those rows to
    keep the table tidy would hide exactly that.
    """
    df = order_df.copy()
    if "allocated_spend" not in df.columns:
        df["allocated_spend"] = 0.0
    if df.empty:
        return pd.DataFrame(columns=STATE_COLUMNS)

    _blocked = _blocked_for(order_df, profile, blocked)
    table = _aggregate(df, "state", "State", _blocked)
    if not region_spend:
        return _state_view(table)

    body = table[table["State"] != GRAND_TOTAL].copy()
    body["State"] = body["State"].map(lambda s: canonical_state(s) or s)
    allocated_total = float(body["Marketing Spend"].sum())

    measured = {canonical_state(k): float(v) for k, v in region_spend.items()}
    body["Marketing Spend"] = body["State"].map(measured).fillna(0.0).astype("float64")

    matched = set(body["State"]) & set(measured)
    unmatched = {k: v for k, v in measured.items() if k not in set(body["State"])}

    if unmatched:
        # Spend with no orders behind it. Shown, never silently absorbed.
        extra = pd.DataFrame([{
            "State": name,
            "Orders Placed": 0, "Orders Volume Contribution %": 0.0,
            "Cancelled Orders": 0, "Cancellation %": np.nan,
            "Confirmed Orders": 0, "Not Dispatched": 0,
            "Orders Delivered": 0, "RTO Orders": 0, "RTO %": np.nan,
            "In Transit": 0, "Out For Delivery": 0, "Undelivered": 0,
            "Shipment Lost": 0,
            "GMV": 0.0, "NMV": 0.0, "ROAS (GMV)": np.nan,
            "COGS": np.nan if "COGS" in _blocked else 0.0,
            "COGS %": np.nan,
            "Logistic Spend": 0.0, "Marketing Spend": float(spend),
            "Profit": 0.0, "Profit %": 0.0,
        } for name, spend in sorted(unmatched.items())])
        body = pd.concat([body, extra], ignore_index=True)

    # Recompute everything that depends on Marketing Spend.
    # Profit and margin run on NMV — only delivered orders were ever paid for.
    # ROAS runs on GMV, which is the whole point of it being a gross measure.
    cogs = body["COGS"].fillna(0.0) if "COGS" in body else 0.0
    body["Profit"] = body["NMV"] - cogs - body["Logistic Spend"] - body["Marketing Spend"]
    body["Profit %"] = np.where(body["NMV"] > 0, body["Profit"] / body["NMV"] * 100.0, 0.0)
    body["ROAS (GMV)"] = np.where(
        body["Marketing Spend"] > 0,
        body["GMV"] / body["Marketing Spend"].replace(0, np.nan),
        np.nan,
    )
    body = body.sort_values("Profit", ascending=False, kind="mergesort").reset_index(drop=True)

    out = _append_grand_total(body, "State", _blocked)
    measured_total = float(body["Marketing Spend"].sum())
    out.attrs["region_reconciliation"] = {
        "allocated_total": allocated_total,
        "measured_total": measured_total,
        "delta": measured_total - allocated_total,
        "matched_states": sorted(matched),
        "unmatched_regions": sorted(unmatched),
        "unmatched_spend": float(sum(unmatched.values())),
        "states_without_spend": sorted(
            set(body.loc[body["Orders Placed"] > 0, "State"]) - set(measured)
        ),
    }
    return _state_view(out)


def zone_pnl(order_df: pd.DataFrame, profile: str = "ziron",
             blocked: frozenset | None = None) -> pd.DataFrame:
    """
    Zone P&L — the ziron stand-in for the State tab.

    Zone_Name is the carrier's billing band (ROI, Regional, Special Zone,
    Local), not geography. It is the only grouping the export supports, and it
    is real measured data rather than an invented state. The column contract and
    the proration logic are identical to the State tab, so the two tabs still
    reconcile exactly.
    """
    df = order_df.copy()
    if "allocated_spend" not in df.columns:
        df["allocated_spend"] = 0.0
    if "zone" not in df.columns:
        df["zone"] = ZONE_UNKNOWN
    if df.empty:
        return pd.DataFrame(columns=["Zone"] + PNL_COLUMNS)
    return _aggregate(df, "zone", "Zone", _blocked_for(order_df, profile, blocked))


PERIOD_UNDATED = "No order date"


def period_pnl(order_df: pd.DataFrame, profile: str = "ziron",
               period: str = "month",
               blocked: frozenset | None = None) -> pd.DataFrame:
    """
    P&L by calendar period — 'week' or 'month' — on the same column contract.

    Grouped on ORDER DATE, like every other tab, so a row means "orders placed
    in this period and everything that later happened to them". That is the only
    basis on which Marketing Spend belongs next to the revenue: the spend was
    incurred to win those orders.

    It is emphatically NOT "what shipped this week". An order placed on the 31st
    and delivered on the 2nd sits in the placing week, with its delivery, its
    freight and its RTO. Grouping by dispatch would put its revenue in one row
    and its ad spend in another.

    Rows are returned oldest first — a time series reads chronologically, unlike
    the campaign and state tabs which sort by Profit.
    """
    df = order_df.copy()
    if "allocated_spend" not in df.columns:
        df["allocated_spend"] = 0.0
    if df.empty or "order_date" not in df.columns:
        return pd.DataFrame(columns=[period.title()] + PNL_COLUMNS)

    dates = pd.to_datetime(df["order_date"], errors="coerce")
    if period == "week":
        # ISO week, labelled with the Monday it starts on so the reader sees a
        # date rather than a week number they have to decode.
        starts = dates - pd.to_timedelta(dates.dt.weekday, unit="D")
        label = starts.dt.strftime("%Y-%m-%d (wk %V)")
        sort_key = starts
        title = "Week"
    else:
        label = dates.dt.strftime("%Y-%m %b")
        sort_key = dates.values.astype("datetime64[M]")
        title = "Month"

    # Undated orders get a named bucket rather than being dropped: they are real
    # orders with real cost, and silently losing them would make the periods
    # fail to sum to the campaign tab.
    df["_period"] = pd.Series(label, index=df.index).fillna(PERIOD_UNDATED)
    df["_period_sort"] = pd.Series(sort_key, index=df.index)

    out = _aggregate(df, "_period", title,
                     _blocked_for(order_df, profile, blocked))
    order = (df.groupby("_period")["_period_sort"].min()
             .sort_values(na_position="last"))
    rank = {name: i for i, name in enumerate(order.index)}
    body = out[out[title] != GRAND_TOTAL].copy()
    total = out[out[title] == GRAND_TOTAL]
    body["_r"] = body[title].map(rank).fillna(len(rank))
    body = body.sort_values("_r", kind="mergesort").drop(columns="_r")
    return pd.concat([body, total], ignore_index=True)


def view_health(order_df: pd.DataFrame, base_health: dict | None = None) -> dict:
    """
    The coverage numbers for the rows currently on screen.

    `clean_and_merge` records health for the whole book, which is the right
    scope for "what did the pipeline ingest" but the wrong one for the banners.
    Driving them from it meant a page filtered to ten days still announced
    "shipping covers 389 of 3,638 orders" and "₹83,480 of ₹23,86,039 booked" —
    figures describing orders the reader had explicitly filtered away, sitting
    directly above KPIs that did respect the filter.

    Everything countable is recounted here against the filtered frame. Facts
    about the FILES rather than the rows — which profile, why COGS is blocked,
    freight scope — are carried over from `base_health` unchanged, because
    filtering rows cannot change them.
    """
    base = dict(base_health or {})
    if order_df is None or order_df.empty:
        return base | {"orders_ingested": 0, "orders_matched_shipping": 0,
                       "orders_without_fship": 0, "shipping_coverage_pct": 0.0,
                       "orders_resolved_by_fulfilment": 0,
                       "orders_resolved_by_fallback": 0,
                       "booked_revenue": 0.0, "delivered_revenue": 0.0,
                       "delivered_revenue_pct": 0.0, "stale_pending": 0,
                       "orders_with_state": 0, "distinct_states": 0,
                       "state_gmv": 0.0, "state_gmv_pct": 0.0,
                       "geography_available": False}

    df = order_df
    n = len(df)
    matched = (int(df["matched_shipping"].sum())
               if "matched_shipping" in df.columns else 0)
    by_ful = (int(df["resolved_by_fulfilment"].sum())
              if "resolved_by_fulfilment" in df.columns else 0)
    ful_cancelled = (int(df["cancelled_by_fulfilment"].sum())
                     if "cancelled_by_fulfilment" in df.columns else 0)
    booked = float(df["tov"].sum()) if "tov" in df.columns else 0.0
    delivered_rev = float(df["gmv"].sum()) if "gmv" in df.columns else 0.0

    has_state = pd.Series(False, index=df.index)
    if "state" in df.columns:
        has_state = df["state"].ne(STATE_UNKNOWN) & df["state"].ne("Unknown")
    state_gmv = float(df.loc[has_state, "gmv"].sum()) if "gmv" in df.columns else 0.0

    stale = 0
    if "order_date" in df.columns and df["order_date"].notna().any():
        latest = df["order_date"].max()
        no_ship = (~df["matched_shipping"] if "matched_shipping" in df.columns
                   else pd.Series(True, index=df.index))
        stale = int((df["status"].eq(STATUS_PENDING) & no_ship
                     & ((latest - df["order_date"]).dt.days > 30)).sum())

    out = base | {
        "orders_ingested": n,
        "orders_matched_shipping": matched,
        "orders_without_fship": n - matched,
        "orders_resolved_by_fulfilment": by_ful,
        "orders_resolved_by_fallback": n - matched - by_ful,
        "fulfilment_cancelled": ful_cancelled,
        "shipping_coverage_pct": (matched / n * 100.0) if n else 0.0,
        "booked_revenue": booked,
        "delivered_revenue": delivered_rev,
        "delivered_revenue_pct": (delivered_rev / booked * 100.0) if booked else 0.0,
        "stale_pending": stale,
        "orders_with_state": int(has_state.sum()),
        "state_coverage_pct": (int(has_state.sum()) / n * 100.0) if n else 0.0,
        "distinct_states": int(df.loc[has_state, "state"].nunique()) if "state" in df else 0,
        "state_gmv": state_gmv,
        "state_gmv_pct": (state_gmv / delivered_rev * 100.0) if delivered_rev else 0.0,
        "geography_available": bool(has_state.any()),
        "orders_with_freight": int((df["freight"] > 0).sum()) if "freight" in df else 0,
    }

    # The cost verdict is a property of the files and is carried over, but the
    # line counts it quotes are per-order and so are recounted for the view.
    cost_basis = dict(base.get("cost_basis") or {})
    if cost_basis and "sku_refs" in df.columns:
        refs = int(df["sku_refs"].sum())
        unpriced = int(df["unpriced_refs"].sum()) if "unpriced_refs" in df.columns else 0
        cost_basis |= {
            "sku_refs": refs,
            "unpriced_refs": unpriced,
            "matched_refs": refs - unpriced,
            "coverage": ((refs - unpriced) / refs) if refs else 0.0,
        }
        out["cost_basis"] = cost_basis
    out["sku_refs_exploded"] = int(df["sku_refs"].sum()) if "sku_refs" in df.columns else 0
    return out


def _blocked_for(order_df: pd.DataFrame, profile: str,
                 override: frozenset | None = None) -> frozenset:
    """
    What is blocked for THIS frame.

    Prefers the verdict `clean_and_merge` recorded after looking at the actual
    cost data, and falls back to the profile default only when a frame arrives
    without one. Falling back to the default errs towards blocking, which is the
    safe direction: a wrongly blocked column shows an em dash, a wrongly
    unblocked one shows a number somebody might act on.
    """
    if override is not None:
        return frozenset(override)
    health = getattr(order_df, "attrs", {}).get("health", {}) if order_df is not None else {}
    if "blocked" in health:
        return frozenset(health["blocked"])
    return blocked_metrics(profile)


def has_geography(order_df: pd.DataFrame) -> bool:
    """True when at least one order carries a real state name."""
    if order_df is None or order_df.empty or "state" not in order_df.columns:
        return False
    return bool(order_df["state"].ne(STATE_UNKNOWN).any())


def group_tab(profile: str, order_df: pd.DataFrame) -> tuple[str, str, str]:
    """
    Decide the second tab: (column, label, tab title).

    Sample is always State. Ziron is State when a geography file was supplied
    and actually joined, and Zone otherwise — decided on whether any order came
    out with a state, not on whether a file was uploaded, so a geography export
    that turns out to describe different orders falls back rather than
    rendering a tab where every row reads "No state on file".
    """
    if profile != "ziron":
        return "state", "State", "State P&L"
    if has_geography(order_df):
        return "state", "State", "State P&L"
    return "zone", "Zone", "Zone P&L"


def group_pnl(order_df: pd.DataFrame, profile: str = "ziron",
              key: str | None = None,
              region_spend: dict[str, float] | None = None,
              blocked: frozenset | None = None) -> pd.DataFrame:
    """
    The profile's second tab, chosen by group_tab().

    `key` pins the choice explicitly. The caller decides the tab from the
    unfiltered frame so the heading does not flicker between State and Zone as
    filters narrow, then passes that decision down here — otherwise filtering to
    a set of orders that happen to have no state would silently swap the tab's
    meaning while its title still said State.
    """
    if key is None:
        key, _, _ = group_tab(profile, order_df)
    if key == "zone":
        return zone_pnl(order_df, profile, blocked)
    return state_pnl(order_df, profile, region_spend, blocked)


def build_totals(order_df: pd.DataFrame, profile: str = "ziron",
                 blocked: frozenset | None = None) -> dict:
    """Headline KPIs for the metric strip."""
    blocked = _blocked_for(order_df, profile, blocked)

    if order_df is None or order_df.empty:
        return {k: 0 for k in (
            "gmv", "cogs", "cm1", "cm1_pct", "logistics", "cm2", "cm2_pct",
            "marketing", "profit", "profit_pct", "orders", "delivered",
            "rto", "cancelled",
        )} | {"roi": None, "roas": None, "roas_gmv": None, "nmv": 0,
              "shipped_gmv": 0, "delivery_rate": 0.0, "rto_rate": 0.0,
              "confirmed": 0, "dispatched": 0, "not_dispatched": 0,
              "delivery_rate_confirmed": 0.0, "rto_rate_confirmed": 0.0,
              "blocked": blocked, "profile": profile}

    df = order_df
    spend_col = "allocated_spend" if "allocated_spend" in df.columns else None

    nmv = float(df["gmv"].sum())                    # delivered revenue
    gmv = float(df["shipped_gmv"].sum()) if "shipped_gmv" in df.columns else nmv
    logistics = float(df["freight"].sum())
    marketing = float(df[spend_col].sum()) if spend_col else 0.0

    # A blocked cost is None, never a float. Anything that formats it gets an em
    # dash; anything that tries arithmetic on it raises instead of quietly
    # treating an unknown cost as zero.
    if "COGS" in blocked:
        cogs = None
        cm1 = None
        cm2 = nmv - logistics          # CM2 (excl. COGS)
    else:
        cogs = float(df["cogs"].sum())
        cm1 = nmv - cogs
        cm2 = cm1 - logistics
    profit = cm2 - marketing

    orders = len(df)
    delivered = int(df["status"].eq(STATUS_DELIVERED).sum())
    rto = int(df["status"].eq(STATUS_RTO).sum())
    cancelled = int(df["status"].eq(STATUS_CANCELLED).sum())
    confirmed = orders - cancelled

    # Delivery % and RTO % are measured against DISPATCHED orders — the ones
    # that actually left the warehouse (In Transit, Delivered, RTO, Returned),
    # which is the same set that earns GMV.
    #
    # The alternative denominator, Confirmed (= Placed − Cancelled), keeps every
    # never-dispatched order in the divisor. On the full book that is 2,103 of
    # 2,907 orders, and it drags Delivery % down to 4.1% — a number that says
    # far more about a dispatch backlog than about whether parcels arrive. Over
    # 1–10 August, where almost everything did ship, the same two formulas give
    # 25.8% and 29.2%; over the whole book they give 4.1% and 14.9%. Dispatched
    # is the honest denominator for a question about delivery.
    #
    # Not Dispatched is still on the P&L tables as its own column, so nothing is
    # hidden by taking it out of here — it is reported rather than divided by.
    dispatched = int(df["status"].isin(SHIPPED_STATUSES).sum())

    return {
        "profile": profile,
        "blocked": blocked,
        # `gmv` stays the delivered figure for every existing caller; `nmv` is
        # its explicit name and `shipped_gmv` is the new gross line.
        "gmv": nmv,
        "nmv": nmv,
        "shipped_gmv": gmv,
        "cogs": cogs,
        "cm1": cm1,
        "cm1_pct": None if cm1 is None else ((cm1 / nmv * 100.0) if nmv else 0.0),
        "logistics": logistics,
        "cm2": cm2,
        "cm2_pct": (cm2 / nmv * 100.0) if nmv else 0.0,
        "marketing": marketing,
        "profit": profit,
        "profit_pct": (profit / nmv * 100.0) if nmv else 0.0,
        "roas_gmv": (gmv / marketing) if marketing > 0 else None,
        "roi": (profit / marketing * 100.0) if marketing > 0 else None,
        # `roas` is the NET ratio (delivered revenue per rupee); `roas_gmv`
        # above is the gross one. Keeping both makes the RTO gap a number.
        "roas": (nmv / marketing) if marketing > 0 else None,
        "orders": orders,
        "delivered": delivered,
        "rto": rto,
        "cancelled": cancelled,
        "confirmed": confirmed,
        "dispatched": dispatched,
        "not_dispatched": confirmed - dispatched,
        "delivery_rate": (delivered / dispatched * 100.0) if dispatched else 0.0,
        "rto_rate": (rto / dispatched * 100.0) if dispatched else 0.0,
        # Kept so the older denominator stays available to anything that wants
        # to show both — the UI names whichever one it prints.
        "delivery_rate_confirmed": (delivered / confirmed * 100.0) if confirmed else 0.0,
        "rto_rate_confirmed": (rto / confirmed * 100.0) if confirmed else 0.0,
    }


# ---------------------------------------------------------------------------
# Credentials
# ---------------------------------------------------------------------------
# The access token never appears in the UI. A token typed into a web form is
# visible over the shoulder, lands in the browser's autofill, and has to be
# re-entered on every restart, which pushes people towards long-lived tokens
# pasted into chat messages. It belongs in a file the user controls.
#
# Resolution order, first hit wins:
#
#   1. .env beside app.py            <- what you edit
#   2. .streamlit/secrets.toml       <- Streamlit's own convention
#   3. process environment           <- for a container or a CI run
#
# The file is read, never written. Nothing here logs, prints or returns the
# token itself; only whether one was found and where from.

ENV_FILENAME = ".env"
TOKEN_KEY = "META_ACCESS_TOKEN"
ACCOUNT_KEY = "META_AD_ACCOUNT_ID"


def _parse_env_file(text: str) -> dict[str, str]:
    """
    Minimal KEY=VALUE parser — no python-dotenv dependency (spec §9).

    Handles the shapes people actually type: blank lines, '#' comments, an
    'export ' prefix, spaces around '=', and values wrapped in single or double
    quotes. A '#' inside a quoted value is kept; outside one it starts a
    comment, because tokens do not contain '#' but comments are common.
    """
    values: dict[str, str] = {}
    for raw in text.splitlines():
        line = raw.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        if line.startswith("export "):
            line = line[len("export "):].lstrip()
        key, _, value = line.partition("=")
        key = key.strip()
        if not key:
            continue
        value = value.strip()
        if value[:1] in ("'", '"'):
            # Quoted: take everything up to the matching close quote and ignore
            # whatever follows, so a trailing comment after the closing quote
            # does not defeat the quote stripping.
            quote = value[0]
            close = value.find(quote, 1)
            value = value[1:close] if close != -1 else value[1:]
        else:
            value = value.split(" #", 1)[0].strip()
        values[key] = value
    return values


def load_credentials(base_dir: Any = None) -> dict:
    """
    Find the Meta token, and the ad account id if one happens to be configured.

    Only the TOKEN has to live in a file. It is a bearer credential: anyone who
    reads it can spend money and read the account, so it must not sit in a form
    field, in browser autofill, or in a screenshot of the dashboard.

    The ad account id is not a secret — it is visible in the Ads Manager URL —
    and being able to point the dashboard at a different account without editing
    a file is genuinely useful. So it is entered on the dashboard, and anything
    found here is only a convenience default.

    Returns {"token", "account", "source", "account_source",
             "has_token", "has_account", "found"}. `found` means "a token was
    located"; it says nothing about the account. Nothing here logs, prints or
    returns anything derived from the token itself.
    """
    import os
    from pathlib import Path

    root = Path(base_dir) if base_dir else Path(__file__).resolve().parent
    token = account = ""
    source = account_source = ""

    def _take(values: dict[str, str], label: str) -> None:
        # Token and account are resolved independently: a token in .env and an
        # account id in the environment is a perfectly reasonable setup, and
        # requiring both to come from the same place would break it.
        nonlocal token, account, source, account_source
        if not token and values.get(TOKEN_KEY):
            token, source = values[TOKEN_KEY], label
        if not account and values.get(ACCOUNT_KEY):
            account, account_source = values[ACCOUNT_KEY], label

    env_path = root / ENV_FILENAME
    if env_path.exists():
        try:
            _take(_parse_env_file(env_path.read_text(encoding="utf-8",
                                                     errors="replace")), ENV_FILENAME)
        except OSError:
            pass

    secrets_path = root / ".streamlit" / "secrets.toml"
    if secrets_path.exists():
        try:
            # Same KEY = "value" shape at the top level; good enough for two
            # keys, and avoids depending on a TOML parser.
            _take(_parse_env_file(secrets_path.read_text(encoding="utf-8",
                                                         errors="replace")),
                  ".streamlit/secrets.toml")
        except OSError:
            pass

    _take({k: os.environ.get(k, "") for k in (TOKEN_KEY, ACCOUNT_KEY)}, "environment")

    token, account = str(token).strip(), str(account).strip()
    return {
        "token": token,
        "account": account,
        "source": source,
        "account_source": account_source,
        "has_token": bool(token),
        "has_account": bool(account),
        # `found` is about the token alone — the account id is entered on the
        # dashboard, so its absence is not a configuration failure.
        "found": bool(token),
    }


GATE_KEY = "DASHBOARD_PASSWORD"


def load_setting(key: str, base_dir: Any = None, default: str = "") -> str:
    """
    Read one non-credential setting from .env / secrets.toml / the environment.

    Same lookup order as load_credentials. Used for DASHBOARD_PASSWORD, which
    guards the app when it is exposed through a tunnel before a proper identity
    layer (Cloudflare Access, SSO) is in front of it.
    """
    import os
    from pathlib import Path

    root = Path(base_dir) if base_dir else Path(__file__).resolve().parent
    for path in (root / ENV_FILENAME, root / ".streamlit" / "secrets.toml"):
        if not path.exists():
            continue
        try:
            value = _parse_env_file(
                path.read_text(encoding="utf-8", errors="replace")).get(key, "")
        except OSError:
            value = ""
        if value:
            return str(value).strip()
    return str(os.environ.get(key, default) or default).strip()


def mask_account(account: str) -> str:
    """'act_1234567890' -> 'act_…7890'. Safe to print."""
    a = str(account or "").strip()
    if len(a) <= 8:
        return a or "—"
    return f"{a[:4]}…{a[-4:]}"


# ---------------------------------------------------------------------------
# Meta Graph API (spec §4.5)
# ---------------------------------------------------------------------------

def _normalize_account(ad_account_id: str) -> str:
    account = str(ad_account_id or "").strip()
    if account and not account.startswith("act_"):
        account = f"act_{account}"
    return account


def _time_params(since: Any = None, until: Any = None,
                 date_preset: str = "last_month") -> dict:
    """
    Meta's own reporting window, pinned to the dashboard's date filter.

    When the dashboard has a date range, spend is fetched for exactly that
    range — otherwise the page divides N days of orders by a different number
    of days of spend, and every ratio on it is quietly wrong. `date_preset` is
    only the fallback for data with no parseable order date.
    """
    if since and until:
        return {"time_range": json.dumps({"since": str(since), "until": str(until)})}
    return {"date_preset": date_preset}


def _graph_insights(
    token: str,
    ad_account_id: str,
    extra_params: dict,
    timeout: int = 30,
    max_pages: int = 50,
) -> tuple[list[dict] | None, str]:
    """
    Page through /insights. Returns (rows, error). Never raises.

    (None, "") means "not attempted" — no token or no account. ([], reason)
    means the call happened and came back unusable.
    """
    if not token or not str(token).strip():
        return None, ""
    account = _normalize_account(ad_account_id)
    if not account:
        return None, ""

    url = f"{GRAPH_BASE}/{GRAPH_API_VERSION}/{account}/insights"
    params = {"limit": 500, "access_token": str(token).strip(), **extra_params}

    rows: list[dict] = []
    try:
        for _ in range(max_pages):
            response = requests.get(url, params=params, timeout=timeout)
            if response.status_code != 200:
                return [], _describe_meta_error(response)
            payload = response.json()
            rows.extend(payload.get("data", []))
            nxt = payload.get("paging", {}).get("next")
            if not nxt:
                break
            url, params = nxt, None
        else:
            # Ran out of pages rather than reaching the end. Better to say so
            # than to report a total that silently omits the tail.
            return [], (f"stopped after {max_pages} pages — narrow the date "
                        "range, the result set is unexpectedly large")
    except requests.exceptions.Timeout:
        return [], f"Meta did not respond within {timeout}s"
    except requests.exceptions.RequestException as exc:
        return [], f"network error: {exc}"
    except ValueError:
        return [], "Meta returned a response that was not valid JSON"
    return rows, ""


def _spend_of(row: dict, spend_divisor: float,
              gst_rate: float = None) -> float:
    """
    One Meta insights row -> the rupees that actually left the bank account.

    Meta reports spend NET of GST: the ₹10,000 in Ads Manager is billed as
    ₹11,800. Since the P&L is measuring cash out, the tax is added back here —
    at ingestion, so every downstream consumer (campaign spend, region spend,
    the allocation to individual orders) is grossed up identically and the tabs
    cannot disagree about what a rupee of spend means.

    Note this makes Marketing Spend a CASH figure, not a deductible-cost one.
    A GST-registered business can usually reclaim this as input tax credit, in
    which case the true cost of advertising is the net number and Profit here is
    understated by the GST. Set the rate to 0 for that view — the sidebar
    exposes it precisely because the right answer depends on whether the credit
    is actually being claimed.
    """
    rate = META_GST_RATE if gst_rate is None else gst_rate
    try:
        net = float(row.get("spend", 0) or 0) / float(spend_divisor)
    except (TypeError, ValueError):
        return 0.0
    try:
        rate = max(float(rate), 0.0)
    except (TypeError, ValueError):
        rate = 0.0
    return net * (1.0 + rate)


def fetch_meta_campaigns(
    token: str,
    ad_account_id: str,
    date_preset: str = "last_month",
    spend_divisor: float = META_SPEND_DIVISOR,
    timeout: int = 30,
    since: Any = None,
    until: Any = None,
    gst_rate: float = None,
) -> pd.DataFrame | None:
    """
    Campaign-level spend from the Graph API — campaign name and spend, nothing else.

    Returns a DataFrame [campaign_id, campaign_name, campaign_spend] or None on
    any failure - a missing token, an expired token, a network error, a throttle.
    The caller surfaces the reason; this never raises, so the dashboard cannot be
    taken down by an ads outage.

    The failure reason is attached as `.attrs["error"]` on an empty frame when
    the call reached Meta but came back unusable, so the UI can show something
    more useful than "failed".
    """
    raw, error = _graph_insights(
        token, ad_account_id,
        {"level": "campaign",
         "fields": "campaign_id,campaign_name,spend",
         **_time_params(since, until, date_preset)},
        timeout=timeout,
    )
    if raw is None:
        return None
    if error:
        return _meta_error(error)

    rows = [{
        "campaign_id": str(row.get("campaign_id", "")).strip(),
        "campaign_name": (str(row.get("campaign_name", "")).strip()
                          or str(row.get("campaign_id", ""))),
        "campaign_spend": _spend_of(row, spend_divisor, gst_rate),
    } for row in raw]
    if not rows:
        return _meta_error("Meta returned no campaigns for this date range")

    # One row per campaign. A campaign can come back split across pages or
    # rows; summing rather than taking the first keeps the total whole.
    frame = (pd.DataFrame(rows)
             .groupby(["campaign_id", "campaign_name"], as_index=False)
             .agg(campaign_spend=("campaign_spend", "sum")))
    return frame.drop_duplicates(subset="campaign_id", keep="first")


def fetch_meta_regions(
    token: str,
    ad_account_id: str,
    date_preset: str = "last_month",
    spend_divisor: float = META_SPEND_DIVISOR,
    timeout: int = 30,
    since: Any = None,
    until: Any = None,
    gst_rate: float = None,
) -> pd.DataFrame | None:
    """
    Spend per region for the same window — Meta's `region` delivery breakdown.

    For an Indian ad account `region` is the state, which is what makes a
    measured State P&L possible instead of an allocation. Only spend is
    requested: `region` is a Type 1 breakdown and Meta will not return off-Meta
    action metrics alongside it, so asking for conversions here would come back
    empty or malformed.

    Returns [state, campaign_id, campaign_name, region_spend], or None when not
    attempted, or an empty frame carrying `.attrs["error"]`.
    """
    raw, error = _graph_insights(
        token, ad_account_id,
        {"level": "campaign",
         "fields": "campaign_id,campaign_name,spend",
         "breakdowns": "region",
         **_time_params(since, until, date_preset)},
        timeout=timeout,
    )
    if raw is None:
        return None
    if error:
        return _region_error(error)

    rows = [{
        "state": str(row.get("region", "") or "").strip(),
        "campaign_id": str(row.get("campaign_id", "")).strip(),
        "campaign_name": (str(row.get("campaign_name", "")).strip()
                          or str(row.get("campaign_id", ""))),
        "region_spend": _spend_of(row, spend_divisor, gst_rate),
    } for row in raw]
    rows = [r for r in rows if r["state"]]
    if not rows:
        return _region_error(
            "Meta returned no regional breakdown for this date range — the "
            "account may have no delivery in the window, or the token may lack "
            "the permission for region-level reporting"
        )
    return pd.DataFrame(rows)


def _meta_error(message: str) -> pd.DataFrame:
    """An empty frame carrying the reason, so the UI can explain the failure."""
    frame = pd.DataFrame(columns=["campaign_id", "campaign_name", "campaign_spend"])
    frame.attrs["error"] = message
    return frame


def _region_error(message: str) -> pd.DataFrame:
    frame = pd.DataFrame(columns=["state", "campaign_id", "campaign_name", "region_spend"])
    frame.attrs["error"] = message
    return frame


def _describe_meta_error(response) -> str:
    """Turn a Graph API error body into something an ops user can act on."""
    try:
        error = response.json().get("error", {})
    except ValueError:
        return f"HTTP {response.status_code}: {response.text[:160]}"

    code = error.get("code")
    message = error.get("message", "")
    if code == 190:
        return "access token is invalid or expired — generate a new System User token"
    if code in (4, 17, 80000, 80003, 80004):
        return "Meta rate limit reached — wait a few minutes and retry"
    if code == 100:
        return f"bad request — check the ad account ID. Meta said: {message[:120]}"
    if response.status_code == 403:
        return "token lacks ads_read on this ad account"
    return f"HTTP {response.status_code} (code {code}): {message[:140]}"


_ACCOUNT_SPLIT = re.compile(r"[,\n;|\s]+")


def parse_accounts(text: Any) -> list[str]:
    """
    'act_1, 22334455 act_66' -> ['act_1', '22334455', 'act_66'].

    Sellers run two or three ad accounts inside one month — an account gets
    restricted and the spend moves, or a media buyer runs their own. Reading
    only the first would silently under-report Marketing Spend and flatter every
    Profit figure on the page, which is the worst kind of wrong: quiet.

    Splits on commas, semicolons, pipes and whitespace so a pasted column from a
    spreadsheet works as-is. Order is preserved and duplicates dropped, because
    the same account entered twice would otherwise double its spend.
    """
    if text is None:
        return []
    seen: dict[str, None] = {}
    for token in _ACCOUNT_SPLIT.split(str(text)):
        token = token.strip()
        if token:
            seen.setdefault(token, None)
    return list(seen)


def _fetch_many(fetcher, token: str, accounts: Iterable[str], key: str,
                **kwargs) -> pd.DataFrame | None:
    """
    Run one of the single-account fetchers across several accounts and stack it.

    Partial failure is the case worth designing for: one account expired, two
    still work. Returning nothing there would blank the whole page over a
    problem with a third of the data, so the good accounts are kept and the
    failures are reported per account in `.attrs["accounts"]`. The UI names
    them; nothing is silently missing.
    """
    accounts = [a for a in accounts if str(a).strip()]
    if not accounts:
        return None

    frames, report, errors = [], [], []
    for account in accounts:
        frame = fetcher(token, account, **kwargs)
        if frame is None:
            report.append({"account": account, "ok": False,
                           "error": "no token or account id", "spend": 0.0})
            continue
        error = frame.attrs.get("error")
        if error:
            report.append({"account": account, "ok": False, "error": error,
                           "spend": 0.0})
            errors.append(f"{mask_account(account)}: {error}")
            continue
        spend = float(frame[key].sum()) if len(frame) else 0.0
        report.append({"account": account, "ok": True, "error": "",
                       "spend": spend})
        if len(frame):
            frames.append(frame)

    if not frames:
        out = _meta_error("; ".join(errors) or "no spend returned for any account")
        out.attrs["accounts"] = report
        return out

    stacked = pd.concat(frames, ignore_index=True)
    out = stacked.groupby(
        [c for c in stacked.columns if c != key], as_index=False, dropna=False
    ).agg(**{key: (key, "sum")})
    out.attrs["accounts"] = report
    if errors:
        # Not an error on the frame — the data is usable. A partial note so the
        # UI can say which account is missing without hiding the rest.
        out.attrs["partial"] = "; ".join(errors)
    return out


def fetch_meta_campaigns_multi(token: str, accounts: Iterable[str],
                               **kwargs) -> pd.DataFrame | None:
    """Campaign spend across several ad accounts, summed per campaign."""
    return _fetch_many(fetch_meta_campaigns, token, accounts, "campaign_spend",
                       **kwargs)


def fetch_meta_regions_multi(token: str, accounts: Iterable[str],
                             **kwargs) -> pd.DataFrame | None:
    """Region spend across several ad accounts, summed per state and campaign."""
    return _fetch_many(fetch_meta_regions, token, accounts, "region_spend",
                       **kwargs)


def demo_meta_campaigns() -> pd.DataFrame:
    """
    Offline spend snapshot so the dashboard is fully usable with no token.

    Campaign IDs match those emitted by make_sample_data.py. Total ≈ ₹2.1 L.
    """
    return pd.DataFrame([
        {"campaign_id": "23856120938410234", "campaign_name": "Prospecting | Broad | Tees",       "campaign_spend": 48_500.0},
        {"campaign_id": "23856120938410235", "campaign_name": "Retargeting | 7D ATC",             "campaign_spend": 31_200.0},
        {"campaign_id": "23856120938410236", "campaign_name": "Prospecting | Lookalike 1% | Hoodies", "campaign_spend": 39_750.0},
        {"campaign_id": "23856120938410237", "campaign_name": "Advantage+ Shopping | Evergreen",  "campaign_spend": 27_400.0},
        {"campaign_id": "23856120938410238", "campaign_name": "Prospecting | Interest | Joggers", "campaign_spend": 22_900.0},
        {"campaign_id": "23856120938410239", "campaign_name": "Retargeting | Cart Abandon 3D",    "campaign_spend": 18_650.0},
        {"campaign_id": "23856120938410240", "campaign_name": "Brand | Video Views",              "campaign_spend": 21_600.0},
    ])


# ---------------------------------------------------------------------------
# Shopify Admin API — live alternative to uploading an orders export
# ---------------------------------------------------------------------------
#
# _shopify_orders() (above, next to _shopify_campaigns) already knows how to
# turn a Shopify orders export into the pipeline's "orders" role — one row per
# order, "Order ID(Text)" chosen and scored against the fulfilment file. That
# function does not care whether its input came from a CSV a human downloaded
# or an API response assembled just now; it only cares about column names.
#
# So fetch_shopify_orders() below does not reimplement any of that. It builds
# a DataFrame with the same column names Shopify's own "Export orders" CSV
# uses (Name, Id, Created at, Financial Status, Fulfillment Status, Total —
# every one a recognised alias in SHOPIFY_SCHEMA["orders"]) and hands it to
# the SAME slot an upload would fill. Everything downstream is unchanged.

SHOPIFY_DOMAIN_KEY = "SHOPIFY_STORE_DOMAIN"
SHOPIFY_TOKEN_KEY = "SHOPIFY_ACCESS_TOKEN"

# Shopify ships a new API version every quarter and keeps each one working for
# about a year after release, so this needs bumping occasionally — it will not
# silently rot, Shopify returns a clear "unsupported version" error once one
# expires.
SHOPIFY_API_VERSION = "2025-10"


def load_shopify_credentials(base_dir: Any = None) -> dict:
    """
    Find the Shopify store domain and Admin API access token.

    Same file, same three-stop resolution order as load_credentials() — see
    that function's docstring for why (.env, then secrets.toml, then the
    process environment). Kept as its own function rather than folded into
    load_credentials() because the two integrations are unrelated: a
    dashboard can have a Meta token, a Shopify token, both or neither, and
    merging their lookups would make "found" ambiguous about which one it
    means.

    Returns {"token", "domain", "source", "domain_source", "has_token",
             "has_domain", "found"}. Unlike Meta's ad account id, the domain
    is not optional here — an API call needs an address to send it to — so
    `found` means both are present, not just the token.
    """
    import os
    from pathlib import Path

    root = Path(base_dir) if base_dir else Path(__file__).resolve().parent
    token = domain = ""
    source = domain_source = ""

    def _take(values: dict[str, str], label: str) -> None:
        nonlocal token, domain, source, domain_source
        if not token and values.get(SHOPIFY_TOKEN_KEY):
            token, source = values[SHOPIFY_TOKEN_KEY], label
        if not domain and values.get(SHOPIFY_DOMAIN_KEY):
            domain, domain_source = values[SHOPIFY_DOMAIN_KEY], label

    env_path = root / ENV_FILENAME
    if env_path.exists():
        try:
            _take(_parse_env_file(env_path.read_text(encoding="utf-8",
                                                     errors="replace")), ENV_FILENAME)
        except OSError:
            pass

    secrets_path = root / ".streamlit" / "secrets.toml"
    if secrets_path.exists():
        try:
            _take(_parse_env_file(secrets_path.read_text(encoding="utf-8",
                                                         errors="replace")),
                  ".streamlit/secrets.toml")
        except OSError:
            pass

    _take({k: os.environ.get(k, "") for k in (SHOPIFY_TOKEN_KEY, SHOPIFY_DOMAIN_KEY)},
          "environment")

    token = str(token).strip()
    # Forgiving of a domain pasted straight from the browser address bar.
    domain = (str(domain).strip().removeprefix("https://").removeprefix("http://")
             .rstrip("/"))
    return {
        "token": token,
        "domain": domain,
        "source": source,
        "domain_source": domain_source,
        "has_token": bool(token),
        "has_domain": bool(domain),
        "found": bool(token) and bool(domain),
    }


def _shopify_graphql(domain: str, token: str, query: str, variables: dict,
                     timeout: int = 30) -> tuple[dict | None, str]:
    """One GraphQL request to the Admin API. Returns (data, error); never raises."""
    url = f"https://{domain}/admin/api/{SHOPIFY_API_VERSION}/graphql.json"
    headers = {"X-Shopify-Access-Token": token, "Content-Type": "application/json"}
    try:
        response = requests.post(
            url, json={"query": query, "variables": variables},
            headers=headers, timeout=timeout,
        )
    except requests.exceptions.Timeout:
        return None, f"Shopify did not respond within {timeout}s"
    except requests.exceptions.RequestException as exc:
        return None, f"network error: {exc}"

    if response.status_code == 401:
        return None, "access token is invalid or was revoked"
    if response.status_code == 403:
        return None, ("token lacks permission for this request — check the "
                      "app's Admin API scopes include read_orders")
    if response.status_code == 404:
        return None, (f"store not found at {domain} — check the domain "
                      "(it should end .myshopify.com)")
    if response.status_code == 429:
        return None, "Shopify rate limit reached — wait a moment and retry"
    if response.status_code != 200:
        return None, f"HTTP {response.status_code}: {response.text[:160]}"

    try:
        payload = response.json()
    except ValueError:
        return None, "Shopify returned a response that was not valid JSON"

    if payload.get("errors"):
        messages = "; ".join(str(e.get("message", e)) for e in payload["errors"][:3])
        return None, f"GraphQL error: {messages[:200]}"
    return payload.get("data"), ""


def _shopify_orders_query(since: Any, until: Any) -> str:
    """
    Shopify's own search syntax for the orders `query` argument, e.g.
    "created_at:>='2026-01-01' AND created_at:<='2026-01-31'". Either end may
    be omitted; both missing returns "" (no filter — every order the token
    can see).
    """
    parts = []
    if since:
        parts.append(f"created_at:>='{since}'")
    if until:
        parts.append(f"created_at:<='{until}'")
    return " AND ".join(parts)


def fetch_shopify_orders(
    domain: str,
    token: str,
    since: Any = None,
    until: Any = None,
    timeout: int = 30,
    max_pages: int = 100,
    page_size: int = 100,
) -> pd.DataFrame | None:
    """
    Orders straight from the Shopify Admin API, shaped like the CSV a human
    gets from Orders -> Export, so _shopify_orders() can take it completely
    unchanged, exactly as if it had been uploaded.

    Returns columns Name, Id, Created at, Financial Status, Fulfillment
    Status, Total — every one a recognised alias in SHOPIFY_SCHEMA["orders"].
    Deliberately nothing else: no customer name, email, phone or address.
    Those fields exist on the API too, but requesting them drags in Shopify's
    "protected customer data" approval step for the custom app, which most
    sellers never need for a P&L. Everything this pipeline actually uses
    lives outside that boundary.

    Returns None when not attempted — no token or no domain, the caller's job
    to check first, same contract as fetch_meta_campaigns. Returns an empty
    frame carrying `.attrs["error"]` when the call was attempted and failed.
    Never raises: an API outage should leave the Orders slot on its bundled
    sample, not take the dashboard down.

    One row per order already — the API has no line-item-per-row quirk to
    undo, unlike the CSV export _shopify_orders() was written to tolerate.
    Feeding it already-collapsed rows is a no-op for that function, not a
    special case it needs to know about.

    A custom app's token sees only the last 60 days of orders unless the app
    also has the `read_all_orders` scope — Shopify's restriction, not this
    function's; a `since` older than that will just come back with fewer rows
    than expected rather than an error.
    """
    if not token or not str(token).strip():
        return None
    if not domain or not str(domain).strip():
        return None

    query = """
    query Orders($first: Int!, $after: String, $query: String) {
      orders(first: $first, after: $after, query: $query, sortKey: CREATED_AT) {
        pageInfo { hasNextPage endCursor }
        nodes {
          name
          legacyResourceId
          createdAt
          displayFinancialStatus
          displayFulfillmentStatus
          currentTotalPriceSet { shopMoney { amount } }
        }
      }
    }
    """
    search = _shopify_orders_query(since, until)
    rows: list[dict] = []
    after = None
    for _ in range(max_pages):
        data, error = _shopify_graphql(
            domain, token, query,
            {"first": page_size, "after": after, "query": search or None},
            timeout=timeout,
        )
        if error:
            return _shopify_error(error)
        conn = (data or {}).get("orders") or {}
        for node in conn.get("nodes", []):
            money = (node.get("currentTotalPriceSet") or {}).get("shopMoney") or {}
            rows.append({
                "Name": node.get("name", "") or "",
                "Id": str(node.get("legacyResourceId", "") or ""),
                "Created at": node.get("createdAt", "") or "",
                "Financial Status": node.get("displayFinancialStatus", "") or "",
                "Fulfillment Status": node.get("displayFulfillmentStatus", "") or "",
                "Total": money.get("amount", "") or "",
            })
        page_info = conn.get("pageInfo") or {}
        if not page_info.get("hasNextPage"):
            break
        after = page_info.get("endCursor")
    else:
        # Ran out of pages rather than reaching the end — see _graph_insights
        # for why that is reported rather than returned as if it were whole.
        return _shopify_error(
            f"stopped after {max_pages} pages — narrow the date range, the "
            "result set is unexpectedly large"
        )

    if not rows:
        return _shopify_error(
            "Shopify returned no orders for this date range" if search
            else "Shopify returned no orders"
        )
    return pd.DataFrame(rows)


def _shopify_error(message: str) -> pd.DataFrame:
    """An empty frame carrying the reason, so the UI can explain the failure."""
    frame = pd.DataFrame(columns=["Name", "Id", "Created at", "Financial Status",
                                  "Fulfillment Status", "Total"])
    frame.attrs["error"] = message
    return frame
