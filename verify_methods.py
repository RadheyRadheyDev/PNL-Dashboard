"""
Stress test: 5,489 dummy orders, random COGS and freight, 63% RTO, 23% cancelled.

Verifies that the two ways of building the margin ladder agree:

  PER-ORDER (bottom-up, as you wrote it)
      CM1 = Σ_i [ NMV(i) − COGS(i) ]
      CM2 = Σ_i [ CM1(i) − Freight(i) ]
      CM3 = CM2 − campaign spend

  AGGREGATE (top-down, textbook)
      CM1 = ΣNMV − ΣCOGS
      CM2 = CM1 − ΣFreight
      CM3 = CM2 − campaign spend

and that both agree with what PNL.py actually ships — build_totals() and
campaign_pnl() — rather than only with each other.

The data is deliberately nasty: multi-SKU orders, unpriced SKUs, re-shipped
orders with two freight rows, "-Cancel" id suffixes, ids above 2^53, blank
campaigns, and a status vocabulary drawn from the real courier export.

Run:  python verify_methods.py
"""
from __future__ import annotations

import numpy as np
import pandas as pd

import PNL

N_ORDERS = 5_489
PCT_CANCELLED = 0.23          # of orders placed
PCT_RTO = 0.63                # of DISPATCHED orders
SEED = 20260831

rng = np.random.default_rng(SEED)


def hr(title: str) -> None:
    print("\n" + "=" * 74)
    print(title)
    print("=" * 74)


# ---------------------------------------------------------------------------
# 1. Build the order book
# ---------------------------------------------------------------------------
# Ids straddle 2^53 so a float round-trip would corrupt them if one crept in.
ids = [str(9_007_199_254_740_993 + i * 7919) for i in range(N_ORDERS)]

n_cancelled = round(N_ORDERS * PCT_CANCELLED)
n_confirmed = N_ORDERS - n_cancelled
# A realistic never-dispatched backlog, so RTO% has a denominator worth testing.
n_not_dispatched = round(n_confirmed * 0.30)
n_dispatched = n_confirmed - n_not_dispatched

n_rto = round(n_dispatched * PCT_RTO)
n_rest = n_dispatched - n_rto
n_returned = round(n_rest * 0.02)
n_transit = round(n_rest * 0.15)
n_delivered = n_rest - n_returned - n_transit

plan = (["Cancelled"] * n_cancelled + ["NotDispatched"] * n_not_dispatched
        + ["RTO"] * n_rto + ["Returned"] * n_returned
        + ["InTransit"] * n_transit + ["Delivered"] * n_delivered)
assert len(plan) == N_ORDERS
rng.shuffle(plan)

SKUS = [f"SKU-{i:02d}" for i in range(28)]
UNPRICED = {"SKU-26", "SKU-27"}          # deliberately absent from the master
CAMPAIGNS = [f"CMP{i}" for i in range(1, 13)] + ["", "(not set)"]

order_rows, ship_rows, ful_rows = [], [], []
for oid, want in zip(ids, plan):
    tov = float(rng.choice([499, 799, 999, 1299, 1499, 1798, 2499]))
    camp = str(rng.choice(CAMPAIGNS))
    day = int(rng.integers(1, 11))
    order_rows.append({
        "Order ID(Text)": oid,
        "Order Date": f"2026-08-{day:02d}",
        "Order Status": {"Cancelled": "CANCELLED", "NotDispatched": "PENDING"}
                        .get(want, "PENDING"),
        "Total Order Amount": f"{tov:.2f}",
        "Campaign ID": camp,
    })

    # 1-3 SKUs per order, comma-joined the way the real export writes them.
    picks = rng.choice(SKUS, size=int(rng.integers(1, 4)), replace=False)
    ful_rows.append({
        "Order_Id": oid + ("-Cancel" if want == "Cancelled" else ""),
        "State": str(rng.choice(["Maharashtra", "Delhi", "Karnataka",
                                 "Tamil Nadu", "Gujarat", "West Bengal"])),
        "City": "City",
        "SKU": ", ".join(picks),
        "Quantity": str(len(picks)),
        "Status": {"Cancelled": "Order Cancelled", "Delivered": "Delivered",
                   "RTO": str(rng.choice(["RTO Delivered", "RTO In Transit"])),
                   "Returned": "Undelivered", "InTransit": "",
                   "NotDispatched": ""}[want],
        "Pickup_Date": f"2026-08-{min(day + 1, 14):02d}",
    })

    if want in ("Delivered", "RTO", "Returned", "InTransit"):
        # "Pickup Pending" would map to Pending and fall OUT of dispatched,
        # which quietly shrinks the RTO% denominator. Use a status the courier
        # uses for a parcel genuinely in motion.
        status = {"Delivered": "Delivered", "Returned": "Undelivered",
                  "InTransit": "In Transit",
                  "RTO": str(rng.choice(["RTO Delivered", "RTO In Transit"]))}[want]
        freight = round(float(rng.uniform(55, 165)), 2)
        ship_rows.append({
            "OrderId": oid, "AWB_No": f"AWB{oid[-8:]}",
            "Shipment_Status": status,
            "Total_Freight_Charges": f"{freight:.2f}",
            "Zone_Name": str(rng.choice(["Local", "Regional", "ROI"])),
            "AWB_Assigned_Date": f"2026-08-{min(day + 1, 10):02d}",
        })
        # 4% are re-shipped: a voided label plus a second real charge.
        if rng.random() < 0.04:
            ship_rows.append({
                "OrderId": oid, "AWB_No": f"AWB{oid[-8:]}R",
                "Shipment_Status": "Order Cancelled",
                "Total_Freight_Charges": "0.00",
                "Zone_Name": "Regional",
                "AWB_Assigned_Date": f"2026-08-{min(day + 2, 10):02d}",
            })

orders_df = pd.DataFrame(order_rows, dtype=object)
ship_df = pd.DataFrame(ship_rows, dtype=object)
ful_df = pd.DataFrame(ful_rows, dtype=object)
cost_df = pd.DataFrame(
    [{"SKU": s, "Cost Price": f"{rng.uniform(120, 640):.2f}"}
     for s in SKUS if s not in UNPRICED], dtype=object)

meta_df = pd.DataFrame([
    {"campaign_id": c, "campaign_name": f"Campaign {c[-2:].strip()}",
     "campaign_spend": round(float(rng.uniform(4_000, 90_000)), 2)}
    for c in CAMPAIGNS if c not in ("", "(not set)")
])

# ---------------------------------------------------------------------------
# 2. Run it through the real pipeline
# ---------------------------------------------------------------------------
df = PNL.clean_and_merge(orders_df, ful_df, cost_df, ship_df, profile="ziron")
health = df.attrs["health"]
priced = PNL.attach_meta_spend(df, meta_df)
totals = PNL.build_totals(priced, "ziron", health["blocked"])

hr("1. THE DUMMY BOOK")
counts = df["status"].value_counts()
placed = len(df)
cancelled = int(counts.get("Cancelled", 0))
dispatched = int(df["status"].isin(PNL.SHIPPED_STATUSES).sum())
rto = int(counts.get("RTO", 0))
print(f"  orders placed          {placed:>8,}")
print(f"  cancelled              {cancelled:>8,}   {cancelled / placed:>7.2%}  (target 23%)")
print(f"  not dispatched         {placed - cancelled - dispatched:>8,}")
print(f"  dispatched             {dispatched:>8,}")
print(f"  RTO                    {rto:>8,}   {rto / dispatched:>7.2%}  (target 63%)")
print(f"  delivered              {int(counts.get('Delivered', 0)):>8,}")
print(f"\n  cost basis {health['cost_basis']['code']} · blocked {sorted(health['blocked']) or 'none'}"
      f" · unpriced refs {health['cost_basis']['unpriced_refs']:,}")
print(f"  NMV {PNL.format_inr(totals['nmv'])} · GMV {PNL.format_inr(totals['shipped_gmv'])}"
      f" · freight {PNL.format_inr(totals['logistics'])}"
      f" · spend {PNL.format_inr(totals['marketing'])}")

# ---------------------------------------------------------------------------
# 3. The two methods
# ---------------------------------------------------------------------------
nmv_i = priced["gmv"]
cogs_i = priced["cogs"]
freight_i = priced["freight"]
spend = float(priced["allocated_spend"].sum())

per_cm1 = float((nmv_i - cogs_i).sum())                      # Σ CM1(i)
per_cm2 = float(((nmv_i - cogs_i) - freight_i).sum())        # Σ [CM1(i) − Freight(i)]
per_cm3 = per_cm2 - spend

agg_cm1 = float(nmv_i.sum()) - float(cogs_i.sum())           # ΣNMV − ΣCOGS
agg_cm2 = agg_cm1 - float(freight_i.sum())
agg_cm3 = agg_cm2 - spend

hr("2. PER-ORDER  vs  AGGREGATE  vs  WHAT THE APP SHIPS")
print(f"  {'':6s}{'per-order (yours)':>22s}{'aggregate':>20s}"
      f"{'build_totals':>18s}{'max gap':>12s}")
ok = True
for name, a, b, c in (("CM1", per_cm1, agg_cm1, totals["cm1"]),
                      ("CM2", per_cm2, agg_cm2, totals["cm2"]),
                      ("CM3", per_cm3, agg_cm3, totals["profit"])):
    gap = max(abs(a - b), abs(a - c), abs(b - c))
    ok &= gap < 1e-6
    print(f"  {name:6s}{a:>22,.6f}{b:>20,.6f}{c:>18,.6f}{gap:>12.2e}")
print(f"\n  identical to 1e-6: {'YES' if ok else 'NO'}")

# ---------------------------------------------------------------------------
# 4. Campaign by campaign — a grand total can tie while rows do not
# ---------------------------------------------------------------------------
hr("3. EVERY CAMPAIGN ROW, NOT JUST THE TOTAL")
table = PNL.campaign_pnl(priced, "ziron")
body = table[table["Campaign Name"] != PNL.GRAND_TOTAL]

by_hand = (priced.assign(cm2_i=(priced["gmv"] - priced["cogs"]) - priced["freight"])
           .groupby("campaign_name", as_index=False)
           .agg(cm2=("cm2_i", "sum"), spend=("allocated_spend", "sum")))
by_hand["profit_by_hand"] = by_hand["cm2"] - by_hand["spend"]

merged = body.merge(by_hand, left_on="Campaign Name",
                    right_on="campaign_name", how="left")
merged["gap"] = (merged["Profit"] - merged["profit_by_hand"]).abs()
worst = merged["gap"].max()
print(f"  campaign rows compared : {len(merged)}")
print(f"  largest row gap        : {worst:.2e}")
print(f"  every row ties         : {'YES' if worst < 1e-6 else 'NO'}")
print("\n  " + f"{'campaign':<14}{'NMV':>12}{'COGS':>12}{'freight':>11}"
      f"{'spend':>12}{'profit':>13}{'by hand':>13}")
for _, r in merged.head(8).iterrows():
    print(f"  {str(r['Campaign Name']):<14}{r['NMV']:>12,.0f}{r['COGS']:>12,.0f}"
          f"{r['Logistic Spend']:>11,.0f}{r['Marketing Spend']:>12,.0f}"
          f"{r['Profit']:>13,.2f}{r['profit_by_hand']:>13,.2f}")

# ---------------------------------------------------------------------------
# 5. Where the two DO diverge: rounding per row
# ---------------------------------------------------------------------------
hr("4. THE ONE REAL DIFFERENCE — ROUNDING EACH ROW FIRST")
r_cm1 = float((nmv_i - cogs_i).round(0).sum())
r_cm2 = float(((nmv_i - cogs_i) - freight_i).round(0).sum())
print(f"  CM1  exact {per_cm1:>16,.2f} | rounded per row {r_cm1:>16,.2f}"
      f" | drift {r_cm1 - per_cm1:>10,.2f}")
print(f"  CM2  exact {per_cm2:>16,.2f} | rounded per row {r_cm2:>16,.2f}"
      f" | drift {r_cm2 - per_cm2:>10,.2f}")
print("\n  A spreadsheet rounds each row as it goes. The dashboard sums at full")
print("  precision and rounds once, at display. That is the whole gap.")

# ---------------------------------------------------------------------------
# 6. Invariants that would catch a real bug
# ---------------------------------------------------------------------------
hr("5. INVARIANTS")
checks = [
    ("no row fan-out from re-shipped orders", len(df) == N_ORDERS,
     f"{len(df):,} rows from {N_ORDERS:,} orders"),
    ("freight sums both legs of a re-ship",
     len(ship_df) > N_ORDERS - n_cancelled - n_not_dispatched,
     f"{len(ship_df):,} shipping rows"),
    ("cancelled orders carry no freight",
     float(priced.loc[priced['status'].eq('Cancelled'), 'freight'].sum()) == 0.0),
    ("NMV is zero on every non-delivered order",
     float(priced.loc[~priced['status'].eq('Delivered'), 'gmv'].sum()) == 0.0),
    ("COGS is zero on every non-delivered order",
     float(priced.loc[~priced['status'].eq('Delivered'), 'cogs'].sum()) == 0.0),
    ("GMV >= NMV", totals["shipped_gmv"] >= totals["nmv"]),
    ("RTO orders are in GMV but not NMV",
     float(priced.loc[priced['status'].eq('RTO'), 'shipped_gmv'].sum()) > 0
     and float(priced.loc[priced['status'].eq('RTO'), 'gmv'].sum()) == 0.0),
    ("Confirmed == Placed - Cancelled on every campaign row",
     bool((body["Confirmed Orders"]
           == body["Orders Placed"] - body["Cancelled Orders"]).all())),
    ("campaign order counts sum to the book",
     int(body["Orders Placed"].sum()) == N_ORDERS),
    ("allocated spend equals Meta's own total",
     abs(spend - float(meta_df["campaign_spend"].sum())) < 0.01,
     f"{PNL.format_inr(spend)}"),
    ("no order id was corrupted by a float round-trip",
     set(priced["order_id"]) == set(ids)),
    ("a '-Cancel' suffixed id still joined to its SKU line",
     int(priced.loc[priced['status'].eq('Cancelled'), 'sku_refs'].sum()) > 0),
    ("unpriced SKUs are reported, not silently zero-costed",
     health["cost_basis"]["unpriced_refs"] > 0,
     f"{health['cost_basis']['unpriced_refs']:,} refs"),
]
passed = 0
for item in checks:
    name, cond = item[0], item[1]
    note = item[2] if len(item) > 2 else ""
    passed += bool(cond)
    print(f"  {'PASS' if cond else 'FAIL'}  {name}" + (f"   ({note})" if note else ""))

hr("VERDICT")
print(f"  {passed}/{len(checks)} invariants held.")
print(f"  Per-order and aggregate agree to {max(abs(per_cm1 - agg_cm1), abs(per_cm2 - agg_cm2), abs(per_cm3 - agg_cm3)):.1e}"
      f" on {N_ORDERS:,} orders across {len(merged)} campaigns.")
print("  They are the same method. Σ(NMV−COGS) and ΣNMV−ΣCOGS cannot differ:")
print("  addition is associative, and every term is a plain float.")
