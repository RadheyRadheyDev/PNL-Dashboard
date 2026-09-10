#!/usr/bin/env bash
# ---------------------------------------------------------------------------
#  D2C Profitability - macOS / Linux launcher
#  Creates a virtual environment on first run, installs dependencies,
#  generates sample data if missing, and starts the app.
#
#      chmod +x run_mac_linux.sh   # once
#      ./run_mac_linux.sh
# ---------------------------------------------------------------------------
set -euo pipefail

cd "$(dirname "$0")"

echo
echo "============================================"
echo "  D2C Profitability Dashboard"
echo "============================================"
echo

PY=""
for candidate in python3.12 python3.11 python3.10 python3; do
    if command -v "$candidate" >/dev/null 2>&1; then
        version=$("$candidate" -c 'import sys; print(f"{sys.version_info.major}{sys.version_info.minor:02d}")')
        if [ "$version" -ge 310 ]; then
            PY="$candidate"
            break
        fi
    fi
done

if [ -z "$PY" ]; then
    echo "[ERROR] Python 3.10 or newer was not found."
    echo "        macOS:  brew install python@3.12"
    echo "        Ubuntu: sudo apt install python3 python3-venv"
    exit 1
fi

if [ ! -x ".venv/bin/python" ]; then
    echo "[1/4] Creating virtual environment (first run only)..."
    "$PY" -m venv .venv
else
    echo "[1/4] Virtual environment found."
fi

echo "[2/4] Installing dependencies..."
.venv/bin/python -m pip install --upgrade pip --quiet
.venv/bin/python -m pip install -r requirements.txt --quiet

if [ ! -f "data/smartbiz_orders.csv" ]; then
    echo "[3/4] Generating sample data..."
    .venv/bin/python make_sample_data.py
else
    echo "[3/4] Sample data present."
fi

echo "[4/4] Starting Streamlit on http://localhost:8501"
echo
echo "    Leave this terminal open while you use the dashboard."
echo "    To share it publicly, open a SECOND terminal and run:"
echo "        cloudflared tunnel --url http://localhost:8501"
echo
echo "    Press Ctrl+C here to stop the server."
echo

exec .venv/bin/python -m streamlit run app.py --server.port 8501 --server.headless true
