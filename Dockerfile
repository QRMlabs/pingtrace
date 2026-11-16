FROM python:3.12-slim-bookworm

# Install mtr-tiny for CLI traceroute/ping measurements, iputils-ping for quick diagnostics,
# and tini as a minimal init (see ENTRYPOINT below)
RUN apt-get update && \
    apt-get install -y --no-install-recommends mtr-tiny iputils-ping tini && \
    rm -rf /var/lib/apt/lists/*

WORKDIR /app

COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

COPY backend/ ./backend/
COPY frontend/ ./frontend/

# Default port for the web dashboard
EXPOSE 8080

# tini runs as PID 1 and reaps orphaned processes. Every mtr run leaves a forked child
# behind that gets reparented to PID 1; without an init to reap them they pile up as
# zombies (~1 per run) until the container hits its process limit and mtr can no longer
# start ("mtr: Unable to start net module"), which silently stopped all data collection.
ENTRYPOINT ["/usr/bin/tini", "--"]
CMD ["uvicorn", "backend.main:app", "--host", "0.0.0.0", "--port", "8080"]

