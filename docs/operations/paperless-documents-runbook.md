# Paperless and Documents operations

Paperless is the archive backend for the native Odoo Documents application.
It runs as a profile of the unified runtime and has no standalone QA or
pre-production stack.

## Authority and access

Odoo owns companies, business links, and access decisions. Paperless owns the
archive originals, previews, OCR text, metadata, versions, search data, and
Trash. Users enter through Odoo or the governed Pocket ID route; Paperless
roles must not grant broader access than Odoo.

Files attached to supported Odoo records remain immediately available in Odoo
and enter the archive asynchronously with their company, record, and safe
classification context.

## Runtime checks

Inspect a protected local runtime without restarting it:

```bash
migration/manage transition status --runtime <runtime-id>
```

Confirm:

- Odoo, Paperless web, PostgreSQL, broker, task workers, and search/vector
  services are healthy;
- native macOS Ollama or the Linux production container matches the recorded
  BGE manifest;
- originals and previews are readable;
- OCR, metadata, permissions, business links, and versions are consistent;
- queues contain no unexplained pending, processing, or failed work;
- Tantivy and vector coverage match the accepted archive identity.

## Office and email previews

Paperless extracts Office text through Tika and renders its PDF preview through
Gotenberg. Email previews also use Gotenberg. Compose uses 9.8 by default. Paperless chooses the API
from the selected image's version tag, so a local image pin to Gotenberg 8
continues to work. The Paperless image alone uses the Gotenberg 8 API. When a
separately managed stack moves to Gotenberg 9, update its renderer pin and set
`USL_PAPERLESS_GOTENBERG_API_MAJOR=9` on the Paperless webserver.
While the managed renderer stays on Gotenberg 8, an earlier Paperless image
can use that same renderer. To roll back after activating Gotenberg 9,
restore the renderer pin and the matching API setting together before
rolling back to a Paperless image that only supports Gotenberg 8.

After changing the renderer, import a synthetic Office document and email
through Paperless. Check that search finds their text, the originals download
unchanged, and the previews use the configured PDF/A profile. The renderer's health
endpoint only confirms that it is ready to receive a request.

## Upgrading and rolling back Paperless

**Index rebuild on every version change of the search schema.** Paperless 3.6
changed the full-text index schema from 4 to 5. The first start of 3.6 runs
`document_index reindex --if-needed` in the `init-search-index` step, before
the webserver starts. Until it ends, Paperless answers nothing, and the Odoo
Documents calls to it (search, previews, archiving) fail or wait. Measured on
the 3.6.2 overlay image under the staging limits (768m, one CPU), upgrading from
3.5.1 with the archive's order of magnitude of 2,000 documents (about 7 KB of
text each): 8 s and 275 MiB for the rebuild itself, 41 s from container start to
the first HTTP answer. The time and memory grow with the archive: 10,000
documents took 24 to 38 s and 446 MiB, and 30,000 documents took 111 s and
789 MiB, which exceeds the 768m limit and spills into swap (still completes).
The healthcheck start period is 300 s. Rolling back to 3.5.1 rebuilds the index
once more (schema 5 back to 4), with the same unavailability.

**Rolling back in place (3.6 to 3.5.1) needs one extra step.** 3.6 signs the
values it stores in the Django cache, and 3.5.1 cannot read them: until the
entries expire (about 50 minutes) cached reads such as
`/api/documents/<id>/metadata/` answer HTTP 500. After the 3.5.1 webserver is up,
delete the Django cache keys, which all start with `:1:`, and nothing else
(`PAPERLESS_REDIS_PREFIX` is unset here; a prefix would come first in the key).
Run it from the project directory of the stack being rolled back.
Do not flush the whole database: the Celery queue and task results live in the
same Redis database and a flush drops queued work.

```bash
docker compose --profile paperless exec -T paperless-broker sh -c \
  "valkey-cli --scan --pattern ':1:*' | xargs -r -n 100 valkey-cli unlink"
```

The command prints the number of keys removed. Sessions survive, because they
fall back to the database. Check with
`valkey-cli --scan --pattern ':1:*'`, which must list nothing, and reload a
document. Release rollbacks use a broker volume per generation and do not need
this step; it is for a manual rollback that keeps the current broker volume.
Upgrading needs nothing: 3.6 treats unsigned entries as misses.

## User and permission reconciliation

Pocket ID subjects map to existing Odoo users. Odoo company and record rules
remain authoritative. Reconcile Paperless users only through the governed
Pocket ID helper for the same runtime identity; never create a parallel local
user or infer permissions from an email address alone.

For an access incident:

1. identify the Odoo user, active companies, business record, and document;
2. verify the Odoo ACL and record rule without `sudo`;
3. inspect the cached Paperless permission and exact document identity;
4. reproduce on a disposable clone;
5. repair the governing Odoo relationship or synchronization behavior;
6. confirm that another company cannot read the record.

## Recovery

The production recovery unit includes Paperless PostgreSQL, broker state,
media, data/search, Trash, export, Tantivy, vectors, and the matching Odoo and
Ollama state. Independent restore must reach exact parity without OCR,
re-ingestion, vector rebuild, or model download. See
[Production operations](production.md).

## External providers

Personal Gemini and other providers are explicit user opt-ins. Missing or
invalid personal credentials must fail without exposing secrets or blocking
the local BGE path. Keep provider keys outside runtime JSON, Compose scope,
logs, screenshots, and committed configuration.
