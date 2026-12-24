FROM python:3.13-slim-bookworm@sha256:e7eb637a371cde6969075753238611dfda78dc9eeea4b5790708ebf4f1addee7 AS service
ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    HOME=/tmp \
    USL_KNOWLEDGE_ROOT=/data/files \
    USL_KNOWLEDGE_STATE=/data/state \
    GIT_COMMITTER_NAME="USL Knowledge" \
    GIT_COMMITTER_EMAIL=knowledge@localhost
RUN apt-get update \
    && apt-get install --yes --no-install-recommends git openssh-client \
    && rm -rf /var/lib/apt/lists/* \
    && useradd --uid 10001 --no-create-home knowledge \
    && install -d -o knowledge -g knowledge /data
WORKDIR /app
COPY services/usl-knowledge-live/requirements.txt ./
RUN python -m pip install --no-cache-dir --requirement requirements.txt
COPY services/usl-knowledge-live/app.py services/usl-knowledge-live/canvas_doc.py services/usl-knowledge-live/note_doc.py services/usl-knowledge-live/texts.py services/usl-knowledge-live/rooms.py services/usl-knowledge-live/repositories.py services/usl-knowledge-live/reports.py services/usl-knowledge-live/history.py services/usl-knowledge-live/pictures.py ./
USER knowledge
VOLUME /data
EXPOSE 8190
HEALTHCHECK --interval=30s --timeout=3s --start-period=10s \
    CMD ["python", "-c", "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8190/healthz', timeout=2)"]
# One process: a file has one shared document, held in memory.
CMD ["python", "-m", "uvicorn", "app:app", "--host", "0.0.0.0", "--port", "8190", "--log-level", "warning", "--no-access-log", "--ws", "websockets"]

FROM service AS test
COPY services/usl-knowledge-live/test_app.py services/usl-knowledge-live/test_canvas_doc.py services/usl-knowledge-live/test_note_doc.py services/usl-knowledge-live/test_rooms.py services/usl-knowledge-live/test_repositories.py services/usl-knowledge-live/test_reports.py services/usl-knowledge-live/test_pictures.py ./
RUN python -m unittest

FROM service
