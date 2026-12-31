#!/bin/bash
# PGO 訓練負載（v2.26 兩段式的中段）。用法: pgo-train.sh <pkgdir> <gcda 目錄>
# 原則：只收集、不判死 —— 任何訓練失敗都不影響構建（全程 || true + timeout 硬上限）。
#   1) 套件樹內有 check 目標就限時 15 分鐘跑 make check（glibc/gcc 全套要數小時，
#      硬切收「部分但真實」的 profile）；
#   2) pkg/ 內每個 ELF 執行檔 --help／--version 冒煙一輪，收基本熱點。
# 插樁二進位會把 .gcda 寫進 $pd（-fprofile-generate=$pd 編譯時已定路徑）。
set -uo pipefail
pdir=$1; pd=$2
cd "$pdir" || exit 0
[ -w "$pd" ] || exit 0

if [ "${3:-}" = mesa-tkg-git ]; then
  [ -f src/_build64/build.ninja ] || exit 1
  for arch in 64 32; do
    builddir="src/_build$arch"
    [ -f "$builddir/build.ninja" ] || continue
    out="$pd/train/$arch"
    mkdir -p "$out" || exit 1
    if ! meson test -C "$builddir" --list --suite llvmpipe | grep -q 'lp_test_'; then
      echo "Mesa $arch 位元的建置缺少 llvmpipe 測試"
      exit 1
    fi
    LLVM_PROFILE_FILE="$out/%m-%p.profraw" meson test -C "$builddir" \
      --no-rebuild --suite llvmpipe --print-errorlogs || exit 1
    if ! find "$out" -type f -name '*.profraw' -size +0c -print -quit | grep -q .; then
      echo "Mesa $arch 位元的 llvmpipe 測試未產生有效 PGO 樣本"
      exit 1
    fi
  done
  exit 0
fi

if [ "${3:-}" = llvm-bolt-git ]; then
  # LLVM/bolt 是 clang 自舉的 CMake+Ninja 專案：沒有 Makefile 給下面第 1 段撿，
  # 插樁也是 clang 的 IR 插樁（產 .profraw，不產 .gcno／.gcda），所以訓練負載
  # 必須自己指定。用 %m-%p 逐程序拆檔，不讓並行的子程序共用同一個 merge pool。
  builddir=src/build
  [ -f "$builddir/build.ninja" ] || { echo "llvm-bolt-git 缺少 Ninja 建置樹（$builddir）"; exit 1; }
  bolt="$builddir/bin/llvm-bolt"
  [ -x "$bolt" ] || { echo "llvm-bolt-git 找不到插樁的 $bolt"; exit 1; }
  out="$pd/train"
  mkdir -p "$out" || exit 1
  export LLVM_PROFILE_FILE="$out/%m-%p.profraw"
  # 1) 上游 lit 測試（容器有 /usr/bin/lit 才跑）：整套 BOLT 測試就是「拿 llvm-bolt
  #    改小 ELF」，是這個套件最貼切的負載。
  if [ -x /usr/bin/lit ]; then
    echo "train: ninja check-bolt（≤10 分鐘）"
    timeout --kill-after=10s 600 ninja -C "$builddir" check-bolt >/dev/null 2>&1 || true
  fi
  # 2) 主力負載：用插樁的 llvm-bolt 對本輪自己編出來的大工具做完整 rewrite。
  #    --reorder-blocks=reverse 讓 BOLT 在沒有 profile 的情況下也跑完整條管線。
  for tgt in "$builddir/bin/llvm-bolt-heatmap" "$builddir/bin/llvm-tblgen" \
             "$builddir/bin/merge-fdata"; do
    [ -f "$tgt" ] || continue
    rm -f "$out/bolted"
    timeout --kill-after=10s 400 "$bolt" "$tgt" -o "$out/bolted" \
      --reorder-blocks=reverse --dyno-stats >/dev/null 2>&1 || true
    rm -f "$out/bolted"
  done
  # 3) 二進位分析工具吃同一批 LLVM/BOLT 程式碼，拿同一個 ELF 當輸入。
  bia="$builddir/bin/llvm-bolt-binary-analysis"
  if [ -x "$bia" ] && [ -f "$builddir/bin/merge-fdata" ]; then
    timeout --kill-after=10s 200 "$bia" "$builddir/bin/merge-fdata" >/dev/null 2>&1 || true
  fi
  if ! find "$out" -type f -name '*.profraw' -size +0c -print -quit | grep -q .; then
    echo "llvm-bolt-git 訓練沒有產生任何非空 .profraw；以下是插樁二進位的實際輸出："
    timeout --kill-after=10s 30 "$bolt" --version 2>&1 | tail -40
    exit 1
  fi
  exit 0
fi

# 0) python 專屬訓練（v2.29）：CPython 官方 PGO 負載 -m test --pgo。
#    PKGBUILD 已廢除 --enable-optimizations（避免雙重插樁），外層 PGO 全權負責，
#    訓練負載由這裡補上 —— 用官方精選的 PGO 測試子集跑插樁直譯器。
python_bin=$(find src -maxdepth 2 -path '*/Python-*/python' -type f 2>/dev/null | sort | head -n1)
if [ -n "$python_bin" ] && [ -x "$python_bin" ]; then
  echo "train: python 專屬負載 -m test --pgo @ ${python_bin%/*}（≤15 分鐘）"
  ( cd "${python_bin%/*}" && timeout --kill-after=10s 900 ./python -m test --pgo >/dev/null 2>&1 ) || true
fi

# 1) 限時 make check/test（部分 profile 勝過沒有；-k 忽略單項測試失敗）
#    test 目標（shard3 #89 re2-git 實測：純 C++ 庫無可執行檔可冒煙，零 gcda；
#    re2 的 Makefile 只有 test: 沒有 check:，測試套件是唯一能執行庫代碼的負載）
find src -maxdepth 5 -name Makefile 2>/dev/null | sort | while read -r mk; do
  grep -qE '^(check|test)[:( ]' "$mk" 2>/dev/null || continue
  d=$(dirname "$mk")
  echo "train: make check @ ${d#src/}（≤15 分鐘）"
  # Tests can ignore TERM or leave child processes running after it.
  ( cd "$d" && timeout --kill-after=10s 900 make check -k >/dev/null 2>&1 ) || true
done

# 2) 冒煙：每個 ELF 執行檔跑 --help／--version（20 秒硬上限各）
# 除了安裝後的 pkg/，也跑 src/ —— libssh2/autoconf 等套件的 check 目標是
# shell 腳本、pkg/ 只有 .so／sh 腳本，只冒煙 pkg/ 會零 .gcda（repo
# shard3 #87 / lfs-pacman #111 實測）。src/ 下套件自己編的 ELF 執行檔
# （tests/、build tool 等）才是插樁過、能寫 gcda 的訓練標的。
for tree in pkg src; do
  find "$tree" -type f -perm -u+x 2>/dev/null | sort | while read -r f; do
    file -b "$f" 2>/dev/null | grep -q 'ELF.*executable' || continue
    timeout --kill-after=10s 20 "$f" --help    >/dev/null 2>&1 || true
    timeout --kill-after=10s 20 "$f" --version >/dev/null 2>&1 || true
  done
done

echo "train: 收到 $(find "$pd" -name '*.gcda' 2>/dev/null | wc -l) 個 .gcda"
exit 0
