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
  install -Dm755 "$source_dir/libprobe.so.1" "$payload$runtime_libdir/libprobe.so.1"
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
# In a minimal root without /proc, glibc cannot always resolve $ORIGIN.
# Register both system library directories and run through PT_INTERP directly.
printf '%s\n' /usr/lib /usr/lib32 > "$root/etc/ld.so.conf"
ldconfig -r "$root"

for bits in 64 32; do
  executable="/usr/libexec/$name/$bits/smoke"
  library=/usr/lib/libprobe.so.1
  if [[ $bits == 32 ]]; then library=/usr/lib32/libprobe.so.1; fi
  readelf -h "$root$executable" | grep -E "Class: *ELF$bits"
  readelf -h "$root$library" | grep -E "Class: *ELF$bits"
  readelf -Wd "$root$executable" | grep -F '[libprobe.so.1]'
  readelf -Wd "$root$executable" | grep -F '[libc.so.6]'
  test "$(chroot "$root" "$executable")" = PASS
  printf 'Installed package runtime passed for ELF%s\n' "$bits"
done

install -m644 "$keys/probe.pem" "$artifacts/probe.pem"
(
  cd "$artifacts"
  sha256sum "$name-$version.apk" index.adb probe.pem > SHA256SUMS
)
