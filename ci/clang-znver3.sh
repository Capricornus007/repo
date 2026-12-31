#!/bin/bash
# feed-bot CI 專用：clang / clang++ 包裝器。與 gcc-znver3.sh 同一手法，但方向相反：
# gcc 包裝器是「補上 -march」，clang 包裝器是「濾掉 GCC 專有旗標」。
#
# 為什麼需要它：makepkg-flags.conf 的 CFLAGS 是全域的，clang 構建的包
# （llvm-bolt-git 用 clang 自舉、librewolf-git 的 cc-rs 探測到 clang、
# sccache-git 的 aws-lc-sys 走 cc crate）會原樣吃到 CFLAGS，而其中
# -fipa-pta / -fdevirtualize-at-ltrans / -fgraphite-identity / -floop-nest-optimize
# 是 GCC（graphite/ipa-pta）專有的，clang 直接
#   clang: error: unknown argument: '-floop-nest-optimize'
# 整個 job 紅（2026-11-22 run #86：llvm-bolt-git / librewolf-git 實測）。
#
# 用戶鐵律「遇衝突修源頭不降旗標」：GCC 構建的包旗標一根不動，只在
# clang 入口處濾掉它不認得的旗標——GCC 包照吃全套六最，clang 包吃
# clang 認得的部分（-march=znver3 -mtune=znver3 -O3 -pipe 等都認）。
#
# ⚠️ 已知缺口（2026-12-31 審計）：-flto=auto 目前仍被一併丟棄。
# 舊註解稱它是「GCC 專屬寫法」是錯的——LLVM 13（2021-09，commit 0a9d740c）
# 起 clang driver 已把 -flto=auto / -flto=jobserver 定義成 -flto=full 的別名，
# 實測 clang 24.0.0git `clang -flto=auto -c` 產出 LLVM IR bitcode。
# 因此此行等於把所有 clang 自舉包（llvm-bolt-git、mesa-tkg-git 等）的
# makepkg LTOFLAGS 直接抹掉，令它們零 LTO；librewolf-git 因上游
# --enable-lto=cross 自行注入 -flto=thin 而例外保有 ThinLTO。
# 依用戶六最鐵律（LTO 必須 Full、不接受 ThinLTO），正解是改寫成 -flto=full
# 並為巨獸包補容器 swap，而不是丟棄；待在飛 librewolf 驗證結束後切換。
real="/usr/bin/${0##*/}"
args=()
for a in "$@"; do
  case "$a" in
    -fipa-pta|-fdevirtualize-at-ltrans|-fgraphite-identity|-floop-nest-optimize|-flto=auto) ;;
    *) args+=("$a") ;;
  esac
done
exec "$real" "${args[@]}"
