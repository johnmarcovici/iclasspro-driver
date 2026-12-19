#!/bin/bash
cd "$(dirname "$0")"
source prepare_env.sh
echo "Stopping any existing server instances..."
./stop_dashboard.sh >/dev/null 2>&1 || true
sleep 1 # Give it a moment to fully shut down

PID_FILE="/tmp/iclasspro-dashboard.pid"

echo $$ > "$PID_FILE"
echo "Starting iClassPro Enrollment Dashboard..."
echo "Access the dashboard at: http://localhost:8000"
echo "Press Ctrl+C to stop the server (or run ./stop_dashboard.sh from another terminal)."

exec python3 -m uvicorn app:app --host 0.0.0.0 --port 8000
