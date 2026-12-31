"""
D2C Profitability — Streamlit UI.

All calculation lives in PNL.py; this file only handles input, state and
presentation. Run it with:

    streamlit run app.py

then expose it with:

    cloudflared tunnel --url http://localhost:8501
"""

from __future__ import annotations

import inspect
import textwrap

from pathlib import Path

import pandas as pd
import streamlit as st

import PNL
import cloud_ui

DATA_DIR = Path(__file__).resolve().parent / "data"

# Real exports live here and are preferred over the bundled samples.
#
# This exists so nothing has to be uploaded. Streamlit's file_uploader forgets
# everything on restart, so a four-file dashboard meant four uploads every
# session — and putting one file in the wrong slot silently broke COGS or the
# State tab with no obvious cause. Drop the exports in data/ziron/ once and the
# dashboard loads them on every start.
#
# Kept separate from data/ deliberately: make_sample_data.py and the acceptance
# suite both write into data/, and would otherwise overwrite real exports with
# generated samples.
LIVE_DIR = DATA_DIR / "ziron"


def _source_path(filename: str) -> Path:
    """Real export if one is present, otherwise the bundled sample."""
    live = LIVE_DIR / filename
    return live if live.exists() else DATA_DIR / filename


def _full_width(widget) -> dict:
    """
    Kwargs that make a widget span its container, on old and new Streamlit alike.

    `use_container_width` was deprecated in favour of `width="stretch"`, but
    requirements.txt allows 1.32+, where `width` does not exist. Detect rather
    than pin, so the app neither warns on new versions nor breaks on old ones.
    """
    try:
        params = inspect.signature(widget).parameters
    except (TypeError, ValueError):
        return {"use_container_width": True}
    if "width" in params:
        return {"width": "stretch"}
    if "use_container_width" in params:
        return {"use_container_width": True}
    return {}


# --- KPI icon badges --------------------------------------------------------
# Which icon and which tone a tile gets is decided here, in Python, from the
# figure itself where that makes sense (Profit flips tone on its own sign) —
# never guessed from DOM position in CSS. That is the same reasoning the
# funnel/KPI CSS comments already give for not keying colour to a selector
# index: a per-tile hook that silently points at the wrong tile once a tile
# is added or reordered is worse than no hook at all.
_ICON_COIN = ('<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8">'
              '<circle cx="12" cy="12" r="8"/><path stroke-linecap="round" '
              'd="M12 8v8M9.3 10.3c0-1 1-1.7 2.7-1.7s2.7.7 2.7 1.7-.9 1.4-2.7 1.7'
              'c-1.8.3-2.7.7-2.7 1.7s.9 1.6 2.7 1.6 2.7-.7 2.7-1.6"/></svg>')
_ICON_LAYERS = ('<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8">'
                '<rect x="4.5" y="12.5" width="15" height="5" rx="1.5"/>'
                '<rect x="6.5" y="6.5" width="11" height="5" rx="1.5"/></svg>')
_ICON_TREND_UP = ('<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" '
                   'stroke-linecap="round" stroke-linejoin="round">'
                   '<path d="M4 16l5-6 4 3 7-9"/><path d="M15 4h5v5"/></svg>')
_ICON_TREND_DOWN = ('<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" '
                     'stroke-linecap="round" stroke-linejoin="round">'
                     '<path d="M4 8l5 6 4-3 7 9"/><path d="M15 20h5v-5"/></svg>')
_ICON_TARGET = ('<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8">'
                '<circle cx="12" cy="12" r="7.5"/><circle cx="12" cy="12" r="3.5"/>'
                '<circle cx="12" cy="12" r=".6" fill="currentColor"/></svg>')


def _kpi_icon(tone: str, svg: str) -> None:
    """The small round badge above a KPI tile. `tone` is 'accent' | 'good' | 'bad'."""
    st.markdown(
        f'<div class="kpi-icon-row"><span class="kpi-icon tone-{tone}">{svg}</span></div>',
        unsafe_allow_html=True,
    )


SOURCES = [
    ("orders",   "smartbiz_orders.csv", "Orders",     "Order ID, Order Date, Campaign ID, Payment Mode"),
    ("fship",    "fship_status.csv",    "Fulfilment", "Order ID, SKU, Qty, Status, City, State. Under Fship this supplies geography, product identity and cancellations — order value is never read from it. Under Shiprocket this is the Shiprocket export: status, geography, SKU and freight (Freight Total Amount + COD Charges + WhatsApp Tracking Charges/Tax) all at once — order value and campaign id still come from the Orders slot."),
    ("cost",     "sku_cost_price.csv",  "SKU costs",  "SKU, Cost Price"),
    ("shipping", "shipping_rate.csv",   "Freight",    "OrderId, Charge_Type, Total_Freight_Charges. Not used under the Shiprocket profile — that aggregator bills inside its fulfilment export, so leave this empty."),
]

st.set_page_config(
    page_title="D2C Profitability",
    page_icon="₹",
    layout="wide",
    initial_sidebar_state="expanded",
)

# --- Presentation layer ----------------------------------------------------
# Every rule here is additive: it changes padding, borders, weight and spacing
# and never hides, moves or reflows content. If Streamlit renames a class in a
# future release the matching rule simply stops applying and the page keeps
# working, plainer. Nothing below is load-bearing.
#
# Structural greys stay rgba so one rule reads on both themes. The data hues are
# hex, chosen against the colour-blindness and contrast gates rather than by eye,
# and restated for the dark surface below — a hue picked for white does not
# survive being dropped on near-black.
#
# THE PALETTE, and why each hue is the one it is.
#
# The funnel row is six marks side by side, so it is held to the categorical bar:
# every neighbouring pair must stay apart under deuteranopia and protanopia as
# well as normal vision. The set below clears that on the on-screen order AND on
# all pairs (worst CVD ΔE 10.0, worst normal-vision ΔE 16.8; the targets are 8
# and 15). Two earlier candidates were rejected by measurement, not taste:
#
#   · Delivered green beside RTO red — the obvious choice — measures ΔE 4.1 for
#     a deuteranope. The two cards that matter most are the two a red-green
#     colourblind reader cannot tell apart. Delivered is therefore the deepest
#     blue, which sits 17.2 from red: the palette's sanctioned diverging pair.
#   · Cancelled amber beside a Not-dispatched yellow measures 13.6 in NORMAL
#     vision — below the floor for everyone, colourblind or not.
#
# Amber (2.99:1) and mid-blue (2.91:1) sit a hair under 3:1 on white. That is
# allowed only where a visible label carries the meaning independently — every
# funnel card prints its stage name, its count and its percentage, so no colour
# is ever the only channel. Do not reuse these two as text.

st.markdown(
    """
    <style>
      :root {
        --line:  rgba(128,128,128,.22);
        --line2: rgba(128,128,128,.34);
        --wash:  rgba(128,128,128,.055);

        /* Funnel — ordered by what the stage costs you */
        --f-base:  #898781;   /* Orders placed — the denominator, not an outcome */
        --f-canc:  #e87ba4;   /* Cancelled — settled; nothing left to do about it */
        --f-pend:  #c98500;   /* Not dispatched — a backlog you can still act on  */
        --f-disp:  #5598e7;   /* Dispatched — in play                            */
        --f-deliv: #184f95;   /* Delivered — the money that stayed               */
        --f-rto:   #d03b3b;   /* RTO — shipped twice, kept nothing               */

        /* Sign, for figures that can be negative */
        --good:  #006300;
        --bad:   #d03b3b;
        --accent: #2a78d6;
      }

      /* No dark-mode override, on purpose — and this is the second attempt.
         The first shipped `@media (prefers-color-scheme: dark)` with a set of
         dark-surface steps, and measuring it showed the media query is not a
         proxy for anything here: with the OS set to dark, Streamlit 1.62 still
         paints rgb(255,255,255) and puts no theme attribute on <html>, so the
         page would have dropped #86b6ef (2.06:1) onto a white background. A
         palette is only valid against the surface it was measured on, so the
         surface is now declared in .streamlit/config.toml rather than guessed.
         A real dark theme means re-stepping these six hues against the dark
         surface and re-running the validator — a deliberate act, never an
         automatic flip. */
      }

      /* Page frame — the old 6rem of dead space above the title was the single
         biggest waste of the fold on a 1366px laptop. */
      .block-container { padding-top: 2.4rem; padding-bottom: 3rem; }
      h1 { font-weight: 700; letter-spacing: -.018em; margin-bottom: .15rem; }
      h2, h3 { letter-spacing: -.01em; }
      hr { margin: 1.5rem 0; border-color: var(--line); }

      /* KPI tiles become actual tiles. Six numbers floating on white with no
         edges read as one run-on sentence; a border makes each a thing. */
      [data-testid="stMetric"] {
        border: 1px solid var(--line);
        border-radius: 10px;
        padding: .7rem .9rem .75rem .9rem;
        background: var(--wash);
        height: 100%;
        border-top: 3px solid var(--accent);
      }
      /* Deliberately one colour for all six. Streamlit exposes no per-tile hook,
         so a per-tile rail would have to be keyed to a DOM index — and the day
         a tile is inserted, every rail after it would state the wrong thing.
         The sign is already carried by the minus sign in the figure and by the
         Profit column below; a rail that repeats it is not worth a selector
         that can silently lie. */
      [data-testid="stMetricValue"] {
        font-size: clamp(1.05rem, 1.35vw, 1.6rem);
        font-weight: 650; letter-spacing: -.02em;
      }
      [data-testid="stMetricLabel"] {
        font-weight: 600; opacity: .72;
      }
      /* Let a long tile name wrap instead of truncating to "Profit (excl. CO…".
         A KPI whose label you cannot read is not a KPI. */
      [data-testid="stMetricLabel"] p { white-space: normal; }
      [data-testid="stMetricDelta"] { font-size: .72rem; }
      [data-testid="stMetricDelta"],
      [data-testid="stMetricDelta"] * {
        white-space: normal; overflow: visible; text-overflow: clip;
      }
      /* The delta's clipping parent is a fixed-width Streamlit div; :has() can
         reach it but cannot give the caption the second line it needs, so the
         delta strings are kept short at the source instead. */

      /* KPI icon badges — a reskin pass. Which icon and which tone a tile
         gets is decided in Python (see _kpi_icon in app.py), never guessed
         from DOM position in CSS — that is the exact trap the comment above
         already called out for colour, and it applies just as much to icons. */
      [data-testid="stVerticalBlockBorderWrapper"]:has(.kpi-icon) {
        border: 1px solid var(--line); border-radius: 12px;
        background: var(--wash); height: 100%;
        box-shadow: 0 1px 2px rgba(20,25,45,.05), 0 1px 8px rgba(20,25,45,.03);
      }
      [data-testid="stVerticalBlockBorderWrapper"]:has(.kpi-icon) [data-testid="stMetric"] {
        border: none; background: transparent; padding: 0 .9rem .7rem .9rem;
      }
      .kpi-icon-row { display: flex; margin: .6rem 0 0 .9rem; }
      .kpi-icon {
        width: 26px; height: 26px; border-radius: 50%; flex: none;
        display: flex; align-items: center; justify-content: center;
      }
      .kpi-icon svg { width: 14px; height: 14px; }
      .kpi-icon.tone-accent { background: color-mix(in srgb, var(--accent) 12%, transparent); color: var(--accent); }
      .kpi-icon.tone-good   { background: color-mix(in srgb, var(--good) 14%, transparent);   color: var(--good); }
      .kpi-icon.tone-bad    { background: color-mix(in srgb, var(--bad) 14%, transparent);    color: var(--bad); }

      /* Funnel row — same numbers as the caption it replaces.
         Each card carries its stage hue in three places at three strengths:
         an 8% wash, a 40% edge, and the bar at full. The colour never has to
         work alone — the stage name, the count and the percentage are all
         printed, which is what licenses the two hues that sit under 3:1. */
      .funnel { display: flex; gap: .5rem; margin: .1rem 0 1.1rem 0;
                flex-wrap: wrap; }
      .funnel-card {
        flex: 1 1 0; min-width: 132px;
        border: 1px solid color-mix(in srgb, var(--hue) 38%, transparent);
        background: color-mix(in srgb, var(--hue) 8%, transparent);
        border-radius: 10px;
        padding: .5rem .7rem .55rem .7rem;
        box-shadow: 0 1px 2px rgba(20,25,45,.05), 0 1px 8px rgba(20,25,45,.03);
      }
      .funnel-name {
        font-size: .68rem; letter-spacing: .05em; text-transform: uppercase;
        opacity: .72; white-space: nowrap; font-weight: 600;
        display: flex; align-items: center; gap: .34rem;
      }
      /* The dot repeats the hue beside the words, so the label and the colour
         are one object rather than two things the eye has to pair up. */
      .funnel-name::before {
        content: ""; width: 7px; height: 7px; border-radius: 50%;
        background: var(--hue); flex: none;
      }
      .funnel-value { font-size: clamp(1rem, 1.25vw, 1.4rem); font-weight: 680;
                      line-height: 1.32; letter-spacing: -.02em; }
      /* 5px bar, 4px rounded data-end, square at the baseline — and the track
         is a light step of the bar's own hue, so the unfilled part reads as
         "the rest of this stage" rather than as unrelated grey furniture. */
      .funnel-track { height: 5px; border-radius: 3px; margin: .3rem 0 .28rem 0;
                      background: color-mix(in srgb, var(--hue) 20%, transparent); }
      .funnel-fill  { height: 5px; border-radius: 3px; background: var(--hue); }
      .funnel-base  { font-size: .68rem; opacity: .68; }

      /* Tabs. TWO levels: the outer pair says which question you are asking,
         the inner pair which cut of it. They are sized apart on purpose — at
         the same weight, six tabs read as one flat list of six and the
         grouping does nothing.

         Selectors matter here. Streamlit 1.62 dropped `data-baseweb="tab"`;
         the hooks are now `[data-testid="stTab"]` and `[role="tablist"]`, and
         a nested tab set sits inside `[data-testid="stTabPanel"]`. Keyed only
         on the old attribute, every rule below silently did nothing — the
         rendered tabs measured 14px/400 with no padding, which is the browser
         default, not this design. The old attribute is kept alongside so an
         older runtime is still styled. */
      .stTabs [role="tablist"],
      .stTabs [data-baseweb="tab-list"] {
        gap: .15rem; border-bottom: 1px solid var(--line);
      }
      .stTabs [data-testid="stTab"],
      .stTabs [data-baseweb="tab"] {
        padding: .5rem 1.15rem !important; font-weight: 700 !important;
        font-size: 1rem !important; border-radius: 8px 8px 0 0;
      }
      .stTabs [data-testid="stTab"] p,
      .stTabs [data-baseweb="tab"] p {
        font-weight: 700 !important; font-size: 1rem !important;
      }
      .stTabs [data-testid="stTab"]:hover,
      .stTabs [data-baseweb="tab"]:hover {
        background: color-mix(in srgb, var(--accent) 8%, transparent);
      }
      .stTabs [data-testid="stTab"][aria-selected="true"],
      .stTabs [data-baseweb="tab"][aria-selected="true"],
      .stTabs [aria-selected="true"] {
        background: color-mix(in srgb, var(--accent) 12%, transparent);
        box-shadow: inset 0 -2px 0 0 var(--accent);
      }

      /* Inner pair — one step quieter, so the hierarchy is visible at a
         glance. Sitting inside a tab panel is what makes it the inner one. */
      .stTabs [data-testid="stTabPanel"] [role="tablist"] {
        gap: .1rem; margin-top: .1rem;
      }
      .stTabs [data-testid="stTabPanel"] [data-testid="stTab"] {
        padding: .3rem .8rem !important; font-weight: 600 !important;
        font-size: .84rem !important; border-radius: 7px 7px 0 0;
      }
      .stTabs [data-testid="stTabPanel"] [data-testid="stTab"] p {
        font-weight: 600 !important; font-size: .84rem !important;
      }
      .stTabs [data-testid="stTabPanel"] [data-testid="stTab"][aria-selected="true"] {
        background: color-mix(in srgb, var(--accent) 9%, transparent);
        box-shadow: inset 0 -2px 0 0 var(--accent);
      }

      /* Tables and expanders get the same edge as the tiles, so the page reads
         as one set of surfaces rather than four unrelated widgets. */
      div[data-testid="stDataFrame"] {
        border: 1px solid var(--line); border-radius: 10px; overflow: hidden;
      }
      div[data-testid="stExpander"] {
        border: 1px solid var(--line) !important; border-radius: 10px;
      }
      div[data-testid="stExpander"] summary { font-weight: 600; }

      div[data-testid="stAlert"] { border-radius: 10px; }
      div[data-testid="stDownloadButton"] button { border-radius: 8px; }

      /* Sidebar */
      section[data-testid="stSidebar"] div[data-testid="stFileUploaderDropzone"] {
          padding: .55rem .75rem;
      }
      section[data-testid="stSidebar"] h1 { font-size: 1.28rem; }
      section[data-testid="stSidebar"] [data-testid="stExpander"] {
        border-radius: 8px;
      }

      .health-line {
          font-family: ui-monospace, SFMono-Regular, Menlo, monospace;
          font-size: .74rem; line-height: 1.6; opacity: .75;
      }
    </style>
    """,
    unsafe_allow_html=True,
)


# ---------------------------------------------------------------------------
# Access gate
# ---------------------------------------------------------------------------
# Off unless DASHBOARD_PASSWORD is set in .env. It exists because this page
# shows revenue, margins and ad spend, and the moment a tunnel is pointed at it
# the URL is reachable by anyone who has it — including before a proper identity
# layer is configured.
#
# This is a shared secret, not identity: it cannot tell you WHO looked, and it
# cannot be revoked for one person. Cloudflare Access (or SSO) in front of the
# tunnel is the real control; this covers the gap until that is switched on, and
# is a second lock afterwards. It runs before any file is read, so nothing is
# loaded or rendered for an unauthenticated visitor.

def _require_access() -> None:
    import hmac

    if user is not None:
        return                              # already signed in by name
    secret = PNL.load_setting(PNL.GATE_KEY, Path(__file__).resolve().parent)
    if not secret:
        return                              # no password configured — open
    if st.session_state.get("_authed"):
        return

    st.title("D2C Profitability")
    st.caption("This dashboard is restricted. Enter the team password to continue.")
    with st.form("gate"):
        entered = st.text_input("Password", type="password")
        if st.form_submit_button("Open dashboard", type="primary"):
            # compare_digest so a wrong guess takes the same time as a right one
            if hmac.compare_digest(entered.strip(), secret):
                st.session_state["_authed"] = True
                st.rerun()
            else:
                st.error("Incorrect password.", icon="🚫")

    # Streamlit's text_input has no autofocus kwarg, so the only way to put
    # the cursor in the field is a script. components.html renders in its own
    # iframe, but same-origin lets it reach back into the page that embeds
    # it — the gate is the only thing on screen (st.stop() below), so there
    # is nothing else a bare `input[type=password]` selector could focus by
    # mistake.
    import streamlit.components.v1 as components

    components.html(
        "<script>"
        "setTimeout(function () {"
        "  var el = window.parent.document.querySelector('input[type=\"password\"]');"
        "  if (el) el.focus();"
        "}, 80);"
        "</script>",
        height=0,
    )
    st.stop()


# Hosted mode (Supabase configured): named users, and one party at a time.
# Otherwise the app behaves exactly as it always has on a single PC.
CLOUD = cloud_ui.enabled()
user = party = None
if CLOUD:
    user = cloud_ui.require_login()

_require_access()


# ---------------------------------------------------------------------------
# Cached I/O and pipeline
# ---------------------------------------------------------------------------

@st.cache_data(show_spinner=False, max_entries=8, ttl=3600)
def read_upload(payload: bytes, name: str) -> tuple[pd.DataFrame, str, str]:
    """
    Parse an uploaded file by content, not by extension.

    Returns (frame, description, error). A failure is returned rather than
    raised so one bad file cannot take the whole dashboard down — the other
    three sources keep working and the UI explains what went wrong.
    """
    try:
        frame, note = PNL.read_any(payload, name)
        return frame, note, ""
    except Exception as exc:                                    # noqa: BLE001
        return pd.DataFrame(), "", str(exc)


@st.cache_data(show_spinner=False, max_entries=8, ttl=3600)
def read_bundled(filename: str, _mtime: float) -> tuple[pd.DataFrame, str, str]:
    """
    Load a source from disk — data/ziron/ first, then data/.

    `_mtime` is part of the cache key so editing a file on disk actually shows
    up. Without it, correcting a cost price and restarting would silently serve
    the version cached at first read.
    """
    path = _source_path(filename)
    if not path.exists():
        return pd.DataFrame(), "", f"{filename} not found in data/ or data/ziron/"
    try:
        frame, note = PNL.read_any(path.read_bytes(), filename)
        return frame, note, ""
    except Exception as exc:                                    # noqa: BLE001
        return pd.DataFrame(), "", str(exc)


@st.cache_data(show_spinner="Running the 5-stage pipeline…", max_entries=4, ttl=1800)
def run_pipeline(
    orders_key: bytes | str,
    fship_key: bytes | str,
    cost_key: bytes | str,
    shipping_key: bytes | str,
    campaign_key: bytes | str,
    profile: str,
    shipping_scope: str,
    _frames: dict,
) -> pd.DataFrame:
    """
    Clean and merge the sources into one row per order.

    The four *_key arguments exist only so Streamlit invalidates this cache when
    a different file is uploaded; the frames themselves ride in `_frames`, whose
    leading underscore tells Streamlit not to hash it. `profile` and
    `shipping_scope` are hashed too — both change every number on the page, so
    a stale cache entry across a profile switch would be silently wrong.
    """
    return PNL.clean_and_merge(
        _frames["orders"], _frames["fship"], _frames["cost"], _frames["shipping"],
        profile=profile, shipping_scope=shipping_scope,
        campaign_df=_frames.get("campaign"),
    )


# `gst_rate` is part of the cache key on both of these. Meta's reported spend is
# net of tax and the P&L wants the billed figure, so changing the rate changes
# every spend number on the page — a cached response from the old rate would be
# silently wrong in exactly the way that is hardest to notice.
@st.cache_data(ttl=3600, max_entries=16, show_spinner="Calling the Meta Graph API…")
def fetch_meta_cached(token: str, accounts: tuple[str, ...], since: str | None,
                      until: str | None, gst_rate: float) -> pd.DataFrame | None:
    """Campaign name and spend, summed across every ad account supplied."""
    return PNL.fetch_meta_campaigns_multi(token, accounts, since=since,
                                          until=until, date_preset="maximum",
                                          gst_rate=gst_rate)


@st.cache_data(ttl=3600, max_entries=16, show_spinner="Fetching spend by region…")
def fetch_regions_cached(token: str, accounts: tuple[str, ...],
                         since: str | None, until: str | None,
                         gst_rate: float) -> pd.DataFrame | None:
    """Spend per region for the same window, across every ad account."""
    return PNL.fetch_meta_regions_multi(token, accounts, since=since,
                                        until=until, date_preset="maximum",
                                        gst_rate=gst_rate)


# Shorter TTL than Meta's: this feeds the Orders slot itself, not a
# supplementary spend number, so a stale hour matters more here. Still
# cached — the "Fetch orders from Shopify" button is what forces a real call,
# an unrelated widget elsewhere in the sidebar should not.
@st.cache_data(ttl=600, max_entries=16, show_spinner="Fetching orders from Shopify…")
def fetch_shopify_cached(domain: str, token: str, since: str | None,
                         until: str | None) -> pd.DataFrame | None:
    """One page-through of the Shopify Admin API, shaped like an orders export."""
    return PNL.fetch_shopify_orders(domain, token, since=since, until=until)


# ---------------------------------------------------------------------------
# Sidebar — sources
# ---------------------------------------------------------------------------

if CLOUD:
    # The party picker sits on top but runs last: it stops the page until a
    # party is chosen, and logging out must work before that.
    _party_box = st.sidebar.container()
    cloud_ui.account_panel(user)
    st.sidebar.divider()
    party = cloud_ui.pick_party(user, _party_box)

st.sidebar.title("Data sources")

# The aggregator choice comes FIRST and decides which slots exist.
#
# It used to sit below the uploaders as an override on auto-detection, and that
# ordering caused a real crash: a seller left the Freight slot empty, the
# loader helpfully filled it with a bundled sample, and the pipeline then
# looked up the wrong aggregator's column name inside a courier file. Asking
# which aggregator produced the files before asking for the files removes the
# ambiguity at the source instead of guarding against it downstream.
#
# This tool serves several sellers on different aggregators, so the label names
# the AGGREGATOR, never a brand.
PROFILE_SOURCES = {
    "ziron":   ["orders", "fship", "cost", "shipping"],
    # Same four files as Fship. The UTM campaign report that could carry
    # attribution for a raw native Shopify export (which has no campaign id
    # column of its own) is deliberately not offered here — every Shopify
    # order reads Organic without it. See PNL.fetch_shopify_orders /
    # _shopify_campaigns in PNL.py if that capability is ever wanted back;
    # the engine still accepts a campaign_df, this UI just never passes one.
    "shopify": ["orders", "fship", "cost", "shipping"],
    # Same orders export as Fship (Smartbiz); the Shiprocket export fills
    # the Fulfilment slot — status, geography, SKU and freight all in one
    # sheet, so there is no Freight slot.
    "shiprocket": ["orders", "fship", "cost"],
}

_profile_choices = [PNL.PROFILES[p]["label"] for p in PNL.PROFILES] + ["Auto-detect"]
_picked = st.sidebar.selectbox(
    "Which aggregator produced these files?",
    _profile_choices,
    index=_profile_choices.index(
        PNL.PROFILES[party["profile"] if party else "ziron"]["label"]),
    key=f"profile_{party['id']}" if party else None,
    help="This decides which files are asked for and how every column is read. "
         "Fship splits fulfilment and courier billing across two exports; "
         "Shiprocket puts both in one. Auto-detect guesses from the headers "
         "and can be wrong when an export ships unhelpful ones — pick the "
         "aggregator outright if you know it.",
)
if _picked == "Auto-detect":
    profile = None          # decided below, once every slot has been read
    active_sources = ["orders", "fship", "cost", "shipping"]
else:
    profile = next(p for p in PNL.PROFILES if PNL.PROFILES[p]["label"] == _picked)
    active_sources = PROFILE_SOURCES[profile]

st.sidebar.caption(
    (PNL.PROFILES[profile]["description"] if profile
     else "Reading all four slots, then deciding from the column headers.")
)
st.sidebar.divider()
st.sidebar.caption(
    "Uploads are saved for every user and stay after a restart. A new upload "
    "becomes the one shown; older ones are kept and can be picked again."
    if CLOUD else
    f"Files in `{LIVE_DIR.name}/` load automatically on every start — put a "
    "seller's real exports there once and you never need to upload again. An "
    "upload here overrides one for the current session only. Nothing leaves "
    "this machine."
)

frames: dict[str, pd.DataFrame] = {}
keys: dict[str, bytes | str] = {}
source_labels: dict[str, str] = {}
source_notes: dict[str, str] = {}
read_errors: dict[str, str] = {}
source_uploaded: set[str] = set()
source_live: set[str] = set()
source_api: set[str] = set()

# --- Shopify live orders -----------------------------------------------
# Only the "orders" slot can be filled this way, and only under the shopify
# profile — Fship still supplies fulfilment, freight and SKU costs the same
# as ever. This has to run BEFORE the SOURCES loop below: shopify_orders_live
# is read when that loop reaches the "orders" slot, in the same pass.
shopify_creds = PNL.load_shopify_credentials(Path(__file__).resolve().parent)
shopify_orders_live: pd.DataFrame | None = None
_since_s = _until_s = None
# One store is configured for the whole server, so with several parties its
# orders would appear under the wrong one. Hosted mode takes the CSV instead.
if profile == "shopify" and not CLOUD:
    with st.sidebar.expander(
        "Fetch Orders from Shopify (instead of uploading)",
        expanded=not shopify_creds["found"],
    ):
        if not shopify_creds["has_token"] or not shopify_creds["has_domain"]:
            st.error(
                f"**No Shopify credentials found.** Add to `{PNL.ENV_FILENAME}` "
                f"next to `app.py`:\n\n"
                f"```\n{PNL.SHOPIFY_DOMAIN_KEY}=your-store.myshopify.com\n"
                f"{PNL.SHOPIFY_TOKEN_KEY}=shpat_xxxxxxxxxxxxxxxx\n```\n\n"
                "Generate the token in Shopify Admin → Settings → Apps and "
                "sales channels → Develop apps → (your app) → API "
                "credentials → **Admin API access token** (not the Client ID "
                "/ Secret — those are for a different, OAuth-based flow), "
                "with `read_orders` access. The file is gitignored and is "
                "only ever read, never written or shown on this page.",
                icon="🔑",
            )
            st.caption(
                "Without this, upload a Shopify orders export CSV in the "
                "Orders slot below instead — everything downstream works the "
                "same either way."
            )
        else:
            st.caption(f"Connected to `{shopify_creds['domain']}` "
                      f"(token from `{shopify_creds['source']}`).")
            # A day-count preset, not a second date-range picker — the app's
            # only such widget is the Order date range below, and it stays
            # that way (see the "one date basis" tests). A preset is also
            # the more honest control here: a custom app without the
            # `read_all_orders` scope cannot see past 60 days no matter what
            # is asked for, so offering an arbitrary start date would let
            # someone pick a range Shopify silently will not honour.
            _shopify_window = st.selectbox(
                "How far back",
                ["Last 30 days", "Last 60 days", "Last 90 days",
                 "Everything the token can see"],
                index=1,
                key="shopify_window",
                help="A custom app without the read_all_orders scope only "
                     "sees the last 60 days regardless of what is picked "
                     "here — that is Shopify's limit, not this dashboard's.",
            )
            _window_days = {"Last 30 days": 30, "Last 60 days": 60,
                            "Last 90 days": 90}.get(_shopify_window)
            _since_s = (str(pd.Timestamp.now(tz="UTC").normalize()
                            - pd.Timedelta(days=_window_days))
                       if _window_days else None)
            _until_s = None
            if st.button("Fetch orders from Shopify", **_full_width(st.button)):
                fetch_shopify_cached.clear()
            shopify_orders_live = fetch_shopify_cached(
                shopify_creds["domain"], shopify_creds["token"],
                _since_s, _until_s,
            )
            _shopify_err = (None if shopify_orders_live is None
                           else shopify_orders_live.attrs.get("error"))
            if shopify_orders_live is not None and not shopify_orders_live.empty:
                st.success(
                    f"Live · {len(shopify_orders_live)} orders fetched",
                    icon="✅",
                )
            elif _shopify_err:
                st.warning(f"Shopify fetch failed: {_shopify_err}", icon="⚠️")
            st.caption(
                "Uploading a file in the Orders slot below always takes "
                "priority over this."
            )

# Four uploaders, each with a help icon, a dropzone and a size caption, is about
# 600px of sidebar spent on a control most sessions never touch — files in
# `ziron/` load on their own. Folded away by default; the Brand picker and every
# error stay outside it, because those are read on every visit.
_uploads = st.sidebar.expander("Data files — upload or replace", expanded=False)

for key, filename, label, headers in SOURCES:
    # A slot this aggregator does not use is not rendered AND not loaded — not
    # even from a bundled sample. Silently filling an unused slot is what once
    # let a courier file reach the wrong aggregator's pipeline.
    if key not in active_sources:
        frames[key], keys[key] = pd.DataFrame(), f"unused::{key}"
        source_labels[key] = "not used by this aggregator"
        source_notes[key] = "not used by this aggregator"
        continue

    uploaded = None if CLOUD else _uploads.file_uploader(
        label,
        type=["csv", "xlsx", "xls", "txt", "tsv"],
        key=f"upload_{key}",
        help=f"Expected headers — {headers}. CSV or Excel; the file is read by "
             f"content, so a mislabelled extension is fine.",
    )
    if CLOUD:
        frame, keys[key], source_labels[key], note, error = cloud_ui.load_slot(
            _uploads, user, party, key, label, headers)
        frames[key] = frame
        source_live.add(key)
    elif uploaded is not None:
        payload = uploaded.getvalue()
        frame, note, error = read_upload(payload, uploaded.name)
        frames[key], keys[key] = frame, payload
        source_labels[key] = f"uploaded · {uploaded.name}"
        source_uploaded.add(key)
    elif (key == "orders" and shopify_orders_live is not None
          and not shopify_orders_live.empty):
        # Second priority, after an upload and before the bundled/live-disk
        # sample — matches the existing precedence (an upload always wins,
        # it is the explicit, current-session choice) while still beating a
        # sample or a stale file left in ziron/ from a previous seller.
        frame, error = shopify_orders_live, None
        note = f"fetched live from Shopify · {_since_s or 'earliest'} to {_until_s or 'now'}"
        frames[key] = frame
        keys[key] = f"shopify-api::{shopify_creds['domain']}::{_since_s}::{_until_s}"
        source_labels[key] = f"Shopify API · {len(frame)} orders"
        source_api.add(key)
    else:
        _path = _source_path(filename)
        _mtime = _path.stat().st_mtime if _path.exists() else 0.0
        frame, note, error = read_bundled(filename, _mtime)
        frames[key], keys[key] = frame, f"disk::{_path}::{_mtime}"
        _live = _path.parent == LIVE_DIR
        source_labels[key] = (f"{'your data' if _live else 'bundled sample'} · "
                              f"{_path.parent.name}/{filename}")
        if _live:
            source_live.add(key)
    source_notes[key] = note
    if error:
        read_errors[key] = error

    # --- Brand, immediately under the Orders uploader ---------------------
    # One export can hold several brands (column E, "Shop Name"). Selecting
    # here filters the orders spine BEFORE the pipeline runs, so the logistics
    # files — which carry no brand of their own — follow automatically: an
    # unselected brand's orders are gone, and its shipments join to nothing.
    if key == "orders":
        # Brand and Shipping partner side by side — same mechanism, same
        # width budget halved, so the two selectors that scope the orders
        # spine before anything else runs don't eat two full sidebar rows.
        _brand_col, _partner_col = st.sidebar.columns(2)
        brand_all = PNL.brand_options(frames["orders"])
        if brand_all:
            brands = _brand_col.multiselect(
                "Brand", options=brand_all, default=brand_all,
                help="From “Shop Name” in the orders export. Upload every "
                     "brand's orders together and pick one here; the whole "
                     "page — margins, coverage, cost basis — then describes "
                     "only that brand.",
            )
            if brands and len(brands) < len(brand_all):
                _before = len(frames["orders"])
                frames["orders"] = PNL.filter_brands(frames["orders"], brands)
                keys["orders"] = (f"{keys['orders']}::brands="
                                  f"{'|'.join(sorted(brands))}")
                st.sidebar.caption(
                    f"**{', '.join(brands)}** — {len(frames['orders']):,} of "
                    f"{_before:,} orders."
                )
            elif not brands:
                st.sidebar.warning(
                    "No brand selected, so no orders are in scope. Pick at "
                    "least one.", icon="🏷️",
                )
                frames["orders"] = frames["orders"].iloc[0:0]
                keys["orders"] = f"{keys['orders']}::brands=none"
        elif not frames["orders"].empty:
            _brand_col.caption(
                "No “Shop Name” column — brand filter off."
            )

        # --- Shipping partner, same mechanism as Brand -------------------
        # One Shop can split shipments across several couriers — a brand
        # filtered to one Shop still mixes confirmed Shiprocket shipments
        # with orders Smartbiz never assigned a courier to at all, and the
        # "not in the fulfilment file" rule reads both as Cancelled. This
        # scopes the orders spine before that rule ever runs.
        partner_all = PNL.shipping_partner_options(frames["orders"])
        if partner_all:
            partners = _partner_col.multiselect(
                "Shipping partner", options=partner_all, default=partner_all,
                help="From “Shipping Partner” in the orders export. Scope to "
                     "one courier when a Shop splits its shipments across "
                     "several — otherwise an order with a different (or no) "
                     "courier recorded reads as Cancelled for lack of a "
                     "matching fulfilment row. "
                     f"“{PNL.SHIPPING_PARTNER_UNASSIGNED}” is every order "
                     "with no courier recorded at all.",
            )
            if partners and len(partners) < len(partner_all):
                _before = len(frames["orders"])
                frames["orders"] = PNL.filter_shipping_partner(
                    frames["orders"], partners
                )
                keys["orders"] = (f"{keys['orders']}::partners="
                                  f"{'|'.join(sorted(partners))}")
                st.sidebar.caption(
                    f"**{', '.join(partners)}** — {len(frames['orders']):,} "
                    f"of {_before:,} orders."
                )
            elif not partners:
                st.sidebar.warning(
                    "No shipping partner selected, so no orders are in "
                    "scope. Pick at least one.", icon="🚚",
                )
                frames["orders"] = frames["orders"].iloc[0:0]
                keys["orders"] = f"{keys['orders']}::partners=none"

for key, _, label, _ in SOURCES:
    if key in read_errors:
        st.sidebar.error(f"**{label}** could not be read\n\n{read_errors[key]}", icon="🚫")

# Only slots this aggregator actually uses can be "missing".
missing = [label for (key, _, label, _) in SOURCES
           if key in active_sources and frames[key].empty
           and key not in read_errors]
if missing:
    st.sidebar.error(
        "No data for: " + ", ".join(missing) +
        (". Upload under “Data files” above." if CLOUD else
         ". Run `python make_sample_data.py` to create the bundled samples.")
    )

_sample_only = [label for (key, _, label, _) in SOURCES
                if key in active_sources
                and key not in source_live and key not in source_uploaded
                and key not in source_api]
if _sample_only:
    st.sidebar.info(
        "Still on the bundled **sample** for: " + ", ".join(_sample_only)
        + f".  \nPut the real export in `{LIVE_DIR.name}/` (same filename) and "
        "it loads on every start.",
        icon="📂",
    )

with st.sidebar.expander("Active sources", expanded=bool(read_errors)):
    for key, _, label, _ in SOURCES:
        if key not in active_sources:
            st.markdown(f"**{label}** — `not used by this aggregator`")
            continue
        note = source_notes.get(key) or "unreadable"
        _tag = ("uploaded" if key in source_uploaded
                else "Shopify API" if key in source_api
                else "your data" if key in source_live else "SAMPLE")
        st.markdown(
            f"**{label}** — `{_tag}` {source_labels[key]}  \n"
            f"`{len(frames[key]):,} rows · {note}`"
        )

if CLOUD and frames["orders"].empty:
    st.title(f"D2C Profitability — {party['name']}")
    st.info("No orders to show for this party. Upload the files under "
            "“Data files” in the sidebar.")
    st.stop()

# Auto-detect was chosen: every slot has now been read, so the headers can
# decide. Shown rather than hidden, because it changes which file every number
# on the page comes from.
detected = PNL.detect_profile(frames)
if profile is None:
    profile = detected
    st.sidebar.info(
        f"Auto-detected **{PNL.PROFILES[profile]['label']}** from the column "
        "headers. Detection can still be wrong when an export ships unhelpful "
        "headers — if this is wrong, pick the aggregator at the top of the "
        "sidebar.",
        icon="🔎",
    )
elif profile != detected:
    st.sidebar.caption(
        f"Auto-detect would have read these as "
        f"**{PNL.PROFILES[detected]['label']}**. Your choice wins."
    )

st.sidebar.divider()
shipping_scope = st.sidebar.selectbox(
    "Freight scope", ["all", "delivered"],
    index=0 if PNL.SHIPPING_SCOPE == "all" else 1,
    format_func=lambda v: ("Every non-cancelled order (incl. RTO)"
                           if v == "all" else "Delivered orders only"),
    help="RTO parcels travel out and back and are billed for it while earning "
         "nothing. Charging freight only to deliveries hides that cost and "
         "flatters the campaigns with the worst return rates.",
)

schema = PNL.diagnose_sources(frames, profile)

order_df = run_pipeline(
    keys["orders"], keys["fship"], keys["cost"], keys["shipping"],
    keys.get("campaign", "unused::campaign"),
    profile, shipping_scope, frames,
)
health = order_df.attrs.get("health", {})
# Whether COGS is computable is decided by clean_and_merge from the data that
# was actually supplied, not by the profile. Reading the static default here was
# the bug that kept the "no SKU anywhere" panel on screen after a fulfilment
# export carrying SKU and Quantity had been uploaded.
blocked = frozenset(health.get("blocked", PNL.blocked_metrics(profile)))
cost_basis = health.get("cost_basis", {})
# Decided from the unfiltered frame so the tab heading stays put while filters
# narrow the view, then pinned and passed down to group_pnl.
group_key, group_label, group_tab_title = PNL.group_tab(profile, order_df)

SOURCE_TITLES = {key: label for key, _, label, _ in SOURCES}


def render_schema_problems(report: dict) -> bool:
    """Name the exact missing headers. Returns True if anything is wrong."""
    broken = {s: r for s, r in report.items() if r["missing"] and not r["empty"]}
    if not broken:
        return False

    st.error(
        "**Some required columns were not found.** The numbers below will be "
        "wrong or empty until these are fixed — the file loaded, but it does "
        "not have the shape this dashboard expects.",
        icon="🚫",
    )
    for source, info in broken.items():
        with st.expander(
            f"{SOURCE_TITLES.get(source, source)} — missing "
            f"{len(info['missing'])} column(s)",
            expanded=True,
        ):
            st.markdown("**Not found:** " + ", ".join(f"`{c}`" for c in info["missing"]))
            if info["present"]:
                st.markdown(
                    "**Matched:** "
                    + ", ".join(f"`{r}` → `{c}`" for r, c in info["present"].items())
                )
            st.markdown(f"**Columns actually in the file ({len(info['columns'])}):**")
            st.code(", ".join(info["columns"]) or "(none)", language=None)
    return True


if order_df.empty:
    st.title("D2C Profitability")
    if not render_schema_problems(schema):
        st.warning(
            "No orders to analyse. Upload the four files in the sidebar, or run "
            "`python make_sample_data.py` to generate the bundled sample set."
        )
    st.stop()


# ---------------------------------------------------------------------------
# Sidebar — filters
# ---------------------------------------------------------------------------

st.sidebar.divider()
st.sidebar.subheader("Filters")

dates = pd.to_datetime(order_df["order_date"], errors="coerce")
has_dates = dates.notna().any()

if has_dates:
    lo, hi = dates.min().date(), dates.max().date()
    picked = st.sidebar.date_input(
        "Order date range", value=(lo, hi), min_value=lo, max_value=hi,
        help="Filters on Order Date from the orders export. The range is capped "
             "to the dates actually in that file — you cannot select a window "
             "with no orders in it. To reach earlier dates, re-export the "
             "orders file over a wider period.",
    )
    # Say what the file actually covers, and how thinly. A month with a handful
    # of orders looks like a broken filter otherwise, and the honest answer is
    # that the export starts mid-month.
    _by_month = dates.dt.to_period("M").value_counts().sort_index()
    _spread = " · ".join(f"{p.strftime('%b')} {n:,}" for p, n in _by_month.items())
    st.sidebar.caption(
        f"File covers **{lo:%d %b %Y} → {hi:%d %b %Y}**  \n{_spread}"
    )
    if len(_by_month) > 1 and _by_month.iloc[0] < _by_month.max() * 0.2:
        st.sidebar.caption(
            f"↳ {_by_month.index[0].strftime('%B')} has only "
            f"{_by_month.iloc[0]:,} orders because the export begins on "
            f"{lo:%d %B} — it is not a full month."
        )
    if isinstance(picked, (tuple, list)) and len(picked) == 2:
        start, end = picked
    else:
        start = end = picked if not isinstance(picked, (tuple, list)) else picked[0]
    mask = dates.dt.date.between(start, end)
else:
    st.sidebar.caption("No parseable Order Date column — date filter disabled.")
    mask = pd.Series(True, index=order_df.index)
    start = end = None

filtered = order_df[mask].copy()

campaign_options = sorted(filtered["campaign_id"].unique().tolist())
chosen = st.sidebar.multiselect(
    "Campaigns", options=campaign_options, default=campaign_options,
    help="Type to search. ORGANIC covers blank and '(not set)' attribution.",
)
if chosen and len(chosen) != len(campaign_options):
    filtered = filtered[filtered["campaign_id"].isin(chosen)]


# ---------------------------------------------------------------------------
# Sidebar — Meta spend
# ---------------------------------------------------------------------------

st.sidebar.divider()

# The TOKEN comes from .env and never from a form — it is a bearer credential,
# and a form field puts it in browser autofill and in every screenshot of the
# sidebar. The ACCOUNT ID is not a secret (it is in the Ads Manager URL), and
# being able to repoint the dashboard without editing a file is worth having,
# so it is entered here. See PNL.load_credentials.
creds = PNL.load_credentials(Path(__file__).resolve().parent)

# Meta's window is pinned to the dashboard's own date filter. Without that,
# N days of orders get divided by a different number of days of spend and every
# ratio on the page is quietly wrong — the same class of error as the paise
# divisor, and just as flattering.
if has_dates:
    _since, _until = str(start), str(end)
    _window = f"{_since} → {_until}"
else:
    _since = _until = None
    _window = "maximum (no parseable order dates)"

meta_df: pd.DataFrame | None = None
region_df: pd.DataFrame | None = None

ad_account = ""
# Defined before the branch so the no-token path can still describe the setting.
gst_pct = PNL.META_GST_RATE * 100.0

# Collapsed by default — a settings panel most sessions only open once, same
# treatment as Pipeline health below it. Title carries just enough to decide
# whether to open it without opening it.
_meta_title = ("Meta Ads spend — " + ("connected" if creds["has_token"] else "not configured"))
with st.sidebar.expander(_meta_title, expanded=not creds["has_token"]):
    if not creds["has_token"]:
        st.error(
            f"**No access token found.** Create a `{PNL.ENV_FILENAME}` file next to "
            f"`app.py` containing one line:\n\n"
            f"```\n{PNL.TOKEN_KEY}=your_token_here\n```\n\n"
            "Use a System User token with `ads_read`. The file is gitignored and is "
            "only ever read, never written — the token is never shown on this page.",
            icon="🔑",
        )
        st.caption(
            "Marketing Spend, ROI and ROAS stay blank until this is set. Every "
            "other number on the page is unaffected."
        )
    else:
        # Several accounts, not one. A seller can run two or three inside a month —
        # an account gets restricted and the spend moves, or a media buyer runs
        # their own. Reading only the first under-reports Marketing Spend and
        # flatters every Profit figure on the page.
        ad_account = st.text_area(
            "Ad account ID(s)",
            value=party["meta_accounts"] if CLOUD else creds["account"],
            key=f"meta_{party['id']}" if CLOUD else None,
            placeholder="act_1234567890\nact_9876543210",
            height=80,
            help="One per line, or separated by commas. Not a secret — each is in "
                 "your Ads Manager URL, with or without the act_ prefix. Spend from "
                 "every account is summed per campaign. Set META_AD_ACCOUNT_ID in "
                 ".env (a list works) to have them prefilled on every start.",
        ).strip()
        if CLOUD and ad_account != party["meta_accounts"]:
            if st.button("Save ad accounts for this party"):
                try:
                    cloud_ui.save_accounts(party, ad_account)
                    st.rerun()
                except cloud_ui.cs.StoreError as exc:
                    st.error(str(exc))
        _accounts = PNL.parse_accounts(ad_account)
        if len(_accounts) > 1:
            st.caption(
                f"**{len(_accounts)} accounts** — "
                + " · ".join(PNL.mask_account(a) for a in _accounts)
            )

        # Meta's API reports spend NET of GST — ₹10,000 in Ads Manager is billed as
        # ₹11,800. The P&L measures cash out, so the tax is added back before the
        # spend reaches any calculation.
        gst_pct = st.number_input(
            "GST on ad spend (%)", min_value=0.0, max_value=100.0,
            value=PNL.META_GST_RATE * 100.0, step=0.5, format="%.1f",
            help="Meta reports spend excluding GST; your invoice includes it. This "
                 "is added back so Marketing Spend is what actually left the bank. "
                 "Set it to 0 if you claim this GST as input tax credit — then the "
                 "net figure is your true cost of advertising.",
        )

        if st.button("Refresh spend from Meta", **_full_width(st.button)):
            fetch_meta_cached.clear()
            fetch_regions_cached.clear()

    if creds["has_token"] and not ad_account:
        st.info(
            "Enter one or more ad account IDs above to fetch spend. The token "
            "is loaded "
            f"from `{creds['source']}` and ready.",
            icon="🔢",
        )
    elif creds["has_token"]:
        _gst = float(gst_pct) / 100.0
        # A tuple, so the cache key changes when an account is added or removed.
        _acct_key = tuple(PNL.parse_accounts(ad_account))
        meta_df = fetch_meta_cached(creds["token"], _acct_key, _since, _until, _gst)
        region_df = fetch_regions_cached(creds["token"], _acct_key, _since, _until,
                                         _gst)

        _err = None if meta_df is None else meta_df.attrs.get("error")
        if meta_df is not None and not meta_df.empty:
            st.success(
                f"Live · {len(meta_df)} campaigns · "
                f"{PNL.format_inr(meta_df['campaign_spend'].sum())}"
                + (f" · {len(_acct_key)} accounts" if len(_acct_key) > 1 else "")
                + f"\n\n`{_window}`",
                icon="✅",
            )
            # Per-account breakdown. With several accounts the total alone hides an
            # account that returned nothing, which looks identical to an account
            # that genuinely spent nothing. Plain text, not a nested expander —
            # Streamlit refuses an expander inside an expander, and this is
            # already one fold deep.
            _per = meta_df.attrs.get("accounts") or []
            if len(_per) > 1:
                st.caption("**Spend by ad account:**")
                for row in _per:
                    if row["ok"]:
                        st.markdown(
                            f"**{PNL.mask_account(row['account'])}** — "
                            f"{PNL.format_inr(row['spend'])}"
                            + ("  \n`returned no campaigns`"
                               if not row["spend"] else "")
                        )
                    else:
                        st.markdown(
                            f"**{PNL.mask_account(row['account'])}** — "
                            f"failed  \n`{str(row['error'])[:110]}`"
                        )
            if meta_df.attrs.get("partial"):
                st.warning(
                    "**Some accounts did not return spend.** Marketing Spend below "
                    "covers only the ones that did, so Profit is optimistic by "
                    f"whatever the rest spent.  \n\n`{meta_df.attrs['partial'][:200]}`",
                    icon="⚠️",
                )
        else:
            st.warning(
                f"Meta call failed — {_err or 'no data returned'}", icon="⚠️")
            meta_df = None

        _rerr = None if region_df is None else region_df.attrs.get("error")
        if region_df is not None and not region_df.empty:
            st.success(
                f"Regions · {region_df['state'].nunique()} · "
                f"{PNL.format_inr(region_df['region_spend'].sum())}",
                icon="🗺️",
            )
        else:
            if _rerr:
                st.info(
                    f"No regional breakdown — {_rerr[:120]}. The State tab will "
                    "fall back to prorating campaign spend.",
                    icon="ℹ️",
                )
            region_df = None

        st.caption(
            f"Token from `{creds['source']}` · account "
            f"`{PNL.mask_account(ad_account)}` · window `{_window}`"
        )

region_spend = PNL.region_spend_map(region_df)
filtered = PNL.attach_meta_spend(filtered, meta_df)
# attach_meta_spend folds campaign-repair/name-match counts into its own
# attrs — picked up here so the banners below that read `health` (campaign
# ids Excel damaged, campaigns matched by name) actually see them, instead
# of the pre-attach snapshot that never carried those keys.
health = filtered.attrs.get("health", health)


# ---------------------------------------------------------------------------
# Sidebar — pipeline health
# ---------------------------------------------------------------------------

st.sidebar.divider()

_camp_ids = set(filtered.loc[filtered["campaign_id"].ne(PNL.ORGANIC), "campaign_id"])
_meta_ids = (set(meta_df["campaign_id"].astype(str).str.strip())
             if meta_df is not None and len(meta_df) else set())

# A count in the title, not the raw dump, is what a reader decides from before
# opening it — same reasoning as "Data quality — N notes" below the fold.
_health_flags = sum(1 for _k in (
    "cost_misses", "duplicate_orders", "fship_duplicate_orders",
    "tov_disagreements", "uuid_sku_lines_dropped",
) if health.get(_k))
_health_title = "Pipeline health" + (
    f" — {_health_flags} flag{'s' if _health_flags != 1 else ''}"
    if _health_flags else " — clean"
)

with st.sidebar.expander(_health_title, expanded=False):
    st.caption(
        "Whole book, before filters. The banners on the page describe the "
        "filtered view instead."
    )
    st.markdown(
        # Markdown reads 4-space-indented lines as a code block, which stops
        # unsafe_allow_html from being honoured and shows the raw tags —
        # dedent so the lines below (kept indented for readability in the
        # source) don't trigger that.
        textwrap.dedent(f"""\
        <div class="health-line">
        profile &nbsp;&nbsp;&nbsp;&nbsp;&nbsp;&nbsp;&nbsp;&nbsp;&nbsp;&nbsp;
        <b>{health.get('profile_label', '—')}</b><br>
        freight scope &nbsp;&nbsp;&nbsp;&nbsp;<b>{health.get('shipping_scope', '—')}</b><br>
        orders ingested &nbsp;&nbsp;<b>{health.get('orders_ingested', 0):,}</b><br>
        in current view &nbsp;&nbsp;<b>{len(filtered):,}</b><br>
        matched to shipping <b>{health.get('orders_matched_shipping', 0):,}</b>
        ({health.get('shipping_coverage_pct', 0.0):.1f}%)<br>
        status by fulfilment <b>{health.get('orders_resolved_by_fulfilment', 0):,}</b><br>
        {("by column letter &nbsp;<b>" + ", ".join(health["positional_roles"]) + "</b><br>")
         if health.get("positional_roles") else ""}
        {("dup fship orders &nbsp;<b>" + f"{health['fship_duplicate_orders']:,}" + "</b><br>")
         if health.get("fship_duplicate_orders") else ""}
        {("dup orders dropped <b>" + f"{health['duplicate_orders']:,}" + "</b><br>")
         if health.get("duplicate_orders") else ""}
        {("dup AWB rows &nbsp;&nbsp;&nbsp;<b>" + f"{health['freight_rows_deduped']:,}" + "</b><br>")
         if health.get("freight_rows_deduped") else ""}
        {("value from fship &nbsp;<b>" + f"{health['tov_from_fulfilment']:,}" + "</b><br>")
         if health.get("tov_from_fulfilment") else ""}
        {("shopify join &nbsp;&nbsp;&nbsp;&nbsp;<b>" + str(health["shopify_join_column"])
          + "</b> " + str(health.get("shopify_join_matches", {})) + "<br>")
         if health.get("shopify_join_column") else ""}
        {("shopify line rows &nbsp;<b>" + f"{health['shopify_line_item_rows']:,}"
          + "</b> collapsed<br>") if health.get("shopify_line_item_rows") else ""}
        {("utm campaigns &nbsp;&nbsp;&nbsp;<b>" + f"{health['shopify_campaigns_applied']:,}"
          + "</b> orders<br>") if health.get("shopify_campaigns_applied") else ""}
        {("value disagrees &nbsp;&nbsp;<b>" + f"{health['tov_disagreements']:,}"
          + "</b> orders · <b>" + PNL.format_inr(health.get('tov_delta', 0.0))
          + "</b><br>")
         if health.get("tov_disagreements") else ""}
        status by fallback &nbsp;<b>{health.get('orders_resolved_by_fallback', 0):,}</b><br>
        campaigns matched &nbsp;<b>{len(_camp_ids & _meta_ids):,}</b>
        of <b>{len(_camp_ids):,}</b><br>
        geography &nbsp;&nbsp;&nbsp;&nbsp;&nbsp;&nbsp;&nbsp;<b>{health.get('orders_with_state', 0):,}</b>
        orders · <b>{health.get('distinct_states', 0)}</b> states ·
        <b>{health.get('state_gmv_pct', 0.0):.1f}%</b> of NMV<br>
        SKU refs exploded &nbsp;<b>{health.get('sku_refs_exploded', 0):,}</b><br>
        freight lines &nbsp;&nbsp;&nbsp;&nbsp;<b>{health.get('freight_rows', 0):,}</b>
        → <b>{health.get('orders_with_freight', 0):,}</b> orders<br>
        cost misses &nbsp;&nbsp;&nbsp;&nbsp;&nbsp;<b>{health.get('cost_misses', 0):,}</b><br>
        {("phantom lines &nbsp;&nbsp;&nbsp;<b>" + f"{health['uuid_sku_lines_dropped']:,}" + "</b> dropped<br>")
         if health.get("uuid_sku_lines_dropped") else ""}
        no fship record &nbsp;<b>{health.get('orders_without_fship', 0):,}</b><br>
        blocked metrics &nbsp;&nbsp;<b>{', '.join(health.get('blocked', [])) or 'none'}</b>
        </div>"""),
        unsafe_allow_html=True,
    )
    if health.get("cost_misses"):
        # Plain text, not a nested expander — already one fold deep here.
        st.markdown(f"**{health['cost_misses']} uncosted SKU refs** — "
                    "treated as ₹0 cost, which overstates CM1 for their orders.")
        st.code("\n".join(health.get("missing_skus", [])) or "—")


# ---------------------------------------------------------------------------
# Header + KPIs
# ---------------------------------------------------------------------------

totals = PNL.build_totals(filtered, profile, blocked)

# Every banner below describes the rows currently on screen, not the whole
# book. `health` covers everything the pipeline ingested — the right scope for
# the sidebar, the wrong one for a page the reader has filtered to ten days.
view = PNL.view_health(filtered, health)
cost_basis = view.get("cost_basis", cost_basis)

st.title(f"D2C Profitability — {party['name']}" if CLOUD else "D2C Profitability")

render_schema_problems(schema)

# --- Data-quality notes ----------------------------------------------------
# Collected as the page computes and rendered once at the very bottom, in a
# collapsed expander below the Methodology.
#
# The rule for what may interrupt the top of the page: only a blocker — a fact
# that means nothing below it can be read. Everything else is a caveat on
# numbers that are still worth reading, and five stacked colour boxes above the
# KPI strip trained people to scroll past all of them, including the two that
# mattered. A caveat nobody reads is worse than one filed where it can be found.
_quality_notes: list[tuple[str, str]] = []


def quality_note(icon: str, text: str) -> None:
    """Queue a coverage caveat for the panel below the Methodology."""
    _quality_notes.append((icon, text))


# Collected rather than printed immediately — on a messy upload more than one
# of these can fire at once (bad product identity AND mangled order IDs AND a
# disjoint logistics file are independent failures), and stacking them as
# separate full-width red boxes is exactly the problem the comment above
# already solved for quality_notes, just one tier up. The worst one still
# renders in full and first; anything else folds into one expander instead of
# pushing the KPI strip another screen down. See the render call below the
# ziron/else block.
_blockers: list[tuple[str, str]] = []


def blocker(icon: str, text: str) -> None:
    """Queue a top-of-page blocker (see _blockers above)."""
    _blockers.append((icon, text))


# --- Blocker B1: metrics this data cannot support -------------------------
# Deliberately the first thing under the title. A reader who takes one glance at
# the KPI strip must not walk away with a CM1 they think is real.
if blocked:
    _code = cost_basis.get("code", "B1")
    _reason = cost_basis.get("reason", "cost cannot be attributed to an order")
    _fix = cost_basis.get("fix", "an order line-item export and a cost master.")
    _resolved = ""
    if _code != "B1" and cost_basis.get("sku_refs"):
        # Say plainly what has already been fixed. A panel that keeps reciting
        # a blocker you have cleared is how people learn to ignore panels.
        _resolved = (
            f"  \n**Already resolved:** product identity is present — "
            f"{cost_basis['sku_refs']:,} SKU line references were read from the "
            "fulfilment export, so blocker B1 is closed."
        )
    blocker(
        "🚫",
        f"**COGS and CM1 are shown as “—” rather than ₹0 — blocker {_code}.**  \n"
        f"{_reason[0].upper() + _reason[1:]}. So **CM1 is not computable and "
        "Profit below excludes product cost** — it is an upper bound, not a "
        f"margin.{_resolved}  \n"
        f"**To unblock:** {_fix}",
    )
elif cost_basis.get("sku_refs"):
    _caveats = []
    if cost_basis.get("uniform"):
        # Stated so the reader knows what the margin can and cannot show them —
        # not as a doubt about the figure. The cost file is taken as given.
        _caveats.append(
            "One cost applies to every SKU, so COGS moves with units, not "
            "product mix."
        )
    if cost_basis.get("unpriced_refs"):
        _caveats.append(
            f"**{cost_basis['unpriced_refs']:,} of "
            f"{cost_basis['sku_refs']:,} references found no price** and are "
            "costed at ₹0, so COGS is understated."
        )
    quality_note(
        "🧮",
        f"**COGS is live** — {cost_basis['sku_refs']:,} SKU line references "
        f"priced at {cost_basis.get('coverage', 0):.0%} coverage, so CM1 and "
        "Profit include product cost and are real margins, not upper bounds."
        + (" " + " ".join(_caveats) if _caveats else ""),
    )

# --- Coverage honesty (spec §4.5) -----------------------------------------
_ingested = view.get("orders_ingested", 0)
_matched = view.get("orders_matched_shipping", 0)
_unmatched = view.get("orders_without_fship", 0)

if profile == "ziron":
    # Under ziron a low join rate is the shape of the data, not a misconfigured
    # upload — 3,249 orders were simply never handed to a courier. A caveat on
    # the numbers, then, rather than a reason not to read them.
    if _ingested:
        quality_note(
            "📦",
            f"**Shipping data covers {_matched:,} of {_ingested:,} orders "
            f"({_matched / _ingested:.1%}).** The rest fall back to the "
            "fulfilment report and then to the merchant's own Order Status — "
            "the fulfilment report can confirm a delivery, that flag cannot.",
        )
    # Logistics files describing a disjoint order book. Above everything,
    # because the page it produces looks like a catastrophic quarter rather
    # than a file problem.
    #
    # Deliberately NOT phrased as "the wrong seller". The evidence only shows
    # the ID sets are disjoint, and a shorter export window or a second store
    # on the same courier account produces exactly the same signature. Naming
    # the wrong cause confidently sends people to check the wrong thing.
    if health.get("foreign_book"):
        _cover = health.get("foreign_book_coverage", 0.0)
        blocker(
            "🛑",
            "**The logistics files describe a different set of orders.** The "
            "Freight and Fulfilment exports match *each other* almost perfectly "
            "and match **none** of the orders in the Orders export. A stale file "
            "or a bad export would break each join separately; only a disjoint "
            "order book breaks both the same way.  \n\n"
            "The usual causes, in the order worth checking: a **shorter date "
            "window** on the logistics export, a **different store** connected "
            "to the courier account, or the two systems **issuing different "
            "order IDs**.  \n\n"
            "**Nothing below can be read until they agree.** NMV is ₹0 because "
            "no order can be confirmed delivered, so every campaign shows its "
            "full ad spend against no revenue."
            + (f"  \n\nNote the sizes: even a perfect join would reach only "
               f"**{_cover:.1%}** of the order book, so a wider logistics "
               "export is probably needed as well."
               if _cover and _cover < 0.5 else ""),
        )

    if health.get("campaigns_repaired"):
        quality_note(
            "🔧",
            f"**{health['campaigns_repaired']:,} campaign IDs damaged by Excel "
            "were matched back to the real Meta campaign** — an 18-digit ID "
            "does not survive a spreadsheet number cell. **Fix at source:** "
            "export the orders file without opening it in Excel, or set the "
            "Campaign ID column to *Text* first.",
        )

    # Excel-mangled order ids. This sits above everything because the symptom —
    # real orders showing almost no revenue against full ad spend — reads as
    # "every campaign is losing money" rather than as a broken join.
    _mangled = health.get("ids_mangled_in_orders", 0)
    _repaired = health.get("ids_repaired", 0)
    if _mangled:
        blocker(
            "🛑",
            f"**{_mangled:,} order IDs in the Orders export have been damaged by "
            "Excel.** They are stored as `1.02619E+15` instead of the full "
            "16-digit number, so the trailing digits are gone from the file and "
            "those orders can never be matched to a shipment. They will show as "
            "Not Dispatched with ₹0 revenue, which understates NMV and makes "
            "campaigns look worse than they are.  \n\n"
            "**Fix at source:** re-export the orders file without opening it in "
            "Excel, or set that column to *Text* before saving. If you must "
            "open it, use Data → From Text/CSV and mark the ID column as Text.",
        )
    if _repaired:
        quality_note(
            "🔧",
            f"**{_repaired:,} order IDs were repaired** from their "
            "Excel-mangled form back to the full-precision ID in the Orders "
            "export. Only unambiguous matches were used — where two orders "
            "could have produced the same mangled value, neither was joined.",
        )

    # A column matched by position that turned out not to be money at all. This
    # is the loudest thing on the page because the alternative — accepting it —
    # would put five-figure freight on every order and look authoritative.
    if health.get("freight_rejected"):
        blocker(
            "🛑",
            f"**Logistic Spend has been withheld.** {health['freight_rejected']}",
        )

    # Both from `view`, not one from each: they appear in the same sentence, so
    # a mixed scope reads as a contradiction.
    _by_ful = view.get("orders_resolved_by_fulfilment", 0)
    _ful_cancelled = view.get("fulfilment_cancelled", 0)
    if _ful_cancelled:
        quality_note(
            "🧾",
            f"**{_ful_cancelled:,} orders are Cancelled on the strength of the "
            "Fulfilment report alone** — the Orders report still lists them as "
            f"pending. In total that report settles {_by_ful:,} outcomes the "
            "courier never recorded. It moves no revenue either way.",
        )
    # The new cancellation rule makes the fulfilment export's COVERAGE
    # load-bearing: every order it does not list is cancelled. On a full export
    # that is right — the absent ones are overwhelmingly already REJECTED or
    # CANCELLED in the orders file. On a NARROW export it
    # would quietly cancel most of the book, zero its GMV and its freight, and
    # look like a catastrophic month rather than a short date range. So the
    # share is stated, and past a third of the book it stops being a note.
    _absent = health.get("orders_absent_from_fulfilment", 0)
    _absent_pct = (_absent / _ingested) if _ingested else 0.0
    if _absent and _absent_pct > 0.33:
        blocker(
            "🛑",
            f"**{_absent:,} of {_ingested:,} orders ({_absent_pct:.0%}) are not "
            "in the Fulfilment export, and are therefore counted as "
            "Cancelled.** That is the rule working as intended when the export "
            "covers the whole book. At this share it more likely means the "
            "**Fulfilment file covers a shorter date range than the Orders "
            "file** — in which case those orders are not cancelled at all, and "
            "their revenue and freight are missing from every figure below.  \n"
            "**Check first:** does the Fulfilment export span the same dates as "
            "the Orders export?",
        )
    elif _absent:
        quality_note(
            "🧾",
            f"**{_absent:,} orders are counted as Cancelled because they do not "
            f"appear in the Fulfilment export** ({_absent_pct:.1%} of the book) "
            "— an order the warehouse has no record of never became a shipment.",
        )
    if health.get("cancel_overruled_by_courier"):
        quality_note(
            "📦",
            f"**{health['cancel_overruled_by_courier']:,} orders the Fulfilment "
            "export marks “Order Cancelled” are counted by their courier "
            "outcome instead** — the courier recorded the parcel moving, and a "
            "voided label says something about the label, not the parcel.",
        )
    _booked = view.get("booked_revenue", 0.0)
    _delivered_rev = view.get("delivered_revenue", 0.0)
    if _booked and (_delivered_rev / _booked) < 0.5:
        quality_note(
            "⚠️",
            f"**NMV is {PNL.format_inr(_delivered_rev)} of "
            f"{PNL.format_inr(_booked)} booked "
            f"({_delivered_rev / _booked:.1%}).** The other "
            f"{PNL.format_inr(_booked - _delivered_rev)} was cancelled, "
            "rejected, returned or never dispatched; every table is built on "
            "the delivered slice.",
        )
    _stale = view.get("stale_pending", 0)
    if _stale:
        quality_note(
            "🕒",
            f"**{_stale:,} orders sit in “Not Dispatched” with no courier "
            "record and are over 30 days old.** They are counted as Pending "
            "rather than written off, because nothing in the export says they "
            "were abandoned — but they hold the delivery rate down.",
        )
elif _ingested and _unmatched / _ingested > 0.5:
    # A schema that validates can still join to nothing. Mixing a real orders
    # export with fulfilment data from a different book produces a page full
    # of confident zeros, which is far more dangerous than a crash.
    blocker(
        "🚫",
        f"**{_unmatched:,} of {_ingested:,} orders ({_unmatched / _ingested:.0%}) "
        "have no matching fulfilment record.** Order IDs in the orders file are "
        "not found in the fulfilment file, so those orders have no status, no "
        "revenue and no cost — GMV and every margin below are effectively blank. "
        "This usually means the four files are from different systems, different "
        "date ranges, or that only some of them have been replaced with your own "
        "data while the rest are still the bundled samples.",
    )
    with st.expander("Compare the ID formats", expanded=True):
        left, right = st.columns(2)
        left.markdown("**Order IDs in the orders file**")
        left.code("\n".join(order_df["order_id"].head(4).tolist()) or "(none)", language=None)
        right.markdown("**Order IDs in the fulfilment file**")
        _f = frames.get("fship", pd.DataFrame())
        _fcol = PNL._pick_column(_f, *PNL.profile_schema(profile)["fship"]["Order ID"]) if len(_f) else None
        right.code(
            "\n".join(_f[_fcol].astype(str).head(4).tolist()) if _fcol else "(none)",
            language=None,
        )
        st.caption(
            "If these look like different ID schemes, the two exports are not "
            "describing the same orders. Replace all four sources together."
        )

# One banner, not a stack. The worst blocker (first appended, in the order
# the checks above already run in) renders in full; anything else folds into
# one expander instead of pushing the KPI strip another screen down — the
# severity and the exact wording are unchanged, only how many full-width red
# boxes a messy upload produces before the first number is visible.
if _blockers:
    _icon0, _text0 = _blockers[0]
    st.error(_text0, icon=_icon0)
    if len(_blockers) > 1:
        _rest = _blockers[1:]
        with st.expander(
            f"🛑 {len(_rest)} more blocking issue{'s' if len(_rest) != 1 else ''} "
            "— numbers below may still be wrong",
            expanded=False,
        ):
            for _icon, _text in _rest:
                st.markdown(f"{_icon} {_text}")
                st.divider()

# Spend that joins to nothing is its own silent failure: every campaign shows
# ₹0 Marketing Spend, ROI reads "—", and Profit quietly equals CM2. That looks
# like a clean page rather than a broken join.
if _meta_ids and _camp_ids and not (_camp_ids & _meta_ids):
    st.warning(
        f"**None of the {len(_camp_ids)} campaign IDs in these orders match the "
        f"{len(_meta_ids)} campaigns Meta returned.** Marketing Spend is ₹0 "
        "everywhere, ROI shows “—”, and Profit is really just CM2. Usually this "
        "means the ad account(s) above are not the ones that generated these "
        "orders, or the date window has no overlap with them. **If this seller "
        "ran more than one account, add the others** — the field takes a list, "
        "one per line. Until it matches, the profit column means nothing.",
        icon="🔗",
    )

# Some Shopify-sourced orders exports populate Campaign ID with a readable
# campaign NAME instead of Meta's numeric id. attach_meta_spend() falls back
# to matching those against Meta's own campaign_name (case-insensitive) when
# the id join misses — surfaced here so a page relying on that fallback says
# so, the same way a repaired Excel-mangled id already does.
if health.get("campaigns_matched_by_name"):
    quality_note(
        "🔧",
        f"**{health['campaigns_matched_by_name']:,} orders had a campaign "
        "NAME instead of an id in Campaign ID, and were matched to Meta by "
        "name instead.** Case-insensitive, exact match only — a renamed "
        "campaign on either side will miss. **Fix at source:** export the "
        "Campaign ID column as Meta's numeric campaign id where possible, "
        "it joins more reliably than a name.",
    )

if profile == "ziron" and "fship" in source_uploaded:
    if view.get("geography_available"):
        quality_note(
            "🗺️",
            f"**Geography joined: {view.get('orders_with_state', 0):,} orders "
            f"across {view.get('distinct_states', 0)} states, covering "
            f"{view.get('state_gmv_pct', 0.0):.1f}% of NMV.** That file is also "
            "read for cancellations and product identity — never for order "
            "value, and never above the courier on delivery outcome.",
        )
    else:
        # Say which of the three possible faults it actually is, rather than
        # listing them and leaving the reader to guess. A wrong-slot upload is
        # the common cause and becomes obvious the moment the columns are shown.
        _f = frames.get("fship", pd.DataFrame())
        _roles = PNL.ZIRON_SCHEMA["fship"]
        _found = {r: PNL._pick_column(_f, *_roles[r]) for r in ("Order ID", "State", "SKU")}
        if _found["Order ID"] and _found["State"]:
            _why = ("it has both an order id and a State column, but **none of "
                    "its order ids match these orders** — this looks like an "
                    "export from a different store or a different period")
        elif not _found["Order ID"]:
            _why = "**no order id column was found in it**"
        else:
            _why = "**it has no State column**"
        st.warning(
            f"**The uploaded fulfilment file supplied no usable geography** — "
            f"{_why}. The second tab has fallen back to Zone. Nothing else was "
            "taken from it: status and order value are never read from this "
            "slot under the Fship profile.",
            icon="⚠️",
        )
        with st.expander("What was actually in that file", expanded=True):
            left, right = st.columns(2)
            left.markdown("**Columns it resolved**")
            left.markdown("\n".join(
                f"- `{r}` → {'`' + c + '`' if c else '**not found**'}"
                for r, c in _found.items()) or "—")
            left.caption(f"{len(_f):,} rows · {len(_f.columns)} columns")
            right.markdown("**Order IDs — orders file vs this file**")
            _fcol = _found["Order ID"]
            right.code(
                "orders:  " + ", ".join(order_df["order_id"].head(2).tolist())
                + "\nuploaded: "
                + (", ".join(_f[_fcol].astype(str).head(2).tolist())
                   if _fcol else "(no id column)"),
                language=None)
            st.markdown("**Every column in the uploaded file:**")
            st.code(", ".join(str(c) for c in _f.columns) or "(none)", language=None)
            st.caption(
                "Expected an AllOrders-style export with `Order_Id`, `State` and "
                "ideally `SKU`/`Quantity`. If these columns look like a freight "
                "or cost file, it went into the wrong uploader — or just put the "
                f"file in `data/ziron/` and it will load automatically."
            )

optional_gaps = [
    (s, SOURCE_TITLES.get(s, s), role)
    for s, r in schema.items() for role in r.get("optional_missing", [])
    # Under ziron the fulfilment slot is optional geography, and its state is
    # already reported by the tab note and the geography banner. Listing its
    # three roles here as separate gaps would say the same thing three times.
    if not (profile == "ziron" and s == "fship")
]
if optional_gaps:
    quality_note(
        "⚠️",
        "**Working without:** "
        + ", ".join(f"{role} ({src})" for _, src, role in optional_gaps)
        + f". Date filtering and the {group_tab_title} tab depend on these.",
    )

# The funnel, as cards rather than as a sentence.
#
# Exactly the counts and rates the caption printed before — orders, cancelled,
# not dispatched, dispatched, delivered with its rate, RTO with its rate. What
# changes is that each stage carries its own denominator on its own card, so the
# drop-off can be read across rather than parsed out of one line of grey text.
#
# Both rates are over DISPATCHED orders — parcels that actually left. The
# never-dispatched pile keeps a card of its own rather than being buried in a
# denominator, so the backlog and the delivery performance stay two facts.
#
# Each card names the base it is a percentage OF. RTO's base is Dispatched, not
# the Delivered card beside it, and a funnel that mislabels its own denominator
# is worse than the sentence it replaced.
_funnel = [
    ("Orders placed",  totals["orders"],         None,                 None,            "--f-base"),
    ("Cancelled",      totals["cancelled"],      totals["orders"],     "orders placed", "--f-canc"),
    ("Not dispatched", totals["not_dispatched"], totals["orders"],     "orders placed", "--f-pend"),
    ("Dispatched",     totals["dispatched"],     totals["orders"],     "orders placed", "--f-disp"),
    ("Delivered",      totals["delivered"],      totals["dispatched"], "dispatched",    "--f-deliv"),
    ("RTO",            totals["rto"],            totals["dispatched"], "dispatched",    "--f-rto"),
]
_cards = []
for _name, _value, _base, _base_name, _hue in _funnel:
    _pct = (_value / _base * 100.0) if _base else None
    # The figure stays in ink. Two of these hues sit under 3:1 on white and
    # would be unreadable as text; the card's wash, edge, dot and bar carry the
    # colour instead, which is where colour belongs.
    _cards.append(
        f"<div class='funnel-card' style='--hue:var({_hue})'>"
        f"<div class='funnel-name'>{_name}</div>"
        f"<div class='funnel-value'>{_value:,}</div>"
        f"<div class='funnel-track'><div class='funnel-fill' style='"
        f"width:{min(_pct or 100.0, 100.0):.1f}%'></div></div>"
        f"<div class='funnel-base'>"
        + (f"{_pct:.1f}% of {_base_name}" if _pct is not None
           else "the whole book")
        + "</div></div>"
    )
st.markdown("<div class='funnel'>" + "".join(_cards) + "</div>",
            unsafe_allow_html=True)

if (abs(totals["delivery_rate"] - totals["delivery_rate_confirmed"]) >= 0.05
        or abs(totals["rto_rate"] - totals["rto_rate_confirmed"]) >= 0.05):
    quality_note(
        "📐",
        f"**Delivery % and RTO % are over dispatched orders.** Over *confirmed* "
        f"orders — which keeps the {totals['not_dispatched']:,} never-dispatched "
        f"in the denominator — they would read "
        f"{totals['delivery_rate_confirmed']:.1f}% and "
        f"{totals['rto_rate_confirmed']:.1f}%.",
    )

# Why this page and a courier report disagree over the same dates.
#
# The filter above is on ORDER DATE — the day the customer ordered, which is the
# day the ad spend that won them was incurred, so it is the only basis on which
# ROAS and the campaign P&L mean anything. A courier report is windowed on
# DISPATCH date. An order placed 31 July and shipped 2 August is inside the
# courier's "1-10 August" and outside this page's. Both counts are right; the
# difference is not a bug and is worth saying out loud, because the natural
# reading of a smaller delivered count is that the dashboard has lost orders.
_recon = PNL.reconcile_dispatch_window(order_df, start, end)
if _recon["ordered_outside"]:
    quality_note(
        "↔",
        f"**Comparing against a courier report?** "
        f"{_recon['dispatched_in_window']:,} orders were *dispatched* in this "
        f"window, but {_recon['ordered_outside']:,} of them were *ordered* "
        f"before it — including {_recon['delivered_outside']:,} delivered "
        f"({PNL.format_inr(_recon['nmv_outside'])} of NMV). Those sit outside "
        "the filter above, which is on order date — the day the customer "
        "ordered. A courier sheet windows on dispatch date and will show them.",
    )

def _of_nmv(value) -> str | None:
    """Delta caption, or nothing at all when the metric is not computable."""
    return None if value is None else f"{value:.1f}% of NMV"


_cm1_blocked = "CM1" in blocked
_scope_note = ("Freight is charged on every non-cancelled order, including RTO."
               if shipping_scope == "all"
               else "Freight is charged to delivered orders only, so RTO "
                    "logistics cost is excluded.")

# The two revenue lines sit side by side deliberately. The distance between
# them IS the RTO problem: GMV is what went out of the door, NMV is what stayed
# sold, and everything in the gap was shipped, paid for, and came back.
_gmv, _nmv = totals.get("shipped_gmv", 0.0), totals["nmv"]
_kept = (_nmv / _gmv * 100.0) if _gmv else 0.0

k1, k2, k3, k4, k5, k6 = st.columns(6)

with k1, st.container(border=True):
    _kpi_icon("accent", _ICON_COIN)
    st.metric("GMV (shipped)", PNL.format_inr(_gmv),
              help="Σ order value of every order that left the warehouse — "
                   "delivered, in transit, returned and RTO. Cancelled and "
                   "never-dispatched orders are excluded: nothing shipped, so "
                   "nothing was risked.")
with k2, st.container(border=True):
    _kpi_icon("accent", _ICON_COIN)
    st.metric("NMV (delivered)", PNL.format_inr(_nmv),
              delta=f"{_kept:.1f}% of GMV", delta_color="off",
              help="Σ order value of delivered orders only — the money that "
                   "stayed. The gap to GMV is revenue that shipped and came back.")
with k3, st.container(border=True):
    _kpi_icon("good", _ICON_LAYERS)
    st.metric("CM1" if not _cm1_blocked else "CM1 (blocked)",
              PNL.format_inr(totals["cm1"]),
              delta=_of_nmv(totals["cm1_pct"]), delta_color="off",
              help=("Not computable from the data supplied — see the panel above."
                    if _cm1_blocked else "NMV − COGS"))
with k4, st.container(border=True):
    _kpi_icon("good", _ICON_LAYERS)
    st.metric("CM2" if not _cm1_blocked else "CM2 (excl. COGS)",
              PNL.format_inr(totals["cm2"]),
              delta=_of_nmv(totals["cm2_pct"]), delta_color="off",
              help=(f"NMV − Logistic Spend, with product cost excluded because it "
                    f"is not computable. {_scope_note}"
                    if _cm1_blocked else f"CM1 − Logistic Spend. {_scope_note}"))
with k5, st.container(border=True):
    # The one tile whose icon tone is computed from the live figure, the same
    # way the table's colour_profit() already does — not a static per-tile
    # colour, a real read of totals["profit"] at render time.
    _profit_up = totals["profit"] >= 0
    _kpi_icon("good" if _profit_up else "bad",
              _ICON_TREND_UP if _profit_up else _ICON_TREND_DOWN)
    st.metric("Profit (CM3)" if not _cm1_blocked else "Profit (excl. COGS)",
              PNL.format_inr(totals["profit"]),
              delta=_of_nmv(totals["profit_pct"]), delta_color="off",
              help=(("CM2 − Marketing Spend, with product cost excluded because it "
                     "cannot be computed. Treat this as an upper bound on profit, "
                     "not a margin."
                     if _cm1_blocked else "CM2 − Marketing Spend")
                    + (f" Marketing Spend includes {gst_pct:g}% GST."
                       if gst_pct else " Marketing Spend excludes GST.")))
with k6, st.container(border=True):
    _kpi_icon("accent", _ICON_TARGET)
    st.metric("ROAS (GMV)", PNL.format_ratio(totals.get("roas_gmv")),
              delta=f"{PNL.format_ratio(totals['roas'])} on NMV", delta_color="off",
              help="Shipped revenue ÷ Marketing Spend. Deliberately gross: it "
                   "measures what the ads set in motion, not what you kept. The "
                   "delta shows the same ratio on delivered revenue — the distance "
                   "between the two is your RTO rate. Profit and Profit % are what "
                   "tell you whether a campaign actually made money."
                   + (f" Note the denominator is GST-inclusive, so this reads "
                      f"{gst_pct:g}% lower than the ROAS in Ads Manager."
                      if gst_pct else ""))

# GMV counts In Transit orders, and under the ziron profile those are precisely
# the ones the courier has no record of — they are "shipped" only because the
# merchant's own status field says so, and that field is demonstrably stale.
# When they make up a large share of GMV, ROAS is resting on them.
_gmv_unconfirmed = float(
    filtered.loc[filtered["status"].eq("In Transit"), "shipped_gmv"].sum()
) if "shipped_gmv" in filtered.columns else 0.0
if _gmv and _gmv_unconfirmed / _gmv > 0.20:
    quality_note(
        "📮",
        f"**{PNL.format_inr(_gmv_unconfirmed)} of the {PNL.format_inr(_gmv)} "
        f"GMV ({_gmv_unconfirmed / _gmv:.0%}) is from orders marked shipped by "
        "the merchant that the courier has no record of.** NMV, CM1, CM2 and "
        "Profit are unaffected — they recognise delivered orders only — but "
        "**ROAS (GMV) is resting on them**, so read it as the optimistic bound.",
    )

if meta_df is not None:
    _gst_note = (
        f"**Marketing Spend includes {gst_pct:g}% GST.** Meta reports spend net "
        "of tax; every figure here is grossed up to what the invoice actually "
        "charges, so it matches the money that left your bank. "
        if gst_pct else
        "**Marketing Spend excludes GST** (the rate is set to 0 in the sidebar). "
        "That is the right basis if you claim the GST back as input tax credit. "
    )
    quality_note(
        "🧾",
        _gst_note
        + f"It is live from Meta for **{_window}** — the same window as the "
        "order filter above, so narrowing the dates moves orders and spend "
        "together. Attribution still differs: Meta counts spend on the day it "
        "was delivered, while an order is counted on the day it was placed, so "
        "a campaign running at the edge of the window will not tie exactly.",
    )


# ---------------------------------------------------------------------------
# Tables
# ---------------------------------------------------------------------------

MONEY_COLS = ["GMV", "NMV", "COGS", "Logistic Spend", "Marketing Spend",
              "Profit", "Gross Profit", "Net Profit"]
PCT_COLS = ["Orders Volume Contribution %", "Profit %",
            "Cancellation %", "RTO %", "COGS %"]
# ROAS is a multiple, not a percentage — 1.89x reads as what it is.
RATIO_COLS = ["ROAS (GMV)"]
INT_COLS = ["Orders Placed", "Cancelled Orders", "Confirmed Orders",
            "Not Dispatched", "Orders Delivered", "RTO Orders",
            "In Transit", "Out For Delivery", "Undelivered", "Shipment Lost"]


def _format_int(value) -> str:
    return f"{int(value):,}" if pd.notna(value) else "—"


def style_table(table: pd.DataFrame, label: str):
    """
    Format for display while keeping the underlying values numeric and sortable.

    One wrinkle worth knowing about. Streamlit's dataframe frontend renders a
    NULL cell as the literal text "None", whatever the Styler's display value
    for it says — the display value is marshalled correctly and then ignored.
    So `na_rep="—"` alone is not enough, and a blocked COGS column would show a
    grid full of "None" instead of em dashes.

    The substitution therefore happens in the data, not in the formatter. A
    column holding any NA is rendered to strings in full — every cell, not just
    the NA ones — because a half-converted object column mixing floats and
    strings cannot be serialised to Arrow at all ("Expected bytes, got a
    'float' object") and takes the whole page down.

    Columns with no NA keep their numeric dtype, so GMV, Profit and the funnel
    counts still sort numerically. Only columns that genuinely contain unknowns
    sort as text, and those are the ones where an ordering means little anyway.
    """
    display = table.copy()

    formatters = {}
    for column, fn in (
        [(c, PNL.format_inr) for c in MONEY_COLS]
        + [(c, PNL.format_pct) for c in PCT_COLS]
        + [(c, PNL.format_ratio) for c in RATIO_COLS]
        + [(c, _format_int) for c in INT_COLS]
    ):
        if column not in display.columns:
            continue
        if display[column].isna().any():
            display[column] = display[column].map(
                lambda v, _fn=fn: "—" if pd.isna(v) else _fn(v)
            ).astype("string")
            formatters[column] = lambda v: v
        else:
            formatters[column] = fn

    def bold_total(row):
        is_total = row[label] == PNL.GRAND_TOTAL
        return ["font-weight: 700; border-top: 2px solid rgba(128,128,128,.45)"
                if is_total else "" for _ in row]

    def colour_profit(value):
        # The text-safe pair, not the mark pair: #006300 / #d03b3b both clear
        # WCAG on white, where the brighter greens used for bars do not.
        if isinstance(value, str) or pd.isna(value):
            return ""
        return ("color: #d03b3b; font-weight: 600" if value < 0
                else "color: #006300; font-weight: 600")

    # The State tab carries Gross Profit and Net Profit where the others carry
    # Profit, so the subset is whatever this table actually has. An empty
    # subset is not passed at all — Styler.map raises on one.
    _profit_cols = [c for c in ("Profit", "Gross Profit", "Net Profit")
                    if c in display.columns]
    styled = (display.style
              .format(formatters, na_rep="—")
              .apply(bold_total, axis=1))
    if _profit_cols:
        styled = styled.map(colour_profit, subset=_profit_cols)
    return styled


# Rate columns that a progress bar may be drawn on.
#
# A bar cannot render an em dash. On a column that can be blocked it draws an
# empty track, which reads as zero — the exact confusion the "—" rule exists to
# prevent — so COGS % is deliberately absent from this list even though it is a
# percentage. Whatever is listed is also checked for NA at render time before a
# bar is attached, because style_table turns any column holding an unknown into
# strings and a bar on a string column is silently blank.
#
# Cancellation % was dropped from this list at the seller's request: the number
# alone reads faster, and two barred columns in one table competed with each
# other rather than drawing the eye to the worse problem. RTO % keeps its bar
# because it is the one rate worth spotting from across the row.
BAR_COLS = {"RTO %": "#d03b3b"}


def _column_config(table: pd.DataFrame, label: str) -> dict:
    """
    Freeze the row label and set widths. Presentation only — no value changes.

    The label column is pinned so it survives a horizontal scroll across 22
    columns; without it the reader loses track of which campaign a row belongs
    to about four columns in, which is most of why the table felt unusable.
    """
    config = {label: st.column_config.Column(pinned=True, width="medium")}
    for column, colour in BAR_COLS.items():
        if column in table.columns and not table[column].isna().any():
            config[column] = st.column_config.ProgressColumn(
                column, min_value=0.0, max_value=100.0, format="%.1f%%",
                width="medium", color=colour,
                help="Bar is the share of this row's DISPATCHED orders — a "
                     "parcel can only come back if it went out. High is bad. "
                     "The colour matches the funnel card at the top of the "
                     "page.",
            )
    return config


def render_tab(
    table: pd.DataFrame,
    label: str,
    title: str,
    filename: str,
    note: str | None = None,
    note_label: str | None = None,
):
    if table.empty:
        st.info("No rows match the current filters.")
        return

    # The tab note was a full-width blue panel above every table — roughly a
    # fifth of the fold on a laptop, re-read on every visit and unchanged
    # between them. Same words, one click away.
    #
    # The BUTTON carries the caveat, not just the word "details". A note that
    # says the state figures are an allocation rather than a measurement is a
    # caveat on the numbers, not decoration, so it has to stay legible without
    # opening anything — folding it away entirely would trade honesty for
    # vertical space. The headline stays on the page; the reasoning goes inside.
    if note:
        with st.popover(note_label
                        or f"How to read this {title.replace(' P&L', '')} table"):
            st.markdown(note)

    st.dataframe(
        style_table(table, label),
        hide_index=True,
        height=min(720, 78 + 35 * len(table)),
        column_config=_column_config(table, label),
        **_full_width(st.dataframe),
    )

    st.caption(
        f"{len(table) - 1} rows plus Grand Total · scroll sideways for all "
        f"{len(table.columns)} columns · click a header to re-sort"
    )
    if blocked:
        st.caption(
            "**" + " and ".join(sorted(blocked)) + "** show “—” because this "
            "export cannot support them. They keep their place in the 15-column "
            "contract and export as empty cells, never as ₹0. Profit therefore "
            "excludes product cost."
        )
    st.download_button(
        f"Download {title} (CSV)",
        data=table.to_csv(index=False).encode("utf-8"),
        file_name=filename,
        mime="text/csv",
    )


if profile == "ziron" and group_key == "zone":
    _group_note = (
        "**Zone is the carrier's billing band, not geography.** The orders and "
        "shipping exports carry no City, State or Pincode anywhere — "
        "`Zone_Name` (ROI, Regional, Special Zone, Local) is the only grouping "
        "they support, so no geographic tab is shown rather than an invented "
        "one. **To get a real State tab, upload an order export that carries "
        "City/State/Pincode into the Fulfilment slot** — an `AllOrders`-style "
        "file with `Order_Id` and `State` is enough. Marketing Spend is "
        "campaign spend prorated by each zone's delivered-revenue share, so it "
        "reconciles exactly to the campaign tab but is an allocation, not a "
        "measurement."
    )
    _group_note_label = ("Zone is a billing band · Marketing Spend is prorated, "
                         "not measured")
elif profile == "ziron":
    _state_pct = view.get("state_coverage_pct", 0.0)
    _gmv_pct = view.get("state_gmv_pct", 0.0)
    _group_note = (
        f"**State comes from the fulfilment export, which covers "
        f"{view.get('orders_with_state', 0):,} of "
        f"{view.get('orders_ingested', 0):,} orders in view ({_state_pct:.1f}%) "
        f"— but {_gmv_pct:.1f}% of NMV.** Those two numbers look contradictory and are "
        "not: the orders it misses are overwhelmingly ones that never shipped "
        "and earned nothing, so the “"
        + PNL.STATE_UNKNOWN +
        "” row is large by order count and near-empty by revenue. Order value "
        "still comes from the orders export and the courier still outranks this "
        "file on delivery outcome — what it adds is geography, product identity "
        "and cancellations the Orders report missed. "
        + ("**Marketing Spend here is Meta's own per-region figure — measured, "
           "not allocated.** It is what Meta actually billed for delivery in "
           "each state, so it will not tie to the campaign tab to the paisa."
           if region_spend else
           "Marketing Spend is campaign spend prorated by each state's "
           "delivered-revenue share, so it reconciles exactly to the campaign "
           "tab but is an allocation, not a measurement.")
    )
    _group_note_label = (
        f"State covers {_state_pct:.1f}% of orders but {_gmv_pct:.1f}% of NMV · "
        + ("Marketing Spend is Meta's measured per-region figure"
           if region_spend else
           "Marketing Spend is prorated, not measured")
    )
else:
    _group_note = (
        "Marketing Spend = campaign spend prorated by each state's "
        "delivered-revenue share. Meta reports no geography, so state totals "
        "reconcile exactly to campaign totals but are an allocation, not a "
        "measurement."
    )
    _group_note_label = "Marketing Spend is prorated by state, not measured"

# The four tables answer two different questions, and as four peer tabs they
# looked like one list of four. Grouped, the page asks which question first.
#
#   Performance — the same book cut by the levers you can pull: which campaign,
#                 which state. This is where a decision gets made.
#   Trends      — the same book cut by time. This is where you notice something
#                 changed.
#
# Nothing about the tables themselves changes; only which one you reach first.
tab_performance, tab_trends = st.tabs(["Performance", "Trends"])

with tab_performance:
    st.caption(f"Where the money came from — by campaign, and by "
               f"{group_label.lower()}.")
    tab_campaign, tab_group = st.tabs(["Campaign P&L", group_tab_title])

with tab_trends:
    st.caption("The same book on a time axis. Rows are the period the orders "
               "were **placed** in, carrying everything that later happened "
               "to them.")
    tab_month, tab_week = st.tabs(["Month P&L", "Week P&L"])

with tab_campaign:
    render_tab(
        PNL.campaign_pnl(filtered, profile, blocked), "Campaign Name",
        "Campaign P&L", "campaign_pnl.csv",
    )

with tab_group:
    _group_table = PNL.group_pnl(filtered, profile, group_key, region_spend, blocked)
    _recon = _group_table.attrs.get("region_reconciliation")
    if _recon:
        if _recon["unmatched_regions"]:
            st.warning(
                f"**{PNL.format_inr(_recon['unmatched_spend'])} of spend went to "
                f"{len(_recon['unmatched_regions'])} region(s) with no matching "
                "orders:** "
                + ", ".join(f"`{r}`" for r in _recon["unmatched_regions"][:12])
                + ". They appear below with zero orders and a negative profit, "
                "which is what spending in a place that bought nothing looks "
                "like. If a name here is just a different spelling of a state "
                "you do sell to, that is a mapping gap rather than wasted spend.",
                icon="🚩",
            )
        # A rupee, not a paisa. Meta's region rows round independently of the
        # campaign rows, so a few paise of drift is arithmetic rather than a
        # finding — and "a gap of ₹0" is a worse thing to print than nothing.
        if abs(_recon["delta"]) >= 1.0:
            st.info(
                f"Meta attributes {PNL.format_inr(_recon['measured_total'])} to "
                f"regions against {PNL.format_inr(_recon['allocated_total'])} at "
                f"campaign level — a gap of "
                f"{PNL.format_inr(abs(_recon['delta']))}. The two tabs split the "
                "same budget along different axes and Meta does not attribute "
                "every rupee to a region, so this is reported rather than "
                "scaled away.",
                icon="⚖️",
            )
    render_tab(
        _group_table, group_label,
        group_tab_title, f"{group_label.lower()}_pnl.csv",
        note=_group_note, note_label=_group_note_label,
    )

# Time tabs. Grouped on ORDER DATE like every other tab, and said out loud
# because the obvious alternative — "what shipped this week" — would put an
# order's revenue in one row and the ad spend that won it in another.
_period_note = (
    "Rows are the period the orders were **placed** in, carrying everything "
    "that later happened to them — a delivery, an RTO, its freight. That is the "
    "only basis on which Marketing Spend belongs beside the revenue, since the "
    "spend was incurred to win those orders. It is not “what shipped this "
    "period”: an order placed on the 31st and delivered on the 2nd sits in the "
    "month it was placed. Rows run oldest first, so the columns read as a "
    "trend; the other tabs sort by Profit."
)

with tab_month:
    render_tab(
        PNL.period_pnl(filtered, profile, "month", blocked), "Month",
        "Month P&L", "month_pnl.csv", note=_period_note,
        note_label="Rows are grouped by the month orders were placed, "
                   "not the month they shipped",
    )

with tab_week:
    render_tab(
        PNL.period_pnl(filtered, profile, "week", blocked), "Week",
        "Week P&L", "week_pnl.csv",
        note=_period_note + "  \nWeeks start on Monday; the label is that "
        "Monday's date with the ISO week number beside it.",
        note_label="Rows are grouped by the week orders were placed, "
                   "not the week they shipped · weeks start Monday",
    )


# ---------------------------------------------------------------------------
# Methodology
# ---------------------------------------------------------------------------

with st.expander("Methodology — how every number is derived"):
    st.markdown(
        """
**Cleaning.** Order IDs are trimmed, and the `-Cancel` suffix that the
fulfilment export puts on cancelled orders is stripped so they still join.
Campaign IDs that are blank or `(not set)` become **ORGANIC**. Statuses are
lowercased with separators collapsed before matching, so `delivered `,
`RTO-Delivered` and `not dispatched` all resolve to one of six canonical states:
Cancelled, Pending, In Transit, Delivered, Returned, RTO.

**Exploding.** One fulfilment row can hold several products as comma-separated
SKU and Qty lists. These are split and paired positionally; a missing or
unparseable quantity defaults to 1 rather than dropping the line. SKUs are
uppercased and trimmed before joining the cost master, which is deduplicated
keeping the first row per SKU. A SKU with no cost is treated as ₹0 and counted
in **cost misses** in the sidebar — that overstates CM1 for the affected orders,
so a non-zero count is worth chasing.

**Freight.** Every charge line for an order is summed: base freight, fuel
surcharge, COD fee, and the RTO return leg. RTO orders legitimately cost more
than delivered ones because the parcel moved twice. Cancelled orders have no
freight.

**The two revenue lines.** **GMV** is the value of everything that *left the
warehouse* — delivered, in transit, returned and RTO. It is what the business
put at risk. **NMV** is the value of what was actually *delivered* — the money
that stayed. Cancelled and never-dispatched orders are in neither, because
nothing shipped and nothing was risked.

The gap between them is the RTO problem stated as a number. An RTO order is
counted in GMV, contributes nothing to NMV, and still carries its freight — which
is exactly why a campaign can post a strong ROAS and lose money.

**Revenue recognition.** NMV and COGS count **delivered orders only**. RTO,
Returned and Cancelled orders contribute zero recognised revenue but keep their
logistics cost.

**The waterfall.** CM1 = NMV − COGS. CM2 = CM1 − Logistic Spend.
Profit (CM3) = CM2 − Marketing Spend. Profit % is over **NMV**, because profit
can only be earned on what was delivered.

**ROAS (GMV)** = GMV ÷ Marketing Spend. Deliberately gross: it measures what the
ads set in motion, not what you kept, and a campaign whose parcels mostly come
back will still show a healthy one. The KPI tile carries the same ratio on NMV
as its subtitle — the distance between the two ratios is the RTO rate. Use
Profit and Profit % to judge whether a campaign made money; use ROAS to judge
whether the ads generated demand. ROAS and contribution show an em dash rather
than zero when the denominator is zero.

**State allocation.** Meta reports spend per campaign, never per state. Inside
each campaign, spend is pushed down to individual orders in proportion to their
delivered revenue, so summing that column by campaign returns the campaign's
full spend and summing it by state gives the geographic split. The two tabs
reconcile by construction. Where a campaign has spend but no delivered revenue,
the spend is split evenly across its orders so nothing is lost. Organic carries
zero spend everywhere.
        """
    )

    if profile == "shiprocket":
        st.markdown(
            """
---
### Under the Shiprocket profile, specifically

**Same Orders file as Fship.** Order value, order date and campaign id all
come from the Smartbiz export, exactly as they do under that profile — the
Shiprocket export never overrules them. Without an Orders upload the
Shiprocket sheet is read a second time as a fallback order spine (id, date,
order value), but then there is no campaign id anywhere and every order
reads Organic.

**One row per order-LINE, not per order.** A multi-SKU order repeats its
order-level fields (`Order Total`, `Freight Total Amount`, `COD Charges`) on
every line it has. Order value and freight are collapsed with **max**, never
summed, so a multi-line order's revenue and logistics are never double
counted. `Product Quantity` is **summed**, so units are still counted
correctly.

**Logistic Spend is four columns, not one.** `Freight Total Amount` + `COD
Charges` + `WhatsApp Tracking Charges` + `WhatsApp Tracking Tax`, added
together once before the pipeline ever reads a "Freight" column. `Shipping
Charges` is deliberately left out — it is ₹0 on every row of the reference
export.

**Shipment Lost gets its own funnel column**, exactly as it already does
under Fship: never delivered, never returned, but it keeps the freight
already paid on it.

**Date filtering runs on the Orders export's `Order Date`**, same as every
other profile. Without an Orders file, the fallback spine uses the
Shiprocket sheet's `Channel Created At` — when the customer placed the
order, matching the ad click — never `Shiprocket Created At`, which is when
the order reached the courier and can run up to two days later.

**Order ID.** Four of the reference export's 135 order ids exceed 2⁵³ and are
read as strings throughout, never as numbers — a float64 cannot hold every
digit of a 16-digit id without rounding it.
""")

    if profile == "ziron":
        st.markdown(
            """
---
### Under the Fship profile, specifically

**Where each number comes from.** Order value is `Total Order Amount` from the
orders export — never `Taxable Amount`, which is a different figure and not a
tax-exclusive version of the same one.

**Delivery outcome — the Fulfilment export decides.** Every order id is looked
up there first, because that file covers everything that shipped. The courier
export answers only for orders the Fulfilment file has nothing on — it covers
the orders that have been INVOICED, which is a narrower set. Last the merchant's
own `Order Status`, a workflow flag that is often never updated after the fact.

In practice the two shipment sources agree almost everywhere and the courier's
orders are a subset of the Fulfilment file's, so the ranking costs very little.
What it buys is one statable rule instead of a tie-break nobody can hold in
their head. Where they do differ, the health panel counts it.

**Cancellation is decided by the Fulfilment export.** Two ways in: the order is
**not in that file at all** — the warehouse never saw it, so it never became a
shipment — or every row it does have says `Order Cancelled`.

Two guards on that rule, both about not deleting real money:

- A cancelled row never masks a live one. An order with a voided line **and** a
  delivered or RTO line keeps the shipment. Reading the rule literally would
  erase genuine deliveries along with the freight already paid on them, and
  books where a re-order is raised against a cancelled line are full of these.
- The same applies across files: where the Fulfilment export says `Order
  Cancelled` but the courier recorded the parcel moving, the courier wins.

Absence only cancels when there **is** a Fulfilment file. With that slot empty
nothing is cancelled by absence — otherwise a missing upload would cancel the
whole book.

**The pickup ladder.** `New`, `Booked`, `Pickup Pending`, `Pickup Initiated` and
`Out for Pickup` are all **Not Dispatched** — a label exists, the parcel has not
left. `Pickup Completed` is **In Transit**: it is in the network. All six are
mapped whether or not your current export uses them, so a spelling that has not
appeared yet lands correctly the first time rather than falling through to
Pending by accident.

**Shipment Lost has its own column.** It has an AWB, it was picked up, freight
was charged, and it will neither arrive nor come back. So it is not Pending
(nothing is waiting to happen) and not RTO (nothing returned). It counts as
shipped — it is in GMV and it keeps its freight — and it never earns NMV. It is
separate from Undelivered because an undelivered parcel comes back and can be
re-shipped, while a lost one is gone with the stock. Before this it was falling
through the status map into Not Dispatched.

**Status mapping** (the courier and fulfilment files share this vocabulary):
`Delivered` → Delivered. `RTO Delivered`, `RTO In Transit`, `Returned to
Origin`, `Pending Return` → **RTO**. `Undelivered` → Returned. `Out For
Delivery`, `Shipped` → In Transit. `Pickup Pending`, `Unassigned` → Pending.
`Order Cancelled` → Cancelled. Falling back to Order Status: `CANCELLED` and
`REJECTED` → Cancelled, `PENDING` and `ACCEPTED` → Pending, `SHIPPED` → In
Transit.

**Why REJECTED is a cancellation.** Rejected orders are overwhelmingly ones
never assigned an AWB, and any that were take their answer from the courier
anyway. Had REJECTED meant "COD refused after dispatch" they would carry AWBs
and RTO rows.

**Why this page disagrees with a courier report over the same dates.** The date
filter is on `Order Date` — the day the customer ordered, and so the day the ad
spend that won them was incurred. Anything else makes ROAS and the campaign P&L
meaningless, so it is the only basis offered. A courier report is windowed on
**dispatch date** instead, and the two are rarely the same day: an order placed
on the 31st and shipped on the 2nd is inside the courier's window and outside
this page's. A caption under the KPI strip quantifies that gap for whichever
window you have selected.

Watch for a fulfilment export that carries its own `Order_Date`. On some
aggregators that column records when the order reached fulfilment, not when it
was placed, and disagrees with the orders export on every row. It is never read
as an order date; only a pickup date is taken from it, and only to fill a
dispatch date the courier file lacks.

**What may and may not recognise revenue.** Delivered is the only status that
creates NMV, so the question of which source is allowed to assign it decides
the whole P&L.

The courier export and the fulfilment export both may. They speak the same
vocabulary because both are reporting the carrier's own scans — a courier
billing file simply covers the orders that have been INVOICED, while the
fulfilment file covers everything that shipped. Treating the second as
untrustworthy because it lacks an AWB column was wrong, and expensive: on a
real seller it downgraded every delivered order the courier had not yet billed,
leaving 2 deliveries out of 110 and every campaign apparently losing money.

The Orders export's `Order Status` may not. That one is a checkout-time
workflow flag with nothing behind it, so an order marked delivered there — no
AWB, no freight, no carrier scan — is held at In Transit instead. It stays in
the funnel and in the confirmed denominator; it simply earns no NMV. The count
of such demotions is in the sidebar.

**Multi-leg shipments.** An order can have several AWBs. Freight is summed
across all of them; the status is resolved by rank, not by row order. Cancelled
ranks *last* here — unlike the fulfilment collapse — because a voided label
followed by a successful re-ship means the parcel arrived.

**What is blocked and why.** There is no product identifier anywhere in this
export, so cost cannot be attributed to an order and **COGS and CM1 are not
computable**. They render as “—” and export as empty cells rather than ₹0,
because a CM1 defaulted to equal GMV looks entirely reasonable and is entirely
fabricated. CM2 and Profit are therefore shown *excluding* product cost and are
upper bounds, not margins.

**Geography and product identity.** The orders and shipping exports contain no
City, State or Pincode, and no SKU. With nothing in the Fulfilment slot the
second tab groups by `Zone_Name`, the carrier's billing band — real measured
data, but four buckets and not geography. Upload an order export carrying
`Order_Id` and `State` and the tab becomes a true State P&L; if the same file
also carries `SKU` and `Quantity`, those lines are costed and COGS unblocks.

What that file is never allowed to supply is an **order value**. Revenue is
settled by the orders export, and a third file overruling it is how a dashboard
starts disagreeing with itself. Status it may supply, but only below the
courier and under the same no-revenue rule as the Order Status fallback.
Product identity is different again: it can only add a cost that was previously
unknown. Order ids there are matched after stripping any `-Cancel` suffix,
which is what those exports append to cancelled orders.

**When COGS is blocked.** It is decided from the data, not assumed from the
profile. Blocker B1 is "no product identifier at all". B2 is "identities exist
but no usable price" — either the cost master does not join, or fewer than 60%
of line references find a price, or every SKU carries the same number. That last
case is a placeholder rather than a cost basis, and costing every product
identically yields a margin that looks plausible and is invented.

**Reading the State tab.** Its coverage looks alarming by order count and is
fine by revenue — a geography file typically joins about an eighth of the orders
while carrying almost all of the GMV, because the orders it misses are the ones
that never shipped. Both figures are printed above the table and in the sidebar;
judge the tab by the revenue one.
            """
        )

# ---------------------------------------------------------------------------
# Data quality — every coverage caveat the page raised, collected
# ---------------------------------------------------------------------------
#
# Collapsed by default, but the count is in the title: a reader can see at a
# glance whether there is anything to open without a wall of colour boxes
# standing between them and the KPIs.

if _quality_notes:
    _n = len(_quality_notes)
    with st.expander(
        f"Data quality — {_n} note{'' if _n == 1 else 's'} on coverage and caveats"
    ):
        st.markdown(
            "\n".join(f"- {icon} {text}" for icon, text in _quality_notes)
        )
        st.caption(
            "These qualify the numbers above; they do not invalidate them. "
            "Anything that stops the page being readable at all is shown at "
            "the top instead, not filed in here."
        )

st.caption(
    "Calculations live in PNL.py and are shared with the React reference "
    "implementation. Data is processed in memory on the machine running this app."
)
