#!/usr/bin/env bash
# 使い方: ./run.sh            (既定の ./input -> ./output)
#         ./run.sh -i 入力 -o 出力
set -euo pipefail
cd "$(dirname "$0")"
python3 split_halfframe.py "$@"
