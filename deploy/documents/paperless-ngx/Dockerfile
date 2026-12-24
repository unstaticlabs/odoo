# Renovate reads the version and the source commit together (renovate.json).
# Its pull request changes only these two values. The base image digest, the
# archive SHA-256 and the overlay hashes stay manual (README.md).
# renovate: datasource=github-tags depName=paperless-ngx/paperless-ngx
ARG PAPERLESS_VERSION=v3.6.3
ARG PAPERLESS_BASE_IMAGE=ghcr.io/paperless-ngx/paperless-ngx@sha256:51992fd0d2b070a52c55b389025ee13d80991f05828f3c07b360e15d6a58b517
ARG PAPERLESS_FRONTEND_BUILD_IMAGE=node@sha256:996f094d0487f4f9cbc9227a4ebba56e011d3653679909b04a9fa6dc7ab54aa4
ARG PAPERLESS_SOURCE_URL=https://github.com/paperless-ngx/paperless-ngx/archive/53e5bf00b0c128b4b97abf112851c0448d22293c.tar.gz

FROM ${PAPERLESS_BASE_IMAGE} AS frontend-source

ARG PAPERLESS_SOURCE_URL
ADD --checksum=sha256:e73ce99c81357cfff080ddd86ea6db816de2fe5ec3b133b35951612a2d3d823c \
    ${PAPERLESS_SOURCE_URL} /tmp/paperless-source.tar.gz
COPY --chmod=0755 \
    deploy/documents/paperless-ngx/apply_frontend_overlay.py \
    /tmp/usl-apply-paperless-frontend-overlay.py
COPY deploy/documents/paperless-ngx/overlay/src-ui/ /tmp/usl-src-ui-overlay/

RUN mkdir -p /tmp/paperless-source \
    && tar -xzf /tmp/paperless-source.tar.gz \
        --directory /tmp/paperless-source --strip-components=1 \
    && cp -a /tmp/usl-src-ui-overlay/. /tmp/paperless-source/src-ui/ \
    && python /tmp/usl-apply-paperless-frontend-overlay.py \
        /tmp/paperless-source/src-ui

FROM ${PAPERLESS_FRONTEND_BUILD_IMAGE} AS compile-frontend

COPY --from=frontend-source /tmp/paperless-source/src-ui /src/src-ui

WORKDIR /src/src-ui
RUN corepack enable \
    && pnpm install --frozen-lockfile
RUN ./node_modules/.bin/ng build --configuration production --localize=false
RUN ./node_modules/.bin/ng build --configuration production

FROM ${PAPERLESS_BASE_IMAGE}

# Keep the bundled Tika 3 client as the default. A paired Tika 4 stack opts in
# to the separately installed client through PYTHONPATH.
ADD --checksum=sha256:44dd7a5227ab2d25bc88b8ff282039602eaac0592e542ee0486d9535ec1be9b2 \
    https://files.pythonhosted.org/packages/81/fe/ee25b47093fc1a71fa49bffdf8ede1f6dc0fde3212fa3568fac20d63e2ac/tika_client-2.0.0-py3-none-any.whl \
    /tmp/tika_client-2.0.0-py3-none-any.whl
RUN python -m pip install --no-deps --no-cache-dir --target /opt/usl/tika-client-v4 /tmp/tika_client-2.0.0-py3-none-any.whl \
    && rm /tmp/tika_client-2.0.0-py3-none-any.whl \
    && python -c 'from importlib.metadata import version; assert version("tika-client") == "1.0.0"' \
    && PYTHONPATH=/opt/usl/tika-client-v4 python -c 'from importlib.metadata import version; import httpx; from tika_client import TikaClient; assert version("tika-client") == "2.0.0"'

LABEL com.unstaticlabs.paperless.tika4-client="2.0.0"

COPY --chmod=0644 deploy/documents/paperless-ngx/overlay/paperless_ai/*.py /usr/src/paperless/src/paperless_ai/
COPY --chmod=0644 \
    deploy/documents/paperless-ngx/overlay/paperless_usl_ranges.py \
    /usr/src/paperless/src/paperless_usl_ranges.py
COPY --chmod=0644 deploy/documents/paperless-ngx/overlay/paperless_usl_tag_scores.py /usr/src/paperless/src/paperless_usl_tag_scores.py
COPY --chmod=0644 deploy/documents/paperless-ngx/overlay/paperless_usl_gotenberg.py \
    /usr/src/paperless/src/paperless_usl_gotenberg.py
COPY deploy/documents/paperless-ngx/overlay/paperless_personal_ai/ \
    /usr/src/paperless/src/paperless_personal_ai/
COPY deploy/documents/paperless-ngx/overlay/paperless_tag_review/ \
    /usr/src/paperless/src/paperless_tag_review/
COPY --chmod=0755 \
    deploy/documents/paperless-ngx/apply_overlay.py \
    /tmp/usl-apply-paperless-overlay.py
COPY --chmod=0755 \
    deploy/documents/paperless-ngx/verify_preview_contract.py \
    /tmp/usl-verify-paperless-preview-contract.py
COPY --chmod=0644 \
    deploy/documents/paperless-ngx/tests/test_gotenberg_contract.py \
    /tmp/usl-test-paperless-gotenberg-contract.py
COPY --from=compile-frontend --chown=root:root \
    /src/src/documents/static/frontend/ \
    /usr/src/paperless/src/documents/static/frontend/

RUN python /tmp/usl-apply-paperless-overlay.py \
    && python /tmp/usl-verify-paperless-preview-contract.py \
    && PYTHONPATH=/usr/src/paperless/src python /tmp/usl-test-paperless-gotenberg-contract.py \
    && python -m compileall -q \
        /usr/src/paperless/src/paperless_usl_tag_scores.py \
        /usr/src/paperless/src/paperless_usl_ranges.py \
        /usr/src/paperless/src/paperless_usl_gotenberg.py \
        /usr/src/paperless/src/paperless/parsers/tika.py \
        /usr/src/paperless/src/paperless/parsers/mail.py \
        /usr/src/paperless/src/paperless_ai/semantic_api.py \
        /usr/src/paperless/src/paperless_personal_ai \
        /usr/src/paperless/src/paperless_tag_review \
        /usr/src/paperless/src/documents/management/commands/document_retagger.py \
        /usr/src/paperless/src/documents/bulk_edit.py \
        /usr/src/paperless/src/documents/bulk_operations.py \
        /usr/src/paperless/src/documents/serialisers.py \
        /usr/src/paperless/src/documents/workflows/ai.py \
        /usr/src/paperless/src/documents/search/_backend.py \
        /usr/src/paperless/src/documents/search/_schema.py \
        /usr/src/paperless/src/documents/signals/handlers.py \
        /usr/src/paperless/src/documents/tasks.py \
        /usr/src/paperless/src/paperless/urls.py \
        /usr/src/paperless/src/paperless/settings/__init__.py \
        /usr/src/paperless/src/paperless/serialisers.py \
        /usr/src/paperless/src/paperless_ai/embedding.py \
        /usr/src/paperless/src/paperless_ai/client.py \
        /usr/src/paperless/src/paperless_ai/ai_classifier.py \
        /usr/src/paperless/src/paperless_ai/chat.py \
        /usr/src/paperless/src/documents/views.py \
    && rm \
        /tmp/usl-apply-paperless-overlay.py \
        /tmp/usl-verify-paperless-preview-contract.py \
        /tmp/usl-test-paperless-gotenberg-contract.py

# The base image collected and compressed its own frontend. WhiteNoise serves
# those .gz and .br copies to every browser, so collect and compress again, as
# the base image does, or browsers keep receiving the upstream frontend. Since
# 3.6.3 the base image leaves the frontend and the collected files to root, so
# that a start with another USERMAP_UID does not change their owner. Take the
# collected files back for the paperless user, then give them to root again.
RUN chown -hR paperless:paperless /usr/src/paperless/static \
    && PAPERLESS_SECRET_KEY=build-time-dummy s6-setuidgid paperless \
        python3 manage.py collectstatic --clear --no-input --link \
    && /usr/local/bin/deduplicate.py /usr/src/paperless/static/ \
    && chown -hR root:root /usr/src/paperless/static

LABEL org.opencontainers.image.title="USL Paperless-ngx Distribution" \
      org.opencontainers.image.version="3.6.3-usl.1" \
      org.opencontainers.image.revision="53e5bf00b0c128b4b97abf112851c0448d22293c" \
      com.unstaticlabs.paperless.base-digest="sha256:51992fd0d2b070a52c55b389025ee13d80991f05828f3c07b360e15d6a58b517" \
      com.unstaticlabs.paperless.patch="scoped-lexical-search-v1+permission-vector-invariance-v3+deferred-bulk-index-v1+semantic-search-api-v2+personal-gemini-v1+ollama-batch-v1+preview-contract-v1+byte-range-download-v1+workflow-ai-disabled-v1+tag-scores-v1+atomic-index-v1+reviewed-tags-v1+gotenberg-9-archive-pdfa-v1"
