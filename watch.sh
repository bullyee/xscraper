#!/usr/bin/env bash
# 在虛擬螢幕（Xvfb）裡跑 watch.py，參數照傳。
cd "$(dirname "$0")" && exec xvfb-run -a .venv/bin/python -u watch.py "$@"
