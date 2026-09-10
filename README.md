# D2C Profitability Dashboard — Streamlit

Live, deployable Python version of the D2C Profitability Analysis dashboard.
Runs locally, shares over the internet through a Cloudflare Tunnel, and reports
the same numbers as the React reference in `src/`.

```
streamlit/
├── PNL.py                # calculation engine — pure pandas, no Streamlit imports
├── app.py                # Streamlit UI
├── make_sample_data.py   # writes the four sample CSVs into data/
├── requirements.txt
├── run_windows.bat       # double-click launcher (Windows)
├── run_mac_linux.sh      # ./run_mac_linux.sh (macOS / Linux)
├── data/                 # bundled sample CSVs
└── README.md
```

---

## 1. Prerequisites

**Python 3.10 or newer.**

- **Windows** — [python.org/downloads](https://www.python.org/downloads/). Tick
  **“Add python.exe to PATH”** in the installer; without it the launcher can’t
  find Python.
- **macOS** — `brew install python@3.12`
- **Linux** — `sudo apt install python3 python3-venv python3-pip`

You do **not** need to install Streamlit by hand. The launcher scripts create a
`.venv` folder beside these files and install everything into it, so nothing
touches your system Python.

---

## 2. Run it locally

**Windows** — double-click `run_windows.bat`.

**macOS / Linux**

```bash
chmod +x run_mac_linux.sh    # first time only
./run_mac_linux.sh
```

**Or by hand, on any platform**

```bash
python3 -m venv .venv
source .venv/bin/activate          # Windows: .venv\Scripts\activate
pip install -r requirements.txt
python make_sample_data.py         # only needed once
streamlit run app.py
```

Open **http://localhost:8501**. The dashboard loads with the bundled sample data
and the demo spend snapshot, so it is fully usable before you connect anything.

Leave that terminal open — closing it stops the server.

---

## 3. Share it: install `cloudflared`

The tunnel gives your locally-running app a public HTTPS URL. Install the client
once:

| Platform | Command |
|----------|---------|
| **Windows** | `winget install --id Cloudflare.cloudflared` |
| **macOS** | `brew install cloudflared` |
| **Linux (Debian/Ubuntu)** | Download the `.deb` from the releases page below, then `sudo dpkg -i cloudflared.deb` |

Official downloads and instructions:
<https://developers.cloudflare.com/cloudflare-one/connections/connect-networks/downloads/>

Verify it works:

```bash
cloudflared --version
```

---

## 4. Open the tunnel

With the dashboard already running, open a **second** terminal:

```bash
cloudflared tunnel --url http://localhost:8501
```

After a few seconds it prints a banner containing your public URL:

```
+--------------------------------------------------------------------------+
|  Your quick Tunnel has been created! Visit it at:                        |
|  https://tidy-marble-brave-swan.trycloudflare.com                        |
+--------------------------------------------------------------------------+
```

---

## 5. Share the link

Send that `https://….trycloudflare.com` URL to anyone. They open it in a browser
— no install, no VPN, no account. Uploads and filters are processed by the
Python engine on **your** machine, in RAM.

Two things worth telling the team up front:

- **The URL dies when you close either terminal.** Quick tunnels are ephemeral,
  and a fresh one gets a new random hostname every time.
- **A quick tunnel has no authentication.** Anyone with the link reaches the
  dashboard. Treat the URL as the credential, and see §7.

---

## 6. Optional: a stable URL

A named tunnel keeps the same hostname across restarts and can sit behind
Cloudflare Access for real authentication. It needs a domain on Cloudflare.

```bash
cloudflared tunnel login                       # browser auth, once
cloudflared tunnel create d2c-dashboard
cloudflared tunnel route dns d2c-dashboard dashboard.yourcompany.com
cloudflared tunnel run --url http://localhost:8501 d2c-dashboard
```

Then add an Access policy (Zero Trust → Access → Applications) restricting it to
your team's email domain. Full guide:
<https://developers.cloudflare.com/cloudflare-one/connections/connect-networks/>

To keep it running unattended, install it as a service with
`cloudflared service install`.

---

## 7. Security notes

**The tunnel is outbound-only.** `cloudflared` dials out to Cloudflare and holds
the connection open. Nothing listens on a public port on your machine, so there
is no router port-forwarding, no firewall hole, and no public IP exposure. Your
home or office network is not reachable through it — only `localhost:8501` is.

**Quick tunnels are unauthenticated.** Anyone with the URL gets in. For anything
beyond a short demo, use a named tunnel with Cloudflare Access (§6).

**Keep the Meta token out of shared files.** Type it into the sidebar field —
it is `type="password"`, lives in the Streamlit session only, and is never
written to disk or logged. Do not paste it into a CSV, a config file, or a
shared doc. Use a **System User** token from Business Settings rather than a
personal one: personal tokens expire in about 60 days, and when they do, the
fetch fails silently at the worst moment.

**Data stays local.** Uploaded CSVs are parsed in memory and never persisted.
Stop the server and everything uploaded is gone. Note that while a tunnel is
open, whoever holds the link can upload *their* files and download the resulting
P&L — the app has no per-user separation.

---

## 8. Using your own data

Drop your four exports into the sidebar uploaders. Each one falls back to the
bundled sample until you upload something, and the **Active sources** expander
shows which is in play. Expected headers:

| File | Headers |
|------|---------|
| `smartbiz_orders.csv` | `Order ID, Order Date, Campaign ID, Payment Mode` |
| `fship_status.csv` | `Order ID, SKU, Qty, Status, Total_Order_Value, City, State` |
| `sku_cost_price.csv` | `SKU, Cost Price` |
| `shipping_rate.csv` | `OrderId, Charge_Type, Total_Freight_Charges` |

Column matching is tolerant of case, spaces and underscores, so `order_id` and
`Order ID` both work.

Watch the **Pipeline health** panel in the sidebar after uploading. `cost misses`
above zero means some SKUs had no cost-master entry and were priced at ₹0, which
overstates CM1 for those orders. `no fship record` counts orders with no
fulfilment row; they are bucketed as Not Dispatched.

---

## 9. Connecting live Meta spend

Turn off **Use demo spend snapshot**, then supply:

- **Access token** — System User token with `ads_read` on the ad account.
  Business Settings → Users → System Users → Add → Generate token.
- **Ad account ID** — with or without the `act_` prefix.

Press **Fetch live spend**. Results are cached for an hour. If the call fails —
expired token, missing permission, rate limit — the app shows the reason and
keeps running with zero marketing spend; every other number stays correct.

> **One thing to check on your first live fetch.** The handoff spec states Meta
> returns `spend` in paise, so `PNL.py` divides the API value by 100 to match the
> React reference. Meta's documented behaviour is to return spend in the
> account's **major currency unit** (`"1234.56"` = ₹1,234.56). If your live spend
> comes back roughly 100× smaller than Ads Manager shows, set
> `META_SPEND_DIVISOR = 1.0` at the top of `PNL.py` — and make the same change in
> the React reference so the two stay in agreement.

---

## 10. Troubleshooting

| Symptom | Fix |
|---------|-----|
| `'python' is not recognized` (Windows) | Reinstall Python with **Add to PATH** ticked |
| `streamlit: command not found` | Use the launcher script, or activate `.venv` first |
| Port 8501 already in use | `streamlit run app.py --server.port 8502` and tunnel to that port |
| `cloudflared` URL returns 502 | Streamlit isn't running, or it's on a different port |
| Blank dashboard, "No orders to analyse" | Run `python make_sample_data.py` |
| Numbers unchanged after upload | Check the **Active sources** expander — a rejected file falls back to the sample |
| Marketing Spend is ₹0 | Demo toggle is off and no successful fetch yet |
