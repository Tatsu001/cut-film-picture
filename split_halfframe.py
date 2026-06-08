#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
split_halfframe.py
------------------
ハーフフレームカメラのフィルムを現像・スキャンした「2コマが1枚に並んだ JPEG」を、
中央の黒帯を自動検出して左右2枚に「無劣化」で切り分けるバッチスクリプト。

無劣化の仕組み:
    Pillow/numpy で黒帯の位置を検出し、切り出しそのものは jpegtran に渡す。
    jpegtran は再エンコードせず DCT 係数をブロック(MCU)単位でそのまま切り出すため、
    保持された領域はビット単位で元画像と一致する(真の無劣化)。
    ※4:2:0 では色差が16px幅で共有されるため、切断面の「最端1列」だけは
      色差補間の都合で数階調変化することがある(再圧縮による劣化ではない)。

前提:
    - jpegtran が PATH 上にあること (Linux: apt install libjpeg-turbo-progs)
    - pip install pillow numpy
"""

from __future__ import annotations
import os
import sys
import math
import struct
import shutil
import argparse
import subprocess
from pathlib import Path

import numpy as np
from PIL import Image

# ============================================================
#  設定 (ここを編集すれば挙動を変えられます)
# ============================================================
INPUT_DIR  = "./input"      # 処理対象の JPEG が入ったフォルダ(固定指定)
OUTPUT_DIR = "./output"     # 出力先フォルダ
SUFFIX_LEFT  = "_L"         # 左コマの接尾辞
SUFFIX_RIGHT = "_R"         # 右コマの接尾辞

# --- 黒帯検出パラメータ (score谷方式) ---
# 帯の輝度は黒〜茶(カラーネガのベース)まで様々だが、共通するのは「平均が低い or 均一(低std)、
# あるいは両方」という点。そこで score = 平均 + K×std を使うと、帯内部(低平均かつ低std)が
# 谷底(最小)になり、遷移エッジ(高std)や暗いだけの隣接コマ(高std/高平均)より必ず一段低い。
# この谷を score_floor+TOL を超えるまで広げて帯の左右端を決める。
BAND_SCORE_K       = 3.0    # score=平均+K×std の K。帯の「均一さ」をどれだけ重視するか
BAND_SCORE_TOL     = 12.0   # 帯内とみなす score 谷底からの許容上昇。広く取れない時は大きく
BAND_EDGE_RUN      = 3      # この数だけ連続で許容超なら端と判定(1pxノイズで切れないため)
BAND_MIN_WIDTH     = 8      # 帯とみなす最小幅(px)。細い帯に対応
BAND_MAX_WIDTH     = 320    # 帯とみなす最大幅(px)。これ以上は誤検出としてスキップ
BAND_CONTRAST_MARGIN = 8.0  # 帯は両隣の領域より score でこの値以上低いこと(検証用)
SMOOTH_WIN         = 7      # 列プロファイルの平滑化窓(px)
EDGE_PROBE         = 14     # 端の外側この幅で隣接領域の score を評価
CENTRAL_LO         = 0.25   # 帯中心がこの範囲(幅比)に無ければ無視
CENTRAL_HI         = 0.75

# --- 切り出し方針 ---
# 右コマの開始Xは無劣化制約上 MCU(通常16px)境界に丸める必要がある。
#   "nearest": 最寄り境界(黒帯残り/写真削れが最小)  ← 既定・推奨
#   "outer"  : 黒帯を絶対残さない側(写真を少し削る)
#   "inner"  : 写真を削らない側(黒帯が少し残ることがある)
SNAP_MODE = "nearest"
SAFETY_MARGIN = 0           # 黒帯の外側にさらに余白px足して切りたい場合(>=0)

JPEGTRAN   = "jpegtran"     # 実行ファイル名/パス
COPY_EXIF  = True           # True: -copy all(EXIF保持) / False: -copy none
OVERWRITE  = False          # True: 既存出力を上書き / False: スキップ

VALID_EXT = {".jpg", ".jpeg", ".jpe"}


# ============================================================
#  JPEG ヘッダから MCU サイズを取得 (4:2:0 → 16x16 等)
# ============================================================
def jpeg_mcu_size(path: Path) -> tuple[int, int]:
    data = path.read_bytes()
    i = 2
    while i < len(data) - 1:
        if data[i] != 0xFF:
            i += 1
            continue
        m = data[i + 1]
        if m in (0xC0, 0xC1, 0xC2):  # SOF0/1/2
            ncomp = data[i + 9]
            off = i + 10
            hmax = vmax = 1
            for _ in range(ncomp):
                hv = data[off + 1]
                hmax = max(hmax, hv >> 4)
                vmax = max(vmax, hv & 0x0F)
                off += 3
            return 8 * hmax, 8 * vmax
        elif m == 0xD8 or 0xD0 <= m <= 0xD7:
            i += 2
        else:
            i += 2 + struct.unpack(">H", data[i + 2:i + 4])[0]
    return 8, 8  # フォールバック


# ============================================================
#  黒帯の検出 (score谷方式)
#  考え方:
#    score(x) = 平均輝度(x) + K×標準偏差(x)
#    1) 中央窓の中で score 最小の列を帯コアとする
#       (帯は「暗い かつ 均一」なので score が最小。遷移エッジは高stdで除外される)
#    2) コアから左右へ、score が floor+TOL を超えるまで谷を広げて端を決める
#       (暗いだけの隣接コマでも、帯より score が一段高いので段差で止まる)
#    3) 帯が両隣より score で十分低く、幅・位置が妥当かを検証
#  戻り値: ((band_left, band_right) または None, 診断文字列)
# ============================================================
def detect_band(path: Path) -> tuple[tuple[int, int] | None, str]:
    gray = np.asarray(Image.open(path).convert("L"), dtype=np.float64)
    W = gray.shape[1]
    col_mean = gray.mean(axis=0)
    col_std = gray.std(axis=0)
    if SMOOTH_WIN > 1:
        k = np.ones(SMOOTH_WIN) / SMOOTH_WIN
        col_mean = np.convolve(col_mean, k, mode="same")
        col_std = np.convolve(col_std, k, mode="same")
    score = col_mean + BAND_SCORE_K * col_std

    lo, hi = int(CENTRAL_LO * W), int(CENTRAL_HI * W)
    x0 = lo + int(np.argmin(score[lo:hi]))   # 帯コア(score最小=最も暗く均一)
    floor = score[x0]
    T = floor + BAND_SCORE_TOL

    def walk(step: int) -> int:
        x, cons, edge = x0, 0, x0
        while 0 <= x + step < W:
            x += step
            if score[x] <= T:
                edge, cons = x, 0
            else:
                cons += 1
                if cons >= BAND_EDGE_RUN:
                    break
        return edge

    left, right = walk(-1), walk(+1)
    width = right - left + 1
    sl = score[max(0, left - EDGE_PROBE):left].mean() if left > 0 else 1e9
    sr = score[right + 1:right + 1 + EDGE_PROBE].mean() if right + 1 < W else 1e9
    diag = (f"帯[{left}-{right}] 幅{width} score底={floor:.0f} "
            f"隣score L={sl:.0f} R={sr:.0f}")

    if not (BAND_MIN_WIDTH <= width <= BAND_MAX_WIDTH):
        return None, f"幅が範囲外({width}px / 許容{BAND_MIN_WIDTH}-{BAND_MAX_WIDTH}) {diag}"
    if not (floor < sl - BAND_CONTRAST_MARGIN and floor < sr - BAND_CONTRAST_MARGIN):
        return None, f"両隣との score 差が不足 {diag}"
    center = (left + right) / 2.0
    if not (CENTRAL_LO * W <= center <= CENTRAL_HI * W):
        return None, f"帯中心が中央から外れている {diag}"
    return (left, right), diag


# ============================================================
#  MCU 境界へのスナップ
# ============================================================
def snap_right_start(photo_start: int, mcu_w: int) -> int:
    lower = (photo_start // mcu_w) * mcu_w
    upper = lower + mcu_w
    if photo_start % mcu_w == 0:
        return photo_start
    if SNAP_MODE == "outer":
        return upper
    if SNAP_MODE == "inner":
        return lower
    # nearest
    return lower if (photo_start - lower) <= (upper - photo_start) else upper


# ============================================================
#  1枚を左右に切り出し
# ============================================================
def process_one(path: Path, out_dir: Path) -> str:
    with Image.open(path) as im:
        W, H = im.size
    mcu_w, _ = jpeg_mcu_size(path)

    band, diag = detect_band(path)
    if band is None:
        return f"SKIP (黒帯を検出できず): {path.name}  [{diag}]"

    bl, br = band
    bl = max(0, bl - SAFETY_MARGIN)
    br = min(W - 1, br + SAFETY_MARGIN)

    # 左コマ: X=0 は常に MCU 境界。幅 = bl (末端は MCU 制約なし)
    left_x, left_w = 0, bl
    # 右コマ: 開始Xを MCU 境界へスナップ
    photo_start = br + 1
    right_x = snap_right_start(photo_start, mcu_w)
    right_w = W - right_x

    if left_w <= 0 or right_w <= 0:
        return f"SKIP (切り出し幅が不正: L={left_w}, R={right_w}): {path.name}"

    stem = path.stem
    out_l = out_dir / f"{stem}{SUFFIX_LEFT}.jpg"
    out_r = out_dir / f"{stem}{SUFFIX_RIGHT}.jpg"

    if not OVERWRITE and out_l.exists() and out_r.exists():
        return f"SKIP (出力済み): {path.name}"

    copy_opt = "all" if COPY_EXIF else "none"
    base = [JPEGTRAN, "-copy", copy_opt]
    subprocess.run(base + ["-crop", f"{left_w}x{H}+{left_x}+0",
                            "-outfile", str(out_l), str(path)], check=True)
    subprocess.run(base + ["-crop", f"{right_w}x{H}+{right_x}+0",
                           "-outfile", str(out_r), str(path)], check=True)

    snapped = right_x - photo_start  # 負=内側(黒帯残り), 正=外側(写真削れ)
    note = ("帯残り%dpx" % (-snapped)) if snapped < 0 else \
           ("写真削れ%dpx" % snapped) if snapped > 0 else "境界一致"
    return (f"OK  {path.name}: 帯[{bl}-{br}] "
            f"L={left_w}x{H}+{left_x}  R={right_w}x{H}+{right_x} ({note})")


# ============================================================
#  メイン
# ============================================================
def main():
    ap = argparse.ArgumentParser(description="ハーフフレーム JPEG を黒帯検出で無劣化2分割")
    ap.add_argument("-i", "--input",  default=INPUT_DIR,  help="入力フォルダ")
    ap.add_argument("-o", "--output", default=OUTPUT_DIR, help="出力フォルダ")
    args = ap.parse_args()

    if shutil.which(JPEGTRAN) is None:
        sys.exit(f"[エラー] '{JPEGTRAN}' が見つかりません。"
                 f" Linux: sudo apt install libjpeg-turbo-progs")

    in_dir = Path(args.input)
    out_dir = Path(args.output)
    if not in_dir.is_dir():
        sys.exit(f"[エラー] 入力フォルダがありません: {in_dir.resolve()}")
    out_dir.mkdir(parents=True, exist_ok=True)

    # 入力一覧(自分の出力 _L/_R は除外)
    files = sorted(
        p for p in in_dir.iterdir()
        if p.suffix.lower() in VALID_EXT
        and not p.stem.endswith(SUFFIX_LEFT)
        and not p.stem.endswith(SUFFIX_RIGHT)
    )
    if not files:
        print(f"[情報] 対象 JPEG が見つかりません: {in_dir.resolve()}")
        return

    print(f"対象 {len(files)} 枚 / 入力: {in_dir.resolve()} → 出力: {out_dir.resolve()}\n")
    ok = skip = err = 0
    for p in files:
        try:
            msg = process_one(p, out_dir)
        except subprocess.CalledProcessError as e:
            msg = f"ERROR (jpegtran失敗): {p.name} -> {e}"
        except Exception as e:  # noqa
            msg = f"ERROR: {p.name} -> {e}"
        print(" ", msg)
        if msg.startswith("OK"):
            ok += 1
        elif msg.startswith("SKIP"):
            skip += 1
        else:
            err += 1

    print(f"\n完了: 成功 {ok} / スキップ {skip} / エラー {err}")
    if skip or err:
        print("※ SKIP/ERROR の行は手動確認をおすすめします"
              "(黒帯検出パラメータ STD_THRESHOLD 等の調整で改善する場合あり)。")


if __name__ == "__main__":
    main()