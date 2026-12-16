#!/bin/sh
set -eu
unset TESTING DEMO_PASSWORD SECOND_DEMO_PASSWORD
. "$1"
export SYROCE_RELEASE_ID="$2"
export SYROCE_RELEASE_WORKERS_SIGNAL="$3"
export SYROCE_RELEASE_WORKERS_LOCK="$4"
export UPLOAD_DIR="$5"
export SECURE_UPLOAD_DIR="$6"
exec "$7" -m uvicorn server:app --host 127.0.0.1 --port "$8" \
    --proxy-headers --forwarded-allow-ips 127.0.0.1 --timeout-graceful-shutdown 25
