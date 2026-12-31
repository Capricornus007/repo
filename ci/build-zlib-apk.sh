#!/usr/bin/env bash
set -euo pipefail

apk=$(realpath "$1")
artifacts=$(realpath -m "$2")
recipe=$(realpath "$(dirname "$0")/../zlib-git/APKBUILD")
work=$(mktemp -d)
trap 'rm -rf -- "$work"' EXIT
chmod 755 "$work"

srcdir="$work/src"
pkgdir="$work/payload"
mkdir -p "$srcdir" "$pkgdir" "$artifacts"
source "$recipe"

git clone --quiet --single-branch --branch develop https://github.com/madler/zlib.git "$work/zlib"
revision=$(git -C "$work/zlib" rev-parse HEAD)
description=$(git -C "$work/zlib" describe --long --tags --match 'v[0-9]*')
if [[ ! $description =~ ^v([0-9]+(\.[0-9]+)+)-([0-9]+)-g[0-9a-f]+$ ]]; then
  printf 'Unsupported zlib development version: %s\n' "$description" >&2
  exit 1
fi
snapshot_version="${BASH_REMATCH[1]}_p${BASH_REMATCH[3]}"
version="$snapshot_version-r$pkgrel"
provides=${provides//=$pkgver/=$snapshot_version}

builddir="$srcdir/zlib-$revision"
mkdir -p "$builddir"
git -C "$work/zlib" archive "$revision" | tar -x -C "$builddir"
printf 'Building %s %s from develop at %s\n' "$pkgname" "$version" "$revision"

export MAKEFLAGS="-j$(nproc)"
build
check
package

root="$work/root"
runtime="$work/runtime"
keys="$work/keys"
mkdir -p "$root/etc/apk" "$keys"
: > "$root/etc/apk/repositories"
openssl genpkey -algorithm RSA -pkeyopt rsa_keygen_bits:2048 -out "$work/signing.pem" 2>/dev/null
openssl pkey -in "$work/signing.pem" -pubout -out "$keys/zlib-test.pem"

for bits in 64 32; do
  case $bits in
    64) libdir=/usr/lib linker=mold ;;
    32) libdir=/usr/lib32 linker=LLD ;;
  esac
  example="$srcdir/zlib-build-$bits/examplesh"
  library="$pkgdir$libdir/libz.so.1"
  readelf -h "$library" | grep -E "Class: *ELF$bits"
  readelf -Wd "$library" | grep -F '[libc.so.6]'
  readelf -p .comment "$example" | grep -Fi "$linker"
  interpreter=$(readelf -Wl "$example" | sed -n 's/.*Requesting program interpreter: \(\/[^]]*\)].*/\1/p')
  test -n "$interpreter"
  install -Dm755 "$interpreter" "$runtime$interpreter"
  install -Dm755 "$libdir/libc.so.6" "$runtime$libdir/libc.so.6"
  install -Dm755 "$example" "$root/probe/example$bits"
done

package_file="$artifacts/$pkgname-$version.apk"
index="$artifacts/index.adb"
apk_build=("$apk" mkpkg --no-xattrs --sign-key "$work/signing.pem" -I "arch:$arch")
"${apk_build[@]}" -I name:mlfs-zlib-test-glibc -I version:1-r0 -I provides:glibc=1-r0 \
  -I 'description:Runner glibc for the isolated zlib installation test' \
  -F "$runtime" -o "$work/mlfs-zlib-test-glibc-1-r0.apk"
"${apk_build[@]}" -I "name:$pkgname" -I "version:$version" -I "repo-commit:$revision" \
  -I "depends:$depends" -I "provides:$provides" -I "replaces:$replaces" \
  -I "license:$license" -I "description:$pkgdesc" -I "url:$url" \
  -F "$pkgdir" -o "$package_file"
"$apk" mkndx --keys-dir "$keys" --sign-key "$work/signing.pem" \
  --description 'MLFS zlib development test repository' -o "$index" "$package_file"
"$apk" verify --keys-dir "$keys" "$package_file" "$index" "$work/mlfs-zlib-test-glibc-1-r0.apk"

apk_root=("$apk" --root "$root" --arch "$arch" --keys-dir "$keys" --no-interactive)
"${apk_root[@]}" add --initdb "$work/mlfs-zlib-test-glibc-1-r0.apk"
"${apk_root[@]}" --repository "file://$index" add "$pkgname=$version"
"${apk_root[@]}" list --installed --manifest "$pkgname" | grep -qxF "$pkgname $version"
printf '%s\n' /usr/lib /usr/lib32 > "$root/etc/ld.so.conf"
ldconfig -r "$root"
for bits in 64 32; do
  libdir=/usr/lib
  if [[ $bits == 32 ]]; then libdir=/usr/lib32; fi
  readelf -h "$root$libdir/libz.so.1" | grep -E "Class: *ELF$bits"
  readelf -Wd "$root/probe/example$bits" | grep -F '[libz.so.1]'
  chroot "$root" "/probe/example$bits" /probe/zlib-test
  printf 'Installed zlib passed the upstream compression test for ELF%s\n' "$bits"
done

install -m644 "$keys/zlib-test.pem" "$artifacts/zlib-test.pem"
(
  cd "$artifacts"
  sha256sum "$pkgname-$version.apk" index.adb zlib-test.pem > SHA256SUMS
)
