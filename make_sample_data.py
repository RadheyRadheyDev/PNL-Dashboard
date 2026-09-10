"""
Generate the four sample CSVs into streamlit/data/.

Seeded, so the numbers are identical on every machine and the acceptance
checks are reproducible.

The data is deliberately messy in exactly the ways real exports are (spec §3):
comma-separated SKU/Qty pairs, `-Cancel` suffixes on cancelled order ids,
`(not set)` and blank campaign ids, a duplicate cost row, a padded SKU,
multi-line freight, and RTO orders carrying two freight legs.

    python3 make_sample_data.py
"""

from __future__ import annotations

import random
from pathlib import Path

import numpy as np
import pandas as pd

SEED = 20260829
N_ORDERS = 250
DATA_DIR = Path(__file__).resolve().parent / "data"

# 7 paid campaigns; ids match PNL.demo_meta_campaigns() exactly.
CAMPAIGN_IDS = [
    "23856120938410234", "23856120938410235", "23856120938410236",
    "23856120938410237", "23856120938410238", "23856120938410239",
    "23856120938410240",
]
_CAMPAIGN_WEIGHTS = np.array([0.20, 0.14, 0.16, 0.12, 0.11, 0.09, 0.08])
CAMPAIGN_WEIGHTS = _CAMPAIGN_WEIGHTS / _CAMPAIGN_WEIGHTS.sum()

# 18 cities across 14 states.
GEOGRAPHY = [
    ("Mumbai", "Maharashtra"), ("Pune", "Maharashtra"), ("Nagpur", "Maharashtra"),
    ("Delhi", "Delhi"), ("Bengaluru", "Karnataka"), ("Mysuru", "Karnataka"),
    ("Chennai", "Tamil Nadu"), ("Coimbatore", "Tamil Nadu"),
    ("Hyderabad", "Telangana"), ("Ahmedabad", "Gujarat"), ("Surat", "Gujarat"),
    ("Jaipur", "Rajasthan"), ("Lucknow", "Uttar Pradesh"), ("Kolkata", "West Bengal"),
    ("Bhopal", "Madhya Pradesh"), ("Patna", "Bihar"), ("Kochi", "Kerala"),
    ("Chandigarh", "Punjab"),
]
GEO_WEIGHTS = np.array(
    [14, 8, 3, 12, 11, 2, 7, 2, 6, 5, 3, 4, 5, 6, 3, 3, 4, 2], dtype=float
)
GEO_WEIGHTS /= GEO_WEIGHTS.sum()

# SKU catalogue: (sku, selling price, cost price)
CATALOGUE = [
    ("SB-TEE-BLK-M", 899, 248), ("SB-TEE-WHT-L", 899, 248),
    ("SB-HDY-GRY-M", 1899, 742), ("SB-HDY-NVY-L", 1899, 742),
    ("SB-JGR-BLK-M", 1499, 566), ("SB-JGR-OLV-XL", 1499, 566),
    ("SB-SOCK-3PK", 499, 132), ("SB-CAP-BLK-OS", 699, 191),
    ("SB-SHRT-CHK-M", 1299, 498), ("SB-PLO-MRN-L", 1099, 402),
    ("SB-SWT-BEI-M", 1699, 655), ("GIFT-WRAP", 99, 22),
]

# Status mix: ~60% delivered, ~16% RTO, ~11% cancelled, remainder split.
STATUS_MIX = {
    "Delivered": 0.60,
    "RTO": 0.16,
    "Cancelled": 0.11,
    "Returned": 0.05,
    "In Transit": 0.05,
    "Pending": 0.03,
}

# Raw spellings written to the CSV, so the normaliser has real work to do.
STATUS_SPELLINGS = {
    "Delivered": ["Delivered", "delivered ", "DELIVERED", " Delivered"],
    "RTO": ["RTO", "rto", "RTO Delivered", "Return to Origin"],
    "Cancelled": ["Cancelled", "cancelled", "CANCELLED"],
    "Returned": ["Returned", "returned", "Return"],
    "In Transit": ["In Transit", "in transit", "In-Transit", "Shipped"],
    "Pending": ["Pending", "pending", "Not Dispatched", "not dispatched"],
}


def main() -> None:
    rng = random.Random(SEED)
    nprng = np.random.default_rng(SEED)
    DATA_DIR.mkdir(parents=True, exist_ok=True)

    statuses = list(STATUS_MIX)
    status_probs = np.array([STATUS_MIX[s] for s in statuses])
    status_probs /= status_probs.sum()

    order_rows, fship_rows, freight_rows = [], [], []
    start = pd.Timestamp("2023-10-01")

    for i in range(N_ORDERS):
        order_id = f"SB{104200 + i}"
        order_date = (start + pd.Timedelta(days=int(nprng.integers(0, 31)))).date()
        status = str(nprng.choice(statuses, p=status_probs))

        # --- campaign attribution: ~22% organic, split between blank and (not set)
        roll = rng.random()
        if roll < 0.12:
            campaign = "(not set)"
        elif roll < 0.22:
            campaign = ""
        else:
            campaign = str(nprng.choice(CAMPAIGN_IDS, p=CAMPAIGN_WEIGHTS))

        payment = "COD" if rng.random() < 0.62 else "Prepaid"
        order_rows.append({
            "Order ID": order_id,
            "Order Date": order_date,
            "Campaign ID": campaign,
            "Payment Mode": payment,
        })

        # --- basket: 1-3 distinct SKUs, comma-joined into one fship row
        n_items = 1 if rng.random() < 0.58 else (2 if rng.random() < 0.78 else 3)
        basket = rng.sample(CATALOGUE, n_items)
        skus = [b[0] for b in basket]
        qtys = [1 if rng.random() < 0.8 else rng.randint(2, 3) for _ in basket]
        tov = sum(price * q for (_, price, _), q in zip(basket, qtys))

        city, state = GEOGRAPHY[int(nprng.choice(len(GEOGRAPHY), p=GEO_WEIGHTS))]

        # Cancelled orders carry the -Cancel suffix in the fship export.
        fship_order_id = order_id
        if status == "Cancelled":
            fship_order_id = order_id + ("-Cancel" if rng.random() < 0.7 else "-cancel")

        # Comma spacing is inconsistent in the real export; mirror that.
        joiner = ", " if rng.random() < 0.7 else ","
        fship_rows.append({
            "Order ID": fship_order_id,
            "SKU": joiner.join(skus),
            "Qty": joiner.join(str(q) for q in qtys),
            "Status": rng.choice(STATUS_SPELLINGS[status]),
            "Total_Order_Value": tov,
            "City": city,
            "State": state,
        })

        # --- freight: none for cancelled; base + surcharges; RTO pays twice
        if status != "Cancelled":
            base = int(nprng.integers(58, 168))
            freight_rows.append({
                "OrderId": order_id,
                "Charge_Type": "Base Freight",
                "Total_Freight_Charges": base,
            })
            if rng.random() < 0.75:
                freight_rows.append({
                    "OrderId": order_id,
                    "Charge_Type": "Fuel Surcharge",
                    "Total_Freight_Charges": int(round(base * rng.uniform(0.10, 0.20))),
                })
            if payment == "COD" and rng.random() < 0.55:
                freight_rows.append({
                    "OrderId": order_id,
                    "Charge_Type": "COD Fee",
                    "Total_Freight_Charges": int(nprng.integers(25, 45)),
                })
            if status in ("RTO", "Returned"):
                # The return leg is a second, real charge - this is what makes
                # RTO orders cost more than delivered ones.
                freight_rows.append({
                    "OrderId": order_id,
                    "Charge_Type": "RTO Return Leg",
                    "Total_Freight_Charges": int(round(base * rng.uniform(0.85, 1.05))),
                })

    orders_df = pd.DataFrame(order_rows)
    fship_df = pd.DataFrame(fship_rows)
    freight_df = pd.DataFrame(freight_rows)

    # --- cost master, with the messiness from spec §3 ----------------------
    cost_rows = [{"SKU": sku, "Cost Price": cost} for sku, _, cost in CATALOGUE]
    cost_rows.append({"SKU": " GIFT-WRAP ", "Cost Price": 22})        # padded value
    cost_rows.append({"SKU": "SB-TEE-BLK-M", "Cost Price": 999})      # duplicate, must lose
    cost_rows.append({"SKU": "SB-BELT-BRN-OS", "Cost Price": 310})    # never ordered
    cost_df = pd.DataFrame(cost_rows)

    orders_df.to_csv(DATA_DIR / "smartbiz_orders.csv", index=False)
    fship_df.to_csv(DATA_DIR / "fship_status.csv", index=False)
    cost_df.to_csv(DATA_DIR / "sku_cost_price.csv", index=False)
    freight_df.to_csv(DATA_DIR / "shipping_rate.csv", index=False)

    print(f"Sample data written to {DATA_DIR}")
    print(f"  smartbiz_orders.csv  {len(orders_df):>5} rows")
    print(f"  fship_status.csv     {len(fship_df):>5} rows")
    print(f"  sku_cost_price.csv   {len(cost_df):>5} rows  (1 duplicate, 1 padded)")
    print(f"  shipping_rate.csv    {len(freight_df):>5} rows  "
          f"({len(freight_df) / max(len(fship_df), 1):.1f} charge lines per order)")
    mix = fship_df["Status"].str.strip().str.lower().value_counts()
    print("\n  raw status spellings emitted:")
    for label, count in mix.items():
        print(f"    {label:<18} {count:>4}")


if __name__ == "__main__":
    main()
