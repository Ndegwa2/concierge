#!/bin/bash
set -e

echo "============================================"
echo "  AutoConcierge Fly.io Entrypoint"
echo "============================================"

# Start Gunicorn (Flask API) on port 8000
cd /app/backend
gunicorn --bind 127.0.0.1:8000 --workers 2 --threads 4 --timeout 120 --max-requests 1000 --max-requests-jitter 50 "run:app" &
GUNICORN_PID=$!

echo "Gunicorn started (pid $GUNICORN_PID). Waiting for /api/health..."
for i in $(seq 1 30); do
    if curl -sf http://127.0.0.1:8000/api/health > /dev/null 2>&1; then
        echo "API is healthy."
        break
    fi
    echo "  API not ready yet, retrying in 1s..."
    sleep 1
done

# Start nginx on port 8080 (Fly.io external port)
exec nginx -g "daemon off;"
