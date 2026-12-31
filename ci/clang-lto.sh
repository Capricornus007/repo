#!/bin/bash
# CI 專用：clang 的 Full LTO 包裝（移植自 xiaoxin /usr/bin/clang-lto 1.1.2）。
# 用戶鐵律：拋棄 ThinLTO、一切 FullLTO；不接受 -flto=auto 被clang 之外的
# 建置系統「自己決定」，也不接受 GCC 風格的 -flto=1/-flto=jobserver 穿透。
# LLVM 13 起 clang 的 -flto=auto 本身就是 -flto=full 的別名，
# 因此把所有 -flto* 一律正規化為 -flto=full，而非像 clang-znver3.sh 那樣丟棄。
#
# 與 clang-znver3.sh 相同，先濾掉 GCC 專有旗標（graphite / ipa-pta），
# 避免全域 CFLAGS 把 clang 構建打紅。
#
# 一律產生 fat LTO 物件（同時含機器碼與 .llvm.lto bitcode），連結預設 lld；
# 若建置系統指定 -fuse-ld=bfd/gold 且容器無 LLVMgold.so，退回fat 物件的機器碼。
args=()
link=1
fat=1
otherld=
for a in "$@"; do
  case "$a" in
    -c|-S|-E|-M|-MM|-fsyntax-only) link=0; args+=("$a") ;;
    -fno-fat-lto-objects) fat=0; args+=("$a") ;;
    -fipa-pta|-fdevirtualize-at-ltrans|-fgraphite-identity|-floop-nest-optimize) ;;
    -flto|-flto=*) ;;
    -fno-lto) no_lto=1; args+=("$a") ;;
    -fuse-ld=bfd|-fuse-ld=gold) otherld=$a; args+=("$a") ;;
    *) args+=("$a") ;;
  esac
done
if [ "${no_lto:-0}" = 1 ]; then
  exec /usr/bin/clang "${args[@]}"
fi
[ "$fat" = 1 ] && args+=(-ffat-lto-objects)
if [ "$link" = 1 ]; then
  if [ -n "$otherld" ] && [ ! -e /usr/lib/LLVMgold.so ]; then
    echo "clang-lto: 沒有 /usr/lib/LLVMgold.so，$otherld 改為連結 fat 物件中的機器碼（不做 LTO）" >&2
    exec /usr/bin/clang "${args[@]}"
  fi
  exec /usr/bin/clang -flto=full -fuse-ld=lld "${args[@]}"
else
  exec /usr/bin/clang -flto=full "${args[@]}"
fi
