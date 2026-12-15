# ---- frontend-build: Svelteのビルド ----
FROM node:22-slim AS frontend-build
WORKDIR /build/frontend
# 独自CA証明書（任意。TLSインスペクション環境向け）。Node.jsは内蔵のルート証明書を使いシステムの
# CAストアを見ないため、証明書がある場合のみ npm ci の実行時に NODE_EXTRA_CA_CERTS で指定する
COPY extra-ca-certs/ /tmp/extra-ca-certs/
COPY frontend/package.json frontend/package-lock.json ./
RUN set -eu; \
    if ls /tmp/extra-ca-certs/*.crt >/dev/null 2>&1; then \
      cat /tmp/extra-ca-certs/*.crt > /tmp/extra-ca.pem; \
      export NODE_EXTRA_CA_CERTS=/tmp/extra-ca.pem; \
    fi; \
    npm ci
COPY frontend/ ./
RUN npm run build

# ---- runtime: FastAPI（認証代理・/grafanaプロキシ・静的アセット配信） ----
FROM python:3.12-slim AS runtime
# 独自CA証明書（任意）。システムのCAストアへ追加する（pipはこれを参照する）
COPY extra-ca-certs/ /usr/local/share/ca-certificates/extra/
RUN update-ca-certificates
RUN pip install --no-cache-dir uv

WORKDIR /app/backend
COPY backend/pyproject.toml backend/uv.lock ./
COPY backend/src ./src
# uvは既定ではシステムのCAストアを見ないため、証明書がある場合のみ SSL_CERT_FILE で指定する
RUN set -eu; \
    if ls /usr/local/share/ca-certificates/extra/*.crt >/dev/null 2>&1; then \
      export SSL_CERT_FILE=/etc/ssl/certs/ca-certificates.crt; \
    fi; \
    uv sync --no-dev --frozen

COPY entrypoint.sh /app/entrypoint.sh
RUN chmod +x /app/entrypoint.sh

COPY --from=frontend-build /build/frontend/dist /app/frontend/dist

ENV PATH="/app/backend/.venv/bin:${PATH}"
WORKDIR /app/backend

EXPOSE 8080
ENTRYPOINT ["/app/entrypoint.sh"]
