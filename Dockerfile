FROM node:24-bookworm-slim AS frontend
WORKDIR /project/frontend
COPY frontend/package.json frontend/package-lock.json ./
RUN npm ci --no-audit --no-fund
COPY frontend/ ./
RUN npm run build

FROM ghcr.io/astral-sh/uv:0.11.20 AS uv

FROM python:3.14-alpine AS python-runtime
ENV PATH="/project/backend/.venv/bin:$PATH" \
    PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1
WORKDIR /project/backend
RUN python -m pip uninstall --yes pip setuptools

FROM python-runtime AS python-deps
COPY --from=uv /uv /usr/local/bin/uv
COPY backend/pyproject.toml backend/uv.lock ./
RUN uv sync --locked --no-dev

FROM python-runtime AS backend
COPY --from=python-deps /project/backend/.venv /project/backend/.venv
COPY backend/app/ ./app/

FROM backend AS parser
RUN install -d -m 0700 -o 10001 -g 10001 /run/pdf-parser
USER 10001:10001
CMD ["python", "-m", "app.parser_transport"]

FROM backend AS app
COPY --from=frontend /project/frontend/dist /project/frontend/dist
COPY backend/tests/fixtures/synthetic/screenplay.pdf backend/tests/fixtures/synthetic/expected_camera_changes.json ./tests/fixtures/synthetic/
RUN install -d -m 0700 -o 10001 -g 10001 /var/lib/artists-equity
USER 10001:10001
EXPOSE 8000
CMD ["uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "8000"]
