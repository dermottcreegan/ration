#!/usr/bin/env sh

set -eu

SCRIPT_DIR=$(CDPATH= cd "$(dirname "$0")" && pwd)
PROJECT_DIR=$(dirname "$SCRIPT_DIR")
CONFIG_PATH="$PROJECT_DIR/providers.local.json"
PYTHON_COMMAND=${PYTHON:-python3}

if ! command -v "$PYTHON_COMMAND" >/dev/null 2>&1; then
    echo "ration: '$PYTHON_COMMAND' was not found; install Python 3.11 or newer." >&2
    exit 1
fi

if ! "$PYTHON_COMMAND" -c 'import sys; raise SystemExit(sys.version_info < (3, 11))'; then
    echo "ration: Python 3.11 or newer is required." >&2
    exit 1
fi

if [ ! -f "$CONFIG_PATH" ]; then
    cp "$PROJECT_DIR/providers.example.json" "$CONFIG_PATH"
    echo "Created $CONFIG_PATH"
    echo "Review its provider credential paths if your CLI tools use non-default locations."
fi

cd "$PROJECT_DIR"

if [ "$#" -eq 0 ]; then
    set -- --watch
fi

exec "$PYTHON_COMMAND" -m ration_dashboard \
    --providers-config "$CONFIG_PATH" \
    "$@"
