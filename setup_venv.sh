#!/bin/bash
#
# Creates the .venv virtual environment for Hindsight and installs
# requirements.txt into it. Safe to re-run; pass --recreate to start clean.
#
# Usage:
#   ./setup_venv.sh
#   ./setup_venv.sh --recreate

set -euo pipefail

REPO_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
VENV_DIR="$REPO_ROOT/.venv"

recreate=false
if [ "${1:-}" = "--recreate" ]; then
    recreate=true
elif [ $# -gt 0 ]; then
    echo "Unknown argument: $1" >&2
    echo "Usage: $0 [--recreate]" >&2
    exit 1
fi

# The interpreter is pinned in .python-version (e.g. 3.14.6 -> python3.14).
pinned_version="$(cat "$REPO_ROOT/.python-version")"
python_bin="python$(echo "$pinned_version" | cut -d. -f1,2)"

if ! command -v "$python_bin" > /dev/null; then
    echo "Error: $python_bin not found (required by .python-version: $pinned_version)." >&2
    echo "Install it with: brew install python@$(echo "$pinned_version" | cut -d. -f1,2)" >&2
    exit 1
fi

if [ "$recreate" = true ] && [ -d "$VENV_DIR" ]; then
    echo "Removing existing virtual environment at $VENV_DIR"
    rm -rf "$VENV_DIR"
fi

if [ -d "$VENV_DIR" ]; then
    echo "Reusing existing virtual environment at $VENV_DIR"
else
    echo "Creating virtual environment at $VENV_DIR using $python_bin"
    "$python_bin" -m venv "$VENV_DIR"
fi

echo "Upgrading pip"
"$VENV_DIR/bin/python" -m pip install --upgrade pip

echo "Installing dependencies from requirements.txt"
"$VENV_DIR/bin/python" -m pip install -r "$REPO_ROOT/requirements.txt"

echo
echo "Done. Python $("$VENV_DIR/bin/python" --version | cut -d' ' -f2) installed in $VENV_DIR"
echo
echo "Activate it with:"
echo "    source $VENV_DIR/bin/activate"
echo
echo "Deactivate with:"
echo "    deactivate"
echo
echo "radarclient is not in requirements.txt. If you need it, run after activating:"
echo "    pip install -i https://pypi.apple.com/simple radarclient"
