#!/usr/bin/env bash
# 在虛擬螢幕（Xvfb）裡開有視窗的 Chrome 跑 scrape.py，參數照傳。
cd "$(dirname "$0")" && exec xvfb-run -a .venv/bin/python -u scrape.py "$@"
