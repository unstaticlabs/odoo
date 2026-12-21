# syntax=docker/dockerfile:1.7

# Pocket ID v3.3.0 with the USL fresh-passkey patch. The build stages mirror
# upstream's docker/Dockerfile for this release; only the source checkout, the
# patch and the test stage are ours.
# Renovate reads the version and the commit of the tag together
# (renovate.json). A new release changes both in one pull request, and the
# patch then fails `git apply --check` until someone rebases it.
# renovate: datasource=github-tags depName=pocket-id/pocket-id
ARG POCKET_ID_VERSION=v3.3.0
ARG POCKET_ID_COMMIT=38991ec3ff4b1d13809b09cfa4a5f05f5c52372e

FROM alpine/git:v2.54.0 AS source
ARG POCKET_ID_COMMIT
WORKDIR /src
RUN git clone --filter=blob:none https://github.com/pocket-id/pocket-id.git . \
    && git checkout --detach "${POCKET_ID_COMMIT}" \
    && test "$(git rev-parse HEAD)" = "${POCKET_ID_COMMIT}"
COPY services/usl-pocket-id/pocket-id-v3.3.0-fresh-passkey.patch /tmp/fresh-passkey.patch
RUN git apply --check /tmp/fresh-passkey.patch \
    && git apply /tmp/fresh-passkey.patch \
    && rm -rf .git

FROM --platform=$BUILDPLATFORM ghcr.io/voidzero-dev/vite-plus:1.11.1 AS frontend-builder
ENV CI=true
WORKDIR /app
COPY --from=source --chown=vp:vp /src/package.json /src/pnpm-workspace.yaml /src/pnpm-lock.yaml /src/.node-version ./
COPY --from=source --chown=vp:vp /src/frontend/package.json ./frontend/
COPY --from=source --chown=vp:vp /src/packages/tests/package.json ./packages/tests/
COPY --from=source --chown=vp:vp /src/packages/email-templates/package.json ./packages/email-templates/
COPY --from=source --chown=vp:vp /src/packages/ui/package.json ./packages/ui/
RUN --mount=type=cache,id=pocket-id-pnpm,target=/home/vp/.local/share/pnpm/store,sharing=locked,uid=1000,gid=1000 \
    vp -C frontend install --frozen-lockfile --prefer-offline
COPY --from=source --chown=vp:vp /src/packages/ui ./packages/ui/
COPY --from=source --chown=vp:vp /src/frontend ./frontend/
RUN --mount=type=cache,target=/app/frontend/node_modules/.vite,uid=1000,gid=1000 \
    --mount=type=cache,target=/app/frontend/.svelte-kit,uid=1000,gid=1000 \
    BUILD_OUTPUT_PATH=dist vp -C frontend run build

FROM golang:1.27.4-alpine AS backend-builder
ARG BUILD_TAGS=""
WORKDIR /build
COPY --from=source /src/backend/go.mod /src/backend/go.sum ./
RUN --mount=type=cache,target=/go/pkg/mod go mod download
COPY --from=source /src/backend ./
COPY --from=frontend-builder /app/frontend/dist ./frontend/dist
COPY --from=source /src/.version .version
WORKDIR /build/cmd
RUN --mount=type=cache,target=/go/pkg/mod \
    --mount=type=cache,target=/root/.cache/go-build \
    VERSION="$(cat /build/.version)-usl1" \
    && CGO_ENABLED=0 GOOS=linux go build \
    -tags "${BUILD_TAGS}" \
    -ldflags="-X github.com/pocket-id/pocket-id/backend/internal/version.Current=${VERSION} -buildid=${VERSION}" \
    -trimpath -o /build/pocket-id .

FROM backend-builder AS backend-test
WORKDIR /build
RUN --mount=type=cache,target=/go/pkg/mod \
    --mount=type=cache,target=/root/.cache/go-build \
    go test -tags=exclude_frontend,unit ./internal/common ./internal/oidc ./internal/webauthn

FROM gcr.io/distroless/static-debian13:nonroot@sha256:8ce6dd87e9823c5b48dcfb2c8604714ccb351ce59607327bcc4957448da279b5
WORKDIR /app
COPY --from=backend-builder /build/pocket-id /app/pocket-id
# Upstream v3 runs as this user. An existing data volume must belong to it
# before the first start: chown -R 65532:65532 on the volume.
USER 65532:65532
WORKDIR /app/data
WORKDIR /app/cache
WORKDIR /app
EXPOSE 1411 1414/udp
ENV APP_ENV=production
HEALTHCHECK --interval=90s --timeout=5s --start-period=10s --retries=3 CMD ["/app/pocket-id", "healthcheck"]
CMD ["/app/pocket-id"]
