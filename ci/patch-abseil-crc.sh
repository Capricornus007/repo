#!/bin/bash
# Inject the GCC16 vector brace-init fix into abseil-cpp-git's PKGBUILD build().
# Called from build-packages.yml BEFORE makepkg extracts sources; the sed itself
# runs inside build() after extraction, when the .cc file exists.
set -euo pipefail
pkgbuild="${1:-pkg_dir/PKGBUILD}"
if grep -q 'PclmulProduct<0>{};' "$pkgbuild"; then
    exit 0
fi
python3 - "$pkgbuild" <<'PY'
import sys
p = sys.argv[1]
s = open(p).read()
needle = "build() {"
if needle not in s:
    raise SystemExit("abseil PKGBUILD has no build()")
line = "  sed -i 's/return {};/return PclmulProduct<0>{};/' \"$srcdir/abseil-cpp/absl/crc/internal/crc_x86_arm_combined.cc\""
s = s.replace(needle, needle + "\n" + line, 1)
open(p, "w").write(s)
PY
grep -q 'PclmulProduct<0>{};' "$pkgbuild" || {
    echo "::error::abseil CRC vector initializer 補丁沒注入 PKGBUILD"
    exit 1
}
echo "abseil: GCC16 vector brace-init 已注入 build()（解壓後生效）"
