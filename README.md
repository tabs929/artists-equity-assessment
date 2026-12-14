# Artists Equity Camera Change Review

Starter application for reviewing screenplay camera changes. The landing page checks the API connection. The local design plan, `Artists_Equity_Design_Plan.md`, describes the planned upload, detection, review, and export workflow. It is shared separately from the codebase.

## Run with Docker

From the repository root, start Docker and run:

```sh
docker compose up --build --wait --wait-timeout 220
```

Open [the local app](http://127.0.0.1:8000). It should show **API connected**. Both `/api/health` and `/healthz` return `{"status":"ok"}`. Stop the app with `docker compose down`.

Compose starts a private ClamAV scanner and a network-isolated PDF parser. Allow time for the scanner to load or refresh its signatures on first boot. The official ClamAV image used here is x86-64, so Docker must support x86-64 emulation on ARM hosts.

## Try PDF intake

With Compose running, run `python3 backend/tests/smoke_compose.py` from the repository root. This uploads the synthetic screenplay, checks the session boundary, verifies two pages of extracted text, and clears the job.

The intake API accepts one multipart `file` per `POST /api/jobs` and returns a job ID. Send the session cookie when polling `GET /api/jobs/{job_id}` or clearing it with `DELETE /api/jobs/{job_id}`. Uploads are limited to 10 MiB and must have selectable text. An image, interactive content, password protection, or an incomplete security scan stops the job. Workspaces expire after 60 idle minutes by default and are cleared on restart. The app binds to localhost for this development setup.

## Run in development

Use Node.js 24, npm, Python 3.14, and uv. Start FastAPI from one terminal:

```sh
cd backend
uv run --locked uvicorn app.main:app --reload
```

Start Vite from a second terminal:

```sh
cd frontend
npm ci
npm run dev
```

Open the URL printed by Vite. Vite proxies API requests to FastAPI on port 8000. The two-process setup is sufficient for the landing page and health endpoints. Use Compose to exercise PDF intake with the scanner and isolated parser.

## Verify

Run `uv run --locked pytest` from `backend/` and `npm run build` from `frontend/`. The frontend build runs TypeScript checks and writes to `frontend/dist/`. Restart FastAPI after building to serve the compiled UI and API from port 8000.

The [fixture guide](backend/tests/fixtures/synthetic/README.md) describes the synthetic PDFs, their hand-labeled answers, and how to regenerate them.
