# Image for the nightly Cloud Run Job: one container run per night, which
# executes the pipeline once and exits with its status.
FROM python:3.13-slim

# Logs reach Cloud Logging immediately, without buffering. In the container
# stdout is the log: no daily file (the filesystem dies with the instance), and
# one JSON object per line so Cloud Logging reads each line's severity.
#
# dbt writes its parse cache and logs next to the project by default; the app
# directory is not writable by the runtime user, so they go to /tmp.
ENV PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1 \
    PIP_NO_CACHE_DIR=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1 \
    LOG_TO_FILE=false \
    LOG_FORMAT=json \
    DBT_PROJECT_DIR=/app/dbt \
    DBT_PROFILES_DIR=/app/dbt \
    DBT_TARGET_PATH=/tmp/dbt/target \
    DBT_LOG_PATH=/tmp/dbt/logs \
    DBT_SEND_ANONYMOUS_USAGE_STATS=false

WORKDIR /app

# Dependencies first, in their own layer: reinstalled only when
# requirements.txt changes, not on every code change.
COPY requirements.txt .
RUN pip install -r requirements.txt

# Unprivileged runtime user. The code stays owned by root, so the process
# cannot modify what it runs.
RUN useradd --create-home --uid 10001 --shell /usr/sbin/nologin pipeline

COPY . .

USER pipeline

CMD ["python", "-m", "orchestrators.run_pipeline"]
