# Deploying CAD Convert Pro — Free Hosting

This app has two parts, and they need two different free hosts:

| Part | What it is | Where it goes | Why |
|---|---|---|---|
| `frontend/index.html` | Static HTML/CSS/JS | **Netlify** (free) | Netlify only serves static files — perfect for this |
| `backend/` | Python FastAPI + OpenCV | **Render** (free) | Needs a real Python process, not just static hosting |

Netlify **cannot** run the Python backend (OpenCV/ezdxf need a real server,
not a static host or a tiny serverless function). Render's free web-service
tier is the piece that makes the whole thing free — no credit card required.

Total cost: **$0**. One trade-off: the free backend "falls asleep" after
15 minutes with no traffic and takes ~30–60 seconds to wake up on the next
request. The app now shows a message explaining this instead of looking
stuck.

---

## Part 1 — Deploy the backend to Render

1. Go to **[render.com](https://render.com)** and sign up (no card needed).
2. Push this project to a GitHub repo (Render deploys from Git).
   ```bash
   cd cadconvert-pro
   git init
   git add .
   git commit -m "CAD Convert Pro"
   git branch -M main
   git remote add origin https://github.com/<your-username>/cadconvert-pro.git
   git push -u origin main
   ```
3. In Render: **New +** → **Web Service** → connect your GitHub repo.
4. Render will detect `render.yaml` automatically and pre-fill everything.
   If it doesn't, set these manually:
   - **Root Directory:** `backend`
   - **Runtime:** Python 3
   - **Build Command:** `pip install -r requirements.txt`
   - **Start Command:** `uvicorn main:app --host 0.0.0.0 --port $PORT`
   - **Instance Type:** Free
5. Click **Create Web Service**. First build takes 3–6 minutes (OpenCV is a
   large dependency). Watch the logs for `Application startup complete.`
6. Copy your live URL — it looks like:
   ```
   https://cadconvert-api.onrender.com
   ```
7. Test it directly in your browser:
   ```
   https://cadconvert-api.onrender.com/api/health
   ```
   You should see `{"status":"ok","service":"cadconvert-backend"}`.

> No GitHub account? Render also supports dragging a zip up via their
> dashboard's manual deploy option, but Git-based deploy is the reliable
> path and lets Render auto-redeploy on future changes.

---

## Part 2 — Point the frontend at your backend

Open `frontend/index.html`, find this clearly-marked block near the top of
the `<script>` section, and replace the URL:

```js
// >>> DEPLOYMENT CONFIG — EDIT THIS LINE BEFORE UPLOADING TO NETLIFY <<<
const API_BASE = window.CADCONVERT_API_BASE || "http://localhost:8000";
```

becomes:

```js
const API_BASE = window.CADCONVERT_API_BASE || "https://cadconvert-api.onrender.com";
```

Save the file.

---

## Part 3 — Deploy the frontend to Netlify (free)

**Easiest way — drag and drop, no account setup needed for a first look:**

1. Go to **[app.netlify.com/drop](https://app.netlify.com/drop)**
2. Drag your whole `frontend` folder onto the page
3. Netlify gives you a live URL in seconds, e.g.
   `https://cadconvert-pro-a1b2c3.netlify.app`
4. Sign up (free) to keep the site permanently and get a custom subdomain

**Recommended way — connected to Git, so it auto-redeploys:**

1. Push the project to GitHub (same repo as the backend is fine)
2. In Netlify: **Add new site** → **Import an existing project** → pick your repo
3. Set:
   - **Base directory:** *(leave blank)*
   - **Publish directory:** `frontend`
   - **Build command:** *(leave blank — there's no build step)*
4. Deploy. Netlify already picks this up automatically via `netlify.toml`
   in the repo root.

---

## Part 4 — Lock CORS down (optional but recommended)

By default the backend accepts requests from any origin (`*`), which is
fine to get started. Once your Netlify URL is live, tighten it:

1. In Render → your service → **Environment**
2. Add an environment variable:
   ```
   Key:   ALLOWED_ORIGINS
   Value: https://cadconvert-pro-a1b2c3.netlify.app
   ```
   (comma-separate multiple origins if you also have a custom domain)
3. Render redeploys automatically. Now only your site can call the API.

---

## Part 5 — Verify the live app

1. Open your Netlify URL
2. Upload a sample floor plan image, set a scale (e.g. `1:100`)
3. Click **Convert to DXF**
4. First request after a period of inactivity: expect ~30–60 seconds
   while Render wakes the free instance up — the UI now tells you this
5. Subsequent requests are fast (a few seconds)
6. Download the DXF and open it in any CAD viewer to confirm it's valid

---

## Troubleshooting

| Symptom | Cause | Fix |
|---|---|---|
| "Couldn't reach the conversion server" | `API_BASE` still points at `localhost` | Re-check Part 2, redeploy frontend |
| Request hangs ~60s then works | Render free instance was asleep | Normal — expected on the free tier |
| `CORS` error in browser console | `ALLOWED_ORIGINS` set too strictly | Add your exact Netlify URL, no trailing slash |
| Render build fails on OpenCV | Wrong Python version | Confirm `runtime.txt` / `PYTHON_VERSION` env var is `3.11.9` |
| 413 "File exceeds limit" | File over 20 MB | Expected — it's a deliberate validation limit, raise `MAX_FILE_MB` in `main.py` if you need more |

---

## Upgrading later (optional)

If the 15-minute sleep / cold start becomes annoying:
- Render **Starter** plan ($7/month) keeps the backend always-on
- Netlify's free tier has no such limitation — the frontend stays instant either way
- A free uptime pinger (e.g. UptimeRobot, free tier) hitting `/api/health`
  every 10 minutes will also keep the free instance awake during the day
