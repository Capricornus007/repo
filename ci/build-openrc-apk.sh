#!/usr/bin/env bash
set -euo pipefail

apk=$(realpath "$1")
artifacts=$(realpath -m "$2")
recipe=$(realpath "$(dirname "$0")/../openrc-git/APKBUILD")
work=$(mktemp -d)
trap 'rm -rf -- "$work"' EXIT

srcdir="$work/src"
runtime="$work/runtime"
root="$work/root"
keys="$work/keys"
cap32="$work/cap32"
mkdir -p "$srcdir" "$artifacts" "$keys" "$root/etc/apk"
source "$recipe"

archive=${source%%::*}
curl -fSsL --retry 3 "${source#*::}" -o "$srcdir/$archive"
(cd "$srcdir" && printf '%s\n' "$sha512sums" | sha512sum -c -)
tar -xzf "$srcdir/$archive" -C "$srcdir"
prepare
version="$pkgver-r$pkgrel"
upstream_version="${pkgver%_p*}-${pkgver##*_p}-g${_gitrev:0:8}"

# Arch supplies the 64-bit libcap. Build the 32-bit test dependency in the workspace.
curl -fSsL --retry 3 https://www.kernel.org/pub/linux/libs/security/linux-privs/libcap2/libcap-2.78.tar.xz -o "$work/libcap-2.78.tar.xz"
(cd "$work" && printf '%s\n' '0d621e562fd932ccf67b9660fb018e468a683d7b827541df27813228c996bb11  libcap-2.78.tar.xz' | sha256sum -c -)
tar -xJf "$work/libcap-2.78.tar.xz" -C "$work"
make -C "$work/libcap-2.78/libcap" -j"$(nproc)" CC='gcc -m32' BUILD_CC=gcc \
  lib=lib32 prefix="$cap32" PTHREADS=no install-cap

cat > "$work/i686.ini" <<EOF
[binaries]
c = ['clang', '-m32']
ar = 'llvm-ar'
strip = 'llvm-strip'
pkg-config = 'pkg-config'

[properties]
needs_exe_wrapper = false
pkg_config_libdir = ['$cap32/lib32/pkgconfig', '/usr/lib32/pkgconfig']

[host_machine]
system = 'linux'
cpu_family = 'x86'
cpu = 'i686'
endian = 'little'
EOF

build_abi() (
  local bits=$1 profile="$work/profile-$1" pkgdir="$work/stage-$1"
  local linker lto generate use
  local flags='-march=znver3 -mtune=znver3 -O3 -pipe -fstack-protector-strong -fno-plt -fcf-protection=full'
  local -a meson_args=()
  mkdir -p "$profile"
  case $bits in
    64)
      export CC=gcc AR=gcc-ar
      linker=mold lto='-flto -flto-partition=none'
      generate="-fprofile-generate=$profile -fprofile-update=atomic -fno-profile-values"
      use="-fprofile-use=$profile -fprofile-partial-training -Werror=coverage-mismatch"
      meson_args=(--libdir=/usr/lib)
      ;;
    32)
      export LD_LIBRARY_PATH="$cap32/lib32"
      export LLVM_PROFILE_FILE="$profile/%m-%p.profraw"
      linker=lld lto='-flto=full'
      generate='-fprofile-instr-generate'
      # Meson's compiler probe defines a separate main with no matching profile.
      use="-fprofile-instr-use=$profile/openrc.profdata"
      meson_args=(--cross-file "$work/i686.ini" --libdir=/usr/lib32)
      ;;
  esac

  build "${meson_args[@]}" "-Dc_args=$flags $lto $generate" "-Dc_link_args=$lto -fuse-ld=$linker $generate"
  check
  for tool in rc-update start-stop-daemon; do
    "$builddir/build/src/$tool/$tool" --version | grep -F "$upstream_version"
  done

  if [[ $bits == 64 ]]; then
    test -n "$(find "$profile" -name '*_usage.c.gcda' -size +0c -print -quit)"
    printf 'GCC training wrote %s nonempty profiles\n' "$(find "$profile" -name '*.gcda' -size +0c | wc -l)"
  else
    llvm-profdata merge -sparse "$profile"/*.profraw -o "$profile/openrc.profdata"
    llvm-profdata show --covered "$profile/openrc.profdata" > "$profile/covered.txt"
    grep -Fx show_version "$profile/covered.txt"
  fi

  build "${meson_args[@]}" "-Dc_args=$flags $lto $use" "-Dc_link_args=$lto -fuse-ld=$linker $use"
  check
  package
)

build_abi 64
build_abi 32
pkgdir="$work/stage-64"
cp -a "$work/stage-32/usr/lib32" "$pkgdir/usr/"

for bits in 64 32; do
  case $bits in
    64) libdir=/usr/lib linker=mold caplib=/usr/lib/libcap.so.2 ;;
    32) libdir=/usr/lib32 linker=LLD caplib="$cap32/lib32/libcap.so.2" ;;
  esac
  for library in librc libeinfo; do
    readelf -h "$pkgdir$libdir/$library.so.1" | grep -E "Class: *ELF$bits"
    readelf -Wd "$pkgdir$libdir/$library.so.1" | grep -F '[libc.so.6]'
  done
  daemon="$work/stage-$bits/sbin/start-stop-daemon"
  readelf -h "$daemon" | grep -E "Class: *ELF$bits"
  readelf -p .comment "$daemon" | grep -Fi "$linker"
  readelf -Wd "$daemon" | grep -F '[libcap.so.2]'
  interpreter=$(readelf -Wl "$daemon" | sed -n 's/.*Requesting program interpreter: \(\/[^]]*\)].*/\1/p')
  test -n "$interpreter"
  install -Dm755 "$interpreter" "$runtime$interpreter"
  install -Dm755 "$libdir/libc.so.6" "$runtime$libdir/libc.so.6"
  install -Dm755 "$caplib" "$runtime$libdir/libcap.so.2"
done

test -L "$pkgdir/sbin/init"
test -x "$pkgdir/sbin/openrc-init"
test ! -e "$pkgdir/etc/sysctl.d/README"
: > "$root/etc/apk/repositories"
openssl genpkey -algorithm RSA -pkeyopt rsa_keygen_bits:2048 -out "$work/signing.pem" 2>/dev/null
openssl pkey -in "$work/signing.pem" -pubout -out "$keys/openrc-test.pem"

package_file="$artifacts/$pkgname-$version.apk"
index="$artifacts/index.adb"
runtime_pkg="$work/mlfs-openrc-test-runtime-1-r0.apk"
apk_build=("$apk" mkpkg --no-xattrs --sign-key "$work/signing.pem" -I "arch:$arch")
"${apk_build[@]}" -I name:mlfs-openrc-test-runtime -I version:1-r0 -I 'provides:glibc=1-r0 libcap=2.78-r0' \
  -I 'description:Runtime libraries for the isolated OpenRC installation test' -F "$runtime" -o "$runtime_pkg"
"${apk_build[@]}" -I "name:$pkgname" -I "version:$version" -I "repo-commit:$_gitrev" \
  -I "depends:$depends" -I "provides:$provides" -I "replaces:$replaces" \
  -I "license:$license" -I "description:$pkgdesc" -I "url:$url" -F "$pkgdir" -o "$package_file"
"$apk" mkndx --keys-dir "$keys" --sign-key "$work/signing.pem" \
  --description 'MLFS OpenRC development test repository' -o "$index" "$package_file"
"$apk" verify --keys-dir "$keys" "$package_file" "$index" "$runtime_pkg"

apk_root=("$apk" --root "$root" --arch "$arch" --keys-dir "$keys" --no-interactive)
"${apk_root[@]}" add --initdb "$runtime_pkg"
"${apk_root[@]}" --repository "file://$index" add "$pkgname=$version"
"${apk_root[@]}" list --installed --manifest "$pkgname" | grep -qxF "$pkgname $version"
printf '%s\n' /usr/lib /usr/lib32 > "$root/etc/ld.so.conf"
ldconfig -r "$root"
chroot "$root" /usr/bin/rc-update --version | grep -F "$upstream_version"
chroot "$root" /sbin/start-stop-daemon --version | grep -F "$upstream_version"
install -Dm755 "$work/stage-32/sbin/start-stop-daemon" "$root/probe/start-stop-daemon32"
chroot "$root" /probe/start-stop-daemon32 --version | grep -F "$upstream_version"

install -m644 "$keys/openrc-test.pem" "$artifacts/openrc-test.pem"
(cd "$artifacts" && sha256sum "$pkgname-$version.apk" index.adb openrc-test.pem > SHA256SUMS)
