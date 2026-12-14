# Artists Equity Camera Change Review

Review screenplay camera changes against their source passages, save edits, and export them to Excel. The local design plan, `Artists_Equity_Design_Plan.md`, is shared separately from the codebase.

## Run with Docker

From the repository root, start Docker and run:

```sh
docker compose up --build --wait --wait-timeout 220
```

Open [the local app](http://127.0.0.1:8000). It should show **API connected**. Both `/api/health` and `/healthz` return `{"status":"ok"}`. Stop the app with `docker compose down`.

Compose starts a private ClamAV scanner and a network-isolated PDF parser. Allow time for the scanner to load or refresh its signatures on first boot. The official ClamAV image used here is x86-64, so Docker must support x86-64 emulation on ARM hosts.

## Try the review workflow

At [localhost:8000](http://127.0.0.1:8000), choose **Try sample**. The app sends the synthetic screenplay through the same scanner and parser as a regular upload. Select a camera change to highlight its original passage, edit the description or reviewed excerpt, and choose **Save changes**. **Download Excel** exports the saved rows with their original PDF evidence.

The sample uses seven hand-labeled suggestions and requires no model key. Other text-based PDFs can be uploaded and read in the script panel. Live suggestions are a later milestone.

With Compose running, run `python3 backend/tests/smoke_compose.py` from the repository root to verify the scanner, parser, sample suggestions, and session boundary without a browser.

The intake API accepts one multipart `file` per `POST /api/jobs` and returns a job ID. Use its session cookie to poll `GET /api/jobs/{job_id}`, save a row with `PATCH /api/jobs/{job_id}/changes/{row_id}`, download `GET /api/jobs/{job_id}/export.xlsx`, or clear the job with `DELETE /api/jobs/{job_id}`. An edit sends `expected_revision`, `description`, and `reviewed_excerpt`. A stale revision returns HTTP 409.

Uploads are limited to 10 MiB and must have selectable text. An image, interactive content, password protection, or an incomplete security scan stops the job. Workspaces expire after 60 idle minutes by default and are cleared on restart. The app binds to localhost for this development setup.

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

With Compose running, install the browser with `npx playwright install chromium` from `frontend/`, then run `npm run test:e2e`. The browser test saves a review edit, reloads the workspace, and checks the downloaded workbook.

The [fixture guide](backend/tests/fixtures/synthetic/README.md) describes the synthetic PDFs, their hand-labeled answers, and how to regenerate them.
