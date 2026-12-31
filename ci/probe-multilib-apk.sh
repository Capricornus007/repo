#!/usr/bin/env bash
set -euo pipefail

apk=$(realpath "$1")
build=$(realpath "$2")
artifacts=$(realpath -m "$3")
work=$(mktemp -d)
trap 'rm -rf -- "$work"' EXIT
chmod 755 "$work"
root="$work/root"
payload="$work/payload"
keys="$work/keys"
version=1.0-r0
name=mlfs-multilib-probe
package="$artifacts/$name-$version.apk"
index="$artifacts/index.adb"

mkdir -p "$artifacts" "$keys" "$root/etc/apk"
install -d -m 755 "$payload"
: > "$root/etc/apk/repositories"
openssl genpkey -algorithm RSA -pkeyopt rsa_keygen_bits:2048 -out "$work/signing.pem" 2>/dev/null
openssl pkey -in "$work/signing.pem" -pubout -out "$keys/probe.pem"

for bits in 64 32; do
  runtime_libdir=/usr/lib
  if [[ $bits == 32 ]]; then runtime_libdir=/usr/lib32; fi
  case $bits in
    64) toolchain=gcc ;;
    32) toolchain=clang ;;
  esac
  source_dir="$build/$bits/$toolchain"
  target_dir="/usr/libexec/$name/$bits"
  install -Dm755 "$source_dir/smoke" "$payload$target_dir/smoke"
  install -Dm755 "$source_dir/libprobe.so.1" "$payload$target_dir/libprobe.so.1"
  interpreter=$(readelf -Wl "$source_dir/smoke" | sed -n 's/.*Requesting program interpreter: \(\/[^]]*\)].*/\1/p')
  test -n "$interpreter"
  install -Dm755 "$interpreter" "$root$interpreter"
  install -Dm755 "$runtime_libdir/libc.so.6" "$root$runtime_libdir/libc.so.6"
done

"$apk" mkpkg --no-xattrs --sign-key "$work/signing.pem" \
  -I "name:$name" -I "version:$version" -I arch:x86_64 \
  -I 'description:MLFS glibc ELF32 and ELF64 smoke test' -F "$payload" -o "$package"
"$apk" mkndx --keys-dir "$keys" --sign-key "$work/signing.pem" \
  --description 'MLFS multilib probe' -o "$index" "$package"
"$apk" verify --keys-dir "$keys" "$package" "$index"

apk_root=("$apk" --root "$root" --arch x86_64 --keys-dir "$keys" --no-interactive
  --repository "file://$index")
"${apk_root[@]}" add --initdb "$name=$version"
"${apk_root[@]}" list --installed --manifest "$name" | grep -qxF "$name $version"

for bits in 64 32; do
  executable="/usr/libexec/$name/$bits/smoke"
  library="${executable%/*}/libprobe.so.1"
  readelf -h "$root$executable" | grep -E "Class: *ELF$bits"
  readelf -h "$root$library" | grep -E "Class: *ELF$bits"
  readelf -Wd "$root$executable" | grep -F '[libprobe.so.1]'
  readelf -Wd "$root$executable" | grep -F '[libc.so.6]'
  if [[ $bits == 32 ]]; then
    # The Arch i686 loader's default search path does not include /usr/lib32.
    result=$(chroot "$root" /lib/ld-linux.so.2 --library-path /usr/lib32 "$executable")
  else
    result=$(chroot "$root" "$executable")
  fi
  test "$result" = PASS
done

install -m644 "$keys/probe.pem" "$artifacts/probe.pem"
(
  cd "$artifacts"
  sha256sum "$name-$version.apk" index.adb probe.pem > SHA256SUMS
)
