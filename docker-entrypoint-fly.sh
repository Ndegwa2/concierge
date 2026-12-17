#!/bin/bash
set -e

echo "============================================"
echo "  AutoConcierge Fly.io Entrypoint"
echo "============================================"

# Run database migrations and fail the deployment if they do not succeed
cd /app/backend
flask db upgrade
echo "Database migrations completed successfully"

# Start Gunicorn on 0.0.0.0:$PORT (Fly.io internal port)
exec gunicorn --bind "0.0.0.0:${PORT:-8080}" --workers 1 --threads 2 --timeout 120 --max-requests 1000 --max-requests-jitter 50 "run:app"
