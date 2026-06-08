# halfframe-splitter

ハーフフレームカメラのフィルムをスキャンした「2コマが横に並んだ JPEG」を、
中央の黒帯を**自動検出**して左右2枚に**無劣化**で切り分けるツールです。

## なぜ無劣化なのか
切り出しは [`jpegtran`](https://libjpeg-turbo.org/) に任せています。jpegtran は画像を
再エンコードせず、DCT 係数を MCU（最小符号化単位＝この種のスキャンでは 16×16px）ブロック
単位でそのまま切り出すため、保持された領域は**ビット単位で元画像と一致**します。

実画像での検証結果（このリポジトリの想定サンプル）：

| | 元画像との一致 |
|---|---|
| 左コマ内部 | 完全一致（max差 0）|
| 右コマ内部 | 完全一致（max差 0）|
| 切断面の最端 1 列のみ | 数階調の差 |

最端 1 列だけ差が出るのは、4:2:0 では色差情報が 16px 幅で共有されており、切断面で隣接
ブロックが消えることで色差補間（fancy upsampling）がその 1 列だけ変化するためです。
**再圧縮による劣化ではなく**、DCT 係数自体は完全に保持されています。

## セットアップ

> **A と B は二者択一です。** A（Dev Container）を使うなら B の作業は不要です。

### A. Dev Container（推奨・環境構築が自動）
VS Code + Dev Containers 拡張で、このフォルダを「Reopen in Container」するだけです。
`.devcontainer/` が Python・jpegtran・pillow・numpy を**コンテナの中に**すべて用意します。

- **Python・jpegtran 等はコンテナ内にだけ入ります。WSL2 のディストリ本体には何も
  インストールされません**（`Dockerfile` の `apt install` / `pip install` はイメージの
  ビルド時にコンテナ内で実行されるため）。
- WSL2 / Windows 側に必要なのは **Docker（Docker Desktop など）と VS Code の
  Dev Containers 拡張だけ**です。
- 「Reopen in Container」した時点でコンテナ内の Python3 が使われます。

### B. コンテナを使わず WSL2 / Linux に直接入れる場合（A を使うなら不要）
Dev Container を使わず、WSL2 や素の Linux に自分で環境を作りたいときだけ以下を実行します。
```bash
sudo apt-get update
sudo apt-get install -y libjpeg-turbo-progs   # jpegtran を入れる
python3 -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
```

## 使い方
1. 分割したい JPEG を `input/` フォルダに入れる
2. 実行：
   ```bash
   python3 split_halfframe.py
   # または  ./run.sh
   # フォルダを変えたいとき:  python3 split_halfframe.py -i 入力 -o 出力
   ```
3. `output/` に `元名_L.jpg` / `元名_R.jpg` が出力される

実行ログに、各ファイルの検出した黒帯位置・切り出し座標・「帯残り/写真削れ」何pxかが
表示されます。

## 設定（`split_halfframe.py` 冒頭）
| 変数 | 既定 | 説明 |
|---|---|---|
| `INPUT_DIR` / `OUTPUT_DIR` | `./input` / `./output` | 入出力フォルダ |
| `SUFFIX_LEFT` / `SUFFIX_RIGHT` | `_L` / `_R` | 出力名の接尾辞 |
| `STD_THRESHOLD` | `10.0` | 「一様な暗部（＝黒帯）」とみなす列方向の標準偏差のしきい値。誤検出時はここを調整 |
| `BAND_MIN_WIDTH` / `BAND_MAX_WIDTH` | `15` / `200` | 黒帯とみなす幅(px)の範囲 |
| `CENTRAL_LO` / `CENTRAL_HI` | `0.30` / `0.70` | 黒帯中心が画像幅のこの範囲内にあること |
| `SNAP_MODE` | `nearest` | 右コマ開始Xの MCU 丸め方。`nearest`（最小誤差・推奨）/ `outer`（黒帯を残さない）/ `inner`（写真を削らない）|
| `SAFETY_MARGIN` | `0` | 黒帯の外側にさらに余白px足して切る |
| `COPY_EXIF` | `True` | EXIF を保持（`-copy all`）|
| `OVERWRITE` | `False` | 既存出力を上書きするか |

## 注意点
- **黒帯を検出できないコマはスキップ**してログに警告します（中央決め打ちで誤った切り出しを
  量産しないため）。スキップされたら手動確認するか、`STD_THRESHOLD` 等を調整してください。
- 写真が Windows 側（例 `C:\...`）にある場合、WSL からは `/mnt/c/...` でアクセスできますが
  速度・権限面でやや不利です。Linux 側に置くと快適です。
- 無劣化制約により、右コマの開始位置は 16px 単位に丸められます。検出した境界が 16px 境界から
  離れている場合、`nearest` でも最大 8px 程度の「帯残り」か「写真削れ」が出ます（ログに表示）。
