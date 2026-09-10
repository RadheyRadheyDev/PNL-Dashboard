"""
SAMPLE — proposed dashboard changes, shown side by side with what is there now.

This file changes NOTHING. app.py and PNL.py are untouched; this reads the same
data through the same PNL engine and renders alternative chrome so the two can
be compared before anything is committed.

    streamlit run sample_redesign.py --server.port 8502

Every panel is labelled with a verdict:

    KEEP     — recommended, works on this data, no new dependency
    CAUTION  — works, but the data has a catch that has to be said out loud
    AGAINST  — recommended against, with the reason and what to do instead

Charts are Altair, which ships inside Streamlit. Nothing new to install.
"""

from __future__ import annotations

import pathlib

import altair as alt
import pandas as pd
import streamlit as st

import PNL

st.set_page_config(page_title="Sample — proposed changes", layout="wide")

HERE = pathlib.Path(__file__).parent
GOOD, BAD, INK, MUTE = "#0f7a3d", "#d03b3b", "#1f2933", "#8a94a6"


def verdict(kind: str, text: str) -> None:
    """A labelled note. **bold** and `code` are honoured inside the HTML box."""
    import re

    colour = {"KEEP": GOOD, "CAUTION": "#b26a00", "AGAINST": BAD}[kind]
    body = re.sub(r"\*\*(.+?)\*\*", r"<b style='color:#1f2933'>\1</b>", text)
    body = re.sub(
        r"`(.+?)`",
        r"<code style='background:rgba(128,128,128,.13);padding:0 .25em;"
        r"border-radius:3px'>\1</code>", body)
    st.markdown(
        f"<div style='border-left:3px solid {colour};padding:.35rem .7rem;"
        f"margin:.2rem 0 .9rem 0;font-size:.82rem;color:{MUTE};"
        f"line-height:1.5'>"
        f"<b style='color:{colour}'>{kind}</b> &nbsp;{body}</div>",
        unsafe_allow_html=True,
    )


# ---------------------------------------------------------------------------
# Data — the real exports, through the real engine
# ---------------------------------------------------------------------------

@st.cache_data(show_spinner="Reading the exports…")
def load():
    def read(name):
        path = HERE / "real" / name
        if not path.exists():
            path = HERE / "data" / "ziron" / name
        return PNL.read_any(path.read_bytes(), path.name)[0]

    orders = read("smartbiz_orders.xlsx")
    ship = read("shipping_rate.xlsx")
    geo = read("AllOrders.xlsx")
    frame = PNL.clean_and_merge(orders, geo, pd.DataFrame(), ship, profile="ziron")
    health = dict(frame.attrs.get("health", {}))
    frame = PNL.attach_meta_spend(frame, None)
    frame.attrs["health"] = health
    return frame, health


order_df, health = load()
blocked = health.get("blocked")
dates = pd.to_datetime(order_df["order_date"], errors="coerce")


# ---------------------------------------------------------------------------
# §4.1  Sidebar accordion
# ---------------------------------------------------------------------------

st.sidebar.title("Data sources")
st.sidebar.selectbox("Which aggregator produced these files?",
                     ["Fship / 4-file", "iCarry / 3-file"])
st.sidebar.caption("The aggregator stays outside the accordion on purpose — it "
                   "decides how many uploaders there are, so hiding it hides "
                   "the reason the sidebar looks the way it does.")

with st.sidebar.expander("Data ingestion & uploads", expanded=False):
    for label in ("Orders", "Fulfilment", "SKU costs", "Freight"):
        st.file_uploader(label, type=["csv", "xlsx", "xls"], key=f"up_{label}")
    st.caption("Four uploaders, four help icons and four size captions — about "
               "620px of sidebar — now one row until it is needed.")

st.sidebar.divider()
st.sidebar.subheader("Filters")
lo, hi = dates.min().date(), dates.max().date()
picked = st.sidebar.date_input("Order date range", value=(lo, hi),
                               min_value=lo, max_value=hi)
start, end = (picked if isinstance(picked, tuple) and len(picked) == 2 else (lo, hi))

mask = dates.dt.date.between(start, end)
filtered = order_df.loc[mask].copy()
filtered.attrs["health"] = health
prior_len = (pd.Timestamp(end) - pd.Timestamp(start)).days + 1
prior_end = pd.Timestamp(start) - pd.Timedelta(days=1)
prior_start = prior_end - pd.Timedelta(days=prior_len - 1)
prior = order_df.loc[dates.dt.date.between(prior_start.date(), prior_end.date())].copy()
prior.attrs["health"] = health

totals = PNL.build_totals(filtered, "ziron", blocked)
prior_totals = PNL.build_totals(prior, "ziron", blocked) if len(prior) else None
prior_partial = len(prior) == 0 or prior_start.date() < lo

st.title("Sample — proposed changes")
st.caption(
    f"Real ZIRON exports · {len(order_df):,} orders · {lo} to {hi}. "
    "Nothing here is wired into the live dashboard."
)

# ---------------------------------------------------------------------------
# §1.2  Funnel micro-cards
# ---------------------------------------------------------------------------

st.subheader("1.2 · Funnel micro-cards")
verdict("KEEP", "Replaces the two caption lines under the title. Each stage "
                "shows its own count and its conversion off the stage before "
                "it, so the drop-off reads in one pass instead of being "
                "reconstructed from a sentence.")

# (label, value, base value, what the base is called). The base is named
# explicitly rather than inferred from the card to its left — RTO's denominator
# is Dispatched, not the Delivered card beside it, and a funnel that mislabels
# its own denominator is worse than the sentence it replaced.
_stages = [
    ("Orders placed", totals["orders"], totals["orders"], None),
    ("Confirmed", totals["confirmed"], totals["orders"], "orders placed"),
    ("Dispatched", totals["dispatched"], totals["confirmed"], "confirmed"),
    ("Delivered", totals["delivered"], totals["dispatched"], "dispatched"),
    ("RTO", totals["rto"], totals["dispatched"], "dispatched"),
]
cols = st.columns(len(_stages))
for col, (name, value, base, base_name) in zip(cols, _stages):
    pct = (value / base * 100.0) if base else None
    is_rto = name == "RTO"
    col.markdown(
        f"<div style='border:1px solid rgba(128,128,128,.22);border-radius:8px;"
        f"padding:.6rem .75rem'>"
        f"<div style='font-size:.72rem;color:{MUTE};text-transform:uppercase;"
        f"letter-spacing:.04em'>{name}</div>"
        f"<div style='font-size:1.5rem;font-weight:650;"
        f"color:{BAD if is_rto else INK};line-height:1.25'>{value:,}</div>"
        f"<div style='height:4px;background:rgba(128,128,128,.16);"
        f"border-radius:2px;margin:.35rem 0 .25rem 0'>"
        f"<div style='height:4px;width:{min(pct or 0.0, 100):.1f}%;"
        f"border-radius:2px;background:{BAD if is_rto else GOOD}'></div></div>"
        f"<div style='font-size:.72rem;color:{MUTE}'>"
        + (f"{pct:.1f}% of {base_name}" if base_name else "the whole book")
        + "</div></div>",
        unsafe_allow_html=True,
    )

with st.popover("What this replaces"):
    st.caption(
        f"{totals['orders']:,} orders · {totals['cancelled']:,} cancelled · "
        f"{totals['not_dispatched']:,} not dispatched · "
        f"**{totals['dispatched']:,} dispatched** → {totals['delivered']:,} "
        f"delivered ({totals['delivery_rate']:.1f}%) · {totals['rto']:,} RTO "
        f"({totals['rto_rate']:.1f}%)"
    )

st.divider()

# ---------------------------------------------------------------------------
# §1.1 / §1.3  KPI strip
# ---------------------------------------------------------------------------

st.subheader("1.1 · Period-over-period deltas  ·  1.3 · the CM2 / Profit pair")

if prior_partial:
    verdict("CAUTION",
            f"There is no complete prior window to compare against — "
            f"{prior_start.date()} to {prior_end.date()} falls outside the "
            f"exports, which start {lo}. The delta must render “—”, never 0%. "
            "A comparison against a partial month is worse than no comparison: "
            "June here holds 103 orders because it is one day, and against "
            "July's 2,342 that reads as a 96% collapse.")
else:
    verdict("KEEP",
            f"Comparing against {prior_start.date()} → {prior_end.date()}, the "
            f"previous {prior_len}-day window. Note it is drawn from OUTSIDE "
            "the date filter — that is the only way a delta can exist, and it "
            "has to be said on the page rather than implied.")


def delta_of(key):
    if prior_partial or prior_totals is None:
        return None
    was, now = prior_totals.get(key), totals.get(key)
    if was in (None, 0) or now is None or pd.isna(was) or pd.isna(now):
        return None
    return f"{(now - was) / abs(was) * 100:+.1f}% vs prev {prior_len}d"


k1, k2, k3, k4, k5, k6 = st.columns(6)
k1.metric("GMV (shipped)", PNL.format_inr(totals["shipped_gmv"]),
          delta=delta_of("shipped_gmv"))
k2.metric("NMV (delivered)", PNL.format_inr(totals["nmv"]), delta=delta_of("nmv"))
k3.metric("CM1 (blocked)" if blocked and "CM1" in blocked else "CM1",
          PNL.format_inr(totals["cm1"]), delta=delta_of("cm1"))
k4.metric("CM2", PNL.format_inr(totals["cm2"]), delta=delta_of("cm2"))

# The pair the suggestion asked to collapse.
_same = (totals["marketing"] or 0) == 0
k5.metric("Profit (CM3)", PNL.format_inr(totals["profit"]),
          delta=("= CM2 · ₹0 ad spend" if _same else delta_of("profit")),
          delta_color="off" if _same else "normal",
          help="CM2 − Marketing Spend. It equals CM2 here because Marketing "
               "Spend is ₹0 — no Meta spend joined these campaign IDs.")
k6.metric("ROAS (GMV)", PNL.format_ratio(totals.get("roas_gmv")))

if _same:
    verdict("AGAINST",
            "**Do not collapse the CM2 and Profit cards.** They are not "
            "duplicates and neither is a placeholder — they are *equal*, and "
            "the equality is the finding: Marketing Spend is ₹0, so nothing "
            "was subtracted. On this export that is because no Meta spend "
            "joined these campaign IDs. Collapsing the cards deletes the only "
            "visible evidence of a broken join. The fix is the opposite — make "
            "the Profit card say why it equals CM2, as it does above.")

st.divider()

# ---------------------------------------------------------------------------
# §2.1 / §2.2 / §3  Campaign tab
# ---------------------------------------------------------------------------

st.subheader("2.1 · Bubble matrix  ·  2.2 · margin killers  ·  3 · table density")

campaign = PNL.campaign_pnl(filtered, "ziron", blocked)
body = campaign[campaign["Campaign Name"] != PNL.GRAND_TOTAL].copy()

_plottable = body[(body["Marketing Spend"] > 0)]
if _plottable.empty:
    verdict("CAUTION",
            f"The matrix cannot be drawn on this export: all "
            f"{len(body)} campaigns have ₹0 Marketing Spend, and Ad Spend is "
            "the X axis. It needs the Meta join working first — which is the "
            "same root cause as the CM2 / Profit pair above. The chart below "
            "is the same code driven by Delivered NMV on X so the shape is "
            "visible; the real one uses Ad Spend.")
    _x, _x_title = "NMV", "Delivered NMV (₹) — stand-in for Ad Spend"
    _plottable = body[body["NMV"] > 0].copy()
else:
    verdict("KEEP", "Ad Spend on X, Profit % on Y, bubble area = Delivered NMV.")
    _x, _x_title = "Marketing Spend", "Ad Spend (₹)"

THRESHOLD = st.slider("Margin-killer threshold — RTO % or Cancellation % above",
                      5, 60, 20, step=5, format="%d%%")

_all_body = body[body["Orders Placed"] > 0]
_breach = int(((_all_body["RTO %"] > THRESHOLD)
               | (_all_body["Cancellation %"] > THRESHOLD)).sum())
_book_rto = totals["rto_rate"]
if THRESHOLD < _book_rto:
    verdict("CAUTION",
            f"**A fixed 20% threshold does not work on this book.** Its own "
            f"baseline RTO rate is **{_book_rto:.1f}%**, so at "
            f"{THRESHOLD}% the rule flags **{_breach} of {len(_all_body)}** "
            "campaigns and the colour stops carrying information — everything "
            "is red. A threshold has to sit above the book's own rate to mean "
            "“worse than usual”. Drag the slider to see it separate. My "
            "recommendation is to default it to the book's median and let it "
            "be moved, rather than hard-code 20%.")

if not _plottable.empty:
    _label = f"Over {THRESHOLD}%"
    _plot = _plottable.assign(
        Flag=lambda d: ((d["RTO %"] > THRESHOLD)
                        | (d["Cancellation %"] > THRESHOLD))
        .map({True: _label, False: "Within range"}))
    bubbles = (
        alt.Chart(_plot)
        .mark_circle(opacity=.72, stroke="white", strokeWidth=1)
        .encode(
            x=alt.X(f"{_x}:Q", title=_x_title,
                    scale=alt.Scale(zero=False, nice=True)),
            y=alt.Y("Profit %:Q", title="Profit % of NMV"),
            size=alt.Size("NMV:Q", title="Delivered NMV",
                          scale=alt.Scale(range=[120, 2200])),
            color=alt.Color("Flag:N", title="RTO / cancellation",
                            scale=alt.Scale(domain=["Within range", _label],
                                            range=[GOOD, BAD])),
            tooltip=["Campaign Name", "Orders Placed", "Orders Delivered",
                     "RTO %", "Cancellation %", "NMV", "Profit", "Profit %"],
        )
        .properties(height=330)
    )
    zero = alt.Chart(pd.DataFrame({"y": [0]})).mark_rule(
        color=MUTE, strokeDash=[4, 4]).encode(y="y:Q")
    st.altair_chart(alt.layer(bubbles, zero).interactive(), use_container_width=True)
    st.caption("Below the dashed line a campaign is losing money on delivered "
               "revenue. Bubble area is Delivered NMV.")

# --- the table -------------------------------------------------------------
CLUSTERS = {
    "Volume": ["Orders Placed", "Confirmed Orders", "Not Dispatched",
               "Orders Delivered", "In Transit", "Out For Delivery",
               "Undelivered", "RTO Orders", "Cancelled Orders"],
    "Rates": ["Cancellation %", "RTO %", "COGS %",
              "Orders Volume Contribution %"],
    "Financials": ["GMV", "NMV", "COGS", "Logistic Spend", "Marketing Spend"],
    "Margins": ["Profit", "Profit %", "ROAS (GMV)"],
}
ordered = ["Campaign Name"] + [c for group in CLUSTERS.values()
                               for c in group if c in campaign.columns]

def _row_style(row):
    if row["Campaign Name"] == PNL.GRAND_TOTAL:
        return ["font-weight:700;border-top:2px solid rgba(128,128,128,.45)"
                for _ in row]
    flag = (row["RTO %"] > THRESHOLD) or (row["Cancellation %"] > THRESHOLD)
    return [("background-color:rgba(208,59,59,.09)"
             if flag and col == "Campaign Name" else "") for col in row.index]


MONEY = ["GMV", "NMV", "COGS", "Logistic Spend", "Marketing Spend", "Profit"]
styled = (campaign.style
          .format({c: PNL.format_inr for c in MONEY if c in campaign.columns},
                  na_rep="—")
          .format({"Profit %": PNL.format_pct,
                   "Orders Volume Contribution %": PNL.format_pct}, na_rep="—")
          .apply(_row_style, axis=1))

_rate_bar = dict(min_value=0, max_value=100, format="%.1f%%")
config = {
    "Campaign Name": st.column_config.Column(pinned=True, width="medium"),
    "RTO %": st.column_config.ProgressColumn("RTO %", **_rate_bar),
    "Cancellation %": st.column_config.ProgressColumn("Cancellation %", **_rate_bar),
}

st.dataframe(styled, hide_index=True, column_order=ordered,
             column_config=config, height=min(560, 78 + 35 * len(campaign)))

verdict("KEEP", "**Freeze the first column** — `Campaign Name` is pinned, so "
                "it stays put through all 22 columns. This is the single "
                "cheapest fix on the list.")
verdict("KEEP", "**Logical clustering** — columns reordered into Volume → "
                "Rates → Financials → Margins via `column_order`.")
verdict("AGAINST", "**Header bands over the clusters.** `st.dataframe` has no "
                   "multi-level header API, and the alternatives all cost more "
                   "than they return: an HTML table loses sorting, resizing and "
                   "the CSV button; prefixing every label (`Vol · Orders "
                   "Placed`) eats the column width the numbers need. Ordering "
                   "gets most of the benefit for none of that.")
verdict("CAUTION", "**In-cell bars.** Live on RTO % and Cancellation % above. "
                   "Two things to know. The bar renders in Streamlit's accent "
                   "colour, so a *good* number and a *bad* one look identical "
                   "— fine on RTO %, where high is always bad; misleading on "
                   "Delivery %, where the same red bar would mean success. And "
                   "a bar cannot show “—”: on a column that can be blocked, "
                   "such as COGS %, it renders an empty track that reads as "
                   "zero. So bars belong only on the three rate columns that "
                   "are always computable.")
verdict("CAUTION", "**Margin-killer highlight** — the tint is on the pinned "
                   "*name* cell, not the RTO cell. A highlight on a column you "
                   "have scrolled past cannot warn anyone; on the frozen "
                   "column it is visible from anywhere in the row.")

st.divider()

# ---------------------------------------------------------------------------
# §2.3  Geography
# ---------------------------------------------------------------------------

st.subheader("2.3 · State — bars, not a map  ·  2.4 · the disclaimer")

state = PNL.group_pnl(filtered, "ziron", "state", None, blocked)
sbody = state[(state["State"] != PNL.GRAND_TOTAL)
              & (state["State"] != PNL.STATE_UNKNOWN)].copy()
sbody["Delivery %"] = (sbody["Orders Delivered"]
                       / sbody["Orders Placed"].where(sbody["Orders Placed"] > 0)
                       * 100.0)
_unknown = state.loc[state["State"] == PNL.STATE_UNKNOWN, "Orders Placed"]
_unknown = int(_unknown.iloc[0]) if len(_unknown) else 0

verdict("AGAINST", f"**An India choropleth.** Three reasons, in order of "
                   f"weight. (1) Coverage: {_unknown:,} of "
                   f"{int(totals['orders']):,} orders in this window have no "
                   "state at all, so a filled map would colour "
                   f"{len(sbody)} states and silently omit most of the book "
                   "while looking authoritative — the opposite of what a map "
                   "is for. (2) It needs an India TopoJSON fetched from a CDN "
                   "at render time, which is a live network dependency on a "
                   "dashboard that currently runs fully offline. (3) India's "
                   "boundaries are a legal question in published material, and "
                   "the off-the-shelf files disagree. The bar chart you "
                   "proposed as the alternative is strictly better here.")

if not sbody.empty:
    ranked = sbody.sort_values("Orders Placed", ascending=False).head(14)
    ranked = ranked.sort_values("Delivery %", ascending=False)
    med = float(sbody["Delivery %"].median())
    bars = (
        alt.Chart(ranked)
        .mark_bar()
        .encode(
            y=alt.Y("State:N", sort="-x", title=None),
            x=alt.X("Delivery %:Q", title="Delivered ÷ orders placed (%)"),
            color=alt.condition(alt.datum["Delivery %"] >= med,
                                alt.value(GOOD), alt.value(BAD)),
            tooltip=["State", "Orders Placed", "Orders Delivered",
                     "RTO Orders", "NMV", "Profit"],
        )
        .properties(height=27 * len(ranked) + 26)
    )
    rule = (alt.Chart(pd.DataFrame({"m": [med]}))
            .mark_rule(color=INK, strokeDash=[4, 3]).encode(x="m:Q"))
    st.altair_chart(alt.layer(bars, rule), use_container_width=True)
    st.caption(f"14 largest states by order count, ranked by delivery rate. "
               f"Dashed line is the median ({med:.1f}%). Green beats it, red "
               f"does not.")

with st.popover("How State spend is allocated · coverage · what is read from where"):
    st.markdown(
        "**This is the blue box, moved.** Meta reports spend per campaign, "
        "never per state, so inside each campaign spend is pushed down to "
        "orders in proportion to delivered revenue. Summing by campaign "
        "returns the campaign's full spend; summing by state gives the "
        "geographic split. The two tabs reconcile by construction.\n\n"
        f"State comes from the fulfilment export. Order value still comes from "
        f"the orders export and the courier still outranks the fulfilment file "
        f"on delivery outcome."
    )
verdict("KEEP", "**Collapse the disclaimer into a popover.** It was ~120 words "
                "of prime vertical space above the table on every visit. It is "
                "one line now and still one click away.")

st.divider()

# ---------------------------------------------------------------------------
# §2.5  Month / Week combo
# ---------------------------------------------------------------------------

st.subheader("2.5 · Dual-axis trend above the Month / Week tables")
verdict("KEEP", "Bars for NMV and Ad Spend, line for Profit %, shared X. "
                "Altair, so no new dependency.")

period = st.radio("Grain", ["month", "week"], horizontal=True,
                  format_func=str.title, key="grain")
ptable = PNL.period_pnl(filtered, "ziron", period, blocked)
pbody = ptable[ptable[period.title()] != PNL.GRAND_TOTAL].copy()

if not pbody.empty:
    label = period.title()
    long = pbody.melt(id_vars=[label], value_vars=["NMV", "Marketing Spend"],
                      var_name="Measure", value_name="Amount")
    combo_bars = (
        alt.Chart(long).mark_bar()
        .encode(
            x=alt.X(f"{label}:N", title=None, axis=alt.Axis(labelAngle=0)),
            xOffset="Measure:N",
            y=alt.Y("Amount:Q", title="₹"),
            color=alt.Color("Measure:N",
                            scale=alt.Scale(domain=["NMV", "Marketing Spend"],
                                            range=["#4c78a8", "#f0a04b"])),
            tooltip=[label, "Measure", "Amount"],
        )
    )
    combo_line = (
        alt.Chart(pbody).mark_line(point=True, color=GOOD, strokeWidth=2.5)
        .encode(
            x=alt.X(f"{label}:N", title=None),
            y=alt.Y("Profit %:Q", title="Profit % of NMV",
                    axis=alt.Axis(titleColor=GOOD)),
            tooltip=[label, "Profit %", "Profit"],
        )
    )
    st.altair_chart(
        alt.layer(combo_bars, combo_line).resolve_scale(y="independent")
        .properties(height=300),
        use_container_width=True)
    if (pbody["Marketing Spend"].fillna(0) == 0).all():
        st.caption("⚠️ The Ad Spend series is flat at ₹0 on this export — the "
                   "same unjoined Meta spend as above, not a charting fault.")

st.divider()

# ---------------------------------------------------------------------------
# §2.6  Dispatch-lag cohort
# ---------------------------------------------------------------------------

st.subheader("2.6 · Fulfilment-lag cohort")

lag_src = filtered.dropna(subset=["dispatch_date"]).copy()
if lag_src.empty:
    verdict("CAUTION", "No dispatch dates in this window.")
else:
    lag_src["lag"] = (pd.to_datetime(lag_src["dispatch_date"])
                      - pd.to_datetime(lag_src["order_date"])).dt.days
    lag_src = lag_src[lag_src["lag"].between(0, 10)]
    cover = len(lag_src) / max(len(filtered), 1)
    verdict("CAUTION",
            f"Buildable today — `dispatch_date` is already on the merged frame "
            f"— but it describes {len(lag_src):,} of {len(filtered):,} orders "
            f"({cover:.1%}). Order → dispatch is the half that exists. Order → "
            "**delivery** does not: the delivery scan date "
            "(`Last_Scan_Date`) is in the AllOrders export but is not ingested "
            "today, so the lag to a final outcome would need a new column "
            "read first. Worth doing — it is the half that diagnoses RTO.")

    # Week as a plain string, not a date: Altair serialises a date object to
    # epoch milliseconds and the axis then reads 1784505600000.
    _start = (pd.to_datetime(lag_src["order_date"]).dt.to_period("W")
              .dt.start_time)
    cohort = (lag_src.assign(_k=_start,
                             week=_start.dt.strftime("Week of %d %b"))
              .groupby(["_k", "week", "lag"], as_index=False)
              .agg(orders=("order_id", "size"))
              .sort_values("_k"))
    _week_order = cohort.drop_duplicates("_k")["week"].tolist()
    heat = (
        alt.Chart(cohort).mark_rect()
        .encode(
            x=alt.X("lag:O", title="Days from order to dispatch"),
            y=alt.Y("week:O", title=None, sort=_week_order),
            color=alt.Color("orders:Q", title="Orders",
                            scale=alt.Scale(scheme="blues")),
            tooltip=["week", "lag", "orders"],
        ).properties(height=30 * cohort["week"].nunique() + 44)
    )
    st.altair_chart(heat, use_container_width=True)
    st.caption("Darker = more orders dispatched that many days after the "
               "order. A band drifting rightward week on week is the "
               "warehouse falling behind.")

st.divider()

# ---------------------------------------------------------------------------
# §4.2  Sticky filter bar
# ---------------------------------------------------------------------------

st.subheader("4.2 · Sticky filter bar")
verdict("AGAINST", "**A sticky (position-fixed) bar.** Streamlit has no sticky "
                   "container; it takes a CSS injection against generated "
                   "class names that change between releases, and it silently "
                   "stops sticking on upgrade rather than failing loudly. A "
                   "plain filter row at the top of the page — below — costs "
                   "nothing and never breaks.")
verdict("CAUTION", "**Courier Partner filter.** The field exists, but not "
                   "where it is needed: `Shipping Partner` in the orders "
                   "export is null on every one of the 3,638 rows. Courier is "
                   "only in the two logistics files, which cover about a tenth "
                   "of the book — so filtering by courier would quietly drop "
                   "~89% of orders. It has to filter *within* matched orders "
                   "and say so, or not exist.")
verdict("AGAINST", "**SKU Category filter.** There is no category column in "
                   "any of the four exports — only free-text `Product_Name` "
                   "and `HSN_Code`. I could infer categories by parsing "
                   "product names, but that is invention, and it would be "
                   "invisible in the numbers once it is wrong.")
_pay = sorted(filtered["payment_mode"].dropna().astype(str).unique())
verdict("CAUTION" if not _pay else "KEEP",
        "**Payment mode — the filter I would want, and it is empty too.** COD "
        "versus prepaid is the actual driver of the RTO rate this whole page "
        "is about, so it is the filter worth having. But this seller's orders "
        f"export has no payment column at all — `payment_mode` is null on all "
        f"{len(filtered):,} rows. The field does exist as `Payment_Method` in "
        "the AllOrders export (447 COD / 3 Prepaid), which is not read for it "
        "today and covers only the orders that shipped. So this is a **column "
        "to start ingesting**, not a filter to add — and it would carry the "
        "same partial coverage as courier until the orders export supplies it.")

f1, f2, f3 = st.columns([2, 1, 1])
f1.date_input("Date range", value=(start, end), key="sticky_dates")
f2.multiselect("Payment mode" + ("" if _pay else " — no data in this export"),
               _pay, key="sticky_pay", disabled=not _pay)
f3.multiselect("Courier — covers ~11% of orders",
               ["Delhivery Surface (Brand)", "Xpressbees New 500 gm",
                "Bluedart Surface - A"], key="sticky_courier")

st.divider()
st.caption("Sample only — app.py and PNL.py are unchanged.")
