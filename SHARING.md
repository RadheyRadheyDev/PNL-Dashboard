# Sharing the dashboard with your team

The app runs on **your PC**. A Cloudflare Tunnel gives your team an `https://`
address that reaches it from anywhere, without opening a port on your router and
without putting any file on someone else's server.

**What actually travels:** only the rendered page. Your exports stay in
`data\ziron\` on this machine — including `fship_status.csv`, which holds names,
emails, phone numbers and home addresses for 450 customers. That file is never
uploaded anywhere, and the dashboard never displays any of it.

**What your PC has to do:** stay on, with the tunnel window open. Close it, sleep
the machine, or lose the internet, and the team sees nothing. If that turns out
to be a problem, the fix is a small always-on server — ask and I'll set it up.

---

## Fastest path — 5 minutes, no domain needed

Good for showing someone today. The URL is random and changes every restart.

**1. Set a team password.** Open `.env` and add a line:

```
DASHBOARD_PASSWORD=pick-something-long-and-not-guessable
```

This is not optional — `run_share.bat` refuses to open a tunnel without it. The
dashboard shows your revenue, margins and ad spend, and tunnel hostnames do get
scanned by bots.

**2. Double-click `run_share.bat`.** That's it. If `cloudflared` isn't on the
machine it downloads the official Windows build (~70 MB) into this folder on
first run — it is a single self-contained .exe, so there is nothing to install.
It then starts the dashboard, waits for it to come up, and prints a URL like:

```
https://something-random-words.trycloudflare.com
```

Send that URL and the password to your team. Keep the window open.

**Limits, honestly:** the URL changes every time you run it, everyone shares one
password, and you cannot tell who viewed what or cut off one person. Fine for a
demo. Not what you want permanently — which is the next section.

---

## Proper path — stable URL, real logins

Your team signs in with their **own work email** and gets a one-time code. No
shared password, and you can remove one person without disturbing anyone else.
Free for up to 50 users.

**You need a domain on Cloudflare.** Your store's domain works — you don't have to
move the website, only let Cloudflare handle its DNS. If you don't have one, a
`.com` is roughly ₹900/year.

### 1. Add your domain to Cloudflare

Sign up at `dash.cloudflare.com`, *Add a site*, follow the steps to point your
registrar's nameservers at Cloudflare. This is the only slow bit — DNS can take a
few hours to propagate.

### 2. Create the tunnel

```powershell
cloudflared tunnel login
cloudflared tunnel create ziron-dashboard
```

The first command opens a browser to authorise; the second prints a **tunnel ID**
and writes a credentials file under `%USERPROFILE%\.cloudflared\`.

### 3. Point a hostname at it

```powershell
cloudflared tunnel route dns ziron-dashboard dashboard.yourdomain.com
```

### 4. Create `tunnel.yml` in `C:\streamlit`

Copy `tunnel.yml.example`, rename it to `tunnel.yml`, and fill in your tunnel ID,
the credentials-file path and your hostname. `run_share.bat` picks it up
automatically and uses the named tunnel instead of a random one.

### 5. Lock it down with Cloudflare Access

In the Cloudflare dashboard: **Zero Trust → Access → Applications → Add an
application → Self-hosted**.

- **Application domain:** `dashboard.yourdomain.com`
- **Policy name:** `Team`
- **Action:** Allow
- **Include:** *Emails* → list your team's addresses
  (or *Emails ending in* → `@yourdomain.com` to cover everyone at the company)

Save. Now anyone opening that URL is asked for their email, gets a six-digit code,
and only proceeds if they are on your list. Removing someone is one line in that
policy.

### 6. Keep the password on as a second lock

Leave `DASHBOARD_PASSWORD` set. Cloudflare Access is the real control, but if the
tunnel is ever run without a policy attached — a mistake that is easy to make and
silent — the password is what stands between a stranger and your P&L.

---

## Notes

**Only localhost is bound.** `run_share.bat` starts Streamlit on `127.0.0.1`, not
`0.0.0.0`, so the tunnel is the only route in. Binding to all interfaces would
also expose the dashboard to everyone on your office network, bypassing
Cloudflare Access entirely.

**Refreshing the data.** Replace the file in `data\ziron\` and restart. The loader
is keyed on file modification time, so an edited file is re-read rather than
served from cache.

**Your Meta token stays put.** It is read from `.env` on this machine and is never
sent to the browser, so nobody on the team — or anyone who reaches the URL — can
see it. They do get to trigger Meta API calls by loading the page, which is
harmless but counts against your rate limit.

**Same-office alternative.** If everyone is on one office network, you can skip
tunnels entirely: run with `--server.address 0.0.0.0` and share
`http://<this-PC's-LAN-IP>:8501`. Nothing touches the internet. Only works for
people physically on that network.
