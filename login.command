#!/bin/zsh -f
set -eu
cd "$(dirname "$0")"
if [[ ! -x .venv/bin/python ]]; then
  print -u2 'Install the virtual environment first. See the README.'
  exit 1
fi
exec .venv/bin/python -I scripts/mac_login.py
