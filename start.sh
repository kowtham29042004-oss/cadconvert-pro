#!/usr/bin/env bash
# CAD Convert Pro — one-command local start (macOS / Linux)
set -e

ROOT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
cd "$ROOT_DIR/backend"

if [ ! -d ".venv" ]; then
  echo "Creating virtual environment…"
  python3 -m venv .venv
fi

source .venv/bin/activate
echo "Installing backend dependencies…"
pip install --quiet --upgrade pip
pip install --quiet -r requirements.txt

echo ""
echo "Starting API on http://localhost:8000 …"
echo "Open frontend/index.html in your browser (or run: python3 -m http.server 5500 --directory ../frontend)"
echo ""
uvicorn main:app --host 0.0.0.0 --port 8000 --reload
