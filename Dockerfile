# check=skip=SecretsUsedInArgOrEnv
# (The skipped check flags IRC_REQUIRE_OPERATOR_AUTH by name; it holds no
# secret. Real secrets are passed at run time, never baked into the image.)
#
# One image, two services: the dashboard (default command) and the simulated
# payment API (override the command, see README "Deployment").
FROM python:3.11-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1 \
    PIP_ROOT_USER_ACTION=ignore \
    HF_HOME=/app/.cache/huggingface \
    ANONYMIZED_TELEMETRY=False \
    # Fail closed: the dashboard is private and its controls stay disabled
    # until an operator password is configured.
    IRC_REQUIRE_OPERATOR_AUTH=true \
    IRC_DASHBOARD_ACCESS=private \
    # Runtime state lives under /data: mount one volume there to keep it.
    IRC_DB_PATH=/data/incidents.db \
    IRC_LOG_DIR=/data/logs \
    IRC_CHROMA_DIR=/data/chroma_db \
    IRC_EVALUATION_RESULTS_DIR=/data/evaluation-results

WORKDIR /app

COPY requirements.txt ./
RUN python -m pip install -r requirements.txt

COPY . .

# Run as an unprivileged user. /data (SQLite, ChromaDB, logs, evaluation
# results) and the model cache must be writable by it.
RUN useradd --create-home --uid 10001 app \
    && mkdir -p /data/logs "$HF_HOME" \
    && chown -R app:app /app /data
USER app

# Download the embedding model at build time so start-up does not depend on
# the Hugging Face Hub. The knowledge base itself is indexed on first start.
RUN python -c "from sentence_transformers import SentenceTransformer; SentenceTransformer('all-MiniLM-L6-v2')"
ENV HF_HUB_OFFLINE=1

EXPOSE 8501
CMD ["sh", "-c", "exec python -m streamlit run app.py --server.port=${PORT:-8501} --server.address=0.0.0.0 --server.headless=true --browser.gatherUsageStats=false"]
