#!/bin/bash
# pi-git 品牌化：把 oh-my-pi 尖端 source 轉成使用者既有 pi 的身分。
#
# 與手動封裝（~/.local/bin/pi + pi-rebrand-dist）的差異：品牌在 **source** 做，
# 不是在 19MB dist 上事後修字串，所以每次 pacman -Syu 跟上游尖端自然換代。
#
# 刻意只改品牌/版本/設定目錄，不改程式行為：
#   * 套件 scope @oh-my-pi → @earendil-works，避免 bun workspace 去 npm 抓
#     不存在於公開 registry 的版本（monorepo 內部 workspace 協定）。
#   * 版本一律 1.7.0 → `pi --version` 報 pi/1.7.0（與現用手工版一致），
#     上游版本從 coding-agent/package.json 讀取，升級也不會漏改。
#   * APP_NAME=pi、CONFIG_DIR_NAME=.pi → 沿用 ~/.pi 的 provider 設定。
#   * __omp_worker_* 前綴 **絕對不改**：那是 daemon/worker 內部協定，改了 daemon 起不來。
#   * edits 非陣列防呆照 pi-rebrand-dist 的邏輯補上（fatal crash 修復）。
set -euo pipefail
ROOT=${1:-.}
cd "$ROOT"

# 先取得上游版本（branding 前）；literal 替換，不誤傷 changelog 歷史版本號。
_upstream_ver=$(python3 -c 'import json;print(json.load(open("packages/coding-agent/package.json"))["version"])')
case "$_upstream_ver" in
  [0-9]*.[0-9]*.[0-9]*) ;;
  *) echo "pi-rebrand: 上游版本格式非預期（$_upstream_ver）" >&2; exit 1 ;;
esac
echo "pi-rebrand: 上游 $_upstream_ver → pi 1.7.0"

# 只處理上游發行會用到的文字檔，一次掃完。
if command -v rg >/dev/null 2>&1; then
  mapfile -t files < <(rg -l --hidden --glob '!.git' --glob '!node_modules' \
    --glob '!*.node' --glob '!*.wasm' --glob '!*.png' --glob '!*.jpg' \
    --glob '!*.zst' --glob '!*.woff*' --glob '!*.ttf' --glob '!*.ico' \
    -F -e '@oh-my-pi' -e "$_upstream_ver" .)
else
  mapfile -t files < <(grep -rl --exclude-dir=.git --exclude-dir=node_modules \
    --exclude='*.node' --exclude='*.wasm' --exclude='*.png' --exclude='*.jpg' \
    --exclude='*.zst' --exclude='*.woff*' --exclude='*.ttf' --exclude='*.ico' \
    -e '@oh-my-pi' -e "$_upstream_ver" .)
fi

for f in "${files[@]}"; do
  python3 - "$f" "$_upstream_ver" <<'PY'
import sys
p = sys.argv[1]
old_ver = sys.argv[2].encode()
raw = open(p, "rb").read()
old = raw
raw = raw.replace(b"@oh-my-pi", b"@earendil-works")
raw = raw.replace(old_ver, b"1.7.0")
if raw != old:
    open(p, "wb").write(raw)
PY
done

# 品牌常數在 source 裡是明確的字面值，逐字替換並驗證命中次數。
python3 - <<'PY'
from pathlib import Path
p = Path("packages/utils/src/dirs.ts")
s = p.read_text()
subs = [
    ('export const APP_NAME: string = "omp";', 'export const APP_NAME: string = "pi";'),
    ('export const APP_URL: string = "https://omp.sh/";', 'export const APP_URL: string = "https://pi.sh/";'),
    ('export const CONFIG_DIR_NAME: string = ".omp";', 'export const CONFIG_DIR_NAME: string = ".pi";'),
    ('export const USER_AGENT = `omp/${VERSION}`;', 'export const USER_AGENT = `pi/${VERSION}`;'),
]
for old, new in subs:
    n = s.count(old)
    if n != 1:
        raise SystemExit(f"pi-rebrand: 預期 dirs.ts 恰好一處 {old!r}，實際 {n} 處（上游已改，勿 blindly 覆蓋）")
    s = s.replace(old, new)
p.write_text(s)

# daemon 顯示名（純字串；worker 協定前綴 __omp_worker_* 保持原樣）。
n = 0
for f in Path("packages").rglob("*.ts"):
    t = f.read_text(errors="surrogateescape")
    c = t.count("omp daemon")
    if c:
        f.write_text(t.replace("omp daemon", "pi daemon"), errors="surrogateescape")
        n += c
if n < 1:
    raise SystemExit("pi-rebrand: 找不到 'omp daemon' 顯示字串（上游已改，請重新核對）")
print(f"pi-rebrand: daemon 顯示名 {n} 處")

# edits 非陣列防呆：與 pi-rebrand-dist 相同，攔截工具卡片 source 產生的
# `TypeError: e.map is not a function` fatal crash。以 source 層做，不用 dist patch。
g = Path("packages/coding-agent/src/cli/gallery-fixtures/edit.ts")
s = g.read_text()
old = "return new Set(edits.map(edit => filePathFromEditEntry(edit.path)).filter(Boolean)).size;"
new = "return Array.isArray(edits) ? new Set(edits.map(edit => filePathFromEditEntry(edit.path)).filter(Boolean)).size : 0;"
if s.count(old) != 2:
    raise SystemExit(f"pi-rebrand: edits 防呆預期 2 處，實際 {s.count(old)} 處（上游已改）")
s = s.replace(old, new)
g.write_text(s)

# manifest 的 bin 名稱也要是 pi，讓 --version 的 bin 欄位與啟動器一致。
c = Path("packages/coding-agent/package.json")
s = c.read_text()
if '"omp": "src/cli.ts"' not in s:
    raise SystemExit("pi-rebrand: 找不到 coding-agent 的 omp bin 欄位")
c.write_text(s.replace('"omp": "src/cli.ts"', '"pi": "src/cli.ts"'))
PY

# 防呆驗證：绝对不能動到 worker 協定前綴。
[ "$(grep -rho '__omp_worker_[a-z_]*' packages/coding-agent/src | wc -l)" -gt 0 ] \
  || { echo "pi-rebrand: __omp_worker_ 前綴消失，daemon 將無法啟動" >&2; exit 1; }
[ "$(grep -c 'export const APP_NAME: string = "pi"' packages/utils/src/dirs.ts)" = 1 ] \
  || { echo "pi-rebrand: APP_NAME 驗證失敗" >&2; exit 1; }
[ "$(grep -c 'export const CONFIG_DIR_NAME: string = ".pi"' packages/utils/src/dirs.ts)" = 1 ] \
  || { echo "pi-rebrand: CONFIG_DIR_NAME 驗證失敗" >&2; exit 1; }
echo "pi-rebrand: 品牌化完成（pi/1.7.0, ~/.pi, __omp_worker_* 保留）"
