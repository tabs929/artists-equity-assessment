# Artists Equity Camera Change Review

Upload a screenplay PDF, review suggested camera changes against the source, and export one row per change to Excel. The app uses React, FastAPI, ClamAV, and Qwen4 via OpenRouter.

## Run the demo

Start Docker and run this command from the repo root.

```sh
docker compose up --build --wait --wait-timeout 220
```

Open [localhost:8000](http://127.0.0.1:8000) and select **Try sample**. The bundled screenplay has seven labeled changes and works without an API key. ARM hosts need x86-64 emulation for the ClamAV container.

1. Select a camera change to highlight its evidence. Edit it and choose **Save and confirm**.
2. Use **More** beside a passage to add a change, correct the text, or move the evidence.
3. Select **Download Excel**. The single **Camera Changes** tab includes the page, change type, reviewed excerpt, complete original passage, and review details.

## Analyze your own PDF

Create `.env` from `.env.example` if needed. In OpenRouter, enable zero-data-retention routing and turn off input/output logging and safety retention. Set these values in `.env`.

- `DETECTION_PROVIDER=openrouter`
- `OPENROUTER_API_KEY` with your OpenRouter key
- `OPENROUTER_PRIVACY_CONFIRMED=true` once the privacy settings are in place
- `LIVE_ANALYSIS_ACCESS_CODE` with a random 24–256 character printable ASCII code without spaces

Rerun the Docker command to apply the settings. PDFs need selectable text and must be at most 10 MiB. Re-uploading the same PDF in the same browser session reuses available results. **Clear screenplay** deletes the workspace. Workspaces also expire after 60 idle minutes by default or on restart.

Live analysis defaults to $0.30 per run and $1.00 per day. For hosting, set `APP_ORIGIN` to the exact HTTPS origin, keep `LIVE_ANALYSIS_LOCAL_ONLY=false`, and preserve the `analysis_usage` volume. Keep credentials in the ignored `.env` file.

## Verify

Run the backend tests and frontend build from the repo root with Python 3.14, uv, and Node.js 24.

```sh
(cd backend && uv run --locked pytest)
(cd frontend && npm ci && npm run build)
```

Run the smoke test and browser suite with the default mock-mode Compose stack running.

```sh
python3 backend/tests/smoke_compose.py
(cd frontend && npx playwright install chromium && npm run test:e2e)
```

[GitHub Actions](.github/workflows/ci.yml) runs the tests, browser checks, and security scans. AWS deployment is manual. See the [fixture guide](backend/tests/fixtures/synthetic/README.md) for the evaluation data.
