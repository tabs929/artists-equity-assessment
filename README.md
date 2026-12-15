# Artists Equity Camera Change Review

Review screenplay camera changes against their source passages, save edits, and export the reviewed changes to Excel. The local design plan is shared separately from the codebase.

## Run with Docker

From the repository root, start Docker and run:

```sh
docker compose up --build --wait --wait-timeout 220
```

Open [the local app](http://127.0.0.1:8000). Both `/api/health` and `/healthz` return `{"status":"ok"}`. Stop the app with `docker compose down`.

Compose starts a private ClamAV scanner and a network-isolated PDF parser. Allow time for the scanner to load or refresh its signatures on first boot. The ClamAV image uses x86-64, so ARM hosts need x86-64 Docker emulation.

## Host a reviewer demo

Run the same Compose stack on a Linux VM. Oracle Cloud Always Free offers an ARM-based Ampere A1 VM with up to 2 OCPUs and 12 GB of memory within the documented free allowance, subject to availability in the account’s home region. Enable x86-64 Docker emulation on that VM before starting Compose. [Oracle Always Free limits](https://docs.oracle.com/en-us/iaas/Content/FreeTier/freetier_topic-Always_Free_Resources.htm)

Keep port 8000 bound to localhost. Put an HTTPS reverse proxy with reviewer authentication in front of the app, set `APP_ORIGIN` to the exact HTTPS origin, and keep `LIVE_ANALYSIS_LOCAL_ONLY=false`. Keep the host’s `.env` private and preserve the `analysis_usage` volume across releases. Start in mock mode and verify the sample and Excel export through the hosted URL before enabling live analysis.

## Try the review workflow

At [localhost:8000](http://127.0.0.1:8000), choose **Try sample**. The app sends the synthetic screenplay through the same scanner and parser as a regular upload. Select a change to highlight its evidence and edit its description. Open **Change details** to edit the category, scene, locations, coverage, reviewed excerpt, or notes. Use **Save and confirm** to approve a change. The list marks only confirmed changes, and the filter can show confirmed or unconfirmed changes.

Open **More** beside a passage beside a script passage to add a change, correct the text, or move a selected change. Save the edit to keep the revised text and flag linked changes for review. **View evidence** jumps to the highlighted passage. To remove a change, select it and use **Remove change** in the editor. **Undo removal** restores the most recently removed change. The original evidence remains available for audit.

Save or cancel drafts before clicking **Download Excel**. The workbook includes **Camera Changes** with saved review data and the original **Screenplay** for reference. Saved text edits add a **Script Corrections** sheet, and incomplete runs include **Analysis Coverage**.

The sample uses seven hand-labeled changes and requires no model key. For an uploaded PDF, the local pass recognizes formal headings, common transitions, and standalone room subheadings. Model analysis finds visual changes implied by action, including arrivals, reactions, and changes in group focus. The suggested setup, timing and rationale follow the detected beat and remain editable.

## Enable model analysis

Create a local `.env` beside `compose.yaml` with `cp .env.example .env` if it does not already exist. Set `OPENROUTER_API_KEY` there. The file is hidden in Finder and ignored by Git.

In your OpenRouter account or guardrail, select zero-data-retention-only routing, opt out of safety retention, and turn off input/output logging. Then set `OPENROUTER_PRIVACY_CONFIRMED=true` and `DETECTION_PROVIDER=openrouter` in `.env`. The app uses Qwen4 35B A3B through `deepinfra/fp4`. Re-run the Compose startup command after changing the settings.

Set `LIVE_ANALYSIS_ACCESS_CODE` to a randomly generated ASCII code of 24 to 256 characters without spaces. Share it only with invited reviewers. For a hosted instance, also set its HTTPS `APP_ORIGIN`. A direct development server can opt in to code-free analysis with `LIVE_ANALYSIS_LOCAL_ONLY=true` when both the connection and browser use loopback. **Try sample** stays available without the code. Keep a dedicated, spend-limited OpenRouter key as a second layer of protection.

Choose a local PDF and click **Analyze PDF** when authorized to share its extracted text with OpenRouter. Layout cues identify spoken dialogue so it can provide context. Visible action and ambiguous formatting stay eligible for detection. Scene headings and room subheadings supply the parent location, current room, and prior room. The model returns short descriptions and evidence quotes, and the server uses source spans to verify the evidence and fill in supported departure locations.

Qwen4 recovers interrupted or unverified windows in smaller ranges. Before each paid request, the app reserves against `LIVE_ANALYSIS_RUN_LIMIT_USD` (default `$0.30`) and `LIVE_ANALYSIS_DAILY_LIMIT_USD` (default `$1.00`, resetting at midnight UTC). The daily allowance is stored in a SQLite ledger on the `analysis_usage` volume. Keep the volume across upgrades. A request with missing usage retains its reservation. `LIVE_ANALYSIS_DEADLINE_SECONDS` (default `120`) stops new requests after that point and lets in-flight requests settle. Verified rows remain available when a limit stops a run.

Uploading the same PDF in the same browser session automatically reopens existing results or joins the active job. **Clear screenplay** deletes the workspace and its reusable results.

From `backend/`, run the offline sample evaluation:

```sh
uv run --locked python -m app.evaluate --provider mock --split all
```

When the key and privacy settings are in place, run one paid smoke test against a synthetic screenplay:

```sh
uv run --locked --env-file ../.env python -m app.evaluate --provider openrouter --split tuning --limit 1
```

Use `--split holdout` for the held-out evaluation after tuning. The evaluator accepts only the checksum-verified synthetic fixtures. It reports event and strict placement scores separately, along with the prompt version, coverage, usage, and latency.

Run `uv run --locked python -m app.benchmark` from `backend/` to time the local pipeline on a generated 126-page synthetic PDF. It measures extraction, the first verified implicit change, and completion with a stubbed provider. A live synthetic run is needed to measure OpenRouter latency or model quality.

Run `uv run --locked pytest tests/test_detection_refinement.py` to check the offline passage classifier and evidence guard. The test feeds 50 labeled visual beats and the same 50 lines as dialogue through a stubbed provider. Use the live holdout evaluation to measure model recall and latency.

With Compose running, run `python3 backend/tests/smoke_compose.py` from the repository root to verify the scanner, parser, session boundary, and saved Excel export without a browser.

The intake API accepts one multipart `file` per `POST /api/jobs` and returns a job ID. For paid analysis, fetch `GET /api/detection-config` first and retain its session cookie. Send `X-Analyze-Screenplay: true` and, for an invite-only instance, `X-Analysis-Access-Code`. Send `X-Refresh-Analysis: true` to start a fresh run after a prior run finishes. Use the returned job cookie for the review routes below. Send `expected_revision` in each review mutation. A stale revision returns HTTP 409.

| Method and path under `/api/jobs/{job_id}` | Action |
| --- | --- |
| `GET /` | Read the workspace |
| `POST /changes` | Add a manual row, with an optional `source_block_id` |
| `PATCH /changes/{row_id}` | Save editable fields or use `reviewed_anchor` to replace the reviewed evidence |
| `PATCH /blocks/{block_id}` | Save `corrected_text`, or send `null` to restore the original text |
| `DELETE /changes/{row_id}` | Remove a row |
| `POST /changes/{row_id}/restore` | Restore the last removed row |
| `GET /export.xlsx` | Export saved changes, the original screenplay, and any corrections or incomplete coverage |
| `DELETE /` | Clear the session workspace |

When the model returns an incomplete response or cites evidence the app cannot verify, the app retries that section in smaller ranges and keeps suggestions it has already verified. Each provider request has its own timeout. The workspace identifies the PDF pages that still need review after recovery.

Uploads are limited to 10 MiB and must have selectable text. An image, interactive content, password protection, or an incomplete security scan stops the job. Workspaces expire after 60 idle minutes by default once analysis has finished and are cleared on restart. The app binds to localhost for this development setup.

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

Run `uv run --locked pytest -q tests/test_defensive_properties.py` from `backend/` to repeat bounded tests for upload metadata, truncated PDFs, page provenance, evidence offsets, provider responses, and literal Excel cells.

CI builds the Compose stack in mock mode and checks parser isolation, credential separation, the persistent ledger mount, workbook download, and scanner failure. The runtime smoke's `--verify-runtime` option expects `DETECTION_PROVIDER=mock` and the synthetic `OPENROUTER_API_KEY=step6-build-isolation-canary` in the test stack. Use `--expect-scanner-unavailable` only after stopping ClamAV in an isolated test stack. `SMOKE_BASE_URL` and `PLAYWRIGHT_BASE_URL` let those checks target an alternate loopback port.

CI also audits locked npm and Python packages, scans tracked files for secrets without printing matched values, and checks the built app, parser, and ClamAV images for high and critical vulnerabilities. Review both the findings and any scanner errors before release.

The [fixture guide](backend/tests/fixtures/synthetic/README.md) describes the synthetic PDFs, their hand-labeled answers, and how to regenerate them.
