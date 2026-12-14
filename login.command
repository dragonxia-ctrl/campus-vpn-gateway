#!/bin/zsh -f
set -eu
cd "$(dirname "$0")"
if [[ ! -x .venv/bin/python ]]; then
  print -u2 '请先按 README 在项目目录中完成安装。'
  exit 1
fi
exec .venv/bin/python -I scripts/mac_login.py
