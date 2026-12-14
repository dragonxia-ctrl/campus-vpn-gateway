#!/bin/zsh -f
set -eu
cd "$(dirname "$0")"
exec .venv/bin/python -I scripts/web_login.py "$@"
