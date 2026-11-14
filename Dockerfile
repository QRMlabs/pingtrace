FROM python:3.12-slim-bookworm

# Install mtr-tiny for CLI traceroute/ping measurements and iputils-ping for quick diagnostics
RUN apt-get update && \
    apt-get install -y --no-install-recommends mtr-tiny iputils-ping && \
    rm -rf /var/lib/apt/lists/*

WORKDIR /app

COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

COPY backend/ ./backend/
COPY frontend/ ./frontend/

# Default port for the web dashboard
EXPOSE 8080

CMD ["uvicorn", "backend.main:app", "--host", "0.0.0.0", "--port", "8080"]

