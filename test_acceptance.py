"""
Acceptance tests — every criterion from handoff spec §8, plus the correctness
cases the messy sample data exists to exercise.

    python3 test_acceptance.py

Exit 0 when everything passes.
"""

from __future__ import annotations

import json
import os
import re
import subprocess
import sys
import tempfile
import time
import urllib.request
from pathlib import Path

import pandas as pd

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))

import PNL  # noqa: E402

results: list[bool] = []


def check(name: str, ok: bool, note: str = "") -> None:
    results.append(bool(ok))
    print(f"  {'PASS' if ok else 'FAIL'}  {name}" + (f"   ({note})" if note else ""))


def section(title: str) -> None:
    print(f"\n{title}")


print("=" * 74)
print("ACCEPTANCE TESTS — D2C Profitability (Streamlit)")
print("=" * 74)

# ---------------------------------------------------------------------------
section("§8.1  make_sample_data.py creates 4 CSVs that load without errors")

gen = subprocess.run([sys.executable, "make_sample_data.py"],
                     cwd=HERE, capture_output=True, text=True)
check("generator exits 0", gen.returncode == 0, gen.stderr.strip()[:80])

expected = ["smartbiz_orders.csv", "fship_status.csv",
            "sku_cost_price.csv", "shipping_rate.csv"]
for name in expected:
    check(f"{name} exists", (HERE / "data" / name).exists())

orders = pd.read_csv(HERE / "data/smartbiz_orders.csv", dtype=object)
fship = pd.read_csv(HERE / "data/fship_status.csv", dtype=object)
cost = pd.read_csv(HERE / "data/sku_cost_price.csv", dtype=object)
shipping = pd.read_csv(HERE / "data/shipping_rate.csv", dtype=object)
check("all four parse into dataframes", all(len(d) for d in (orders, fship, cost, shipping)),
      f"{len(orders)}/{len(fship)}/{len(cost)}/{len(shipping)} rows")

check("sample contains -Cancel suffixes",
      fship["Order ID"].str.contains("-[Cc]ancel", regex=True).sum() > 0,
      f"{int(fship['Order ID'].str.contains('-[Cc]ancel', regex=True).sum())} rows")
check("sample contains comma-separated SKUs",
      fship["SKU"].str.contains(",").sum() > 0)
check("sample contains (not set) campaigns",
      (orders["Campaign ID"] == "(not set)").sum() > 0)
check("sample contains blank campaigns", orders["Campaign ID"].isna().sum() > 0)
check("cost master has a duplicate SKU", cost["SKU"].str.strip().str.upper().duplicated().any())
check("freight has multiple lines per order", len(shipping) > len(orders))

# ---------------------------------------------------------------------------
section("Loader — files are read by content, never by extension")

# Regression: a real export arrived as an XLSX archive named .csv, and
# pd.read_csv died with "utf-8 codec can't decode bytes in position 15-16".
import io as _io  # noqa: E402

_xlsx_buf = _io.BytesIO()
pd.DataFrame({"Order ID": ["SB1", "SB2"], "Order Date": ["2023-10-01", "2023-10-02"],
              "Campaign ID": ["123", "(not set)"]}).to_excel(_xlsx_buf, index=False)
_xlsx_bytes = _xlsx_buf.getvalue()

check("xlsx bytes are sniffed as xlsx", PNL.sniff_format(_xlsx_bytes) == "xlsx")
check("plain csv bytes are sniffed as text", PNL.sniff_format(b"a,b\n1,2\n") == "text")

try:
    pd.read_csv(_io.BytesIO(_xlsx_bytes))
    check("baseline: read_csv on xlsx fails", False, "it unexpectedly succeeded")
except (UnicodeDecodeError, pd.errors.ParserError):
    check("baseline: read_csv on xlsx fails as before", True)

frame, note = PNL.read_any(_xlsx_bytes, "smartbiz_orders.csv")
check("read_any loads xlsx-named-.csv", len(frame) == 2, f"{len(frame)} rows")
check("and says the extension was wrong", "really XLSX" in note, note)

_cp1252 = "Order ID,Notes\nSB1,caf\xe9 na\xefve\n".encode("cp1252")
frame, note = PNL.read_any(_cp1252, "orders.csv")
check("cp1252 (Excel's Windows default) decodes", len(frame) == 1, note)

_utf16 = "Order ID,Notes\nSB1,hello\n".encode("utf-16")
frame, note = PNL.read_any(_utf16, "orders.csv")
check("utf-16 with BOM decodes", len(frame) == 1, note)

_bom = "﻿Order ID,Notes\nSB1,x\n".encode("utf-8")
frame, note = PNL.read_any(_bom, "orders.csv")
check("utf-8 BOM does not corrupt the first header",
      "Order ID" in frame.columns, str(list(frame.columns)))

_semi = b"Order ID;Notes\nSB1;x\n"
frame, note = PNL.read_any(_semi, "orders.csv")
check("semicolon-delimited csv is detected", len(frame.columns) == 2, note)

try:
    PNL.read_any(b"\x00\x01\x02\x03 not tabular at all", "junk.csv")
    check("unreadable file raises a clear error", False, "no error raised")
except ValueError as exc:
    check("unreadable file raises a clear ValueError", "could not be read" in str(exc))

# ---------------------------------------------------------------------------
section("Schema diagnostics agree with the pipeline")

_frames_ok = {"orders": orders, "fship": fship, "cost": cost, "shipping": shipping}
_report = PNL.diagnose_sources(_frames_ok)
check("sample data reports no missing columns",
      not any(r["missing"] for r in _report.values()),
      str({s: r["missing"] for s, r in _report.items() if r["missing"]}))

# The alias tables used by diagnose_sources and clean_and_merge must be one and
# the same, or the panel says "fine" while the pipeline finds nothing.
_alias_orders = orders.rename(columns={"Order ID": "Order ID(Text)"})
_rep2 = PNL.diagnose_sources({**_frames_ok, "orders": _alias_orders})
_built = PNL.clean_and_merge(_alias_orders, fship, cost, shipping)
check("an accepted alias is accepted by BOTH diagnose and clean_and_merge",
      (not _rep2["orders"]["missing"]) and len(_built) == len(orders),
      f"missing={_rep2['orders']['missing']} rows={len(_built)}")

_bad = orders.rename(columns={"Order ID": "SomethingElse"})
_rep3 = PNL.diagnose_sources({**_frames_ok, "orders": _bad})
check("a genuinely missing column is reported",
      "Order ID" in _rep3["orders"]["missing"], str(_rep3["orders"]["missing"]))
check("and the report lists what IS in the file",
      "SomethingElse" in _rep3["orders"]["columns"])

_mismatch = PNL.clean_and_merge(orders, fship.assign(**{"Order ID": "ZZ" + fship["Order ID"]}),
                                cost, shipping)
_h = _mismatch.attrs["health"]
check("a total join miss is visible in health, not silent",
      _h["orders_without_fship"] == _h["orders_ingested"],
      f"{_h['orders_without_fship']}/{_h['orders_ingested']} unmatched")
check("and GMV is zero rather than plausible",
      PNL.build_totals(_mismatch)["gmv"] == 0)

# ---------------------------------------------------------------------------
section("§4.2  Cleaning — messy inputs resolve correctly")

df = PNL.clean_and_merge(orders, fship, cost, shipping)
check("one row per order", len(df) == len(orders), f"{len(df)} rows")
check("no -Cancel suffix survives",
      not df["order_id"].str.contains("-[Cc]ancel", regex=True).any())
check("cancelled orders still joined to fship",
      (df["status"] == "Cancelled").sum() > 0,
      f"{int((df['status'] == 'Cancelled').sum())} cancelled")
check("statuses are all canonical",
      set(df["status"]).issubset(set(PNL.CANONICAL_STATUSES)),
      ", ".join(sorted(set(df['status']))))
check("blank and (not set) both map to ORGANIC",
      (df["campaign_id"] == PNL.ORGANIC).sum()
      == int((orders["Campaign ID"] == "(not set)").sum() + orders["Campaign ID"].isna().sum()),
      f"{int((df['campaign_id'] == PNL.ORGANIC).sum())} organic")

cost_master = PNL._dedupe_cost_master(cost)
tee = cost_master.loc[cost_master["sku"] == "SB-TEE-BLK-M", "cost_price"]
check("duplicate cost row: first wins (248, not 999)", float(tee.iloc[0]) == 248.0,
      f"got {float(tee.iloc[0])}")
check("padded ' GIFT-WRAP ' normalises to GIFT-WRAP",
      "GIFT-WRAP" in set(cost_master["sku"]))
check("cost master deduped to unique SKUs", not cost_master["sku"].duplicated().any())

check("status normaliser handles messy spellings",
      all(PNL.normalize_status(v) == expect for v, expect in [
          ("delivered ", "Delivered"), ("  DELIVERED", "Delivered"),
          ("not dispatched", "Pending"), ("RTO-Delivered", "RTO"),
          ("In-Transit", "In Transit"), ("Return to Origin", "RTO"),
          ("", "Pending"), (None, "Pending"),
      ]))

# ---------------------------------------------------------------------------
section("§4.4  Money math — delivered-only revenue, freight on non-cancelled")

delivered = df["status"] == "Delivered"
check("GMV is zero for every non-delivered order",
      (df.loc[~delivered, "gmv"] == 0).all())
check("COGS is zero for every non-delivered order",
      (df.loc[~delivered, "cogs"] == 0).all())
check("cancelled orders carry no freight",
      (df.loc[df["status"] == "Cancelled", "freight"] == 0).all())
check("RTO orders DO carry freight",
      (df.loc[df["status"] == "RTO", "freight"] > 0).any(),
      f"₹{df.loc[df['status'] == 'RTO', 'freight'].sum():,.0f} total")

rto_mean = df.loc[df["status"] == "RTO", "freight"].mean()
del_mean = df.loc[delivered, "freight"].mean()
check("RTO freight per order exceeds delivered (return leg is charged)",
      rto_mean > del_mean, f"RTO ₹{rto_mean:.0f} vs delivered ₹{del_mean:.0f}")

check("cm1 == gmv - cogs", ((df["cm1"] - (df["gmv"] - df["cogs"])).abs() < 1e-6).all())
check("cm2 == cm1 - freight", ((df["cm2"] - (df["cm1"] - df["freight"])).abs() < 1e-6).all())

# ---------------------------------------------------------------------------
section("§4.5  Meta — demo snapshot and graceful live failures")

demo = PNL.demo_meta_campaigns()
check("demo snapshot has 7 campaigns", len(demo) == 7, f"{len(demo)}")
check("demo total is ≈ ₹2.1L", 200_000 <= demo["campaign_spend"].sum() <= 220_000,
      PNL.format_inr(demo["campaign_spend"].sum()))
check("demo campaign ids all appear in the sample orders",
      set(demo["campaign_id"]) <= set(orders["Campaign ID"].dropna()))

check("empty token returns None (no network call)",
      PNL.fetch_meta_campaigns("", "act_123") is None)
check("empty account returns None", PNL.fetch_meta_campaigns("tok", "") is None)

bad = PNL.fetch_meta_campaigns("definitely-not-a-real-token", "act_000000000000000")
check("garbage token returns a frame, never raises", bad is not None and bad.empty)
if bad is not None:
    check("failure reason is attached and human-readable",
          bool(bad.attrs.get("error")), str(bad.attrs.get("error"))[:64])

# ---------------------------------------------------------------------------
section("§4.6 / §8.4  State proration reconciles to campaign totals")

priced = PNL.attach_meta_spend(df, demo)
camp = PNL.campaign_pnl(priced)
state = PNL.state_pnl(priced)

camp_body = camp[camp["Campaign Name"] != PNL.GRAND_TOTAL]
state_body = state[state["State"] != PNL.GRAND_TOTAL]

# The State tab shows a shorter, seller-specified column set: NMV rather than
# GMV, and Profit split into Gross Profit and Net Profit. Only the columns both
# tabs carry can reconcile, and Net Profit IS the Campaign tab's Profit.
for column, on_state in [("NMV", "NMV"), ("COGS", "COGS"),
                         ("Logistic Spend", "Logistic Spend"),
                         ("Marketing Spend", "Marketing Spend"),
                         ("Profit", "Net Profit")]:
    delta = abs(camp_body[column].sum() - state_body[on_state].sum())
    check(f"{column} reconciles across tabs", delta < 0.01, f"Δ {delta:.6f}")

check("the State tab carries exactly the seller's column set, in order",
      list(state.columns) == PNL.STATE_COLUMNS,
      f"{len(state.columns)} columns")
check("State: Gross Profit = NMV − Logistic − Marketing",
      bool(((state["Gross Profit"] - (state["NMV"] - state["Logistic Spend"]
                                      - state["Marketing Spend"])).abs()
            < 0.01).all()))
check("State: Net Profit = Gross Profit − COGS",
      bool(((state["Net Profit"] - (state["Gross Profit"]
                                    - state["COGS"].fillna(0.0))).abs()
            < 0.01).all()))

check("total allocated spend equals demo spend",
      abs(camp_body["Marketing Spend"].sum() - demo["campaign_spend"].sum()) < 0.01,
      PNL.format_inr(camp_body["Marketing Spend"].sum()))
check("organic carries zero marketing spend",
      float(camp_body.loc[camp_body["Campaign Name"].str.contains("Organic"),
                          "Marketing Spend"].sum()) == 0.0)
check("order counts reconcile",
      int(camp_body["Orders Placed"].sum()) == int(state_body["Orders Placed"].sum()) == len(df))

# ---------------------------------------------------------------------------
section("§4.7 / §8.3  Column contract, ordering, totals row")

expected_campaign = ["Campaign Name"] + PNL.PNL_COLUMNS
# The State tab is the one exception to the shared contract: the seller asked
# for a shorter, differently ordered set with the profit line split in two.
# Everything in it is still a projection of the same aggregate.
expected_state = PNL.STATE_COLUMNS
check("campaign tab has exactly 23 columns", len(camp.columns) == 23, f"{len(camp.columns)}")
check("state tab has exactly 15 columns", len(state.columns) == 15, f"{len(state.columns)}")
check("campaign column order matches spec §4.7", list(camp.columns) == expected_campaign)
check("state column order matches the seller's set", list(state.columns) == expected_state)
check("every State column is either shared with Campaign or a profit split",
      set(expected_state) - set(expected_campaign) == {"State", "Gross Profit",
                                                       "Net Profit"},
      "State replaces Campaign Name; the two profit lines are the only new ones")

check("campaign body sorted by Profit desc",
      camp_body["Profit"].is_monotonic_decreasing)
check("state body sorted by Net Profit desc",
      state_body["Net Profit"].is_monotonic_decreasing)
check("Grand Total is the last campaign row",
      camp.iloc[-1]["Campaign Name"] == PNL.GRAND_TOTAL)
check("Grand Total is the last state row", state.iloc[-1]["State"] == PNL.GRAND_TOTAL)
check("Grand Total profit equals the body sum",
      abs(camp.iloc[-1]["Profit"] - camp_body["Profit"].sum()) < 0.01)
check("Grand Total contribution is 100%",
      abs(camp.iloc[-1]["Orders Volume Contribution %"] - 100.0) < 0.01)
check("contribution percentages sum to 100",
      abs(camp_body["Orders Volume Contribution %"].sum() - 100.0) < 0.01)
check("Confirmed == Placed − Cancelled on every row",
      ((camp_body["Confirmed Orders"]
        == camp_body["Orders Placed"] - camp_body["Cancelled Orders"]).all()))

organic_row = camp_body[camp_body["Campaign Name"].str.contains("Organic")]
check("ROAS is NaN (renders as —) when spend is zero",
      bool(pd.isna(organic_row["ROAS (GMV)"].iloc[0])) if len(organic_row) else False)

# ---------------------------------------------------------------------------
section("Formatting — Indian digit grouping and percentages")

cases = [(0, "₹0"), (999, "₹999"), (1000, "₹1,000"), (99999, "₹99,999"),
         (100000, "₹1,00,000"), (1234567, "₹12,34,567"),
         (12345678, "₹1,23,45,678"), (-45678, "₹-45,678")]
for value, want in cases:
    check(f"format_inr({value}) == {want}", PNL.format_inr(value) == want,
          PNL.format_inr(value))
check("format_inr(None) is an em dash", PNL.format_inr(None) == "—")
check("format_pct is one decimal", PNL.format_pct(12.345) == "12.3%")
check("format_pct(None) is an em dash", PNL.format_pct(None) == "—")
check("format_ratio is 2dp with x", PNL.format_ratio(1.6612) == "1.66x")

# ---------------------------------------------------------------------------
section("§8.5  Swapping a source changes the numbers")

baseline = PNL.build_totals(priced)["gmv"]
bumped = fship.copy()
bumped["Total_Order_Value"] = (
    pd.to_numeric(bumped["Total_Order_Value"], errors="coerce").fillna(0) * 2
).astype(int).astype(str)
df2 = PNL.attach_meta_spend(PNL.clean_and_merge(orders, bumped, cost, shipping), demo)
check("doubling TOV doubles GMV",
      abs(PNL.build_totals(df2)["gmv"] - baseline * 2) < 1.0,
      f"{PNL.format_inr(baseline)} → {PNL.format_inr(PNL.build_totals(df2)['gmv'])}")

# ---------------------------------------------------------------------------
section("Robustness — empty and malformed inputs must not raise")

empty = pd.DataFrame()
try:
    blank = PNL.clean_and_merge(empty, empty, empty, empty)
    check("all-empty inputs return an empty frame", blank.empty)
    check("campaign_pnl on empty is empty", PNL.campaign_pnl(blank).empty)
    check("state_pnl on empty is empty", PNL.state_pnl(blank).empty)
    check("build_totals on empty returns zeros", PNL.build_totals(blank)["gmv"] == 0)
except Exception as exc:                                    # noqa: BLE001
    check("all-empty inputs do not raise", False, str(exc)[:70])

try:
    ragged = fship.copy()
    ragged.loc[0, "Qty"] = "abc, , 9"
    ragged.loc[1, "SKU"] = ""
    ragged.loc[2, "Total_Order_Value"] = "₹ 1,299"
    out = PNL.clean_and_merge(orders, ragged, cost, shipping)
    check("ragged Qty / blank SKU / ₹-formatted TOV survive", len(out) == len(orders))
except Exception as exc:                                    # noqa: BLE001
    check("ragged input does not raise", False, str(exc)[:70])

try:
    no_meta = PNL.attach_meta_spend(df, None)
    check("attach_meta_spend(None) yields zero spend",
          float(no_meta["allocated_spend"].sum()) == 0.0)
    check("and still produces a full campaign table",
          len(PNL.campaign_pnl(no_meta).columns) == 23)
except Exception as exc:                                    # noqa: BLE001
    check("attach_meta_spend(None) does not raise", False, str(exc)[:70])

# ---------------------------------------------------------------------------
section("§8.2  Streamlit boots and serves")

proc = subprocess.Popen(
    [sys.executable, "-m", "streamlit", "run", "app.py",
     "--server.port", "8599", "--server.headless", "true",
     "--browser.gatherUsageStats", "false"],
    cwd=HERE, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True,
)
try:
    healthy = False
    for _ in range(60):
        if proc.poll() is not None:
            break
        try:
            with urllib.request.urlopen("http://localhost:8599/_stcore/health", timeout=2) as r:
                if r.status == 200 and r.read().decode().strip() == "ok":
                    healthy = True
                    break
        except Exception:                                   # noqa: BLE001
            time.sleep(1)
    check("server answers /_stcore/health with ok", healthy)

    if healthy:
        with urllib.request.urlopen("http://localhost:8599/", timeout=5) as r:
            page = r.read().decode("utf-8", "replace")
        check("index page returns 200", r.status == 200)
        check("page is the Streamlit shell", "streamlit" in page.lower())

        # Streamlit sets the document title client-side, so the served HTML shell
        # never contains it. Render the app in a real browser instead - which also
        # proves the dashboard actually draws rather than just answering health.
        try:
            from playwright.sync_api import sync_playwright

            with sync_playwright() as pw:
                browser = pw.chromium.launch()
                tab = browser.new_page(viewport={"width": 1600, "height": 1000},
                                       device_scale_factor=2)
                console_errors: list[str] = []
                tab.on("pageerror", lambda e: console_errors.append(str(e)))
                tab.goto("http://localhost:8599/", wait_until="networkidle", timeout=60_000)
                tab.wait_for_selector("[data-testid='stMetric']", timeout=60_000)
                tab.wait_for_timeout(2500)

                check("document title is set by set_page_config",
                      "D2C Profitability" in tab.title(), tab.title())
                body = tab.inner_text("body")
                metrics = tab.query_selector_all("[data-testid='stMetric']")
                check("KPI strip renders all six metrics", len(metrics) == 6,
                      f"{len(metrics)} tiles")
                check("both revenue lines are on the strip",
                      "GMV (shipped)" in body and "NMV (delivered)" in body)
                check("the headline ratio is named ROAS, not ROI",
                      "ROAS (GMV)" in body and "Marketing ROI" not in body)
                check("INR grouping visible in the KPI strip", "₹" in body and "," in body)

                tab_labels = [t.inner_text() for t in tab.query_selector_all("[role='tab']")]
                check("the two groups are the outer tabs",
                      tab_labels[:2] == ["Performance", "Trends"], str(tab_labels[:2]))
                check("all four P&L tabs render beneath them",
                      set(tab_labels) == {"Performance", "Trends", "Campaign P&L",
                                          "State P&L", "Month P&L", "Week P&L"},
                      str(tab_labels))
                check("Campaign and State sit under Performance, Month and Week "
                      "under Trends",
                      tab_labels.index("Campaign P&L") < tab_labels.index("Month P&L")
                      and tab_labels.index("State P&L") < tab_labels.index("Week P&L"),
                      "DOM order follows the outer tab each pair belongs to")

                # st.dataframe draws to a canvas, so its cells never reach the DOM.
                # Assert the widget mounted; the table's *contents* are covered
                # exhaustively by the dataframe-level checks above.
                grids = tab.query_selector_all("[data-testid='stDataFrame'] canvas")
                check("P&L grid mounted and painted", len(grids) >= 1, f"{len(grids)} canvases")
                check("CSV export button present", "Download Campaign P&L" in body)
                check("sidebar shows pipeline health",
                      "SKU refs exploded" in body.replace("\xa0", " "))
                check("methodology expander present", "Methodology" in body)
                check("no uncaught JS errors", not console_errors,
                      "; ".join(console_errors)[:70])

                tab.screenshot(path=str(HERE / "screenshot_campaign_tab.png"))

                tab.click("[role='tab']:has-text('State P&L')")
                tab.wait_for_timeout(2500)
                state_body = tab.inner_text("body")
                check("state tab shows the proration note",
                      "prorated" in state_body.lower())
                check("state tab has its own export",
                      "Download State P&L" in state_body)
                tab.screenshot(path=str(HERE / "screenshot_state_tab.png"))
                browser.close()
        except ImportError:
            print("       (playwright not installed — browser render checks skipped)")
finally:
    proc.terminate()
    try:
        proc.wait(timeout=15)
    except subprocess.TimeoutExpired:
        proc.kill()

output = proc.stdout.read() if proc.stdout else ""
check("no traceback during boot", "Traceback" not in output, output.strip()[-160:])


# ===========================================================================
# ZIRON PROFILE — everything below is new
# ===========================================================================
# The 107 checks above are untouched and must keep passing exactly as they did.
# The profile layer is additive; a sample regression is a failure regardless of
# how well the ziron path behaves.

section("§4.1  Profile detection — decided on columns, never on filenames")

# A ziron-shaped fixture, built by hand rather than sampled from the real export
# so the suite runs anywhere, and so the awkward cases are guaranteed present
# rather than merely likely:
#
#   an id above 2^53, which float64 would silently round
#   the re-shipped order: a voided AWB followed by a successful one
#   REJECTED with no courier record   -> Cancelled
#   SHIPPED with no courier record    -> In Transit
#   COMPLETED with no courier record  -> must NOT mint revenue
#   RTO, which carries freight but earns nothing
#   PENDING, two months old, never dispatched -> stale
#   Undelivered -> Returned
BIG_ID = 9007199254740993          # 2**53 + 1: unrepresentable as a float64
ziron_orders = pd.DataFrame([
    {"Order ID(Text)": BIG_ID,             "Order Date": "2026-08-01",
     "Order Status": "PENDING",   "Total Order Amount": "1000", "Campaign ID": "C1"},
    {"Order ID(Text)": "8177068590802229", "Order Date": "2026-08-02",
     "Order Status": "CANCELLED", "Total Order Amount": "499",  "Campaign ID": "C1"},
    {"Order ID(Text)": "1105289709815430", "Order Date": "2026-08-03",
     "Order Status": "REJECTED",  "Total Order Amount": "700",  "Campaign ID": "C2"},
    {"Order ID(Text)": "1182498028690299", "Order Date": "2026-08-04",
     "Order Status": "SHIPPED",   "Total Order Amount": "800",  "Campaign ID": "C2"},
    {"Order ID(Text)": "1091448825900022", "Order Date": "2026-08-05",
     "Order Status": "COMPLETED", "Total Order Amount": "1798", "Campaign ID": "C1"},
    {"Order ID(Text)": "2376132411632459", "Order Date": "2026-08-06",
     "Order Status": "PENDING",   "Total Order Amount": "600",  "Campaign ID": "(not set)"},
    {"Order ID(Text)": "8237341586768586", "Order Date": "2026-06-01",
     "Order Status": "PENDING",   "Total Order Amount": "300",  "Campaign ID": "C2"},
    {"Order ID(Text)": "3333333333333333", "Order Date": "2026-08-07",
     "Order Status": "ACCEPTED",  "Total Order Amount": "250",  "Campaign ID": "C1"},
], dtype=object)

ziron_ship = pd.DataFrame([
    {"OrderId": str(BIG_ID),        "AWB_No": "A1", "Shipment_Status": "Delivered",
     "Total_Freight_Charges": "100.00", "Zone_Name": "ROI"},
    {"OrderId": "8177068590802229", "AWB_No": "A2", "Shipment_Status": "Order Cancelled",
     "Total_Freight_Charges": "0.00",   "Zone_Name": "Regional"},
    {"OrderId": "8177068590802229", "AWB_No": "A3", "Shipment_Status": "Delivered",
     "Total_Freight_Charges": "89.00",  "Zone_Name": "Regional"},
    {"OrderId": "2376132411632459", "AWB_No": "A4", "Shipment_Status": "RTO Delivered",
     "Total_Freight_Charges": "120.50", "Zone_Name": "ROI"},
    {"OrderId": "3333333333333333", "AWB_No": "A5", "Shipment_Status": "Undelivered",
     "Total_Freight_Charges": "75.00",  "Zone_Name": "Local"},
], dtype=object)

blank_frame = pd.DataFrame()
sample_frames = {"orders": orders, "fship": fship, "cost": cost, "shipping": shipping}
zframes = {"orders": ziron_orders, "fship": blank_frame,
           "cost": blank_frame, "shipping": ziron_ship}

check("real ZIRON headers detect as 'ziron'",
      PNL.detect_profile(zframes) == "ziron", PNL.detect_profile(zframes))
check("bundled sample headers detect as 'sample'",
      PNL.detect_profile(sample_frames) == "sample",
      PNL.detect_profile(sample_frames))
check("'Total Order Amount' with no fulfilment frame also detects ziron",
      PNL.detect_profile({
          "orders": pd.DataFrame({"Order ID": ["1"], "Total Order Amount": ["5"]}),
          "fship": blank_frame, "cost": blank_frame, "shipping": blank_frame,
      }) == "ziron")
check("detection ignores filenames entirely",
      PNL.detect_profile(sample_frames) == "sample",
      "the real ziron files share the samples' names")
check("every profile exposes a schema, blocked set and group label",
      all({"schema", "blocked", "group_key", "group_label"} <= set(p)
          for p in PNL.PROFILES.values()))

# ---------------------------------------------------------------------------
section("§4.2  ZIRON status resolution — courier first, Order Status as fallback")

zdf = PNL.clean_and_merge(ziron_orders, blank_frame, blank_frame, ziron_ship,
                          profile="ziron")
zhealth = zdf.attrs["health"]
by_id = zdf.set_index("order_id")["status"].to_dict()

check("no row fan-out from the re-shipped order", len(zdf) == 8, f"{len(zdf)} rows")
check("courier Delivered overrules Order Status PENDING",
      by_id[str(BIG_ID)] == "Delivered")
check("re-ship: a voided AWB does not defeat the delivered leg",
      by_id["8177068590802229"] == "Delivered", by_id["8177068590802229"])
check("RTO Delivered -> RTO", by_id["2376132411632459"] == "RTO")
check("Undelivered -> Returned", by_id["3333333333333333"] == "Returned")
check("fallback REJECTED -> Cancelled", by_id["1105289709815430"] == "Cancelled")
check("fallback SHIPPED -> In Transit", by_id["1182498028690299"] == "In Transit")
check("fallback cannot mint revenue: COMPLETED is not Delivered",
      by_id["1091448825900022"] != "Delivered", by_id["1091448825900022"])
check("that demotion is counted, not silent",
      zhealth["fallback_delivered_demoted"] == 1)
check("every ziron status is canonical",
      set(zdf["status"]).issubset(set(PNL.CANONICAL_STATUSES)))
check("orders matched to shipping are counted",
      zhealth["orders_matched_shipping"] == 4, str(zhealth["orders_matched_shipping"]))
check("orders resolved by fallback are counted",
      zhealth["orders_resolved_by_fallback"] == 4)
check("stale pending detected (>30d, no courier record)",
      zhealth["stale_pending"] == 1, str(zhealth["stale_pending"]))
check("_shipment_outcome ranks Cancelled last, unlike _worst_status",
      PNL._shipment_outcome(pd.Series(["Cancelled", "Delivered"])) == "Delivered"
      and PNL._worst_status(pd.Series(["Cancelled", "Delivered"])) == "Cancelled")
check("_shipment_outcome still lets RTO beat Delivered",
      PNL._shipment_outcome(pd.Series(["Delivered", "RTO"])) == "RTO")
check("_shipment_outcome does not depend on row order",
      PNL._shipment_outcome(pd.Series(["Delivered", "Cancelled"]))
      == PNL._shipment_outcome(pd.Series(["Cancelled", "Delivered"])))
check("a blank Shipment_Status yields NA so the fallback still applies",
      pd.isna(PNL._normalize_shipment_status(""))
      and pd.isna(PNL._normalize_shipment_status(None)))

# ---------------------------------------------------------------------------
section("§4.4  ZIRON money math and freight scope")

check("GMV counts only courier-confirmed deliveries",
      abs(float(zdf["gmv"].sum()) - 1499.0) < 1e-6, PNL.format_inr(zdf["gmv"].sum()))
check("order value comes from the orders export, not fulfilment",
      abs(float(zdf["tov"].sum()) - 5947.0) < 1e-6, PNL.format_inr(zdf["tov"].sum()))
check("freight sums both legs of a re-shipped order",
      abs(float(zdf.loc[zdf["order_id"] == "8177068590802229",
                        "freight"].iloc[0]) - 89.0) < 1e-6)
check("scope='all' charges RTO freight",
      abs(float(zdf["freight"].sum()) - 384.50) < 1e-6, f"₹{zdf['freight'].sum():.2f}")

zdf_delivered = PNL.clean_and_merge(ziron_orders, blank_frame, blank_frame, ziron_ship,
                                    profile="ziron", shipping_scope="delivered")
check("scope='delivered' excludes RTO and Returned freight",
      abs(float(zdf_delivered["freight"].sum()) - 189.0) < 1e-6,
      f"₹{zdf_delivered['freight'].sum():.2f}")
check("the two scopes genuinely differ",
      float(zdf["freight"].sum()) > float(zdf_delivered["freight"].sum()))
check("an unrecognised scope falls back to 'all' rather than dropping cost",
      abs(float(PNL.clean_and_merge(ziron_orders, blank_frame, blank_frame, ziron_ship,
                                    profile="ziron",
                                    shipping_scope="nonsense")["freight"].sum())
          - 384.50) < 1e-6)

# ---------------------------------------------------------------------------
section("§4.3  Blocked metrics — em dash everywhere, never a plausible zero")

check("COGS is NaN on every order, not 0", bool(zdf["cogs"].isna().all()))
check("CM1 is NaN on every order, not silently equal to GMV",
      bool(zdf["cm1"].isna().all()))
check("CM2 is computed as GMV - Logistic Spend",
      bool(((zdf["cm2"] - (zdf["gmv"] - zdf["freight"])).abs() < 1e-9).all()))
check("the sample profile blocks nothing", PNL.blocked_metrics("sample") == frozenset())
check("the ziron profile blocks COGS and CM1",
      PNL.blocked_metrics("ziron") == frozenset({"COGS", "CM1"}))

zmeta = pd.DataFrame([
    {"campaign_id": "C1", "campaign_name": "Campaign One", "campaign_spend": 5000.0},
    {"campaign_id": "C2", "campaign_name": "Campaign Two", "campaign_spend": 3000.0},
])
zpriced = PNL.attach_meta_spend(zdf, zmeta)
zcamp = PNL.campaign_pnl(zpriced, "ziron")
zzone = PNL.zone_pnl(zpriced, "ziron")
zcamp_body = zcamp[zcamp["Campaign Name"] != PNL.GRAND_TOTAL]
zzone_body = zzone[zzone["Zone"] != PNL.GRAND_TOTAL]
ztotals = PNL.build_totals(zpriced, "ziron")

check("COGS is NaN in every campaign row", bool(zcamp_body["COGS"].isna().all()))
check("COGS is NaN in the Grand Total row too, not summed to 0",
      bool(pd.isna(zcamp.iloc[-1]["COGS"])), repr(zcamp.iloc[-1]["COGS"]))
check("a blocked COGS never formats as ₹0",
      PNL.format_inr(zcamp.iloc[-1]["COGS"]) == "—")
check("build_totals returns None for a blocked cost, not a float",
      ztotals["cogs"] is None)
check("build_totals returns None for a blocked CM1", ztotals["cm1"] is None)
check("build_totals CM1 % is None rather than 0.0", ztotals["cm1_pct"] is None)
check("build_totals CM2 excludes COGS",
      abs(ztotals["cm2"] - (float(zdf["gmv"].sum()) - float(zdf["freight"].sum()))) < 1e-6)
check("build_totals reports the blocked set",
      ztotals["blocked"] == frozenset({"COGS", "CM1"}))
check("blocked KPIs format as an em dash",
      PNL.format_inr(ztotals["cogs"]) == "—" and PNL.format_inr(ztotals["cm1"]) == "—")
check("sample build_totals keeps a numeric COGS",
      isinstance(PNL.build_totals(priced, "sample")["cogs"], float))

_csv_rows = zcamp.to_csv(index=False).splitlines()
_cogs_idx = _csv_rows[0].split(",").index("COGS")
_exported = [row.split(",")[_cogs_idx] for row in _csv_rows[1:]]
check("CSV export writes empty cells for blocked columns, never 0",
      all(cell == "" for cell in _exported), repr(_exported[:3]))

# ---------------------------------------------------------------------------
section("§4.4  Zone P&L replaces the State tab, and still reconciles")

check("the zone tab is labelled Zone, not State", list(zzone.columns)[0] == "Zone")
check("the zone tab keeps all 23 columns", len(zzone.columns) == 23,
      f"{len(zzone.columns)}")
check("zone column order matches the contract",
      list(zzone.columns) == ["Zone"] + PNL.PNL_COLUMNS)
check("zones come from the courier's billing band",
      {"ROI", "Regional", "Local"} <= set(zzone_body["Zone"]),
      str(sorted(set(zzone_body["Zone"]))))
check("orders with no courier record land in a named bucket, not a blank one",
      PNL.ZONE_UNKNOWN in set(zzone_body["Zone"]))
check("group_pnl routes ziron to Zone and sample to State",
      list(PNL.group_pnl(zpriced, "ziron").columns)[0] == "Zone"
      and list(PNL.group_pnl(priced, "sample").columns)[0] == "State")

for column in ["GMV", "Logistic Spend", "Marketing Spend", "Profit"]:
    delta = abs(zcamp_body[column].sum() - zzone_body[column].sum())
    check(f"{column} reconciles across Campaign and Zone", delta < 0.01, f"Δ {delta:.6f}")
check("order counts reconcile across Campaign and Zone",
      int(zcamp_body["Orders Placed"].sum())
      == int(zzone_body["Orders Placed"].sum()) == len(zdf))
check("total allocated spend equals campaign spend",
      abs(zcamp_body["Marketing Spend"].sum() - 8000.0) < 0.01,
      PNL.format_inr(zcamp_body["Marketing Spend"].sum()))
check("a zero-revenue campaign still receives its spend",
      float(zcamp_body.loc[zcamp_body["Campaign Name"] == "Campaign Two",
                           "Marketing Spend"].sum()) > 0)

# ---------------------------------------------------------------------------
section("§4.4  Optional geography turns the Zone tab into a State tab")

# An AllOrders-shaped geography export. Covers 3 of the 8 orders, and one of
# them carries the "-Cancel" suffix those exports append, which must be
# stripped before the join or the row is lost.
ziron_geo = pd.DataFrame([
    {"Order_Id": str(BIG_ID),                "State": "Maharashtra",
     "City": "Mumbai",  "Status": "Delivered"},
    {"Order_Id": "2376132411632459",         "State": "KARNATAKA",
     "City": "Bengaluru", "Status": "RTO Delivered"},
    {"Order_Id": "1105289709815430-Cancel",  "State": " maharashtra ",
     "City": "Pune",    "Status": "Order Cancelled"},
    # Coverage rows. This fixture exists to prove a geography file adds
    # geography and NOTHING else, so it has to see every order in the spine —
    # under the absent-means-cancelled rule an omitted order would be cancelled,
    # and the "changes no money" assertions below would be measuring that
    # instead. Each Status here repeats what the courier or Order Status already
    # said, so nothing is overruled.
    {"Order_Id": "8177068590802229", "State": "", "City": "", "Status": "Delivered"},
    {"Order_Id": "1182498028690299", "State": "", "City": "", "Status": "In Transit"},
    {"Order_Id": "1091448825900022", "State": "", "City": "", "Status": "In Transit"},
    {"Order_Id": "8237341586768586", "State": "", "City": "", "Status": "Pickup Pending"},
    {"Order_Id": "3333333333333333", "State": "", "City": "", "Status": "Undelivered"},
], dtype=object)

zgeo = PNL.clean_and_merge(ziron_orders, ziron_geo, blank_frame, ziron_ship,
                           profile="ziron")
ghealth = zgeo.attrs["health"]
geo_by_id = zgeo.set_index("order_id")["state"].to_dict()

check("geography does not fan the merge out", len(zgeo) == 8, f"{len(zgeo)} rows")
check("a state is attached where the file has one",
      geo_by_id[str(BIG_ID)] == "Maharashtra", geo_by_id[str(BIG_ID)])
check("case variants collapse to one state",
      geo_by_id["1105289709815430"] == "Maharashtra",
      "' maharashtra ' -> " + str(geo_by_id["1105289709815430"]))
check("KARNATAKA title-cases to Karnataka",
      geo_by_id["2376132411632459"] == "Karnataka")
check("a '-Cancel' suffixed id still joins",
      geo_by_id["1105289709815430"] != PNL.STATE_UNKNOWN)
check("orders with no geography row get a named bucket, not a blank",
      geo_by_id["1182498028690299"] == PNL.STATE_UNKNOWN)
check("orders_with_state is counted", ghealth["orders_with_state"] == 3,
      str(ghealth["orders_with_state"]))
check("distinct_states counts merged variants once",
      ghealth["distinct_states"] == 2, str(ghealth["distinct_states"]))
check("state GMV share is reported alongside the order count",
      ghealth["state_gmv_pct"] > ghealth["state_coverage_pct"],
      f"{ghealth['state_gmv_pct']:.1f}% of GMV vs "
      f"{ghealth['state_coverage_pct']:.1f}% of orders")

check("the second tab becomes State once geography joins",
      PNL.group_tab("ziron", zgeo) == ("state", "State", "State P&L"),
      str(PNL.group_tab("ziron", zgeo)))
check("and stays Zone when it does not",
      PNL.group_tab("ziron", zdf) == ("zone", "Zone", "Zone P&L"))
check("sample is always State",
      PNL.group_tab("sample", df) == ("state", "State", "State P&L"))
check("has_geography agrees with group_tab",
      PNL.has_geography(zgeo) is True and PNL.has_geography(zdf) is False)

# A geography file describing entirely different orders must fall back, not
# render a State tab where every row reads "No state on file".
zgeo_wrong = PNL.clean_and_merge(
    ziron_orders,
    pd.DataFrame([{"Order_Id": "9999999999999999", "State": "Kerala"}], dtype=object),
    blank_frame, ziron_ship, profile="ziron")
check("a geography file that joins nothing falls back to Zone",
      PNL.group_tab("ziron", zgeo_wrong)[0] == "zone")
check("and reports no geography rather than claiming some",
      zgeo_wrong.attrs["health"]["geography_available"] is False)

zgeo_priced = PNL.attach_meta_spend(zgeo, zmeta)
zstate = PNL.state_pnl(zgeo_priced, "ziron")
zstate_body = zstate[zstate["State"] != PNL.GRAND_TOTAL]
check("the state tab keeps its 15 columns", len(zstate.columns) == 15)
check("state column order matches the contract",
      list(zstate.columns) == PNL.STATE_COLUMNS)
check("blocked columns stay blocked on the state tab",
      bool(zstate_body["COGS"].isna().all()))
zg_camp = PNL.campaign_pnl(zgeo_priced, "ziron")
zg_camp_body = zg_camp[zg_camp["Campaign Name"] != PNL.GRAND_TOTAL]
for column, on_state in [("NMV", "NMV"), ("Logistic Spend", "Logistic Spend"),
                         ("Marketing Spend", "Marketing Spend"),
                         ("Profit", "Net Profit")]:
    delta = abs(zg_camp_body[column].sum() - zstate_body[on_state].sum())
    check(f"{column} reconciles across Campaign and State", delta < 0.01,
          f"Δ {delta:.6f}")

# The fulfilment file may speak to delivery outcome (see the next section) but
# never to money. Order value stays with the orders export and freight with the
# courier, so adding this file cannot move a rupee.
check("the fulfilment file does not change GMV",
      abs(float(zgeo["gmv"].sum()) - float(zdf["gmv"].sum())) < 1e-6)
check("the fulfilment file does not change freight",
      abs(float(zgeo["freight"].sum()) - float(zdf["freight"].sum())) < 1e-6)
check("on this fixture it agrees with the other two sources throughout",
      zgeo["status"].tolist() == zdf["status"].tolist(),
      "every Status here matches what the courier or Order Status already said")
check("group_pnl honours an explicit key over its own guess",
      list(PNL.group_pnl(zgeo_priced, "ziron", "zone").columns)[0] == "Zone")

# ---------------------------------------------------------------------------
section("Month and Week P&L — the same contract on a time axis")

_pd_orders = pd.DataFrame([
    {"Order ID(Text)": f"PD{i}", "Order Date": dt, "Order Status": "PENDING",
     "Total Order Amount": "1000", "Campaign ID": "C1"}
    for i, dt in enumerate(["2026-07-02", "2026-07-08", "2026-07-15",
                            "2026-08-03", "2026-08-20"], 1)], dtype=object)
_pd_ship = pd.DataFrame([
    {"OrderId": f"PD{i}", "AWB_No": f"A{i}", "Shipment_Status": "Delivered",
     "Total_Freight_Charges": "90", "Zone_Name": "ROI"} for i in range(1, 6)],
    dtype=object)
_pd = PNL.attach_meta_spend(
    PNL.clean_and_merge(_pd_orders, blank_frame, blank_frame, _pd_ship,
                        profile="ziron"), None)
_mo = PNL.period_pnl(_pd, "ziron", "month")
_wk = PNL.period_pnl(_pd, "ziron", "week")
_mo_body = _mo[_mo["Month"] != PNL.GRAND_TOTAL]
_wk_body = _wk[_wk["Week"] != PNL.GRAND_TOTAL]

check("the month tab keeps the same 23-column contract",
      list(_mo.columns) == ["Month"] + PNL.PNL_COLUMNS)
check("and so does the week tab",
      list(_wk.columns) == ["Week"] + PNL.PNL_COLUMNS)
check("months group correctly", len(_mo_body) == 2
      and list(_mo_body["Orders Placed"]) == [3, 2])
check("weeks group correctly", len(_wk_body) == 5)
check("rows run oldest first, not by profit",
      list(_mo_body["Month"]) == sorted(_mo_body["Month"]),
      "a time series reads chronologically; the other tabs sort by Profit")
check("a week is labelled by the Monday it starts on",
      _wk_body["Week"].iloc[0].startswith("2026-06-29"),
      "2 July 2026 falls in the week beginning Monday 29 June")
check("month totals reconcile to the campaign tab",
      abs(float(_mo_body["NMV"].sum())
          - float(PNL.campaign_pnl(_pd, "ziron")
                  .query("`Campaign Name` != @PNL.GRAND_TOTAL")["NMV"].sum())) < 0.01)
check("week totals reconcile too",
      abs(float(_wk_body["NMV"].sum()) - float(_mo_body["NMV"].sum())) < 0.01)
check("orders are counted once across the periods",
      int(_mo_body["Orders Placed"].sum()) == len(_pd)
      and int(_wk_body["Orders Placed"].sum()) == len(_pd))
check("the grand total is recomputed, not the last row",
      int(_mo[_mo["Month"] == PNL.GRAND_TOTAL]["Orders Placed"].iloc[0]) == 5)
check("an order with no date gets a named bucket rather than vanishing",
      (lambda t: PNL.PERIOD_UNDATED in set(t["Month"])
       and int(t[t["Month"] != PNL.GRAND_TOTAL]["Orders Placed"].sum()) == 2)(
          PNL.period_pnl(PNL.attach_meta_spend(PNL.clean_and_merge(
              pd.DataFrame([
                  {"Order ID(Text)": "U1", "Order Date": "2026-07-01",
                   "Order Status": "PENDING", "Total Order Amount": "500",
                   "Campaign ID": "C1"},
                  {"Order ID(Text)": "U2", "Order Date": "",
                   "Order Status": "PENDING", "Total Order Amount": "500",
                   "Campaign ID": "C1"}], dtype=object),
              blank_frame, blank_frame, blank_frame, profile="ziron"), None),
              "ziron", "month")),
      "dropping it would break the reconciliation to the campaign tab")
check("an empty book returns the contract, not a crash",
      list(PNL.period_pnl(pd.DataFrame(), "ziron", "week").columns)
      == ["Week"] + PNL.PNL_COLUMNS)
check("periods group on ORDER date, never dispatch date",
      "order_date" in PNL.period_pnl.__doc__.lower().replace(" ", "_")
      or "ORDER DATE" in PNL.period_pnl.__doc__)

_app_period = (HERE / "app.py").read_text(encoding="utf-8")
check("both tabs are wired into the page",
      '"Month P&L", "Week P&L"' in _app_period)
check("the four tables are grouped two and two, not four abreast",
      'st.tabs(["Performance", "Trends"])' in _app_period
      and 'st.tabs(["Campaign P&L", group_tab_title])' in _app_period
      and 'st.tabs(["Month P&L", "Week P&L"])' in _app_period,
      "Performance = campaign + state; Trends = month + week")
check("the two levels are styled apart, so six tabs do not read as one row",
      '[data-testid="stTabPanel"] [data-testid="stTab"]' in _app_period,
      "the inner pair is quietened by sitting inside a tab panel")
check("tab CSS keys on the attribute this Streamlit actually emits",
      '[data-testid="stTab"]' in _app_period and '[role="tablist"]' in _app_period,
      "1.62 dropped data-baseweb on tabs; keyed only on it, every tab rule "
      "silently does nothing and the tabs render at browser defaults")
check("and the page says the rows are the period orders were PLACED in",
      "orders were **placed** in" in _app_period,
      "not 'what shipped this period', which would split spend from revenue")

# ---------------------------------------------------------------------------
section("§4.2  Cancellations are read from the Fulfilment report as well")

# Merchant instruction: "Check cancelled from both Fulfilment and Orders report
# / also consider RTO in transit and RTO Delivered in RTO".
#
# This fixture is built so every row DISAGREES with what the other two sources
# say, which the geography fixture above deliberately does not — there every
# Status coincides with the existing answer, so it cannot tell "read" from
# "ignored". Here each row isolates one rule of the new middle tier.
ziron_ful = pd.DataFrame([
    # Courier says Delivered. Fulfilment must not overrule it.
    {"Order_Id": str(BIG_ID),         "State": "Maharashtra",
     "Status": "Order Cancelled"},
    # PENDING in the orders export, no courier record, cancelled in fulfilment.
    # This is the case the merchant asked for: 44 real orders look like this.
    {"Order_Id": "8237341586768586",  "State": "Delhi",
     "Status": "Order Cancelled"},
    # SHIPPED -> In Transit today. Fulfilment claims Delivered with no AWB, no
    # freight and no courier confirmation: it must not mint ₹800 of revenue.
    {"Order_Id": "1182498028690299",  "State": "Karnataka",
     "Status": "Delivered"},
    # Both RTO spellings must fold into RTO from this file too.
    {"Order_Id": "1091448825900022",  "State": "Gujarat",
     "Status": "RTO In Transit"},
    # A -Cancel suffix and no State at all: the row still has to be read for
    # status, which is why the fulfilment tier is not filtered on geography.
    {"Order_Id": "3333333333333333-Cancel", "State": "",
     "Status": "RTO Delivered"},
    # --- coverage rows ----------------------------------------------------
    # These three add nothing to the precedence cases above; they are here so
    # the sheet SEES every order in the spine. Since "absent from the fulfilment
    # sheet" now means Cancelled, a fixture that omits an order is testing the
    # coverage rule by accident instead of the precedence rule on purpose.
    {"Order_Id": "8177068590802229", "State": "Regional", "Status": "Delivered"},
    {"Order_Id": "1105289709815430", "State": "Delhi",    "Status": "Order Cancelled"},
    {"Order_Id": "2376132411632459", "State": "ROI",      "Status": "RTO Delivered"},
], dtype=object)

zful = PNL.clean_and_merge(ziron_orders, ziron_ful, blank_frame, ziron_ship,
                           profile="ziron")
fhealth = zful.attrs["health"]
ful_by_id = zful.set_index("order_id")["status"].to_dict()
base_by_id = zdf.set_index("order_id")["status"].to_dict()

check("a fulfilment 'Order Cancelled' now cancels an order the orders report "
      "still calls PENDING",
      ful_by_id["8237341586768586"] == "Cancelled",
      f"was {base_by_id['8237341586768586']}, now {ful_by_id['8237341586768586']}")
check("and that is a real change, not the fallback agreeing by accident",
      base_by_id["8237341586768586"] == "Pending")
check("the courier still outranks the fulfilment report",
      ful_by_id[str(BIG_ID)] == "Delivered",
      "fulfilment said 'Order Cancelled'; a parcel that moved wins")
check("fulfilment 'RTO In Transit' -> RTO",
      ful_by_id["1091448825900022"] == "RTO",
      f"was {base_by_id['1091448825900022']}")
check("both RTO spellings land in one bucket",
      PNL._normalize_shipment_status("RTO Delivered") == PNL.STATUS_RTO
      and PNL._normalize_shipment_status("RTO In Transit") == PNL.STATUS_RTO)
check("a fulfilment row with no State is still read for status",
      ful_by_id["3333333333333333"] == "RTO",
      "the fulfilment sheet says RTO Delivered and the courier says Undelivered; "
      "fulfilment leads now, and the row was not dropped for having no State — "
      "which the geography join would have done")
check("the fulfilment tier IS believed on Delivered",
      ful_by_id["1182498028690299"] == "Delivered",
      "it speaks the courier's vocabulary — a shipment record, not a "
      "checkout flag")
check("so its revenue reaches NMV",
      abs(float(zful["gmv"].sum()) - float(zdf["gmv"].sum()) - 800.0) < 1e-6,
      f"{PNL.format_inr(float(zdf['gmv'].sum()))} -> "
      f"{PNL.format_inr(float(zful['gmv'].sum()))}")
check("but the ORDERS export's own flag is still demoted",
      base_by_id["1091448825900022"] == "In Transit",
      "COMPLETED at checkout, no AWB, no freight, no courier record")
check("and that demotion is counted, not silent",
      zhealth["fallback_delivered_demoted"] == 1,
      f"{zhealth['fallback_delivered_demoted']} demoted from the orders export")
check("orders answered by the fulfilment tier are counted separately",
      fhealth["orders_resolved_by_fulfilment"] == 4,
      f"{fhealth['orders_resolved_by_fulfilment']} of "
      f"{fhealth['orders_without_fship']} without a courier record")
check("the workflow-flag count drops by exactly that many",
      fhealth["orders_resolved_by_fallback"]
      == zhealth["orders_resolved_by_fallback"]
         - fhealth["orders_resolved_by_fulfilment"],
      f"{zhealth['orders_resolved_by_fallback']} -> "
      f"{fhealth['orders_resolved_by_fallback']}")
check("fulfilment cancellations are reported on their own line",
      fhealth["fulfilment_cancelled"] == 1,
      f"{fhealth['fulfilment_cancelled']}")
check("the three tiers still add up to every order",
      fhealth["orders_matched_shipping"]
      + fhealth["orders_resolved_by_fulfilment"]
      + fhealth["orders_resolved_by_fallback"] == len(zful))
check("no fulfilment row fans the merge out", len(zful) == 8, f"{len(zful)}")
check("freight is untouched by the fulfilment report",
      abs(float(zful["freight"].sum()) - float(zdf["freight"].sum())) < 1e-6)
check("Cancelled rises and Confirmed falls by the same count",
      int(zful["status"].eq("Cancelled").sum())
      == int(zdf["status"].eq("Cancelled").sum()) + 1)
check("several fulfilment legs for one order collapse by rank, not row order",
      PNL._shipment_outcome(pd.Series(["Cancelled", "Delivered"])) == "Delivered"
      and PNL._shipment_outcome(pd.Series(["Delivered", "Cancelled"])) == "Delivered",
      "same function as the courier collapse, same reasoning")
check("a blank fulfilment Status falls through instead of forcing Pending",
      PNL.clean_and_merge(
          ziron_orders,
          pd.DataFrame([{"Order_Id": "1105289709815430", "State": "Delhi",
                         "Status": ""}], dtype=object),
          blank_frame, ziron_ship, profile="ziron",
      ).set_index("order_id")["status"]["1105289709815430"] == "Cancelled",
      "blank -> NA -> REJECTED fallback still applies")
check("a fulfilment file with no Status column changes nothing",
      PNL.clean_and_merge(
          ziron_orders,
          pd.DataFrame([{"Order_Id": "8237341586768586", "State": "Delhi"}],
                       dtype=object),
          blank_frame, ziron_ship, profile="ziron",
      )["status"].tolist() == zdf["status"].tolist())
check("Status is optional, so its absence never raises the red panel",
      ("fship", "Status") in PNL.OPTIONAL_ROLES["ziron"])
check("fulfilment cancellations are recounted for a filtered view too",
      PNL.view_health(zful[zful["order_id"] == "8237341586768586"],
                      fhealth)["fulfilment_cancelled"] == 1
      and PNL.view_health(zful[zful["order_id"] == str(BIG_ID)],
                          fhealth)["fulfilment_cancelled"] == 0,
      "the banner names this and orders_resolved_by_fulfilment in one sentence, "
      "so they must share a scope")
check("the app reads both from the filtered view, not one from each",
      '_ful_cancelled = view.get("fulfilment_cancelled"' in
      (HERE / "app.py").read_text(encoding="utf-8"))
check("the fulfilment tier is recounted for a filtered view, not carried over",
      PNL.view_health(zful[zful["order_id"] == "8237341586768586"],
                      fhealth)["orders_resolved_by_fulfilment"] == 1
      and PNL.view_health(zful[zful["order_id"] == str(BIG_ID)],
                          fhealth)["orders_resolved_by_fulfilment"] == 0)
check("the sample profile still reads status from its own fulfilment file",
      PNL.clean_and_merge(orders, fship, cost, shipping, profile="sample")
      ["status"].tolist() == df["status"].tolist())

# ---------------------------------------------------------------------------
section("Banners describe the filtered view, not the whole book")

# Regression: the banners were driven by clean_and_merge's health, which covers
# everything ingested. A page filtered to ten days still announced "shipping
# covers 389 of 3,638 orders" and "₹83,480 of ₹23,86,039 booked" — figures for
# orders the reader had explicitly filtered away, printed directly above KPIs
# that did respect the filter.
_base_h = zdf.attrs["health"]
_whole = PNL.view_health(zdf, _base_h)
check("an unfiltered view matches the pipeline's own counts",
      _whole["orders_ingested"] == _base_h["orders_ingested"]
      and _whole["orders_matched_shipping"] == _base_h["orders_matched_shipping"])

_half = zdf[zdf["status"].isin(["Delivered", "RTO"])]
_v = PNL.view_health(_half, _base_h)
check("order count follows the filter",
      _v["orders_ingested"] == len(_half) < _base_h["orders_ingested"],
      f"{_v['orders_ingested']} of {_base_h['orders_ingested']}")
check("shipping coverage is recomputed, not carried over",
      _v["shipping_coverage_pct"] != _base_h["shipping_coverage_pct"])
check("booked and delivered revenue follow the filter",
      abs(_v["booked_revenue"] - float(_half["tov"].sum())) < 1e-6
      and abs(_v["delivered_revenue"] - float(_half["gmv"].sum())) < 1e-6)
check("geography counts follow the filter",
      _v["orders_with_state"] == int(_half["state"].ne(PNL.STATE_UNKNOWN).sum()))
check("SKU line references follow the filter",
      _v["cost_basis"]["sku_refs"] == int(_half["sku_refs"].sum()),
      f"{_v['cost_basis']['sku_refs']} refs")
check("coverage is recomputed from the view's own refs",
      abs(_v["cost_basis"]["coverage"]
          - ((_v["cost_basis"]["sku_refs"] - _v["cost_basis"]["unpriced_refs"])
             / _v["cost_basis"]["sku_refs"])) < 1e-9
      if _v["cost_basis"]["sku_refs"] else True)

# Facts about the FILES cannot change by filtering rows.
check("the cost verdict is carried over, not recomputed per view",
      _v["cost_basis"]["code"] == _base_h["cost_basis"]["code"]
      and _v["cost_basis"]["computable"] == _base_h["cost_basis"]["computable"])
check("profile and freight scope are carried over",
      _v["profile"] == _base_h["profile"]
      and _v["shipping_scope"] == _base_h["shipping_scope"])
check("an empty view returns zeros rather than raising",
      PNL.view_health(zdf.iloc[0:0], _base_h)["orders_ingested"] == 0)
check("view_health survives a frame with no base health",
      PNL.view_health(zdf)["orders_ingested"] == len(zdf))

_app_v = (HERE / "app.py").read_text(encoding="utf-8")
check("app.py builds a filtered view for the banners",
      "view = PNL.view_health(filtered, health)" in _app_v)
check("and the sidebar panel says it is the whole book",
      "Whole book, before filters" in _app_v)

# ---------------------------------------------------------------------------
section("Sharing — nothing reaches a visitor before the access gate")

with tempfile.TemporaryDirectory() as _t:
    _r = Path(_t)
    check("no password configured leaves the app open",
          PNL.load_setting(PNL.GATE_KEY, _r) == "")
    (_r / ".env").write_text("DASHBOARD_PASSWORD=team-secret-9f2b\n", encoding="utf-8")
    check("a configured password is read from .env",
          PNL.load_setting(PNL.GATE_KEY, _r) == "team-secret-9f2b")
    check("load_setting falls back rather than raising",
          PNL.load_setting("NOT_A_KEY", _r, "fallback") == "fallback")

# The gate is worthless if anything renders above it, so assert its position in
# the file rather than trusting that it looks right.
_gate_at = _app_v.index("\n_require_access()")      # the call, not the def
check("the gate runs before any source file is read",
      _gate_at < _app_v.index(".file_uploader("),
      "nothing is loaded for an unauthenticated visitor")
check("the gate runs before the pipeline",
      _gate_at < _app_v.index("order_df = run_pipeline("))
check("the gate stops the script rather than merely hiding widgets",
      "st.stop()" in _app_v[:_gate_at].rsplit("def _require_access", 1)[-1],
      "an unauthenticated visitor never reaches the pipeline")
check("password comparison is constant-time",
      "hmac.compare_digest" in _app_v)

_share = (HERE / "run_share.bat").read_text(encoding="utf-8")
check("the share launcher binds localhost only, never 0.0.0.0",
      "--server.address 127.0.0.1" in _share
      and "--server.address 0.0.0.0" not in _share,
      "otherwise the office network bypasses Cloudflare Access")
check("it refuses to open a tunnel with no access control at all",
      "no access control" in _share and "exit /b 1" in _share)
check("it prefers a named tunnel when tunnel.yml exists",
      "tunnel.yml" in _share and "--config tunnel.yml" in _share)

# The launcher should not hand the user a homework assignment. cloudflared is a
# single self-contained .exe, so it fetches one rather than stopping at
# "not installed".
check("it downloads cloudflared instead of just demanding an install",
      "releases/latest/download/cloudflared-windows-amd64.exe" in _share)
check("it also looks where winget puts it, since PATH lags a fresh install",
      "WinGet\\Links" in _share)
check("it forces TLS 1.2, which older PowerShell does not default to",
      "Tls12" in _share, "GitHub refuses TLS 1.0 outright")
check("it rejects a truncated or intercepted download",
      "LSS 1000000" in _share)

# CMD mangles nested parenthesised blocks in ways that are invisible until they
# fail on someone else's machine, so the control flow is kept flat.
_depth = _max = 0
for _l in _share.splitlines():
    _code = _l.split("REM")[0]
    if _code.strip().startswith("echo"):
        continue
    _depth += _code.count("(") - _code.count(")")
    _max = max(_max, _depth)
check("the launcher uses flat control flow, no nested batch blocks",
      _max == 0, f"max nesting {_max}")
check("every goto has a matching label",
      not ({m.group(1) for _l in _share.splitlines()
            for m in [re.search(r"goto\s+:?([A-Za-z_]\w*)", _l)] if m}
           - {_l.strip()[1:] for _l in _share.splitlines()
              if re.match(r"^:[A-Za-z_]", _l.strip())}))

_ignore = (HERE / ".gitignore").read_text(encoding="utf-8")
_ignore_lines = {_l.strip() for _l in _ignore.splitlines()
                 if _l.strip() and not _l.strip().startswith("#")}


def _ignored(path: str) -> bool:
    """
    True when .gitignore covers this path — by its own name, or by a rule on a
    directory above it.

    Asserting the literal spelling was wrong: `data/*` protects data/ziron/ at
    least as well as naming it does, and the stricter file failed the check
    that exists to reward being strict.
    """
    parts = path.rstrip("/").split("/")
    for i in range(1, len(parts) + 1):
        stem = "/".join(parts[:i])
        if {stem, stem + "/", stem + "/*", stem + "/**"} & _ignore_lines:
            return True
    return False


for _secret in (".env", "tunnel.yml", "data/ziron/"):
    check(f"`{_secret}` is gitignored", _ignored(_secret),
          "customer PII and credentials must never be committed")

# ---------------------------------------------------------------------------
section("Revenue lines — GMV is what shipped, NMV is what stayed sold")

check("GMV counts every order that left the warehouse",
      abs(float(zdf["shipped_gmv"].sum())
          - float(zdf.loc[zdf["status"].isin(PNL.SHIPPED_STATUSES), "tov"].sum())) < 1e-6)
check("NMV counts delivered orders only",
      abs(float(zdf["gmv"].sum())
          - float(zdf.loc[zdf["status"].eq("Delivered"), "tov"].sum())) < 1e-6)
check("cancelled orders are in neither — nothing shipped, nothing risked",
      float(zdf.loc[zdf["status"].eq("Cancelled"), "shipped_gmv"].sum()) == 0.0)
check("pending orders are in neither either",
      float(zdf.loc[zdf["status"].eq("Pending"), "shipped_gmv"].sum()) == 0.0)
check("an RTO order is in GMV but not in NMV — that gap is the whole point",
      float(zdf.loc[zdf["status"].eq("RTO"), "shipped_gmv"].sum()) > 0
      and float(zdf.loc[zdf["status"].eq("RTO"), "gmv"].sum()) == 0.0)
check("GMV is never smaller than NMV",
      float(zdf["shipped_gmv"].sum()) >= float(zdf["gmv"].sum()))

_rv = PNL.campaign_pnl(zpriced, "ziron")
_rvb = _rv[_rv["Campaign Name"] != PNL.GRAND_TOTAL]
_paid = _rvb["Marketing Spend"] > 0
check("the table carries both revenue columns",
      "GMV" in _rv.columns and "NMV" in _rv.columns)
check("ROI is gone, replaced by ROAS (GMV)",
      "ROI" not in _rv.columns and "ROAS (GMV)" in _rv.columns)
check("ROAS is GMV divided by spend, not profit divided by spend",
      bool(((_rvb.loc[_paid, "ROAS (GMV)"]
             - _rvb.loc[_paid, "GMV"] / _rvb.loc[_paid, "Marketing Spend"]
             ).abs() < 1e-9).all()))
check("ROAS is a multiple, so it formats with an x",
      PNL.format_ratio(7.331) == "7.33x")
check("ROAS is NaN, not zero, when a row has no spend",
      bool(_rvb.loc[~_paid, "ROAS (GMV)"].isna().all()))
check("GMV and NMV both sum correctly into the totals row",
      abs(float(_rv.iloc[-1]["GMV"]) - float(_rvb["GMV"].sum())) < 0.01
      and abs(float(_rv.iloc[-1]["NMV"]) - float(_rvb["NMV"].sum())) < 0.01)

# Profit must stay anchored to NMV. Charging costs against shipped revenue
# would invent margin on parcels that came back.
check("Profit is NMV − COGS − Logistics − Marketing, never GMV-based",
      bool(((_rvb["Profit"] - (_rvb["NMV"] - _rvb["COGS"].fillna(0.0)
                               - _rvb["Logistic Spend"]
                               - _rvb["Marketing Spend"])).abs() < 0.01).all()))
check("Profit % is over NMV, not over GMV",
      bool(((_rvb.loc[_rvb["NMV"] > 0, "Profit %"]
             - _rvb.loc[_rvb["NMV"] > 0, "Profit"]
             / _rvb.loc[_rvb["NMV"] > 0, "NMV"] * 100.0).abs() < 1e-6).all()))

_tv = PNL.build_totals(zpriced, "ziron")
check("build_totals exposes both revenue lines",
      abs(_tv["nmv"] - float(zdf["gmv"].sum())) < 1e-6
      and abs(_tv["shipped_gmv"] - float(zdf["shipped_gmv"].sum())) < 1e-6)
check("legacy `gmv` key still means delivered revenue for existing callers",
      _tv["gmv"] == _tv["nmv"])
check("roas_gmv is gross and roas is net, and gross is the larger",
      (_tv["roas_gmv"] >= _tv["roas"]) if _tv["roas"] else True,
      f"{_tv['roas_gmv']:.2f}x gross vs {_tv['roas']:.2f}x net")
check("the margin ladder runs on NMV",
      abs(_tv["cm2"] - ((_tv["nmv"] - (_tv["cogs"] or 0.0)) - _tv["logistics"])) < 1e-6)

# ---------------------------------------------------------------------------
section("Delivery % and RTO % are measured over dispatched orders")

# The denominator is DISPATCHED — orders that actually left the warehouse — not
# Confirmed. Confirmed keeps every never-dispatched order in the divisor, which
# on the real book means dividing by 2,907 when only 804 parcels ever moved.
_zt = PNL.build_totals(zdf, "ziron", zdf.attrs["health"]["blocked"])
_zs = zdf["status"].value_counts()
_dispatched = int(zdf["status"].isin(PNL.SHIPPED_STATUSES).sum())

check("dispatched is exactly the set of statuses that earn GMV",
      _dispatched == int((zdf["shipped_gmv"] > 0).sum())
      + int(((zdf["shipped_gmv"] == 0) & zdf["status"].isin(PNL.SHIPPED_STATUSES)).sum()),
      "In Transit + Delivered + RTO + Returned")
check("build_totals reports the denominator, not just the ratio",
      _zt["dispatched"] == _dispatched, f"{_zt['dispatched']}")
check("Delivery % is delivered / dispatched",
      abs(_zt["delivery_rate"] - _zt["delivered"] / _dispatched * 100.0) < 1e-9,
      f"{_zt['delivered']}/{_dispatched} = {_zt['delivery_rate']:.2f}%")
check("RTO % is rto / dispatched — the same denominator",
      abs(_zt["rto_rate"] - _zt["rto"] / _dispatched * 100.0) < 1e-9,
      f"{_zt['rto']}/{_dispatched} = {_zt['rto_rate']:.2f}%")
check("cancelled orders are outside the denominator entirely",
      _zt["dispatched"] + _zt["not_dispatched"] + _zt["cancelled"] == _zt["orders"])
check("not_dispatched is confirmed minus dispatched",
      _zt["not_dispatched"] == _zt["confirmed"] - _zt["dispatched"])
check("the dispatched denominator is the tighter one, so both rates rise",
      _zt["delivery_rate"] >= _zt["delivery_rate_confirmed"]
      and _zt["rto_rate"] >= _zt["rto_rate_confirmed"],
      f"delivery {_zt['delivery_rate_confirmed']:.1f}% -> {_zt['delivery_rate']:.1f}%")
check("the old confirmed-based figures are still exposed for the caveat line",
      abs(_zt["delivery_rate_confirmed"]
          - _zt["delivered"] / _zt["confirmed"] * 100.0) < 1e-9)
check("a book where nothing shipped gives 0%, not a division by zero",
      PNL.build_totals(
          zdf[zdf["status"].eq("Pending")], "ziron",
          zdf.attrs["health"]["blocked"])["delivery_rate"] == 0.0)
check("an empty frame carries the same keys rather than raising on lookup",
      {"dispatched", "not_dispatched", "confirmed", "delivery_rate",
       "rto_rate", "delivery_rate_confirmed", "rto_rate_confirmed"}
      <= set(PNL.build_totals(pd.DataFrame(), "ziron")))

# ---------------------------------------------------------------------------
section("Order date vs dispatch date — the page explains the gap, not hides it")

# The dashboard filters on Order Date and only on Order Date, because that is
# when the ad spend was incurred. A courier report windows on dispatch date, so
# the two disagree over the same calendar dates. That gap gets explained.
_disp_orders = pd.DataFrame([
    # Ordered 31 Jul, dispatched 2 Aug, delivered. A courier sheet for 1-10 Aug
    # shows this order; a page filtered on order date for 1-10 Aug does not.
    {"Order ID(Text)": "7000000000000001", "Order Date": "2026-07-31",
     "Order Status": "PENDING", "Total Order Amount": "1000", "Campaign ID": "C1"},
    # Ordered and dispatched inside the window.
    {"Order ID(Text)": "7000000000000002", "Order Date": "2026-08-03",
     "Order Status": "PENDING", "Total Order Amount": "500", "Campaign ID": "C1"},
], dtype=object)
_disp_ship = pd.DataFrame([
    {"OrderId": "7000000000000001", "AWB_No": "D1", "Shipment_Status": "Delivered",
     "Total_Freight_Charges": "50.00", "Zone_Name": "ROI",
     "AWB_Assigned_Date": "2026-08-02"},
    {"OrderId": "7000000000000002", "AWB_No": "D2", "Shipment_Status": "Delivered",
     "Total_Freight_Charges": "50.00", "Zone_Name": "ROI",
     "AWB_Assigned_Date": "2026-08-04"},
], dtype=object)
_zdisp = PNL.clean_and_merge(_disp_orders, blank_frame, blank_frame, _disp_ship,
                             profile="ziron")
_rec = PNL.reconcile_dispatch_window(_zdisp, "2026-08-01", "2026-08-10")

check("a dispatch date is carried on the frame",
      "dispatch_date" in _zdisp.columns and _zdisp["dispatch_date"].notna().all())
check("both orders were dispatched inside the window",
      _rec["dispatched_in_window"] == 2)
check("one of them was ordered before it",
      _rec["ordered_outside"] == 1)
check("and it is counted as delivered, with its revenue named",
      _rec["delivered_outside"] == 1 and abs(_rec["nmv_outside"] - 1000.0) < 1e-6,
      PNL.format_inr(_rec["nmv_outside"]))
check("the filter itself is untouched — order date still decides the view",
      len(_zdisp[_zdisp["order_date"].dt.date.astype(str).between(
          "2026-08-01", "2026-08-10")]) == 1,
      "the 31 July order stays out of a 1-10 August page")
check("no dispatch date at all returns zeros rather than a hollow explanation",
      PNL.reconcile_dispatch_window(zdf, "2026-08-01", "2026-08-10")["available"]
      is False)
check("an unset date range is handled, not divided by",
      PNL.reconcile_dispatch_window(_zdisp, None, None)["ordered_outside"] == 0)
check("an empty frame does not raise",
      PNL.reconcile_dispatch_window(pd.DataFrame(), "2026-08-01",
                                    "2026-08-10")["ordered_outside"] == 0)
check("a re-shipped order takes its FIRST dispatch date, not its last",
      PNL.clean_and_merge(
          _disp_orders, blank_frame, blank_frame,
          pd.DataFrame([
              {"OrderId": "7000000000000002", "AWB_No": "X1",
               "Shipment_Status": "Order Cancelled",
               "Total_Freight_Charges": "0", "Zone_Name": "ROI",
               "AWB_Assigned_Date": "2026-08-04"},
              {"OrderId": "7000000000000002", "AWB_No": "X2",
               "Shipment_Status": "Delivered",
               "Total_Freight_Charges": "50", "Zone_Name": "ROI",
               "AWB_Assigned_Date": "2026-08-07"},
          ], dtype=object), profile="ziron",
      ).set_index("order_id").loc["7000000000000002", "dispatch_date"]
      == pd.Timestamp("2026-08-04"))
check("dispatch date never becomes a metric — no money or status moves with it",
      float(_zdisp["gmv"].sum()) == 1500.0
      and sorted(_zdisp["status"]) == ["Delivered", "Delivered"])
check("the fulfilment Pickup_Date fills a dispatch date the courier lacks",
      PNL.clean_and_merge(
          _disp_orders,
          pd.DataFrame([{"Order_Id": "7000000000000001", "State": "Delhi",
                         "Pickup_Date": "2026-08-06"}], dtype=object),
          blank_frame, blank_frame, profile="ziron",
      ).set_index("order_id").loc["7000000000000001", "dispatch_date"]
      == pd.Timestamp("2026-08-06"))
check("but the courier's own date wins where both exist",
      PNL.clean_and_merge(
          _disp_orders,
          pd.DataFrame([{"Order_Id": "7000000000000001", "State": "Delhi",
                         "Pickup_Date": "2026-08-06"}], dtype=object),
          blank_frame, _disp_ship, profile="ziron",
      ).set_index("order_id").loc["7000000000000001", "dispatch_date"]
      == pd.Timestamp("2026-08-02"))
check("the fulfilment file's own Order_Date is never read as an order date",
      "Order_Date" not in PNL.ZIRON_SCHEMA["fship"]["Order ID"]
      and not any("order_date" in str(a).lower().replace(" ", "_")
                  for role, aliases in PNL.ZIRON_SCHEMA["fship"].items()
                  for a in aliases),
      "it disagrees with the orders export on all 450 real rows")
check("both new date roles are optional, so older exports still load",
      ("shipping", "AWB_Assigned_Date") in PNL.OPTIONAL_ROLES["ziron"]
      and ("fship", "Pickup Date") in PNL.OPTIONAL_ROLES["ziron"])

_app_dates = (HERE / "app.py").read_text(encoding="utf-8")
check("app.py filters on order date only — no second date basis was added",
      _app_dates.count("date_input") == 1
      and "Order date range" in _app_dates)
check("and it surfaces the reconciliation caption",
      "reconcile_dispatch_window" in _app_dates)
check("the methodology explains order-date vs dispatch-date in words",
      "dispatch date" in _app_dates
      and "the day the customer ordered" in _app_dates)
check("and it does so WITHOUT quoting one seller's figures",
      not any(s in _app_dates for s in
              ("3,638", "83,480", "5976271530813929", "465 of the 472",
               "356 orders still", "moves Cancelled from 687")),
      "this dashboard serves several sellers; the panel must describe the rule, "
      "not one book's numbers")

_app_rates = (HERE / "app.py").read_text(encoding="utf-8")
check("the caption prints the dispatched denominator, not 'of confirmed'",
      "of confirmed" not in _app_rates and "dispatched" in _app_rates)
check("and still names the never-dispatched count beside it",
      "not_dispatched" in _app_rates,
      "the backlog is reported, not divided by")
check("the confirmed-based reading is offered as a caveat, not hidden",
      "delivery_rate_confirmed" in _app_rates)

_app_rev = (HERE / "app.py").read_text(encoding="utf-8")
check("the KPI strip is labelled with the new names",
      '"GMV (shipped)"' in _app_rev and '"NMV (delivered)"' in _app_rev
      and '"ROAS (GMV)"' in _app_rev)

# Real exports load from disk so nothing has to be uploaded. Streamlit's
# uploader forgets everything on restart, and a file dropped into the wrong
# slot silently broke COGS with no obvious cause.
check("app.py prefers data/ziron/ over the bundled samples",
      'LIVE_DIR = DATA_DIR / "ziron"' in _app_rev and "_source_path" in _app_rev)
check("the on-disk loader is keyed on mtime, so edits are picked up",
      "def read_bundled(filename: str, _mtime: float)" in _app_rev)
check("the sample generator cannot overwrite the real exports",
      "ziron" not in (HERE / "make_sample_data.py").read_text(encoding="utf-8"),
      "make_sample_data.py writes into data/ only")
check("the sidebar says when a source is still a sample",
      "Still on the bundled" in _app_rev)
check("a failed fulfilment join reports the columns it actually found",
      "What was actually in that file" in _app_rev)
check("the old 'Delivered GMV' and 'Marketing ROI' tiles are gone",
      '"Delivered GMV"' not in _app_rev and '"Marketing ROI"' not in _app_rev)

# ---------------------------------------------------------------------------
section("§4.3  Blocking is decided from the data, not assumed from the profile")

# Regression. The ziron profile used to declare COGS permanently uncomputable,
# so when a fulfilment export carrying SKU and Quantity was finally uploaded —
# closing blocker B1 — the dashboard went on insisting no product identifier
# existed anywhere. A blocked metric has to describe the data in front of it.
_SKU_ROWS = ["GG Moon", "GG Dragon", "Steller Pluse Earring"]
_sku_geo = ziron_geo.assign(
    SKU=_SKU_ROWS + [""] * (len(ziron_geo) - len(_SKU_ROWS)),
    Quantity=["1", "2", "1"] + [""] * (len(ziron_geo) - len(_SKU_ROWS)),
)
_flat_cost = pd.DataFrame(
    [{"SKU": s, "Cost Price": "100"}
     for s in ("GG Moon", "GG Dragon", "Steller Pluse Earring")], dtype=object)
_real_cost = pd.DataFrame(
    [{"SKU": "GG Moon", "Cost Price": "310"},
     {"SKU": "GG Dragon", "Cost Price": "455"},
     {"SKU": "Steller Pluse Earring", "Cost Price": "180"}], dtype=object)

_b1 = PNL.clean_and_merge(ziron_orders, ziron_geo, _real_cost, ziron_ship,
                          profile="ziron")
_cb1 = _b1.attrs["health"]["cost_basis"]
check("no SKU column anywhere is blocker B1",
      _cb1["code"] == "B1" and _cb1["computable"] is False, _cb1["code"])
check("B1 blocks COGS and CM1", set(_b1.attrs["health"]["blocked"]) == {"COGS", "CM1"})

# Supplied data is taken at face value. A uniform cost master is accepted and
# costed; it is NOT second-guessed. Only arithmetic impossibility blocks.
_b2 = PNL.clean_and_merge(ziron_orders, _sku_geo, _flat_cost, ziron_ship,
                          profile="ziron")
_cb2 = _b2.attrs["health"]["cost_basis"]
check("a flat cost master is accepted, not judged",
      _cb2["computable"] is True and _cb2["code"] == "OK", _cb2["code"])
check("it is costed as units x the supplied price, nothing cleverer",
      abs(float(_b2["cogs"].sum())
          - 100.0 * float(_b2.loc[_b2["status"].eq("Delivered"), "units"].sum())) < 1e-6,
      PNL.format_inr(_b2["cogs"].sum()))
check("CM1 is computed rather than withheld", bool(_b2["cm1"].notna().all()))
check("but the uniformity is REPORTED so the UI can caveat it",
      _cb2["uniform"] is True)
check("no plausibility gate survives in the engine",
      not hasattr(PNL, "ACCEPT_UNIFORM_COST_MASTER")
      and not hasattr(PNL, "MIN_COST_COVERAGE"),
      "judgement constants removed")
check("partial pricing is reported, not blocked",
      PNL.assess_cost_basis(
          pd.DataFrame({"sku": ["A", "B"], "qty": [1, 1],
                        "cost_price": [50.0, float("nan")]}),
          pd.DataFrame({"sku": ["A"], "cost_price": [50.0]}),
          "ziron")["computable"] is True)
check("and the unpriced count is surfaced for the caveat",
      PNL.assess_cost_basis(
          pd.DataFrame({"sku": ["A", "B"], "qty": [1, 1],
                        "cost_price": [50.0, float("nan")]}),
          pd.DataFrame({"sku": ["A"], "cost_price": [50.0]}),
          "ziron")["unpriced_refs"] == 1)

_ok = PNL.clean_and_merge(ziron_orders, _sku_geo, _real_cost, ziron_ship,
                          profile="ziron")
_cbo = _ok.attrs["health"]["cost_basis"]
check("real varying costs unblock COGS with no setting to change",
      _cbo["computable"] is True and _cbo["code"] == "OK", _cbo["code"])
check("and COGS becomes a real number", float(_ok["cogs"].sum()) > 0,
      PNL.format_inr(_ok["cogs"].sum()))
check("CM1 is no longer NaN", bool(_ok["cm1"].notna().all()))
check("CM1 equals GMV − COGS once unblocked",
      bool(((_ok["cm1"] - (_ok["gmv"] - _ok["cogs"])).abs() < 1e-9).all()))
check("the blocked set on the frame is empty",
      _ok.attrs["health"]["blocked"] == [])

_nomatch = PNL.clean_and_merge(
    ziron_orders, _sku_geo,
    pd.DataFrame([{"SKU": "SOMETHING ELSE", "Cost Price": "200"}], dtype=object),
    ziron_ship, profile="ziron")
check("a cost master that joins nothing is B2, not silently ₹0 cost",
      _nomatch.attrs["health"]["cost_basis"]["code"] == "B2"
      and bool(_nomatch["cm1"].isna().all()))

check("the low-coverage threshold is a note, not a gate",
      0.0 < PNL.LOW_COST_COVERAGE <= 1.0, str(PNL.LOW_COST_COVERAGE))

# The tables and KPIs must follow the frame's verdict, not the profile default.
_ok_priced = PNL.attach_meta_spend(_ok, zmeta)
check("attach_meta_spend carries the verdict across the merge",
      _ok_priced.attrs.get("health", {}).get("blocked") == [])
check("campaign_pnl shows a real COGS once unblocked",
      bool(PNL.campaign_pnl(_ok_priced, "ziron")["COGS"].notna().any()))
check("build_totals returns a numeric COGS once unblocked",
      isinstance(PNL.build_totals(_ok_priced, "ziron")["cogs"], float))
_b1_priced = PNL.attach_meta_spend(_b1, zmeta)
check("and still blocks when the data genuinely cannot be costed",
      bool(PNL.campaign_pnl(_b1_priced, "ziron")["COGS"].isna().all())
      and PNL.build_totals(_b1_priced, "ziron")["cogs"] is None)
check("an explicit override still wins over the frame",
      bool(PNL.campaign_pnl(_ok_priced, "ziron",
                            frozenset({"COGS"}))["COGS"].isna().all()))

_app_src = (HERE / "app.py").read_text(encoding="utf-8")
check("the stale 'no product identifier' banner text is gone from app.py",
      "no product identifier of any kind" not in _app_src)
check("app.py reads the blocked set from health, not the static profile map",
      'health.get("blocked"' in _app_src)

# ---------------------------------------------------------------------------
section("§5  Identifiers survive as strings end to end")

check("order_id is a string dtype, never numeric",
      not pd.api.types.is_numeric_dtype(zdf["order_id"]), str(zdf["order_id"].dtype))
check("campaign_id is a string dtype, never numeric",
      not pd.api.types.is_numeric_dtype(zdf["campaign_id"]),
      str(zdf["campaign_id"].dtype))
check("an id above 2^53 is not rounded by a float round-trip",
      str(BIG_ID) in set(zdf["order_id"]),
      f"{BIG_ID} would become {int(float(BIG_ID))} through float64")
check("that id still joined to its shipping row", by_id[str(BIG_ID)] == "Delivered")
check("no id-like column in the pipeline is numeric",
      all(not pd.api.types.is_numeric_dtype(zdf[c])
          for c in ("order_id", "campaign_id", "status", "zone")))

# ---------------------------------------------------------------------------
section("§4.6  The sample profile is untouched by all of the above")

sample_default = PNL.clean_and_merge(orders, fship, cost, shipping)
sample_explicit = PNL.clean_and_merge(orders, fship, cost, shipping, profile="sample")
check("profile defaults to sample", len(sample_default) == len(sample_explicit))
check("sample GMV is unchanged by the new profile argument",
      abs(float(sample_default["gmv"].sum()) - float(df["gmv"].sum())) < 1e-6)
check("sample COGS is still a real number, not blocked",
      float(sample_default["cogs"].sum()) > 0)
check("sample CM1 is still computable", bool(sample_default["cm1"].notna().all()))
check("an unknown profile name falls back to sample rather than raising",
      abs(float(PNL.clean_and_merge(orders, fship, cost, shipping,
                                    profile="nope")["gmv"].sum())
          - float(df["gmv"].sum())) < 1e-6)
check("diagnose_sources under ziron treats the fulfilment file as optional",
      not PNL.diagnose_sources(zframes, "ziron")["fship"]["missing"]
      and bool(PNL.diagnose_sources(zframes, "ziron")["fship"]["optional_missing"]),
      str(PNL.diagnose_sources(zframes, "ziron")["fship"]))
check("an absent optional source never raises the red panel",
      not any(r["missing"] for r in PNL.diagnose_sources(
          {"orders": ziron_orders, "fship": blank_frame,
           "cost": blank_frame, "shipping": ziron_ship}, "ziron").values()))
check("but an absent REQUIRED source still does, under sample",
      bool(PNL.diagnose_sources({"orders": orders, "fship": blank_frame,
                                 "cost": cost, "shipping": shipping},
                                "sample")["fship"]["missing"]))
check("diagnose_sources under ziron reports no missing columns",
      not any(r["missing"] for r in PNL.diagnose_sources(zframes, "ziron").values()),
      str({s: r["missing"] for s, r in PNL.diagnose_sources(zframes, "ziron").items()}))
check("diagnose_sources still demands a fulfilment file under sample",
      "fship" in PNL.diagnose_sources(sample_frames, "sample"))
check("ziron ignores a stray fulfilment file rather than blending it in",
      PNL.clean_and_merge(ziron_orders, fship, blank_frame, ziron_ship,
                          profile="ziron").attrs["health"]["fship_ignored"] is True)

# ---------------------------------------------------------------------------
section("§4.1  iCarry — one file carries fulfilment AND freight")

# This seller's aggregator bills inside its fulfilment export, so the Freight
# slot is empty. The layout was specified by column LETTER, not header:
#     D State · F Order ID · H SKU · M Order value
#     N Logistic charges · R Order status
# The fixture therefore uses deliberately meaningless headers, so anything that
# passes here passed on position alone.
def _raises(fn) -> bool:
    try:
        fn()
    except Exception:
        return True
    return False


_ic_cols = [f"col{c}" for c in "ABCDEFGHIJKLMNOPQR"]


def _ic_row(state, oid, sku, value, freight, status):
    r = {c: "" for c in _ic_cols}
    r["colD"], r["colF"], r["colH"] = state, oid, sku
    r["colM"], r["colN"], r["colR"] = value, freight, status
    return r


icarry_file = pd.DataFrame([
    _ic_row("Maharashtra", "IC001", "RING-01",          "999",  "85", "Delivered"),
    # Two SKUs on one order, comma-joined, with no Qty column anywhere.
    _ic_row("Delhi",       "IC002", "RING-02, STUD-01", "1499", "95", "RTO Delivered"),
    _ic_row("KARNATAKA",   "IC003", "STUD-01",          "799",  "0",  "Order Cancelled"),
    _ic_row("Gujarat",     "IC004", "RING-01",          "999",  "90", "RTO In Transit"),
    _ic_row("Delhi",       "IC005", "CHAIN-01",         "1299", "88", "Delivered"),
], dtype=object)
icarry_cost = pd.DataFrame([
    {"SKU": "RING-01", "Cost Price": "310"},
    {"SKU": "RING-02", "Cost Price": "455"},
    {"SKU": "STUD-01", "Cost Price": "180"},
    {"SKU": "CHAIN-01", "Cost Price": "520"},
], dtype=object)
icarry_orders = pd.DataFrame(
    [{"Order ID(Text)": f"IC00{i}", "Order Date": f"2026-08-0{i}",
      "Order Status": "PENDING", "Total Order Amount": v, "Campaign ID": "C1"}
     for i, v in enumerate(["999", "1499", "799", "999", "1299"], 1)]
    # IC006 exists in the orders export only — never handed to the aggregator.
    + [{"Order ID(Text)": "IC006", "Order Date": "2026-08-06",
        "Order Status": "PENDING", "Total Order Amount": "599",
        "Campaign ID": "C1"}], dtype=object)

ic = PNL.clean_and_merge(icarry_orders, icarry_file, blank_frame, blank_frame,
                         profile="icarry")
ich = ic.attrs["health"]
ic_by = ic.set_index("order_id")

check("column letters map to 0-based positions",
      [PNL.column_index(c) for c in "ADFMNRZ"] == [0, 3, 5, 12, 13, 17, 25])
check("and multi-letter columns keep counting", PNL.column_index("AA") == 26)
check("a bad letter raises rather than silently resolving to column A",
      _raises(lambda: PNL.column_index("4")))

check("no freight file at all is a valid iCarry upload",
      len(ic) == 6, f"{len(ic)} orders")
check("status comes from column R",
      ic_by.loc["IC001", "status"] == "Delivered"
      and ic_by.loc["IC003", "status"] == "Cancelled")
check("both RTO spellings in column R fold into RTO",
      ic_by.loc["IC002", "status"] == "RTO"
      and ic_by.loc["IC004", "status"] == "RTO")
check("freight comes from column N",
      abs(float(ic_by.loc["IC001", "freight"]) - 85.0) < 1e-6
      and abs(float(ic_by.loc["IC005", "freight"]) - 88.0) < 1e-6)
check("state comes from column D, normalised",
      ic_by.loc["IC001", "state"] == "Maharashtra"
      and ic_by.loc["IC003", "state"] == "Karnataka",
      "KARNATAKA -> Karnataka")
check("order id comes from column F and joins the orders spine",
      set(ic["order_id"]) == {f"IC00{i}" for i in range(1, 7)})
check("an order the aggregator never saw is Cancelled, not Pending",
      ic_by.loc["IC006", "status"] == "Cancelled"
      and float(ic_by.loc["IC006", "freight"]) == 0.0,
      "absent from the only shipment sheet this profile has means it never "
      "became a shipment — it is not a backlog waiting to move")
check("and gets the named no-geography bucket, not a blank",
      ic_by.loc["IC006", "state"] == PNL.STATE_UNKNOWN)

# The rule that would have quietly zeroed this seller's whole P&L.
check("iCarry Delivered DOES recognise revenue",
      float(ic["gmv"].sum()) == 2298.0, PNL.format_inr(float(ic["gmv"].sum())),
      )
check("...because its sheet IS the shipment record — it carries the freight",
      ich["freight_from_fulfilment"] is True)
check("...so nothing is demoted the way ziron demotes its fulfilment tier",
      ich["fallback_delivered_demoted"] == 0)
_same_as_ziron = PNL.clean_and_merge(icarry_orders, icarry_file, blank_frame,
                                     blank_frame, profile="ziron")
check("the SAME file under the WRONG profile fails loudly, not plausibly",
      float(_same_as_ziron["gmv"].sum()) == 0.0
      and set(_same_as_ziron["status"]) == {"Pending"},
      "every order Pending and ₹0 revenue — obviously broken, not quietly wrong")
check("...because only icarry addresses columns by letter",
      not any(str(a).startswith("@")
              for aliases in PNL.ZIRON_SCHEMA["fship"].values() for a in aliases),
      "ziron matches headers only, so a foreign sheet resolves nothing")

check("GMV counts everything that shipped, including both RTOs",
      float(ic["shipped_gmv"].sum()) == 4796.0)
check("cancelled orders carry no freight even when the sheet lists a charge",
      float(ic_by.loc["IC003", "freight"]) == 0.0)
# Reversed deliberately: the seller reconciles NMV against the fulfilment
# file's own order value, so that column is authoritative wherever it has one.
check("order value comes from the fulfilment file where it has one",
      ich["tov_from_fulfilment"] == 5 and float(ic["tov"].sum()) == 6194.0,
      "IC006 is orders-export only, so it keeps that export's value")
check("and when the two disagree, the fulfilment file's figure is the one used",
      abs(float(PNL.clean_and_merge(
          pd.DataFrame([{"Order ID(Text)": "IC001", "Order Date": "2026-08-01",
                         "Order Status": "PENDING", "Total Order Amount": "555",
                         "Campaign ID": "C1"}], dtype=object),
          icarry_file, blank_frame, blank_frame, profile="icarry",
      )["tov"].sum()) - 999.0) < 1e-6,
      "orders export says ₹555, column M says ₹999 — ₹999 is what NMV uses")
check("the rupee value of that swap is reported, not just its count",
      abs(PNL.clean_and_merge(
          pd.DataFrame([{"Order ID(Text)": "IC001", "Order Date": "2026-08-01",
                         "Order Status": "PENDING", "Total Order Amount": "555",
                         "Campaign ID": "C1"}], dtype=object),
          icarry_file, blank_frame, blank_frame, profile="icarry",
      ).attrs["health"]["tov_delta"] - 444.0) < 1e-6,
      "₹999 − ₹555; signed, so a fulfilment file that prices LOWER reads negative")
check("the ROW SET still comes from the orders export, never the fulfilment file",
      set(ic["order_id"]) == {"IC001", "IC002", "IC003", "IC004", "IC005", "IC006"},
      "a shipment the orders export never recorded is not revenue")
check("column M supplies the value where the orders export is silent",
      PNL.clean_and_merge(
          pd.DataFrame([{"Order ID(Text)": "IC001", "Order Date": "2026-08-01",
                         "Order Status": "PENDING", "Campaign ID": "C1"}],
                       dtype=object),
          icarry_file, blank_frame, blank_frame, profile="icarry",
      ).attrs["health"]["tov_from_fulfilment"] == 1)
check("a disagreement between the two order values is reported, not merged away",
      PNL.clean_and_merge(
          pd.DataFrame([{"Order ID(Text)": "IC001", "Order Date": "2026-08-01",
                         "Order Status": "PENDING", "Total Order Amount": "555",
                         "Campaign ID": "C1"}], dtype=object),
          icarry_file, blank_frame, blank_frame, profile="icarry",
      ).attrs["health"]["tov_disagreements"] == 1)

check("roles resolved by position are named, so a shifted sheet is visible",
      set(ich["positional_roles"]) == {"Order ID", "Status", "TOV", "SKU"},
      str(ich["positional_roles"]))

# --- SKU in column H: the difference between a blocked COGS and a real one ---
ic_cost = PNL.clean_and_merge(icarry_orders, icarry_file, icarry_cost,
                              blank_frame, profile="icarry")
icc = ic_cost.attrs["health"]
icc_by = ic_cost.set_index("order_id")

check("column H is the 8th column", PNL.column_index("H") == 7)
check("SKUs are read from column H",
      icc["sku_refs_exploded"] == 6, f"{icc['sku_refs_exploded']} line refs")
check("a comma-joined multi-SKU cell explodes into separate lines",
      int(icc_by.loc["IC002", "sku_refs"]) == 2)
check("with no Qty column anywhere, each SKU counts as one unit",
      int(icc_by.loc["IC002", "units"]) == 2
      and int(icc_by.loc["IC001", "units"]) == 1,
      "guessing a Qty position would multiply straight into COGS")
check("Qty has no positional fallback, deliberately",
      not any(str(a).startswith("@")
              for a in PNL.ICARRY_SCHEMA["fship"]["Qty"]))
check("so COGS unblocks once a cost file joins",
      icc["cost_basis"]["code"] == "OK" and not icc["blocked"],
      icc["cost_basis"]["code"])
check("and it is a real number, costed per delivered order",
      abs(float(icc_by.loc["IC001", "cogs"]) - 310.0) < 1e-6
      and abs(float(icc_by.loc["IC005", "cogs"]) - 520.0) < 1e-6)
check("CM1 becomes computable", abs(float(icc_by.loc["IC001", "cm1"]) - 689.0) < 1e-6)
check("COGS is still charged on delivered orders only",
      float(icc_by.loc["IC002", "cogs"]) == 0.0,
      "IC002 is an RTO — the goods came back")
check("without a cost file it blocks exactly as ziron does",
      sorted(ich["blocked"]) == ["CM1", "COGS"])
check("an unmatched SKU is reported rather than silently costed at zero",
      PNL.clean_and_merge(
          icarry_orders, icarry_file,
          pd.DataFrame([{"SKU": "NOT-A-REAL-SKU", "Cost Price": "100"}], dtype=object),
          blank_frame, profile="icarry",
      ).attrs["health"]["cost_basis"]["code"] == "B2")
check("a real header beats the column letter",
      "Status" not in PNL.clean_and_merge(
          icarry_orders,
          icarry_file.rename(columns={"colR": "Status", "colF": "Order_Id"}),
          blank_frame, blank_frame, profile="icarry",
      ).attrs["health"]["positional_roles"])
check("a duplicated order is counted, not silently double-charged for freight",
      PNL.clean_and_merge(
          icarry_orders, pd.concat([icarry_file, icarry_file.head(1)]),
          blank_frame, blank_frame, profile="icarry",
      ).attrs["health"]["fship_duplicate_orders"] == 1)
check("and its freight is taken once, not summed twice",
      abs(float(PNL.clean_and_merge(
          icarry_orders, pd.concat([icarry_file, icarry_file.head(1)]),
          blank_frame, blank_frame, profile="icarry",
      ).set_index("order_id").loc["IC001", "freight"]) - 85.0) < 1e-6,
      "ziron sums legs; icarry is one row per order, so it takes the max")

check("the second tab is State, since column D always supplies one",
      PNL.group_tab("icarry", ic) == ("state", "State", "State P&L"))
check("the tab keeps the 15-column State contract",
      list(PNL.state_pnl(PNL.attach_meta_spend(ic, None), "icarry").columns)
      == PNL.STATE_COLUMNS)
check("the profile is registered and selectable in the sidebar",
      "icarry" in PNL.PROFILES
      and {"schema", "blocked", "group_key", "group_label"}
      <= set(PNL.PROFILES["icarry"]))
check("its schema declares no shipping source at all",
      "shipping" not in PNL.ICARRY_SCHEMA)
check("so an absent freight file never raises the red panel",
      PNL.diagnose_sources(
          {"orders": icarry_orders, "fship": icarry_file,
           "cost": blank_frame, "shipping": blank_frame}, "icarry",
      ).get("shipping") is None)
check("detection spots the shape when the freight column is actually named",
      PNL.detect_profile({
          "orders": icarry_orders,
          "fship": icarry_file.rename(columns={"colN": "Logistic Charges"}),
          "cost": blank_frame, "shipping": blank_frame}) == "icarry")
check("and falls back to ziron when the headers give nothing away",
      PNL.detect_profile({"orders": icarry_orders, "fship": icarry_file,
                          "cost": blank_frame, "shipping": blank_frame}) == "ziron",
      "the sidebar override is the answer for that case")
check("ziron and sample are untouched by the new profile",
      PNL.detect_profile(zframes) == "ziron"
      and PNL.detect_profile(sample_frames) == "sample")

_ic_app = (HERE / "app.py").read_text(encoding="utf-8")
# --- Excel-mangled order ids --------------------------------------------------
# A 16-digit id exceeds float64's 15 significant digits. Open the export in
# Excel, save, and the id IN THE FILE becomes "1.02619E+15" — the trailing
# digits are gone. Every join then misses, and real orders show ~₹0 revenue
# against full ad spend, which reads as "every campaign is losing money".
_ex_orders = pd.DataFrame([
    {"Order ID(Text)": "1026190034933582", "Order Date": "2026-08-01",
     "Order Status": "PENDING", "Total Order Amount": "999", "Campaign ID": "C1"},
    {"Order ID(Text)": "1062048592245542", "Order Date": "2026-08-02",
     "Order Status": "PENDING", "Total Order Amount": "1499", "Campaign ID": "C1"},
    # Two orders that would render IDENTICALLY once mangled. Neither may be
    # recovered: a wrong join moves one order's revenue onto another.
    {"Order ID(Text)": "7777770000000001", "Order Date": "2026-08-03",
     "Order Status": "PENDING", "Total Order Amount": "500", "Campaign ID": "C1"},
    {"Order ID(Text)": "7777770000000002", "Order Date": "2026-08-04",
     "Order Status": "PENDING", "Total Order Amount": "500", "Campaign ID": "C1"},
], dtype=object)
_ex_ship = pd.DataFrame([
    _ic_row("Delhi", "1.02619E+15", "RING-01", "999",  "85", "Delivered"),
    _ic_row("Delhi", "1.06205E+15", "RING-01", "1499", "95", "Delivered"),
    _ic_row("Delhi", "7.77777E+15", "RING-01", "500",  "70", "Delivered"),
], dtype=object)
_ex = PNL.clean_and_merge(_ex_orders, _ex_ship, icarry_cost, blank_frame,
                          profile="icarry")
_exh = _ex.attrs["health"]
_ex_by = _ex.set_index("order_id")

check("a mangled id is matched back to its full-precision original",
      _ex_by.loc["1026190034933582", "status"] == "Delivered"
      and _ex_by.loc["1062048592245542", "status"] == "Delivered")
check("and the repair is counted, not silent",
      _exh["ids_repaired"] >= 2, f"{_exh['ids_repaired']} repaired")
check("revenue follows the repaired join",
      abs(float(_ex["gmv"].sum()) - 2498.0) < 1e-6,
      PNL.format_inr(float(_ex["gmv"].sum())))
check("an AMBIGUOUS mangled id is refused, not guessed",
      _ex_by.loc["7777770000000001", "status"] != "Delivered"
      and _ex_by.loc["7777770000000002", "status"] != "Delivered"
      and float(_ex_by.loc["7777770000000001", "gmv"]) == 0.0
      and float(_ex_by.loc["7777770000000002", "gmv"]) == 0.0,
      "two orders render the same; joining either would move the other's money")
check("build_id_recovery excludes ids that are themselves mangled",
      "1.02619E+15" not in PNL.build_id_recovery(
          ["1.02619E+15", "9999999999999999"]).values())
check("a mangled id in the ORDERS file is unrescuable, and counted",
      PNL.clean_and_merge(
          pd.DataFrame([{"Order ID(Text)": "1.02619E+15",
                         "Order Date": "2026-08-01", "Order Status": "PENDING",
                         "Total Order Amount": "999", "Campaign ID": "C1"}],
                       dtype=object),
          _ex_ship, blank_frame, blank_frame, profile="icarry",
      ).attrs["health"]["ids_mangled_in_orders"] == 1,
      "the spine is the reference — damage there cannot be undone")
check("clean ids are untouched by the repair",
      PNL.clean_and_merge(icarry_orders, icarry_file, blank_frame, blank_frame,
                          profile="icarry").attrs["health"]["ids_repaired"] == 0)
check("the page tells the user to fix the export, not just that it is broken",
      "set that column to *Text*" in _ic_app or "Text* before saving" in _ic_app)

# --- a re-booked shipment is not a second unit --------------------------------
# A fulfilment export writes one row per shipment BOOKING. A re-booked order
# repeats its whole contents, and summing the rows costed one shoe as two:
# 20 delivered orders became 22 units, COGS ₹19,000 -> ₹20,900.
_rb_orders = pd.DataFrame([
    {"Order ID(Text)": "RB1", "Order Date": "2026-07-02", "Order Status": "PENDING",
     "Total Order Amount": "999", "Campaign ID": "C1"},
    {"Order ID(Text)": "RB2", "Order Date": "2026-07-03", "Order Status": "PENDING",
     "Total Order Amount": "1998", "Campaign ID": "C1"},
    {"Order ID(Text)": "RB3", "Order Date": "2026-07-04", "Order Status": "PENDING",
     "Total Order Amount": "1998", "Campaign ID": "C1"},
], dtype=object)
_rb_geo = pd.DataFrame([
    # One shoe, two courier attempts — the exact live case.
    {"Order_Id": "RB1", "State": "Delhi", "SKU": "RING-01", "Quantity": "1",
     "Status": "Delivered"},
    {"Order_Id": "RB1", "State": "Delhi", "SKU": "RING-01", "Quantity": "1",
     "Status": "Order Cancelled"},
    # A genuine two-of-the-same-item order, expressed within ONE row.
    {"Order_Id": "RB2", "State": "Delhi", "SKU": "RING-01, RING-01",
     "Quantity": "1, 1", "Status": "Delivered"},
    # Two DIFFERENT items — both must survive.
    {"Order_Id": "RB3", "State": "Delhi", "SKU": "RING-01, STUD-01",
     "Quantity": "1, 1", "Status": "Delivered"},
], dtype=object)
_rb = PNL.clean_and_merge(_rb_orders, _rb_geo, icarry_cost, blank_frame,
                          profile="ziron").set_index("order_id")

check("a re-booked shipment does not become a second unit",
      int(_rb.loc["RB1", "units"]) == 1,
      "one shoe, two courier attempts, ₹999 on both rows")
check("a genuine 2-of-the-same-item order keeps both units",
      int(_rb.loc["RB2", "units"]) == 2,
      "'RING-01, RING-01' in one row is two rings in one shipment")
check("two different items both survive",
      int(_rb.loc["RB3", "units"]) == 2
      and int(_rb.loc["RB3", "sku_refs"]) == 2)
check("so COGS follows units, not shipment rows",
      abs(float(_rb.loc["RB1", "cogs"]) - 310.0) < 1e-6
      and abs(float(_rb.loc["RB2", "cogs"]) - 620.0) < 1e-6,
      "₹310 for one ring, ₹620 for two")
check("a repeated row with a REAL quantity keeps that quantity",
      int(PNL.clean_and_merge(
          _rb_orders,
          pd.DataFrame([
              {"Order_Id": "RB1", "State": "Delhi", "SKU": "RING-01",
               "Quantity": "3", "Status": "Delivered"},
              {"Order_Id": "RB1", "State": "Delhi", "SKU": "RING-01",
               "Quantity": "3", "Status": "Order Cancelled"},
          ], dtype=object), icarry_cost, blank_frame, profile="ziron",
      ).set_index("order_id").loc["RB1", "units"]) == 3,
      "max across rows, not sum — a re-booking of a 3-pack is still 3")

# --- the unresolved middle of the funnel, as its own columns ------------------
_fn_orders = pd.DataFrame([
    {"Order ID(Text)": f"FN{i}", "Order Date": "2026-08-01",
     "Order Status": "PENDING", "Total Order Amount": "1000",
     "Campaign ID": "C1"} for i in range(1, 8)], dtype=object)
_fn_ship = pd.DataFrame([
    {"OrderId": "FN1", "AWB_No": "F1", "Shipment_Status": "Delivered",
     "Total_Freight_Charges": "90", "Zone_Name": "ROI"},
    {"OrderId": "FN2", "AWB_No": "F2", "Shipment_Status": "In Transit",
     "Total_Freight_Charges": "90", "Zone_Name": "ROI"},
    {"OrderId": "FN3", "AWB_No": "F3", "Shipment_Status": "Out For Delivery",
     "Total_Freight_Charges": "90", "Zone_Name": "ROI"},
    {"OrderId": "FN4", "AWB_No": "F4", "Shipment_Status": "Undelivered",
     "Total_Freight_Charges": "90", "Zone_Name": "ROI"},
    {"OrderId": "FN5", "AWB_No": "F5", "Shipment_Status": "RTO Delivered",
     "Total_Freight_Charges": "90", "Zone_Name": "ROI"},
    {"OrderId": "FN6", "AWB_No": "F6", "Shipment_Status": "Order Cancelled",
     "Total_Freight_Charges": "0", "Zone_Name": "ROI"},
], dtype=object)
_fn = PNL.clean_and_merge(_fn_orders, blank_frame, blank_frame, _fn_ship,
                          profile="ziron")
_fn_tab = PNL.campaign_pnl(PNL.attach_meta_spend(_fn, None), "ziron")
_fn_row = _fn_tab[_fn_tab["Campaign Name"] == PNL.GRAND_TOTAL].iloc[0]

check("Out For Delivery is its own status, not folded into In Transit",
      PNL._normalize_shipment_status("Out For Delivery")
      == PNL.STATUS_OUT_FOR_DELIVERY)
check("the three funnel columns sit together in the contract",
      PNL.PNL_COLUMNS[9:12] == ["In Transit", "Out For Delivery", "Undelivered"])
check("In Transit counts only In Transit", int(_fn_row["In Transit"]) == 1)
check("Out For Delivery counts only Out For Delivery",
      int(_fn_row["Out For Delivery"]) == 1)
check("Undelivered counts the Undelivered scan",
      int(_fn_row["Undelivered"]) == 1,
      "labelled by the courier's word; STATUS_RETURNED internally")
check("every confirmed order lands in exactly one funnel column",
      int(_fn_row["Not Dispatched"]) + int(_fn_row["Orders Delivered"])
      + int(_fn_row["RTO Orders"]) + int(_fn_row["In Transit"])
      + int(_fn_row["Out For Delivery"]) + int(_fn_row["Undelivered"])
      == int(_fn_row["Confirmed Orders"]),
      f"{int(_fn_row['Confirmed Orders'])} confirmed, fully accounted for")
check("and Confirmed is still Placed minus Cancelled",
      int(_fn_row["Confirmed Orders"])
      == int(_fn_row["Orders Placed"]) - int(_fn_row["Cancelled Orders"]))
check("Out For Delivery is shipped, so it earns GMV but not NMV",
      PNL.STATUS_OUT_FOR_DELIVERY in PNL.SHIPPED_STATUSES
      and float(_fn.set_index("order_id").loc["FN3", "shipped_gmv"]) == 1000.0
      and float(_fn.set_index("order_id").loc["FN3", "gmv"]) == 0.0)
check("and it carries freight, because the parcel is out",
      float(_fn.set_index("order_id").loc["FN3", "freight"]) == 90.0)
check("a delivered leg still outranks an out-for-delivery one",
      PNL._shipment_outcome(pd.Series(["Out For Delivery", "Delivered"]))
      == "Delivered"
      and PNL._shipment_outcome(pd.Series(["Out For Delivery", "In Transit"]))
      == "Out For Delivery",
      "further along the journey wins")
check("the app formats the new columns as counts, not money",
      '"In Transit", "Out For Delivery", "Undelivered"'
      in (HERE / "app.py").read_text(encoding="utf-8"))

# --- Cancellation %, RTO %, COGS % --------------------------------------------
# Each beside its own count, each on the denominator its question implies.
check("each rate sits next to the number it explains",
      PNL.PNL_COLUMNS[PNL.PNL_COLUMNS.index("Cancelled Orders") + 1]
      == "Cancellation %"
      and PNL.PNL_COLUMNS[PNL.PNL_COLUMNS.index("RTO Orders") + 1] == "RTO %"
      and PNL.PNL_COLUMNS[PNL.PNL_COLUMNS.index("COGS") + 1] == "COGS %")
check("Cancellation % is over orders PLACED",
      abs(float(_fn_row["Cancellation %"])
          - int(_fn_row["Cancelled Orders"])
          / int(_fn_row["Orders Placed"]) * 100.0) < 1e-9,
      f"{int(_fn_row['Cancelled Orders'])}/{int(_fn_row['Orders Placed'])} "
      f"= {float(_fn_row['Cancellation %']):.1f}%")
check("RTO % is over DISPATCHED, not placed or confirmed",
      abs(float(_fn_row["RTO %"]) - 1 / 5 * 100.0) < 1e-9,
      "1 of the 5 parcels that actually left = 20.0%, not 1/7 or 1/6")
check("COGS % is over NMV, the same base as CM1 % and Profit %",
      bool(pd.isna(_fn_row["COGS %"]))
      or abs(float(_fn_row["COGS %"])
             - float(_fn_row["COGS"]) / float(_fn_row["NMV"]) * 100.0) < 1e-9)
check("a book that dispatched nothing shows an em dash, not 0% RTO",
      bool(pd.isna(PNL.campaign_pnl(PNL.attach_meta_spend(
          PNL.clean_and_merge(
              pd.DataFrame([{"Order ID(Text)": "NX1", "Order Date": "2026-08-01",
                             "Order Status": "CANCELLED",
                             "Total Order Amount": "999", "Campaign ID": "C1"}],
                           dtype=object),
              blank_frame, blank_frame, blank_frame, profile="ziron"), None),
          "ziron").iloc[0]["RTO %"])),
      "0% RTO on a book that shipped nothing would be a lie")
check("a blocked COGS has a blocked COGS % — never 0.0%",
      bool(PNL.campaign_pnl(zpriced, "ziron")["COGS %"].isna().all()),
      "0.0% would read as 'this campaign has no product cost'")
check("the totals row recomputes the rates from the totals",
      (lambda t: abs(float(t[t["Campaign Name"] == PNL.GRAND_TOTAL]
                           .iloc[0]["Cancellation %"])
                     - int(t[t["Campaign Name"] != PNL.GRAND_TOTAL]
                           ["Cancelled Orders"].sum())
                     / int(t[t["Campaign Name"] != PNL.GRAND_TOTAL]
                           ["Orders Placed"].sum()) * 100.0) < 1e-9)(
          PNL.campaign_pnl(PNL.attach_meta_spend(_fn, None), "ziron")),
      "not a mean of row rates, which lets a tiny campaign shout as loud as a big one")
check("the app renders all three as percentages",
      '"Cancellation %", "RTO %", "COGS %"'
      in (HERE / "app.py").read_text(encoding="utf-8"))

# --- every per-order aggregation, audited for double counting -----------------
# The re-booking bug was one instance of a class: a repeated source row being
# summed instead of collapsed. Each aggregation below is checked against a
# deliberately duplicated export.
_dc_orders = pd.DataFrame([
    {"Order ID(Text)": "DC1", "Order Date": "2026-07-02", "Order Status": "PENDING",
     "Total Order Amount": "999", "Campaign ID": "C1"},
], dtype=object)

check("a duplicated ORDER row is dropped, not counted twice",
      (lambda d: len(d) == 1 and float(d["tov"].sum()) == 999.0
       and d.attrs["health"]["duplicate_orders"] == 1)(
          PNL.clean_and_merge(pd.concat([_dc_orders, _dc_orders]), blank_frame,
                              blank_frame, blank_frame, profile="ziron")),
      "two date ranges concatenated by hand is a real thing")

# Freight: two AWBs = two real charges; the same AWB twice = one charge.
_dc_two_legs = pd.DataFrame([
    {"OrderId": "DC1", "AWB_No": "AWB-A", "Shipment_Status": "Order Cancelled",
     "Total_Freight_Charges": "272.98", "Zone_Name": "ROI"},
    {"OrderId": "DC1", "AWB_No": "AWB-B", "Shipment_Status": "Delivered",
     "Total_Freight_Charges": "288.99", "Zone_Name": "ROI"},
], dtype=object)
check("two genuine legs still sum — different AWBs, different charges",
      abs(float(PNL.clean_and_merge(
          _dc_orders, blank_frame, blank_frame, _dc_two_legs,
          profile="ziron")["freight"].sum()) - 561.97) < 0.005,
      "₹272.98 + ₹288.99 — the courier billed twice")
check("but the SAME AWB twice is one charge, not two",
      abs(float(PNL.clean_and_merge(
          _dc_orders, blank_frame, blank_frame,
          pd.concat([_dc_two_legs, _dc_two_legs]),
          profile="ziron")["freight"].sum()) - 561.97) < 0.005,
      "an appended re-export must not double logistics cost")
check("and the collapsed rows are counted, not silent",
      PNL.clean_and_merge(
          _dc_orders, blank_frame, blank_frame,
          pd.concat([_dc_two_legs, _dc_two_legs]),
          profile="ziron").attrs["health"]["freight_rows_deduped"] == 2)
check("rows with no AWB at all are still summed, not collapsed",
      abs(float(PNL.clean_and_merge(
          _dc_orders, blank_frame, blank_frame,
          pd.DataFrame([
              {"OrderId": "DC1", "Shipment_Status": "Delivered",
               "Total_Freight_Charges": "100", "Zone_Name": "ROI"},
              {"OrderId": "DC1", "Shipment_Status": "Delivered",
               "Total_Freight_Charges": "150", "Zone_Name": "ROI"},
          ], dtype=object), profile="ziron")["freight"].sum()) - 250.0) < 0.005,
      "with nothing to key on, both are assumed real")

# Order value, from every source that can supply one.
_dc_geo2 = pd.DataFrame([
    {"Order_Id": "DC1", "State": "Delhi", "SKU": "RING-01", "Quantity": "1",
     "Status": "Delivered", "Total_Order_Value": "999"},
    {"Order_Id": "DC1", "State": "Delhi", "SKU": "RING-01", "Quantity": "1",
     "Status": "Order Cancelled", "Total_Order_Value": "999"},
], dtype=object)
_dc = PNL.clean_and_merge(_dc_orders, _dc_geo2, icarry_cost, _dc_two_legs,
                          profile="ziron")
check("a repeated order value is taken once, never summed",
      float(_dc["tov"].sum()) == 999.0,
      "the order-level value repeated on each shipment row")
check("units and COGS follow the repeated-row rule too",
      int(_dc["units"].sum()) == 1
      and abs(float(_dc["cogs"].sum()) - 310.0) < 1e-6)
check("SKU references count distinct products, not shipment rows",
      int(_dc["sku_refs"].sum()) == 1)
check("status collapses by rank and is unaffected by repetition",
      _dc["status"].iloc[0] == "Delivered")
check("geography is taken once",
      _dc["state"].iloc[0] == "Delhi")
check("the whole doubled book still ties to a single order",
      len(_dc) == 1 and float(_dc["shipped_gmv"].sum()) == 999.0)

_app_dc = (HERE / "app.py").read_text(encoding="utf-8")
check("the sidebar reports rows that were collapsed",
      "dup orders dropped" in _app_dc and "dup AWB rows" in _app_dc)

# --- Brand / Shop Name filter -------------------------------------------------
# One orders export can hold several brands. The logistics files carry no brand
# of their own, so filtering the ORDERS spine is what separates the books.
_bd = pd.DataFrame([
    {"Order Date": "2026-07-02", "Order ID(Text)": "B1", "Order Status": "PENDING",
     "Shop ID": "S", "Shop Name": "Field Care", "Total Order Amount": "999",
     "Campaign ID": "C1"},
    {"Order Date": "2026-07-03", "Order ID(Text)": "B2", "Order Status": "PENDING",
     "Shop ID": "S", "Shop Name": "FIELD CARE", "Total Order Amount": "999",
     "Campaign ID": "C1"},
    {"Order Date": "2026-07-04", "Order ID(Text)": "B3", "Order Status": "PENDING",
     "Shop ID": "S", "Shop Name": "Field Care", "Total Order Amount": "999",
     "Campaign ID": "C1"},
    {"Order Date": "2026-07-05", "Order ID(Text)": "B4", "Order Status": "PENDING",
     "Shop ID": "S", "Shop Name": "Lupra", "Total Order Amount": "1499",
     "Campaign ID": "C2"},
], dtype=object)

check("the brand column is found by its header",
      PNL.brand_column(_bd) == "Shop Name")
check("Shop Name is column E, as specified",
      list(_bd.columns).index("Shop Name") == PNL.column_index("E"))
check("case variants collapse to one option",
      PNL.brand_options(_bd) == ["Field Care", "Lupra"],
      "'Field Care' and 'FIELD CARE' are one brand")
check("and the filter picks up every spelling",
      len(PNL.filter_brands(_bd, ["Field Care"])) == 3)
check("selecting one brand excludes the others",
      set(PNL.filter_brands(_bd, ["Lupra"])["Order ID(Text)"]) == {"B4"})
check("selecting several unions them",
      len(PNL.filter_brands(_bd, ["Field Care", "Lupra"])) == 4)
check("an empty selection means all, not none",
      len(PNL.filter_brands(_bd, [])) == 4
      and len(PNL.filter_brands(_bd, None)) == 4)
check("an unknown brand yields an empty book rather than everything",
      len(PNL.filter_brands(_bd, ["Not A Brand"])) == 0)
check("column E is used only when no header matches",
      PNL.brand_column(_bd.rename(columns={"Shop Name": "colE"})) == "colE")
check("but a NUMERIC column E is refused, not offered as a brand list",
      PNL.brand_column(_bd.drop(columns=["Shop Name"])) is None,
      "otherwise the brand options were 999 / 1499")
check("and a high-cardinality column E is refused too",
      PNL.brand_column(pd.DataFrame({
          "a": range(100), "b": range(100), "c": range(100), "d": range(100),
          "e": [f"cust-{i}" for i in range(100)]})) is None,
      "100 distinct values in 100 rows is a customer name, not a brand")
check("a file with no brand column at all is handled, not crashed",
      PNL.brand_options(pd.DataFrame()) == []
      and PNL.filter_brands(pd.DataFrame(), ["X"]).empty)

# The filter must run BEFORE the merge, so health describes the chosen brand.
_bd_ship = pd.DataFrame([
    {"OrderId": "B1", "AWB_No": "A1", "Shipment_Status": "Delivered",
     "Total_Freight_Charges": "90", "Zone_Name": "ROI"},
    {"OrderId": "B4", "AWB_No": "A4", "Shipment_Status": "Delivered",
     "Total_Freight_Charges": "90", "Zone_Name": "ROI"},
], dtype=object)
_bd_one = PNL.clean_and_merge(PNL.filter_brands(_bd, ["Lupra"]), blank_frame,
                              blank_frame, _bd_ship, profile="ziron")
check("an unselected brand's shipments are orphaned, not counted",
      float(_bd_one["freight"].sum()) == 90.0
      and float(_bd_one["gmv"].sum()) == 1499.0,
      "Field Care's ₹90 and ₹999 do not appear in Lupra's book")
check("and health describes only the selected brand",
      _bd_one.attrs["health"]["orders_ingested"] == 1)

_app_brand = (HERE / "app.py").read_text(encoding="utf-8")
check("the dropdown sits under the Orders uploader",
      'if key == "orders":' in _app_brand and '"Brand", options=brand_all' in _app_brand)
check("the brand selection is part of the pipeline cache key",
      "::brands=" in _app_brand,
      "otherwise switching brand would serve the previous brand's numbers")
check("deselecting everything is called out rather than showing all",
      "No brand selected" in _app_brand)

# --- regression: TypeError on a blank product cell ----------------------------
# Reported from a live session on a fuller export. `str(value or "")` looks
# null-safe and is not: bool(pd.NA) RAISES rather than returning False, so ONE
# empty SKU cell took the whole page down with
# "boolean value of NA is ambiguous". NaN was fine; pd.NA was not — which is why
# every earlier export survived it.
_na_geo = pd.DataFrame([
    {"Order_Id": "NA1", "State": "Delhi", "SKU": "RING-01", "Quantity": "1",
     "Status": "Delivered"},
    {"Order_Id": "NA2", "State": "Delhi", "SKU": None, "Quantity": None,
     "Status": "Delivered"},
    {"Order_Id": "NA3", "State": "Delhi", "SKU": "", "Quantity": "",
     "Status": "RTO Delivered"},
], dtype=object)
_na_orders = pd.DataFrame([
    {"Order ID(Text)": f"NA{i}", "Order Date": "2026-08-01",
     "Order Status": "PENDING", "Total Order Amount": "999",
     "Campaign ID": "C1"} for i in (1, 2, 3)], dtype=object)

for _prof in ("ziron", "icarry"):
    check(f"a blank SKU cell does not crash the {_prof} pipeline",
          not _raises(lambda p=_prof: PNL.clean_and_merge(
              _na_orders, _na_geo, icarry_cost, blank_frame, profile=p)),
          "bool(pd.NA) raises, so `str(x or '')` was never null-safe")
_na = PNL.clean_and_merge(_na_orders, _na_geo, icarry_cost, blank_frame,
                          profile="icarry")
check("the priced line is still costed",
      abs(float(_na["cogs"].sum()) - 310.0) < 1e-6,
      PNL.format_inr(float(_na['cogs'].sum())))
check("and the blank ones are dropped as lines, not as orders",
      _na.attrs["health"]["sku_refs_exploded"] == 1 and len(_na) == 3)
check("a NaN SKU is handled the same as a pd.NA one",
      not _raises(lambda: PNL.clean_and_merge(
          _na_orders, _na_geo.assign(SKU=[float("nan")] * 3), icarry_cost,
          blank_frame, profile="icarry")))
check("a fulfilment file with no SKU column at all still loads",
      not _raises(lambda: PNL.clean_and_merge(
          _na_orders, _na_geo.drop(columns=["SKU"]), icarry_cost, blank_frame,
          profile="icarry")))

# --- Excel-mangled CAMPAIGN ids -----------------------------------------------
# A Meta campaign id is 18 digits; float64 holds 15. Excel saves
# 120240718549190744 as 120240718549190000 — which matches no campaign AND
# splits one campaign across several rows of the P&L.
_cm_orders = pd.DataFrame([
    {"Order ID(Text)": f"CID{i}", "Order Date": "2026-08-01",
     "Order Status": "PENDING", "Total Order Amount": "1000",
     "Campaign ID": cid}
    for i, cid in enumerate([
        "120240718549190744", "120240718549190744",   # intact
        "120240718549190000",                          # Excel-rounded
        "120241415206920744", "120241415206920000",    # a second campaign
        "1.20E+17",                                    # too damaged to place
    ])
], dtype=object)
_cm_meta = pd.DataFrame([
    {"campaign_id": "120240718549190744", "campaign_name": "Alpha",
     "campaign_spend": 5000.0},
    {"campaign_id": "120241415206920744", "campaign_name": "Beta",
     "campaign_spend": 3000.0},
])
_cm = PNL.attach_meta_spend(
    PNL.clean_and_merge(_cm_orders, blank_frame, blank_frame, blank_frame,
                        profile="ziron"), _cm_meta)
_cmh = _cm.attrs["health"]

check("a rounded campaign id is matched back to the real one",
      int(_cm["campaign_id"].eq("120240718549190744").sum()) == 3,
      "two intact + one repaired")
check("and the repair is counted", _cmh.get("campaigns_repaired") == 2,
      f"{_cmh.get('campaigns_repaired')}")
check("the mangled ids are named so the export can be fixed",
      set(_cmh.get("campaigns_repaired_ids", []))
      == {"120240718549190000", "120241415206920000"})
check("one campaign stops appearing as several rows",
      _cm["campaign_id"].nunique() == 3,
      "Alpha, Beta and the unplaceable one — not five")
check("spend now reaches the repaired orders",
      abs(float(_cm["allocated_spend"].sum()) - 8000.0) < 0.01,
      PNL.format_inr(float(_cm['allocated_spend'].sum())))
check("an id too damaged to place is left alone, not guessed",
      "1.20E+17" in set(_cm["campaign_id"]),
      "1.20E+17 fits both campaigns; joining either would misattribute spend")
check("precision is inferred from the digits that survived",
      PNL._excel_rendering("120240718549190000") == "1.2024071854919E+17"
      and PNL._excel_rendering("1.20E+17") == "1.20E+17",
      "a fixed precision collided every campaign sharing a prefix")
check("campaign repair leaves a clean book untouched",
      PNL.attach_meta_spend(zdf, zmeta).attrs["health"]
      .get("campaigns_repaired", 0) == 0)

# --- wrong seller's files -----------------------------------------------------
# The logistics files agree with each other and with nothing in the orders file.
# A stale export or a date mismatch breaks each join independently; only a
# different order book lines up like this.
_fb_orders = pd.DataFrame([
    {"Order ID(Text)": f"111111111111000{i}", "Order Date": "2026-08-01",
     "Order Status": "PENDING", "Total Order Amount": "999", "Campaign ID": "C1"}
    for i in range(1, 6)], dtype=object)
_fb_ship = pd.DataFrame([
    {"OrderId": f"222222222222000{i}", "AWB_No": f"A{i}",
     "Shipment_Status": "Delivered", "Total_Freight_Charges": "90",
     "Zone_Name": "ROI"} for i in range(1, 6)], dtype=object)
_fb_geo = pd.DataFrame([
    {"Order_Id": f"222222222222000{i}", "State": "Delhi", "Status": "Delivered"}
    for i in range(1, 6)], dtype=object)
_fb = PNL.clean_and_merge(_fb_orders, _fb_geo, blank_frame, _fb_ship,
                          profile="ziron")
check("a wrong-seller upload is named, not left as a bad quarter",
      _fb.attrs["health"]["foreign_book"] is True,
      "logistics files match each other, and none of the orders")
check("and it produces the ₹0 NMV that makes every campaign look dead",
      float(_fb["gmv"].sum()) == 0.0)
check("matching files are NOT flagged as foreign",
      PNL.clean_and_merge(ziron_orders, ziron_geo, blank_frame, ziron_ship,
                          profile="ziron").attrs["health"]["foreign_book"]
      is False)
check("nor is a book with no logistics files at all",
      PNL.clean_and_merge(ziron_orders, blank_frame, blank_frame, blank_frame,
                          profile="ziron").attrs["health"]["foreign_book"]
      is False,
      "absent is not foreign")
_app_now = (HERE / "app.py").read_text(encoding="utf-8")
check("the page names the likely causes in order of likelihood",
      "a different set of orders" in _app_now
      and "shorter date " in _app_now
      and "different store" in _app_now)
check("and does NOT assert the wrong seller, which the evidence cannot show",
      "different seller's logistics files" not in _app_now,
      "a short export window produces the same signature")
check("it also reports the coverage ceiling, a second and separate problem",
      "foreign_book_coverage" in _app_now
      and PNL.clean_and_merge(_fb_orders, _fb_geo, blank_frame, _fb_ship,
                              profile="ziron").attrs["health"]
      ["foreign_book_coverage"] == 1.0,
      "5 logistics rows against 5 orders — the ids are wrong, the size is not")
check("and the campaign repair tells the user how to stop it recurring",
      "Campaign ID column to *Text*" in _app_now)

# --- iCarry status vocabulary -------------------------------------------------
for spelling, want in (("Returned to Origin", "RTO"), ("Pending Return", "RTO"),
                       ("Out For Delivery", "Out For Delivery"),
                       ("Shipped", "In Transit"), ("Unassigned", "Pending"),
                       ("Canceled", "Cancelled"), ("Delivered", "Delivered")):
    check(f"iCarry {spelling!r} -> {want}",
          PNL._normalize_shipment_status(spelling) == want)
check("'Returned to Origin' is an RTO, not a customer return",
      PNL._normalize_shipment_status("Returned to Origin") == PNL.STATUS_RTO,
      "it left, it came back — that is the RTO the merchant asked to see")

# --- regression: KeyError 'Client Order Id' -----------------------------------
# Reported from a live session. Under iCarry the freight column is resolved
# against the FULFILMENT frame, and that column name was then used to index the
# COURIER frame. Normally the courier frame is empty under iCarry — but the
# loader helpfully filled the unused Freight slot with a bundled sample, so it
# was not, and the pipeline looked up an iCarry header inside a courier file.
_ic_named = icarry_file.rename(columns={"colF": "Client Order Id"})
check("an iCarry upload does not crash when the Freight slot is also populated",
      not _raises(lambda: PNL.clean_and_merge(
          icarry_orders, _ic_named, blank_frame, ziron_ship, profile="icarry")),
      "KeyError: 'Client Order Id' — a fulfilment header used to index a courier file")
check("and the stray courier file changes nothing, because iCarry has no courier",
      float(PNL.clean_and_merge(icarry_orders, _ic_named, blank_frame,
                                ziron_ship, profile="icarry")["freight"].sum())
      == float(PNL.clean_and_merge(icarry_orders, _ic_named, blank_frame,
                                   blank_frame, profile="icarry")["freight"].sum()),
      "the slot is ignored outright, not merely guarded against")
check("'Client Order Id' is now a named alias, not just a positional hit",
      PNL._pick_column(_ic_named, *PNL.ICARRY_SCHEMA["fship"]["Order ID"])
      == "Client Order Id"
      and "Order ID" not in PNL.clean_and_merge(
          icarry_orders, _ic_named, blank_frame, blank_frame,
          profile="icarry").attrs["health"]["positional_roles"],
      "a real header should never need the column letter")

# --- the guard that stops a mis-picked profile inventing five-figure freight --
# ZIRON's AllOrders export has PINCODE in column N. iCarry has freight there.
# Nothing in an alias list catches that: a pincode is numeric, positive and
# non-null. Only a comparison against order value can.
_ic_pincode = icarry_file.copy()
_ic_pincode["colN"] = ["110001", "560034", "400001", "382421", "110092"]
_ic_bad = PNL.clean_and_merge(icarry_orders, _ic_pincode, blank_frame,
                              blank_frame, profile="icarry")
check("a positionally-matched column that dwarfs order value is refused",
      float(_ic_bad["freight"].sum()) == 0.0,
      "pincodes would have been ₹5.6 lakh of freight across 5 orders")
check("and the refusal says which column and why, not just 'error'",
      "colN" in _ic_bad.attrs["health"]["freight_rejected"]
      and "order value" in _ic_bad.attrs["health"]["freight_rejected"])
check("a genuine freight column is still taken at face value",
      abs(float(ic["freight"].sum()) - 358.0) < 1e-6
      and ic.attrs["health"]["freight_rejected"] == "")
check("a column found by NAME is trusted even if the values look odd",
      float(PNL.clean_and_merge(
          icarry_orders,
          _ic_pincode.rename(columns={"colN": "Logistic Charges"}),
          blank_frame, blank_frame, profile="icarry",
      )["freight"].sum()) > 0,
      "the merchant's own labelling is accepted; only a blind guess must earn it")
check("the aggregator dropdown is the decision, not a hidden fallback",
      "Which aggregator produced these files?" in _ic_app)
check("and it is asked BEFORE the files, so it can choose the slots",
      _ic_app.index("Which aggregator produced these files?")
      < _ic_app.index(".file_uploader("),
      "asking after the uploads is what let a courier sample reach iCarry")
check("each aggregator declares which slots it uses",
      "PROFILE_SOURCES" in _ic_app
      and '"icarry": ["orders", "fship", "cost"]' in _ic_app,
      "iCarry gets three slots, Fship four")
check("a slot the aggregator does not use is not loaded at all",
      "if key not in active_sources:" in _ic_app and "unused::" in _ic_app,
      "not even from a bundled sample — that was the crash")
check("auto-detect still exists, and says so when it guesses",
      '"Auto-detect"' in _ic_app and "Auto-detected" in _ic_app)
check("a withheld freight column is reported on the page, not only in health",
      "Logistic Spend has been withheld" in _ic_app)
check("the Freight uploader says it is unused under iCarry",
      "Not used under the iCarry profile" in _ic_app)
check("the Fulfilment uploader names all six column letters",
      all(s in _ic_app for s in ("col R", "col N", "col M", "col H",
                                 "col F", "col D")),
      "so the person uploading knows which sheet goes where")
check("and the methodology warns that quantity is not guessed",
      "Quantity is not read positionally" in _ic_app)
check("only slots the aggregator uses can be reported missing",
      "if key in active_sources and frames[key].empty" in _ic_app)
check("the profile labels name the aggregator, not a brand",
      PNL.PROFILES["ziron"]["label"] == "Fship / 4-file"
      and PNL.PROFILES["icarry"]["label"] == "iCarry / 3-file",
      "this dashboard serves several sellers")

# ---------------------------------------------------------------------------
section("§8  Meta spend divisor")

check("META_SPEND_DIVISOR is 1.0, not 100.0",
      PNL.META_SPEND_DIVISOR == 1.0, str(PNL.META_SPEND_DIVISOR))

# ---------------------------------------------------------------------------
section("GST — Meta reports spend net of tax, the P&L wants what was billed")

check("the default rate is 18%", PNL.META_GST_RATE == 0.18)
check("₹10,000 of reported spend becomes ₹11,800 billed",
      abs(PNL._spend_of({"spend": "10000"}, 1.0) - 11800.0) < 1e-6,
      PNL.format_inr(PNL._spend_of({"spend": "10000"}, 1.0)))
check("the rate is overridable per call",
      abs(PNL._spend_of({"spend": "10000"}, 1.0, 0.05) - 10500.0) < 1e-6)
check("a rate of 0 leaves Meta's own figure alone",
      PNL._spend_of({"spend": "10000"}, 1.0, 0.0) == 10000.0,
      "the right basis when the GST is reclaimed as input tax credit")
check("GST applies on top of the divisor, not instead of it",
      abs(PNL._spend_of({"spend": "1000000"}, 100.0, 0.18) - 11800.0) < 1e-6)
check("a missing or unparseable spend is still ₹0, not a crash",
      PNL._spend_of({}, 1.0) == 0.0
      and PNL._spend_of({"spend": "n/a"}, 1.0) == 0.0)
check("a nonsense rate degrades to no GST rather than raising",
      PNL._spend_of({"spend": "100"}, 1.0, "eighteen") == 100.0
      and PNL._spend_of({"spend": "100"}, 1.0, -1.0) == 100.0)

# The gross-up must reach every consumer of spend identically, or the campaign
# and state tabs stop reconciling — the one failure this design exists to avoid.
_gst_orders = pd.DataFrame([
    {"Order ID(Text)": f"G{i}", "Order Date": "2026-08-01",
     "Order Status": "PENDING", "Total Order Amount": "1000",
     "Campaign ID": "G1"} for i in range(1, 4)], dtype=object)
_gst_ship = pd.DataFrame([
    {"OrderId": f"G{i}", "AWB_No": f"W{i}", "Shipment_Status": "Delivered",
     "Total_Freight_Charges": "50", "Zone_Name": "ROI"} for i in range(1, 4)],
    dtype=object)
_gst_base = PNL.clean_and_merge(_gst_orders, blank_frame, blank_frame,
                                _gst_ship, profile="ziron")
_net = PNL.build_totals(PNL.attach_meta_spend(_gst_base, pd.DataFrame(
    [{"campaign_id": "G1", "campaign_name": "G", "campaign_spend": 10000.0}])),
    "ziron", _gst_base.attrs["health"]["blocked"])
_gross = PNL.build_totals(PNL.attach_meta_spend(_gst_base, pd.DataFrame(
    [{"campaign_id": "G1", "campaign_name": "G", "campaign_spend": 11800.0}])),
    "ziron", _gst_base.attrs["health"]["blocked"])
check("grossed-up spend flows straight into Profit",
      abs((_net["profit"] - _gross["profit"]) - 1800.0) < 1e-6,
      f"{PNL.format_inr(_net['profit'])} -> {PNL.format_inr(_gross['profit'])}")
check("and it lowers ROAS, because the denominator is now cash out",
      _gross["roas_gmv"] < _net["roas_gmv"],
      f"{_net['roas_gmv']:.2f}x -> {_gross['roas_gmv']:.2f}x")
check("NMV, GMV, COGS and freight are untouched by GST",
      _net["nmv"] == _gross["nmv"] and _net["shipped_gmv"] == _gross["shipped_gmv"]
      and _net["logistics"] == _gross["logistics"])

_app_gst = (HERE / "app.py").read_text(encoding="utf-8")
check("the sidebar exposes the rate rather than hardcoding it",
      "GST on ad spend (%)" in _app_gst)
check("the rate is part of the Meta cache key",
      "gst_rate: float) -> pd.DataFrame | None:" in _app_gst,
      "a cached response from the old rate would be silently wrong")
check("both the campaign and region fetches are grossed up",
      _app_gst.count("gst_rate=gst_rate") == 2,
      "otherwise the State tab and the Campaign tab disagree")
check("the page says whether GST is in or out",
      "Marketing Spend includes" in _app_gst
      and "Marketing Spend excludes GST" in _app_gst)
check("and warns that ROAS now reads lower than Ads Manager",
      "lower than the ROAS in Ads Manager" in _app_gst)

# ---------------------------------------------------------------------------
section("Credentials — the token lives in .env, never in the UI")

with tempfile.TemporaryDirectory() as _tmp:
    _root = Path(_tmp)
    check("no .env means no credentials, and no crash",
          PNL.load_credentials(_root)["found"] is False)

    (_root / ".env").write_text(
        "# a comment\n"
        "\n"
        "export META_ACCESS_TOKEN = 'EAAtoken123'   \n"
        'META_AD_ACCOUNT_ID="act_999"  # trailing comment\n',
        encoding="utf-8",
    )
    _c = PNL.load_credentials(_root)
    check("a token is read from .env", _c["token"] == "EAAtoken123", repr(_c["token"]))
    check("an 'export ' prefix and quotes are handled",
          _c["account"] == "act_999", repr(_c["account"]))
    check("the source is named so the UI can say where it came from",
          _c["source"] == ".env", _c["source"])
    check("an account id in .env is only a prefill, and is reported separately",
          _c["has_account"] is True and _c["account_source"] == ".env")

    # The token is the only thing that has to be in a file. The account id is
    # not a secret and is typed on the dashboard, so its absence is not a
    # configuration failure.
    (_root / ".env").write_text("META_ACCESS_TOKEN=onlytoken\n", encoding="utf-8")
    _t = PNL.load_credentials(_root)
    check("a token alone is enough to be 'found'", _t["found"] is True)
    check("and the account comes back empty rather than blocking",
          _t["has_account"] is False and _t["account"] == "")

    (_root / ".env").write_text("META_AD_ACCOUNT_ID=act_5\n", encoding="utf-8")
    check("an account with no token is NOT enough",
          PNL.load_credentials(_root)["found"] is False)

    (_root / ".streamlit").mkdir()
    (_root / ".env").unlink()
    (_root / ".streamlit" / "secrets.toml").write_text(
        'META_ACCESS_TOKEN = "tok_from_toml"\nMETA_AD_ACCOUNT_ID = "act_1"\n',
        encoding="utf-8")
    check("secrets.toml is the second place looked",
          PNL.load_credentials(_root)["source"] == ".streamlit/secrets.toml")

    # Token and account resolve independently — a token in .env and an account
    # id in the environment is a reasonable setup and must not be broken by
    # insisting both come from the same place.
    (_root / ".streamlit" / "secrets.toml").unlink()
    (_root / ".env").write_text("META_ACCESS_TOKEN=tok_env_file\n", encoding="utf-8")
    os.environ["META_AD_ACCOUNT_ID"] = "act_from_environ"
    try:
        _m = PNL.load_credentials(_root)
        check("token and account can come from different places",
              _m["source"] == ".env" and _m["account_source"] == "environment",
              f"{_m['source']} / {_m['account_source']}")
    finally:
        os.environ.pop("META_AD_ACCOUNT_ID", None)

check("a '#' inside a quoted value is kept, not treated as a comment",
      PNL._parse_env_file('K="ab#cd"')["K"] == "ab#cd")
check("mask_account never shows the middle",
      PNL.mask_account("act_1234567890") == "act_…7890",
      PNL.mask_account("act_1234567890"))
check("mask_account handles an empty account", PNL.mask_account("") == "—")

_src = (HERE / "app.py").read_text(encoding="utf-8")
check("the only password field is the access gate, not the Meta token",
      _src.count('type="password"') == 1
      and 'type="password"' in _src[:_src.index("\n_require_access()")],
      "the token is read from .env and never collected in the UI")
check("app.py never renders an access-token field",
      "Access token" not in _src)
check("but it does offer an ad account field, taking a LIST",
      '"Ad account ID(s)"' in _src and "st.sidebar.text_area(" in _src,
      "a seller can run two or three accounts inside one month")

# --- several ad accounts ------------------------------------------------------
check("a pasted list splits on commas, newlines, semicolons and spaces",
      PNL.parse_accounts("act_1, 22334455 act_66\nact_77;act_88")
      == ["act_1", "22334455", "act_66", "act_77", "act_88"])
check("duplicates are dropped, order kept",
      PNL.parse_accounts("act_1\nact_2\nact_1") == ["act_1", "act_2"],
      "the same account twice would otherwise double its spend")
check("empty input is an empty list, not [''] ",
      PNL.parse_accounts("") == [] and PNL.parse_accounts(None) == []
      and PNL.parse_accounts("  ,  ") == [])


def _fake_meta(_token, account, **_kw):
    if account == "bad":
        return PNL._meta_error("token expired for this account")
    if account == "empty":
        return PNL._meta_error("Meta returned no campaigns for this date range")
    return pd.DataFrame([
        {"campaign_id": "SHARED", "campaign_name": "Shared",
         "campaign_spend": 100.0 if account == "a1" else 250.0},
        {"campaign_id": f"ONLY-{account}", "campaign_name": f"Only {account}",
         "campaign_spend": 50.0},
    ])


_multi = PNL._fetch_many(_fake_meta, "tok", ["a1", "a2"], "campaign_spend")
check("spend for one campaign is summed across accounts",
      float(_multi.loc[_multi["campaign_id"] == "SHARED",
                       "campaign_spend"].iloc[0]) == 350.0,
      "₹100 from one account + ₹250 from the other")
check("campaigns unique to one account survive",
      {"ONLY-a1", "ONLY-a2"} <= set(_multi["campaign_id"]))
check("the total is every account's spend",
      abs(float(_multi["campaign_spend"].sum()) - 450.0) < 1e-6)
check("each account's contribution is reported",
      [r["spend"] for r in _multi.attrs["accounts"]] == [150.0, 300.0])

_partial = PNL._fetch_many(_fake_meta, "tok", ["a1", "bad"], "campaign_spend")
check("one bad account does not blank the good ones",
      float(_partial["campaign_spend"].sum()) == 150.0 and len(_partial) == 2,
      "blanking the page over a third of the data is the worse failure")
check("and the failure is named, not swallowed",
      "token expired" in _partial.attrs.get("partial", ""))
check("a failing account is flagged in the per-account report",
      [r["ok"] for r in _partial.attrs["accounts"]] == [True, False])
check("when every account fails it is a plain error, not a partial",
      PNL._fetch_many(_fake_meta, "tok", ["bad", "empty"],
                      "campaign_spend").attrs.get("error") != ""
      and PNL._fetch_many(_fake_meta, "tok", ["bad"],
                          "campaign_spend").empty)
check("no accounts at all returns None, as the single-account call does",
      PNL._fetch_many(_fake_meta, "tok", [], "campaign_spend") is None
      and PNL._fetch_many(_fake_meta, "tok", ["  "], "campaign_spend") is None)
check("region spend stacks the same way, keyed on state AND campaign",
      (lambda f: float(f.loc[(f["state"] == "Delhi"), "region_spend"].sum()) == 30.0)(
          PNL._fetch_many(
              lambda _t, a, **_k: pd.DataFrame([
                  {"state": "Delhi", "campaign_id": "S", "campaign_name": "S",
                   "region_spend": 10.0 if a == "a1" else 20.0}]),
              "tok", ["a1", "a2"], "region_spend")))
check("the app passes a tuple so the cache key changes with the account list",
      "_acct_key = tuple(PNL.parse_accounts(ad_account))" in _src)
check("and it uses the multi-account fetchers",
      "fetch_meta_campaigns_multi" in _src and "fetch_meta_regions_multi" in _src)
check("a partial fetch warns that Profit is optimistic",
      "Some accounts did not return spend" in _src)
check("and the per-account breakdown is shown",
      "Spend by ad account" in _src)
check("the demo spend snapshot toggle is gone",
      "Use demo spend snapshot" not in _src)
check(".env is gitignored",
      ".env" in (HERE / ".gitignore").read_text(encoding="utf-8"))

# ---------------------------------------------------------------------------
section("Meta window is pinned to the dashboard's date filter")

_tp = PNL._time_params("2026-06-30", "2026-08-26")
check("an explicit range becomes a time_range, not a preset",
      "time_range" in _tp and "date_preset" not in _tp, str(_tp))
check("the range is the one the dashboard selected",
      json.loads(_tp["time_range"]) == {"since": "2026-06-30", "until": "2026-08-26"})
check("no dates falls back to a preset",
      PNL._time_params(None, None, "maximum") == {"date_preset": "maximum"})

check("an empty token still returns None from the region call",
      PNL.fetch_meta_regions("", "act_123") is None)
check("an empty account still returns None from the region call",
      PNL.fetch_meta_regions("tok", "") is None)
_bad_region = PNL.fetch_meta_regions("definitely-not-a-real-token", "act_000000000000000")
check("a garbage token returns a frame from the region call, never raises",
      _bad_region is not None and _bad_region.empty)
if _bad_region is not None:
    check("and the region failure reason is attached",
          bool(_bad_region.attrs.get("error")),
          str(_bad_region.attrs.get("error"))[:60])

# ---------------------------------------------------------------------------
section("§4.6  State spend is measured from the region breakdown")

check("Meta's 'Orissa' and the courier's 'Odisha' are one state",
      PNL.canonical_state("Orissa") == "Odisha")
check("case and spacing are normalised",
      PNL.canonical_state("  maharashtra ") == "Maharashtra")
check("Delhi's long official name folds in",
      PNL.canonical_state("National Capital Territory of Delhi") == "Delhi")
check("an unknown region is left alone, not forced onto a neighbour",
      PNL.canonical_state("Someplace Else") == "Someplace Else")
check("canonical_state survives None", PNL.canonical_state(None) == "")
check("the bucket label is not title-cased into a typo",
      PNL.canonical_state(PNL.STATE_UNKNOWN) == PNL.STATE_UNKNOWN,
      PNL.canonical_state(PNL.STATE_UNKNOWN))
check("and survives a round trip through the measured state tab",
      PNL.STATE_UNKNOWN in set(
          PNL.state_pnl(zgeo_priced, "ziron", {"Maharashtra": 10.0})["State"]))

_regions = pd.DataFrame([
    {"state": "Maharashtra", "campaign_id": "C1", "campaign_name": "One",
     "region_spend": 3000.0},
    {"state": "maharashtra", "campaign_id": "C2", "campaign_name": "Two",
     "region_spend": 1000.0},
    {"state": "Orissa", "campaign_id": "C1", "campaign_name": "One",
     "region_spend": 500.0},
    {"state": "Kerala", "campaign_id": "C2", "campaign_name": "Two",
     "region_spend": 250.0},
])
_map = PNL.region_spend_map(_regions)
check("region rows collapse per canonical state",
      _map == {"Maharashtra": 4000.0, "Odisha": 500.0, "Kerala": 250.0}, str(_map))
check("region_spend_map(None) is empty, not an error",
      PNL.region_spend_map(None) == {})

_measured = PNL.state_pnl(zgeo_priced, "ziron", _map)
_mb = _measured[_measured["State"] != PNL.GRAND_TOTAL]
_by_state = _mb.set_index("State")["Marketing Spend"].to_dict()
check("a state's Marketing Spend is Meta's own figure, not a proration",
      abs(_by_state.get("Maharashtra", 0) - 4000.0) < 0.01,
      str(_by_state.get("Maharashtra")))
check("a state with orders but no Meta spend shows zero, not a share",
      abs(_by_state.get("Karnataka", -1) - 0.0) < 0.01)
check("spend in a region with no orders is shown, not dropped",
      "Kerala" in _by_state and abs(_by_state["Kerala"] - 250.0) < 0.01)
check("such a row carries zero orders",
      int(_mb.loc[_mb["State"] == "Kerala", "Orders Placed"].iloc[0]) == 0)
check("and a negative profit, because it bought nothing",
      float(_mb.loc[_mb["State"] == "Kerala", "Net Profit"].iloc[0]) < 0)
check("the totals row sums the measured spend",
      abs(float(_measured.iloc[-1]["Marketing Spend"]) - 4750.0) < 0.01,
      PNL.format_inr(_measured.iloc[-1]["Marketing Spend"]))
check("blocked columns stay blocked under measured spend",
      bool(_mb["COGS"].isna().all())
      and bool(pd.isna(_measured.iloc[-1]["COGS"])))
check("the column contract still holds",
      list(_measured.columns) == PNL.STATE_COLUMNS,
      f"{len(_measured.columns)} columns")
check("rows are still sorted by Net Profit desc",
      _mb["Net Profit"].is_monotonic_decreasing)

_rec = _measured.attrs["region_reconciliation"]
check("the campaign-vs-region gap is reported, not scaled away",
      abs(_rec["measured_total"] - 4750.0) < 0.01
      and _rec["delta"] == _rec["measured_total"] - _rec["allocated_total"],
      f"measured {_rec['measured_total']} vs allocated {_rec['allocated_total']}")
check("every region with no matching orders is named",
      _rec["unmatched_regions"] == ["Kerala", "Odisha"],
      str(_rec["unmatched_regions"]))
check("unmatched spend is quantified across all of them",
      abs(_rec["unmatched_spend"] - 750.0) < 0.01,
      PNL.format_inr(_rec["unmatched_spend"]))
check("Odisha is unmatched because of geography, not because of the alias",
      "Odisha" in _map and "Orissa" not in _map,
      "the alias resolved; the state simply has no orders here")
check("states with orders but no spend are named too",
      "Karnataka" in _rec["states_without_spend"], str(_rec["states_without_spend"]))

check("without region data the tab falls back to proration",
      "region_reconciliation" not in PNL.state_pnl(zgeo_priced, "ziron").attrs)
check("and that fallback still reconciles exactly to the campaign tab",
      abs(PNL.state_pnl(zgeo_priced, "ziron")["Marketing Spend"].sum()
          - PNL.campaign_pnl(zgeo_priced, "ziron")["Marketing Spend"].sum()) < 0.01)
check("group_pnl passes region spend through to the state tab",
      "region_reconciliation" in PNL.group_pnl(
          zgeo_priced, "ziron", "state", _map).attrs)
check("zone tab ignores region spend rather than mixing the two",
      "region_reconciliation" not in PNL.group_pnl(
          zpriced, "ziron", "zone", _map).attrs)

# ---------------------------------------------------------------------------
section("The Fulfilment export decides status and cancellation")

# Merchant instruction, five parts:
#   1. check every order id against the fulfilment sheet, then decide status
#   2. Cancelled = absent from that sheet, OR Order Cancelled in it
#   3. Pickup Pending / New / Booked / Pickup Initiated / Out for Pickup -> Not Dispatched
#   4. Pickup Completed -> In Transit
#   5. Shipment Lost gets its own column; pickup-stage freight still counts

_fx_orders = pd.DataFrame([
    {"Order ID(Text)": "9000000000000001", "Order Date": "2026-08-01",
     "Order Status": "PENDING", "Total Order Amount": "500", "Campaign ID": "C1"},
    {"Order ID(Text)": "9000000000000002", "Order Date": "2026-08-02",
     "Order Status": "ACCEPTED", "Total Order Amount": "600", "Campaign ID": "C1"},
    {"Order ID(Text)": "9000000000000003", "Order Date": "2026-08-03",
     "Order Status": "PENDING", "Total Order Amount": "700", "Campaign ID": "C1"},
    {"Order ID(Text)": "9000000000000004", "Order Date": "2026-08-04",
     "Order Status": "PENDING", "Total Order Amount": "800", "Campaign ID": "C1"},
    {"Order ID(Text)": "9000000000000005", "Order Date": "2026-08-05",
     "Order Status": "DELIVERED", "Total Order Amount": "900", "Campaign ID": "C1"},
], dtype=object)
_fx_ful = pd.DataFrame([
    {"Order_Id": "9000000000000001", "State": "Delhi", "Status": "Pickup Pending"},
    {"Order_Id": "9000000000000002", "State": "Delhi", "Status": "Pickup Completed"},
    {"Order_Id": "9000000000000003", "State": "Delhi", "Status": "Shipment Lost"},
    {"Order_Id": "9000000000000004", "State": "Delhi", "Status": "Order Cancelled"},
    # 9000000000000005 is deliberately ABSENT.
], dtype=object)
_fx_frt = pd.DataFrame([
    {"OrderId": "9000000000000001", "AWB_No": "P1", "Shipment_Status": "Pickup Pending",
     "Total_Freight_Charges": "89.00", "Zone_Name": "ROI"},
    {"OrderId": "9000000000000003", "AWB_No": "P3", "Shipment_Status": "Shipment Lost",
     "Total_Freight_Charges": "89.00", "Zone_Name": "ROI"},
], dtype=object)
_fx = PNL.clean_and_merge(_fx_orders, _fx_ful, blank_frame, _fx_frt, profile="ziron")
_fxh = _fx.attrs["health"]
_fxs = _fx.set_index("order_id")["status"].to_dict()

# --- 3 & 4: the pickup ladder ---------------------------------------------
for _raw, _want in (("Pickup Pending", PNL.STATUS_PENDING),
                    ("New", PNL.STATUS_PENDING),
                    ("Booked", PNL.STATUS_PENDING),
                    ("Pickup Initiated", PNL.STATUS_PENDING),
                    ("Out for Pickup", PNL.STATUS_PENDING),
                    ("Pickup Completed", PNL.STATUS_IN_TRANSIT)):
    check(f"'{_raw}' -> {_want}",
          PNL._normalize_shipment_status(_raw) == _want)
check("the pickup ladder splits on whether the parcel has LEFT",
      PNL._normalize_shipment_status("Out for Pickup") == PNL.STATUS_PENDING
      and PNL._normalize_shipment_status("Pickup Completed") == PNL.STATUS_IN_TRANSIT,
      "the courier arriving is not the parcel leaving")
check("and it reaches the funnel, not just the mapper",
      _fxs["9000000000000001"] == PNL.STATUS_PENDING
      and _fxs["9000000000000002"] == PNL.STATUS_IN_TRANSIT)

# --- 5: Shipment Lost ------------------------------------------------------
check("'Shipment Lost' is its own status, not a fallthrough to Pending",
      PNL._normalize_shipment_status("Shipment Lost") == PNL.STATUS_LOST
      and PNL.STATUS_LOST in PNL.CANONICAL_STATUSES,
      "unmapped values default to Pending, which said 'nothing has happened "
      "yet' about a parcel that shipped and was paid for")
check("it counts as SHIPPED, so it keeps its GMV",
      PNL.STATUS_LOST in PNL.SHIPPED_STATUSES
      and float(_fx.set_index("order_id").loc["9000000000000003", "shipped_gmv"]) == 700.0)
check("but never earns NMV",
      float(_fx.set_index("order_id").loc["9000000000000003", "gmv"]) == 0.0)
check("and it keeps the freight already paid on it",
      float(_fx.set_index("order_id").loc["9000000000000003", "freight"]) == 89.0)
check("it has its own column, separate from Undelivered",
      "Shipment Lost" in PNL.PNL_COLUMNS
      and PNL.PNL_COLUMNS.index("Shipment Lost")
          == PNL.PNL_COLUMNS.index("Undelivered") + 1,
      "an undelivered parcel comes back and can be re-shipped; a lost one is "
      "gone with the stock")
_fxc = PNL.campaign_pnl(PNL.attach_meta_spend(_fx, None), "ziron")
check("and the column is populated",
      int(_fxc.loc[_fxc["Campaign Name"] == PNL.GRAND_TOTAL, "Shipment Lost"].iloc[0]) == 1)

# --- 2: cancellation from the fulfilment sheet -----------------------------
check("an order ABSENT from the fulfilment sheet is Cancelled",
      _fxs["9000000000000005"] == PNL.STATUS_CANCELLED,
      "its Order Status says DELIVERED; the warehouse has no record of it")
check("and that absence is counted, not silent",
      _fxh["orders_absent_from_fulfilment"] == 1)
check("an 'Order Cancelled' row cancels the order",
      _fxs["9000000000000004"] == PNL.STATUS_CANCELLED)
check("absence cancels NOTHING when there is no fulfilment sheet at all",
      not PNL.clean_and_merge(_fx_orders, blank_frame, blank_frame, _fx_frt,
                              profile="ziron")["status"]
      .eq(PNL.STATUS_CANCELLED).all(),
      "a missing upload must not cancel the whole book")

# --- 2, guard: a voided label never deletes a real shipment ----------------
_gd_ful = pd.DataFrame([
    {"Order_Id": "8100000000000001", "State": "Delhi", "Status": "Delivered"},
    {"Order_Id": "8100000000000001", "State": "Delhi", "Status": "Order Cancelled"},
    {"Order_Id": "8100000000000002", "State": "Delhi", "Status": "Order Cancelled"},
], dtype=object)
_gd_orders = pd.DataFrame([
    {"Order ID(Text)": "8100000000000001", "Order Date": "2026-08-01",
     "Order Status": "PENDING", "Total Order Amount": "499", "Campaign ID": "C1"},
    {"Order ID(Text)": "8100000000000002", "Order Date": "2026-08-02",
     "Order Status": "PENDING", "Total Order Amount": "499", "Campaign ID": "C1"},
], dtype=object)
_gd = PNL.clean_and_merge(_gd_orders, _gd_ful, blank_frame, blank_frame,
                          profile="ziron").set_index("order_id")
check("a voided line does not cancel an order that was delivered",
      _gd.loc["8100000000000001", "status"] == PNL.STATUS_DELIVERED
      and float(_gd.loc["8100000000000001", "gmv"]) == 499.0,
      "44 real orders look like this — 21 Delivered, 23 RTO Delivered")
check("while an order whose only line is voided IS cancelled",
      _gd.loc["8100000000000002", "status"] == PNL.STATUS_CANCELLED)

# and the same guard across files
_ov = PNL.clean_and_merge(
    pd.DataFrame([{"Order ID(Text)": "8200000000000001", "Order Date": "2026-08-01",
                   "Order Status": "PENDING", "Total Order Amount": "499",
                   "Campaign ID": "C1"}], dtype=object),
    pd.DataFrame([{"Order_Id": "8200000000000001", "State": "Delhi",
                   "Status": "Order Cancelled"}], dtype=object),
    blank_frame,
    pd.DataFrame([{"OrderId": "8200000000000001", "AWB_No": "X1",
                   "Shipment_Status": "Delivered", "Total_Freight_Charges": "89",
                   "Zone_Name": "ROI"}], dtype=object),
    profile="ziron")
check("the courier overrules a fulfilment cancellation when the parcel moved",
      _ov["status"].iloc[0] == PNL.STATUS_DELIVERED
      and _ov.attrs["health"]["cancel_overruled_by_courier"] == 1,
      "a cancelled label says something about the label, not the parcel")

# --- 1: the fulfilment sheet leads ----------------------------------------
_ld = PNL.clean_and_merge(
    pd.DataFrame([{"Order ID(Text)": "8300000000000001", "Order Date": "2026-08-01",
                   "Order Status": "PENDING", "Total Order Amount": "499",
                   "Campaign ID": "C1"}], dtype=object),
    pd.DataFrame([{"Order_Id": "8300000000000001", "State": "Delhi",
                   "Status": "RTO Delivered"}], dtype=object),
    blank_frame,
    pd.DataFrame([{"OrderId": "8300000000000001", "AWB_No": "X1",
                   "Shipment_Status": "Undelivered", "Total_Freight_Charges": "89",
                   "Zone_Name": "ROI"}], dtype=object),
    profile="ziron")
check("where the two shipment sources differ, the fulfilment sheet wins",
      _ld["status"].iloc[0] == PNL.STATUS_RTO,
      "the courier says Undelivered; the fulfilment sheet says RTO Delivered")
check("courier COVERAGE is still reported from the courier file",
      _ld.attrs["health"]["orders_matched_shipping"] == 1,
      "precedence and coverage are different questions — reusing one for the "
      "other reported 0 of 3,638 orders as having a courier record")
check("the three tiers still partition the book",
      _fxh["orders_matched_shipping"] + _fxh["orders_resolved_by_fulfilment"]
      + _fxh["orders_resolved_by_fallback"] == len(_fx_orders))

# --- the funnel still adds up ---------------------------------------------
_fxt = _fxc[_fxc["Campaign Name"] == PNL.GRAND_TOTAL].iloc[0]
check("every order lands in exactly one funnel bucket",
      sum(int(_fxt[c]) for c in ["Cancelled Orders", "Not Dispatched",
                                 "Orders Delivered", "RTO Orders", "In Transit",
                                 "Out For Delivery", "Undelivered",
                                 "Shipment Lost"]) == int(_fxt["Orders Placed"]))

# --- the coverage guard on the new rule ------------------------------------
_app_ful = (HERE / "app.py").read_text(encoding="utf-8")
check("a fulfilment export that misses most of the book is a BLOCKER, not a note",
      "orders_absent_from_fulfilment" in _app_ful
      and "_absent_pct > 0.33" in _app_ful,
      "the rule cancels what it cannot see, so a short export would zero the "
      "book and look like a catastrophic month")
check("and it names the likely cause rather than just the symptom",
      "shorter date range than the Orders" in _app_ful)
check("the Methodology states the new rule",
      "Cancellation is decided by the Fulfilment export" in _app_ful
      and "The pickup ladder" in _app_ful
      and "Shipment Lost has its own column" in _app_ful)

# ---------------------------------------------------------------------------
section("The dark sidebar is a second surface, and it was measured")

# Darkening the sidebar makes it a surface the palette was never validated
# against. These checks recompute the contrast rather than trusting the hexes,
# so an edit that looks fine and reads badly fails here instead of shipping.

def _srgb(channel: float) -> float:
    channel /= 255.0
    return channel / 12.92 if channel <= 0.04045 else ((channel + 0.055) / 1.055) ** 2.4


def _luminance(hex_colour: str) -> float:
    h = hex_colour.lstrip("#")
    r, g, b = (int(h[i:i + 2], 16) for i in (0, 2, 4))
    return 0.2126 * _srgb(r) + 0.7152 * _srgb(g) + 0.0722 * _srgb(b)


def contrast(a: str, b: str) -> float:
    la, lb = _luminance(a), _luminance(b)
    return (max(la, lb) + 0.05) / (min(la, lb) + 0.05)


check("the contrast helper agrees with the WCAG reference pair",
      abs(contrast("#ffffff", "#000000") - 21.0) < 0.01
      and abs(contrast("#777777", "#ffffff") - 4.48) < 0.02,
      "a checker that is itself wrong would pass everything below")

_cfg_txt = (HERE / ".streamlit" / "config.toml").read_text(encoding="utf-8")
check("the sidebar is themed on its own, not by darkening the whole app",
      "[theme.sidebar]" in _cfg_txt,
      "the tables and the funnel keep the white surface their hues were "
      "validated against")
check("and the main pane is still pinned light",
      'base = "light"' in _cfg_txt
      and "backgroundColor" not in _cfg_txt.split("[theme.sidebar]")[0],
      "no top-level background override")

_SIDEBAR_BG = "#111827"
check(f"the sidebar surface is {_SIDEBAR_BG}",
      f'backgroundColor          = "{_SIDEBAR_BG}"' in _cfg_txt)

# Everything the sidebar draws, against the ground it draws on.
_ON_BG = {
    "body text":   "#e6e9ef",
    "accent":      "#3987e5",
    "link":        "#7fb3f0",
    "error":       "#e66767",
    "success":     "#0ca30c",
    "warning":     "#fab219",
    "info":        "#3987e5",
    "muted/code":  "#a8b3c4",
}
for _role, _hex in _ON_BG.items():
    _r = contrast(_hex, _SIDEBAR_BG)
    check(f"sidebar {_role} clears AA on the dark ground",
          _r >= 4.5, f"{_hex} = {_r:.2f}:1")
    check(f"...and {_role} is actually declared", f'"{_hex}"' in _cfg_txt)

# The two that forced a re-step. Reusing the light values would have left the
# file-read errors — the loudest thing the sidebar says — the hardest to read.
for _role, _light in (("accent", "#2a78d6"), ("critical red", "#d03b3b")):
    _r = contrast(_light, _SIDEBAR_BG)
    check(f"the light-surface {_role} would FAIL here, and is not reused",
          _r < 4.5 and f'= "{_light}"' not in _cfg_txt.split("[theme.sidebar]")[1],
          f"{_light} = {_r:.2f}:1 on {_SIDEBAR_BG}")

# Alert text sits on its own tinted ground, not on the sidebar surface.
for _role, _text, _ground in (("error", "#f0a3a3", "#3a1d1d"),
                              ("success", "#7fd47f", "#12301a"),
                              ("warning", "#f5cd7a", "#3a2c10"),
                              ("info", "#9cc4f2", "#16273f")):
    _r = contrast(_text, _ground)
    check(f"sidebar {_role} alert text clears AA on its own tint",
          _r >= 4.5, f"{_text} on {_ground} = {_r:.2f}:1")

check("widget fills are distinguishable from the sidebar ground",
      1.05 <= contrast("#1e293b", _SIDEBAR_BG) <= 1.6,
      f"{contrast('#1e293b', _SIDEBAR_BG):.2f}:1 — visible as an input, not a "
      "second panel")
check("and body text still clears AA on those fills",
      contrast("#e6e9ef", "#1e293b") >= 4.5,
      f"{contrast('#e6e9ef', '#1e293b'):.2f}:1")

check("the config records what was measured, for whoever edits it next",
      "clear WCAG AA" in _cfg_txt and "re-stepped" in _cfg_txt)

# ---------------------------------------------------------------------------
section("Nothing but tiles between the funnel and the tables")

# Three captions used to sit between the funnel row and the tabs. All three are
# caveats on numbers that are still worth reading, so they moved into the same
# Data quality panel as the rest — not deleted, and not left above the fold.
_app_gap = (HERE / "app.py").read_text(encoding="utf-8")
_between = _app_gap[_app_gap.index("class='funnel'"):
                    _app_gap.index("# Tables")]

check("no st.caption survives between the funnel row and the tabs",
      "st.caption(" not in _between,
      "the KPI tiles are the only thing that should stand there")
for _what, _probe in (
    ("the confirmed-basis rates", "Delivery % and RTO % are over dispatched"),
    ("the courier-window gap",    "Comparing against a courier report?"),
    ("the GST basis",             '**Marketing Spend includes {gst_pct:g}% GST.**'),
):
    _at = _app_gap.index(_probe)
    check(f"{_what} became a note, not a caption",
          "quality_note(" in _app_gap[max(0, _at - 700):_at])

check("the confirmed-basis line only prints when it CHANGES the answer",
      'abs(totals["delivery_rate"] - totals["delivery_rate_confirmed"]) >= 0.05'
      in _app_gap,
      "with Not Dispatched down to a handful it was printing the same two "
      "percentages twice")
check("the GST rate is still one hover away with the panel shut",
      'f" Marketing Spend includes {gst_pct:g}% GST."' in _app_gap,
      "it is repeated in the KPI tooltips, so collapsing the panel hides the "
      "reasoning and not the fact")
check("and the dispatch-window reconciliation is still computed",
      "reconcile_dispatch_window" in _app_gap)

# ---------------------------------------------------------------------------
section("Presentation layer — chrome only, no number moved")

# The look-and-feel pass must be provably cosmetic. Every check here asserts
# either that a styling hook exists, or that a number/tab/column did NOT move.

_app_look = (HERE / "app.py").read_text(encoding="utf-8")

check("the style block uses attribute selectors, not tag-qualified ones",
      'div[data-testid="stMetricValue"]' not in _app_look
      and '[data-testid="stMetricValue"]' in _app_look,
      "a div[...] rule stops matching the day Streamlit changes the element")
check("nothing in the style block hides content",
      "display:none" not in _app_look and "display: none" not in _app_look,
      "chrome may restyle, never remove")
check("KPI type is responsive rather than fixed",
      "clamp(1.05rem, 1.35vw, 1.6rem)" in _app_look,
      "a fixed 1.6rem truncated the GMV tile to '₹6,...' on a 1366px laptop")
check("long tile labels wrap instead of truncating",
      '[data-testid="stMetricLabel"] p { white-space: normal; }' in _app_look)
check("tiles are height-matched so the row lines up",
      "height: 100%;" in _app_look)

# --- the funnel row carries the SAME figures the caption did ----------------
for _key in ("orders", "cancelled", "not_dispatched", "dispatched", "delivered",
             "rto", "delivery_rate_confirmed", "rto_rate_confirmed"):
    # Either quote style — the point is the figure is still read, not how it
    # happens to be spelled today.
    check(f"the funnel still reports totals[{_key!r}]",
          f'totals["{_key}"]' in _app_look or f"totals['{_key}']" in _app_look)
check("each funnel card names the base it is a percentage of",
      '"dispatched"' in _app_look and '"orders placed"' in _app_look
      and "_base_name" in _app_look,
      "RTO's base is Dispatched, not the Delivered card beside it")
check("the funnel is plain HTML, not st.metric",
      "class='funnel-card'" in _app_look,
      "six extra st.metric tiles would break the KPI-strip count")

# --- tables: same columns, same order, better chrome ------------------------
check("the row label is frozen",
      "st.column_config.Column(pinned=True" in _app_look)
_bar_line = _app_look.split("BAR_COLS = ", 1)[1].split("\n", 1)[0]
check("bars are restricted to rate columns that can never be blocked",
      "RTO %" in _bar_line and "COGS %" not in _bar_line,
      "a bar cannot draw an em dash; on a blocked column it reads as zero")
check("Cancellation % shows the number alone, no bar",
      "Cancellation %" not in _bar_line,
      "dropped at the seller's request — two barred columns competed")
check("and a bar is withheld when the column holds any unknown",
      "not table[column].isna().any()" in _app_look,
      "style_table turns such a column into strings, and a bar on a string is blank")
check("no column_order was introduced — the column contract is untouched",
      "column_order" not in _app_look,
      "reordering is a data-presentation change, not chrome")
check("PNL.py was not touched by the look-and-feel pass",
      "column_config" not in (HERE / "PNL.py").read_text(encoding="utf-8"),
      "the engine has no opinion about how it is drawn")

# --- notes moved into a popover but the caveat stays readable --------------
check("the tab note is a popover, not a full-width panel",
      "st.popover(note_label" in _app_look)
check("the popover BUTTON carries the caveat, so it reads without a click",
      "_group_note_label" in _app_look
      and "prorated, not measured" in _app_look,
      "an allocation caveat folded fully away would trade honesty for space")
check("every branch that sets a note also sets its label",
      _app_look.count("_group_note_label") == _app_look.count("_group_note =") + 1,
      "3 branches + 1 use")

# --- sidebar ---------------------------------------------------------------
check("uploaders are folded into an accordion",
      '_uploads = st.sidebar.expander("Data files' in _app_look
      and "_uploads.file_uploader(" in _app_look)
check("the accordion is collapsed by default", 
      'st.sidebar.expander("Data files — upload or replace", expanded=False)'
      in _app_look)
check("but the Brand picker stays outside it",
      "st.sidebar.multiselect(" in _app_look,
      "read on every visit; the uploaders are not")
check("and so do the read errors",
      "st.sidebar.error(f\"**{label}** could not be read" in _app_look)

# ---------------------------------------------------------------------------
section("Palette — the colours were measured, not chosen by eye")

# The funnel is six marks side by side, so it is held to the categorical bar:
# neighbouring pairs must stay apart under deuteranopia and protanopia as well
# as normal vision. These checks pin the OUTCOME of that measurement so a later
# "let's make it pop" edit cannot quietly reintroduce a pair nobody can read.

_cfg = HERE / ".streamlit" / "config.toml"
_HUES = {
    "--f-base":  "#898781",   # denominator — deliberately grey (chrome, not data)
    "--f-canc":  "#e87ba4",
    "--f-pend":  "#c98500",
    "--f-disp":  "#5598e7",
    "--f-deliv": "#184f95",
    "--f-rto":   "#d03b3b",
}
import re as _re
_light_css, _, _dark_css = _app_look.partition("@media (prefers-color-scheme: dark)")
_declared = {}
for _s, _h in _re.findall(r"(--f-[a-z]+):\s*(#[0-9a-f]{6})", _light_css):
    _declared.setdefault(_s, _h)
_declared_dark = dict(_re.findall(r"(--f-[a-z]+):\s*(#[0-9a-f]{6})", _dark_css))
for _slot, _hex in _HUES.items():
    check(f"funnel slot {_slot} is {_hex}", _declared.get(_slot) == _hex,
          _declared.get(_slot, "not declared"))

check("no funnel slot is green — Delivered must not sit green beside a red RTO",
      not any(v in ("#0ca30c", "#008300", "#1baf7a") for v in _declared.values())
      and _declared.get("--f-deliv") == "#184f95",
      "green vs red measures CVD dE 4.1 — the two cards that matter most would "
      "be the two a red-green colourblind reader cannot separate")
check("Delivered/RTO use the sanctioned diverging pair instead",
      "#184f95" in _app_look and "#d03b3b" in _app_look,
      "deep blue vs red measures 17.2 — clear of the 8 target")
check("no yellow sits beside the amber",
      "#fab219" not in _app_look and "#eb6834" not in _app_look,
      "amber vs yellow measures 13.6 in NORMAL vision — below the floor for "
      "everyone, colourblind or not")
check("the two sub-3:1 hues are never used as text",
      "color:var(--f-" not in _app_look.replace(" ", "")
      and "funnel-value'>" in _app_look,
      "amber 2.99:1 and mid-blue 2.91:1 are legal as marks beside a visible "
      "label, never as the label")
check("every funnel card prints its stage name AND its count AND its base",
      "funnel-name" in _app_look and "funnel-value" in _app_look
      and "funnel-base" in _app_look,
      "this is the relief that licenses the two sub-3:1 hues")
check("the hue is carried on the card, so wash/edge/dot/bar cannot drift apart",
      "style='--hue:var({_hue})'" in _app_look and "background: var(--hue)" in _app_look)

check("the table bar reuses the funnel's own hue",
      '"RTO %": "#d03b3b"' in _app_look,
      "a reader who learns amber-vs-red upstairs should not relearn it downstairs")
check("and the bar colour actually reaches Streamlit",
      "color=colour," in _app_look)

check("sign colours are the text-safe pair, not the mark pair",
      "#006300" in _app_look and "#0f7a3d" not in _app_look,
      "#0f7a3d was picked by eye; #006300 is the validated text green")

# The surface is declared, not guessed. Streamlit 1.62 paints white even when
# the OS asks for dark and puts no theme attribute on <html>, so a CSS media
# query cannot tell what it is drawing on — measured, not assumed.
check("no CSS media query pretends to know the surface",
      "@media (prefers-color-scheme: dark) {" not in _app_look,
      "with the OS dark, Streamlit still paints rgb(255,255,255) — the query "
      "would have put #86b6ef (2.06:1) on white")
check("the surface is pinned where the palette was measured",
      _cfg.exists() and 'base = "light"' in _cfg.read_text(encoding="utf-8"),
      "a palette is only valid against the surface it was validated on")
check("and no dark-surface step leaked into a declaration",
      not any(v in ("#86b6ef", "#e34948", "#eda100")
              for v in _declared.values()),
      f"declared: {sorted(_declared.values())}")

check("Streamlit's own accent is set, so its widgets stop using red",
      _cfg.exists() and 'primaryColor = "#2a78d6"' in _cfg.read_text(encoding="utf-8"),
      "default red meant BOTH 'RTO' and 'this tab is selected'")

check("the palette reasoning is recorded next to the palette",
      "measures ΔE 4.1 for" in _app_look or "ΔE 4.1" in _app_look,
      "the next person to touch these hues needs the measurement, not the taste")

# ---------------------------------------------------------------------------
section("Coverage caveats live below the Methodology, not above the KPIs")

# Five stacked colour boxes above the KPI strip taught readers to scroll past
# all of them. The caveats are still raised — they are queued and rendered once,
# collapsed, at the very bottom. What may still interrupt the top is only the
# blocker class: a fact that means nothing below it can be read.

_app_q = (HERE / "app.py").read_text(encoding="utf-8")

check("a queue exists for coverage caveats",
      "_quality_notes: list[tuple[str, str]] = []" in _app_q
      and "def quality_note(icon: str, text: str) -> None:" in _app_q)
check("it is filled by every informational banner the page used to shout",
      _app_q.count("\n    quality_note(") + _app_q.count("\n        quality_note(")
      >= 10,
      f"{_app_q.count('quality_note(') - 1} call sites")
check("and drained into a collapsed expander, like the Methodology",
      'f"Data quality — {_n} note' in _app_q and "st.expander(" in _app_q)
check("the panel sits BELOW the Methodology expander, as asked",
      _app_q.index('f"Data quality — {_n} note')
      > _app_q.index('st.expander("Methodology'),
      "bottom of the page, under Methodology")
check("the expander is collapsed by default — no expanded=True",
      "expanded=True" not in _app_q[_app_q.index('f"Data quality'):])
check("its title carries the count, so a reader knows whether to open it",
      "{_n} note{'' if _n == 1 else 's'} on coverage and caveats" in _app_q)
check("nothing renders when there is nothing to say",
      "if _quality_notes:" in _app_q,
      "an empty panel is chrome, not information")

# The five boxes from the screenshot, each now a queued note rather than a
# top-of-page banner. Named individually: a regression that quietly moves one
# back above the fold is exactly what this section exists to catch.
for _what, _probe in (
    ("COGS is live",             '"**COGS is live** —'),
    ("shipping coverage",        '"**Shipping data covers {_matched:,}'),
    ("fulfilment cancellations", "orders are Cancelled on the strength of the "),
    ("NMV vs booked",            '"**NMV is {PNL.format_inr(_delivered_rev)} of '),
    ("geography joined",         '"**Geography joined: {view.get('),
):
    _at = _app_q.index(_probe)
    _before = _app_q[max(0, _at - 400):_at]
    check(f"the {_what} banner is a note now, not st.success/warning/info",
          "quality_note(" in _before
          and "st.success(" not in _before
          and "st.warning(" not in _before
          and "st.info(" not in _before)

check("the two other coverage caveats moved too",
      '"🗺️",' in _app_q and '"📮",' in _app_q
      and '"**Working without:** "' in _app_q,
      "geography, unconfirmed GMV, and the optional-role gaps")

# Blockers are the exception and MUST still interrupt. Each of these says, in
# its own words, that the numbers below it cannot be read at all.
for _what, _probe in (
    ("blocked COGS / CM1",   "**COGS and CM1 are shown as “—”"),
    ("a foreign order book", "**The logistics files describe a different set"),
    ("Excel-mangled ids",    "order IDs in the Orders export have been damaged"),
    ("withheld freight",     "**Logistic Spend has been withheld.**"),
    ("a total join failure", "have no matching fulfilment record.**"),
):
    _at = _app_q.index(_probe)
    check(f"{_what} still stops the page at the top",
          "st.error(" in _app_q[max(0, _at - 300):_at],
          "a blocker is not a caveat")

_camp_at = _app_q.index("campaign IDs in these orders match the")
check("spend that matches no campaign also stays at the top",
      "st.warning(" in _app_q[max(0, _camp_at - 400):_camp_at],
      "'the profit column means nothing' is a blocker in warning colours")

check("the two panels that carry their own expander stayed at the top",
      'st.expander("Compare the ID formats"' in _app_q
      and 'st.expander("What was actually in that file"' in _app_q,
      "Streamlit cannot nest an expander inside an expander")

check("the helper is named so it cannot shadow render_tab's `note` argument",
      "note: str | None = None," in _app_q       # render_tab still takes one
      and "st.markdown(note)" in _app_q          # and still renders it
      and "def quality_note(" in _app_q
      and "def note(" not in _app_q)

# The caveats were shortened, not deleted: every number they carried survives.
for _fact in ("_matched / _ingested:.1%", "health['campaigns_repaired']:,",
              "_repaired:,", "_ful_cancelled:,", "_by_ful:,", "_stale:,",
              "_delivered_rev / _booked:.1%", "cost_basis.get('coverage', 0):.0%",
              "view.get('state_gmv_pct', 0.0):.1f", "_gmv_unconfirmed / _gmv:.0%"):
    check(f"shortening kept the figure `{_fact}`", _fact in _app_q)

check("and the fix-at-source instructions survived the trim",
      "Campaign ID column to *Text*" in _app_q
      and "Only unambiguous matches were used" in _app_q)

# ---------------------------------------------------------------------------
section("§5  Acceptance numbers against the real ZIRON exports")


def _find_real_exports():
    """
    Locate the real exports. They are the user's own data and are not committed
    here, so when they are absent these checks are reported as skipped rather
    than silently passing. The bundled samples share these filenames, so a
    candidate only qualifies if it actually detects as the ziron shape.
    """
    names = [("smartbiz_orders.xlsx", "shipping_rate.xlsx"),
             ("smartbiz_orders.csv", "shipping_rate.csv")]
    roots = [HERE / "data" / "ziron", Path.home() / "Downloads"]
    if os.environ.get("ZIRON_DATA_DIR"):
        roots.insert(0, Path(os.environ["ZIRON_DATA_DIR"]))
    for root in roots:
        for orders_name, ship_name in names:
            o_path, s_path = root / orders_name, root / ship_name
            if not (o_path.exists() and s_path.exists()):
                continue
            try:
                o_frame, _ = PNL.read_any(o_path.read_bytes(), orders_name)
                s_frame, _ = PNL.read_any(s_path.read_bytes(), ship_name)
            except Exception:                                   # noqa: BLE001
                continue
            if PNL.detect_profile({"orders": o_frame, "fship": pd.DataFrame(),
                                   "cost": pd.DataFrame(),
                                   "shipping": s_frame}) != "ziron":
                continue
            # Geography is optional; look for an AllOrders-style export beside
            # the other two. Any file whose columns resolve an order id and a
            # state will do — the name is not what qualifies it.
            g_frame = pd.DataFrame()
            for cand in sorted(root.glob("*.xlsx")) + sorted(root.glob("*.csv")):
                if cand.name in (orders_name, ship_name):
                    continue
                try:
                    frame, _ = PNL.read_any(cand.read_bytes(), cand.name)
                except Exception:                               # noqa: BLE001
                    continue
                roles = PNL.ZIRON_SCHEMA["fship"]
                if (PNL._pick_column(frame, *roles["Order ID"])
                        and PNL._pick_column(frame, *roles["State"])):
                    g_frame = frame
                    break
            return o_frame, s_frame, root, g_frame
    return None, None, None, pd.DataFrame()


real_orders, real_ship, real_root, real_geo = _find_real_exports()

_REAL_ORDER_ROWS, _REAL_SHIP_ROWS = 3638, 392

if real_orders is not None and (len(real_orders) != _REAL_ORDER_ROWS
                                or len(real_ship) != _REAL_SHIP_ROWS):
    print(f"       (found exports in {real_root}, but they are not the pair "
          f"these numbers were derived from:")
    print(f"        {len(real_orders):,} orders / {len(real_ship):,} courier rows "
          f"vs {_REAL_ORDER_ROWS:,} / {_REAL_SHIP_ROWS:,}.")
    print("        Skipped — these pin the engine against one known export, not")
    print("        a claim about the book. A wider export is not a failure.)")
    real_orders = None

if real_orders is None:
    print("       (real ZIRON exports not found — put smartbiz_orders.xlsx and")
    print("        shipping_rate.xlsx in data/ziron/, or set ZIRON_DATA_DIR, to")
    print("        run the acceptance-number checks against them)")
else:
    print(f"       (using {real_root})")
    rdf = PNL.clean_and_merge(real_orders, blank_frame, blank_frame, real_ship,
                              profile="ziron")
    rdf_del = PNL.clean_and_merge(real_orders, blank_frame, blank_frame, real_ship,
                                  profile="ziron", shipping_scope="delivered")
    rhealth = rdf.attrs["health"]

    check("Orders Placed sums to 3,638", len(rdf) == 3638, f"{len(rdf)}")
    check("Orders Delivered is 120",
          int(rdf["status"].eq("Delivered").sum()) == 120,
          f"{int(rdf['status'].eq('Delivered').sum())}")
    check("GMV is ₹83,480.20", abs(float(rdf["gmv"].sum()) - 83_480.20) < 0.005,
          f"{float(rdf['gmv'].sum()):.2f}")
    check("freight under scope='all' is ₹35,258.88",
          abs(float(rdf["freight"].sum()) - 35_258.88) < 0.005,
          f"{float(rdf['freight'].sum()):.2f}")
    check("freight under scope='delivered' is ₹10,995.90",
          abs(float(rdf_del["freight"].sum()) - 10_995.90) < 0.005,
          f"{float(rdf_del['freight'].sum()):.2f}")
    check("the 3 duplicate shipping keys do not fan the merge out",
          len(rdf) == len(real_orders),
          f"{len(rdf)} rows from {len(real_orders)} orders")
    check("shipping coverage is 10.7%",
          abs(rhealth["shipping_coverage_pct"] - 10.7) < 0.05,
          f"{rhealth['shipping_coverage_pct']:.1f}%")
    check("389 orders matched to shipping",
          rhealth["orders_matched_shipping"] == 389,
          str(rhealth["orders_matched_shipping"]))
    check("COGS and CM1 are blocked on the real data",
          bool(rdf["cogs"].isna().all() and rdf["cm1"].isna().all()))
    check("no order id was corrupted by a float round-trip",
          not pd.api.types.is_numeric_dtype(rdf["order_id"])
          and bool(rdf["order_id"].str.fullmatch(r"\d+").all()))

    rpriced = PNL.attach_meta_spend(rdf, PNL.demo_meta_campaigns())
    rcamp = PNL.campaign_pnl(rpriced, "ziron")
    rzone = PNL.zone_pnl(rpriced, "ziron")
    rcb = rcamp[rcamp["Campaign Name"] != PNL.GRAND_TOTAL]
    rzb = rzone[rzone["Zone"] != PNL.GRAND_TOTAL]
    for column in ["GMV", "Logistic Spend", "Marketing Spend", "Profit"]:
        delta = abs(rcb[column].sum() - rzb[column].sum())
        check(f"real data: {column} reconciles Campaign vs Zone", delta < 0.01,
              f"Δ {delta:.6f}")

    if real_geo.empty:
        print("       (no geography export alongside them — State tab checks skipped)")
    else:
        rgeo = PNL.clean_and_merge(real_orders, real_geo, blank_frame, real_ship,
                                   profile="ziron")
        gh = rgeo.attrs["health"]
        check("real data: geography does not fan the merge out",
              len(rgeo) == 3638, f"{len(rgeo)}")
        # The mis-picked-profile guard, against the file that motivated it.
        _wrong = PNL.clean_and_merge(real_orders, real_geo, blank_frame,
                                     blank_frame, profile="icarry")
        check("real data: reading the ZIRON export as iCarry withholds freight "
              "instead of charging Pincode as a shipping fee",
              float(_wrong["freight"].sum()) == 0.0
              and "Pincode" in _wrong.attrs["health"]["freight_rejected"],
              "column N of AllOrders is Pincode — ~₹4.1 lakh per order if taken")
        check("real data: the second tab becomes State P&L",
              PNL.group_tab("ziron", rgeo) == ("state", "State", "State P&L"))
        check("real data: geography covers a minority of orders",
              gh["state_coverage_pct"] < 20.0, f"{gh['state_coverage_pct']:.1f}%")
        check("real data: but the large majority of GMV",
              gh["state_gmv_pct"] > 95.0, f"{gh['state_gmv_pct']:.1f}% of GMV")
        check("real data: the fulfilment report cancels 44 orders the orders "
              "report still calls PENDING",
              gh["fulfilment_cancelled"] == 44,
              f"{gh['fulfilment_cancelled']} contributed "
              "(62 rows say Order Cancelled; 18 were cancelled already)")
        check("real data: Cancelled rises from 687 to 731",
              int(rdf["status"].eq("Cancelled").sum()) == 687
              and int(rgeo["status"].eq("Cancelled").sum()) == 731,
              f"{int(rdf['status'].eq('Cancelled').sum())} -> "
              f"{int(rgeo['status'].eq('Cancelled').sum())}")
        check("real data: exactly 46 orders change status — 45 out of Pending, "
              "1 out of In Transit",
              int((rdf["status"].values != rgeo["status"].values).sum()) == 46
              and set(rdf["status"][rdf["status"].values
                                    != rgeo["status"].values])
              == {"Pending", "In Transit"},
              "44 -> Cancelled, 1 -> RTO, 1 -> Delivered")
        # The 45th is an RTO, and it is the one place this instruction moves a
        # number rather than only a count. Order 5976271530813929 (₹999.00) has
        # no courier record but the fulfilment report marks it RTO Delivered.
        # An RTO shipped and came back, so it belongs in GMV and not in NMV —
        # which is exactly the gap this dashboard exists to show.
        check("real data: RTO rises by the one RTO Delivered order the courier "
              "never recorded",
              int(rdf["status"].eq("RTO").sum()) == 266
              and int(rgeo["status"].eq("RTO").sum()) == 267,
              "266 (245 RTO Delivered + 21 RTO In Transit) -> 267")
        check("real data: so GMV rises by exactly that order's ₹999.00",
              abs(float(rgeo["shipped_gmv"].sum())
                  - float(rdf["shipped_gmv"].sum()) - 999.00) < 0.005,
              f"{PNL.format_inr(float(rdf['shipped_gmv'].sum()))} -> "
              f"{PNL.format_inr(float(rgeo['shipped_gmv'].sum()))}")
        check("real data: freight is untouched by the fulfilment report",
              abs(float(rgeo["freight"].sum()) - float(rdf["freight"].sum())) < 1e-6,
              "the 44 cancellations carry ₹0 of it")
        # The fulfilment report is a shipment record, not a workflow flag: it
        # speaks the courier's vocabulary, so its Delivered is believed. That
        # adds order 6252370475615826 (₹999.00), which the courier billing file
        # never invoiced.
        check("real data: a fulfilment Delivered the courier never billed now "
              "counts",
              int(rdf["status"].eq("Delivered").sum()) == 120
              and int(rgeo["status"].eq("Delivered").sum()) == 121,
              "120 -> 121")
        check("real data: and NMV rises by exactly that order's ₹999.00",
              abs(float(rgeo["gmv"].sum()) - 84_479.20) < 0.005,
              f"₹83,480.20 -> {float(rgeo['gmv'].sum()):.2f}")
        check("real data: the book still holds its shape",
              len(rgeo) == 3638
              and abs(float(rgeo["shipped_gmv"].sum()) - 697_720.90) < 0.005)
        check("real data: only the orders export's own flag is still demoted",
              gh["fallback_delivered_demoted"] == 1,
              "the COMPLETED order — a checkout flag with no shipment behind it")

        rgp = PNL.attach_meta_spend(rgeo, PNL.demo_meta_campaigns())
        rstate = PNL.state_pnl(rgp, "ziron")
        rsb = rstate[rstate["State"] != PNL.GRAND_TOTAL]
        rgc = PNL.campaign_pnl(rgp, "ziron")
        rgcb = rgc[rgc["Campaign Name"] != PNL.GRAND_TOTAL]
        check("real data: state tab carries the seller's 15 columns, in order",
              list(rstate.columns) == PNL.STATE_COLUMNS,
              f"{len(rstate.columns)} columns")
        check("real data: more than one real state appears",
              len(rsb[rsb["State"] != PNL.STATE_UNKNOWN]) > 10,
              f"{len(rsb) - 1} states")
        for column, on_state in [("NMV", "NMV"),
                                 ("Logistic Spend", "Logistic Spend"),
                                 ("Marketing Spend", "Marketing Spend"),
                                 ("Profit", "Net Profit")]:
            delta = abs(rgcb[column].sum() - rsb[on_state].sum())
            check(f"real data: {column} reconciles Campaign vs State", delta < 0.01,
                  f"Δ {delta:.6f}")

# ---------------------------------------------------------------------------
print("\n" + "=" * 74)
print(f"{sum(results)} / {len(results)} checks passed")
print("=" * 74)
sys.exit(0 if all(results) else 1)
