@echo off
REM CAD Convert Pro — one-command local start (Windows)
cd /d "%~dp0backend"

if not exist ".venv" (
  echo Creating virtual environment...
  python -m venv .venv
)

call .venv\Scripts\activate.bat
echo Installing backend dependencies...
pip install --quiet --upgrade pip
pip install --quiet -r requirements.txt

echo.
echo Starting API on http://localhost:8000 ...
echo Open frontend\index.html in your browser to use the app.
echo.
uvicorn main:app --host 0.0.0.0 --port 8000 --reload
