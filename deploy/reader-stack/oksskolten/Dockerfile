# ==============================================================================
# Patched Oksskolten Docker Image for Legal-RSSHUB Reader Stack
#
# Pulls a pinned upstream commit of babarot/oksskolten and applies 3 focused patches:
#   0001: SSRF_ALLOWLIST_HOSTS for internal Docker services (rsshub / legal-bridge)
#   0002: CJK prose detection fix + PDF/RSS inline full-text preference
#   0003: Remote stateless Streamable HTTP MCP server mounted at POST /mcp
# ==============================================================================
FROM node:22-bookworm-slim AS base

ENV TZ=Asia/Shanghai
RUN apt-get update -qq && apt-get install -y -qq ca-certificates curl tzdata \
 && rm -rf /var/lib/apt/lists/*

FROM base AS source

ARG OKSSKOLTEN_REPO=https://github.com/babarot/oksskolten.git
ARG OKSSKOLTEN_REF=3d1504b7ad7b80bf411a9a0a048d5d07409d0ad6

RUN apt-get update -qq && apt-get install -y -qq git \
 && rm -rf /var/lib/apt/lists/*

WORKDIR /src
RUN git init \
 && git remote add origin "${OKSSKOLTEN_REPO}" \
 && git fetch --depth 1 origin "${OKSSKOLTEN_REF}" \
 && git checkout FETCH_HEAD

COPY patches/*.patch /tmp/patches/
RUN for patch_file in /tmp/patches/*.patch; do \
      echo "Applying ${patch_file}..."; \
      git apply --check "${patch_file}"; \
      git apply "${patch_file}"; \
    done

FROM base AS build

WORKDIR /app
COPY --from=source /src/package.json /src/package-lock.json* ./
RUN npm ci
COPY --from=source /src ./
RUN npm run build && npx tsc -p server/tsconfig.build.json

FROM base AS runtime

ARG OKSSKOLTEN_REF=3d1504b7ad7b80bf411a9a0a048d5d07409d0ad6
ENV NODE_ENV=production
ENV GIT_COMMIT=${OKSSKOLTEN_REF}
ENV GIT_TAG=legal-rsshub-patched

WORKDIR /app
COPY --from=source /src/package.json /src/package-lock.json* ./
RUN npm ci --omit=dev
COPY --from=build /app/dist ./dist
COPY --from=build /app/dist-server ./dist-server
COPY --from=source /src/migrations ./migrations

RUN addgroup --system app && adduser --system --ingroup app app \
 && mkdir -p /app/data && chown app:app /app/data
USER app

EXPOSE 3000
HEALTHCHECK --interval=30s --timeout=5s --start-period=15s --retries=3 \
  CMD curl -fsS http://localhost:3000/api/health || exit 1
CMD ["node", "--dns-result-order=ipv4first", "dist-server/server/index.js"]
