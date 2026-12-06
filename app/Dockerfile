# ---- frontend-build: Svelteのビルド ----
FROM node:22-slim AS frontend-build
WORKDIR /build/frontend
COPY frontend/package.json frontend/package-lock.json ./
RUN npm ci
COPY frontend/ ./
RUN npm run build

# ---- runtime: FastAPI（認証代理・/grafanaプロキシ・静的アセット配信） ----
FROM python:3.12-slim AS runtime
RUN pip install --no-cache-dir uv

WORKDIR /app/backend
COPY backend/pyproject.toml backend/uv.lock ./
COPY backend/src ./src
RUN uv sync --no-dev --frozen

COPY entrypoint.sh /app/entrypoint.sh
RUN chmod +x /app/entrypoint.sh

COPY --from=frontend-build /build/frontend/dist /app/frontend/dist

ENV PATH="/app/backend/.venv/bin:${PATH}"
WORKDIR /app/backend

EXPOSE 8080
ENTRYPOINT ["/app/entrypoint.sh"]
