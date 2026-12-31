#!/usr/bin/env bash
set -euo pipefail

apk=$(realpath "$1")
artifacts=$(realpath -m "$2")
work=$(mktemp -d)
trap 'rm -rf -- "$work"' EXIT
chmod 755 "$work"

git clone -q --single-branch --branch develop https://github.com/madler/zlib.git "$work/src"
revision=$(git -C "$work/src" rev-parse HEAD)
description=$(git -C "$work/src" describe --long --tags --match 'v[0-9]*')
[[ $description =~ ^v([0-9]+(\.[0-9]+)+)-([0-9]+)-g[0-9a-f]+$ ]]
version="${BASH_REMATCH[1]}_p${BASH_REMATCH[3]}-r0"
printf 'Building zlib develop %s (%s)\n' "$revision" "$version"

cat > "$work/pgo.mk" <<'MAKE'
CFLAGS += $(PGO_FLAGS)
SFLAGS += $(PGO_FLAGS)
LDFLAGS += $(PGO_FLAGS)
MAKE

for bits in 64 32; do
  libdir=/usr/lib
  if [[ $bits == 32 ]]; then libdir=/usr/lib32; fi
  for cc in gcc clang; do
    build="$work/build-$bits-$cc"
    profile="$build/profile"
    stage="$work/stage-$bits-$cc"
    mkdir -p "$profile" "$stage"
    git -C "$work/src" archive "$revision" | tar -x -C "$build"
    case $cc in
      gcc)
        lto='-flto -flto-partition=none'
        linker=mold ar=gcc-ar ranlib=gcc-ranlib
        generate="-fprofile-generate=$profile -fprofile-update=atomic"
        use="-fprofile-use=$profile -Werror=coverage-mismatch"
        ;;
      clang)
        lto=-flto=full
        linker=lld ar=llvm-ar ranlib=llvm-ranlib
        generate=-fprofile-generate
        use="-fprofile-use=$profile/zlib.profdata -Werror=profile-instr-out-of-date"
        ;;
    esac
    (
      cd "$build"
      CC="$cc" AR="$ar" RANLIB="$ranlib" \
        CFLAGS="-m$bits -march=znver3 -mtune=znver3 -O3 $lto -ffat-lto-objects" \
        LDFLAGS="-m$bits $lto -fuse-ld=$linker" \
        ./configure --prefix=/usr --libdir="$libdir"
      make_args=(-f Makefile -f "$work/pgo.mk" -j"$(nproc)")
      LLVM_PROFILE_FILE="$profile/%m-%p.profraw" make "${make_args[@]}" "PGO_FLAGS=$generate" test
      if [[ $cc == gcc ]]; then
        for routine in deflate inflate; do
          test -n "$(find "$profile" -name "*$routine.gcda" -size +0c -print -quit)"
        done
      else
        llvm-profdata merge -sparse "$profile"/*.profraw -o "$profile/zlib.profdata"
        llvm-profdata show --covered "$profile/zlib.profdata" > "$profile/covered.txt"
        for routine in deflate inflate; do
          grep -qxF "$routine" "$profile/covered.txt"
        done
      fi
      make clean
      make "${make_args[@]}" "PGO_FLAGS=$use" test
      make "${make_args[@]}" "PGO_FLAGS=$use" DESTDIR="$stage" install
      readelf -h "$stage$libdir/libz.so.1" | grep -E "Class: *ELF$bits"
      readelf -Wd "$stage$libdir/libz.so.1" | grep -F '[libc.so.6]'
      readelf -p .comment examplesh | grep -i "$linker"
      # The installed static archive also works when a consumer disables LTO.
      gcc -m"$bits" -fno-lto -I "$stage/usr/include" test/example.c "$stage$libdir/libz.a" -o example-native
      ./example-native native-test
      printf 'zlib passed with %s, %s, ELF%s, Full LTO and PGO\n' "$cc" "$linker" "$bits"
    )
  done
done

name=zlib-git
payload="$work/stage-64-gcc"
mkdir -p "$artifacts"
cmp "$payload/usr/include/zconf.h" "$work/stage-32-clang/usr/include/zconf.h"
cp -a "$work/stage-32-clang/usr/lib32" "$payload/usr/"
install -Dm644 "$work/src/LICENSE" "$payload/usr/share/licenses/$name/LICENSE"

root="$work/root"
runtime="$work/runtime"
keys="$work/keys"
mkdir -p "$root/etc/apk" "$keys"
: > "$root/etc/apk/repositories"
openssl genpkey -algorithm RSA -pkeyopt rsa_keygen_bits:2048 -out "$work/signing.pem" 2>/dev/null
openssl pkey -in "$work/signing.pem" -pubout -out "$keys/zlib-probe.pem"

for bits in 64 32; do
  case $bits in
    64) cc=gcc libdir=/usr/lib ;;
    32) cc=clang libdir=/usr/lib32 ;;
  esac
  example="$work/build-$bits-$cc/examplesh"
  interpreter=$(readelf -Wl "$example" | sed -n 's/.*Requesting program interpreter: \(\/[^]]*\)].*/\1/p')
  test -n "$interpreter"
  install -Dm755 "$interpreter" "$runtime$interpreter"
  install -Dm755 "$libdir/libc.so.6" "$runtime$libdir/libc.so.6"
  install -Dm755 "$example" "$root/probe/example$bits"
done

package="$artifacts/$name-$version.apk"
index="$artifacts/index.adb"
apk_build=("$apk" mkpkg --no-xattrs --sign-key "$work/signing.pem" -I arch:x86_64)
"${apk_build[@]}" -I name:mlfs-zlib-probe-glibc -I version:1-r0 -I provides:glibc=1-r0 \
  -I 'description:Runner glibc for the isolated zlib installation test' \
  -F "$runtime" -o "$work/mlfs-zlib-probe-glibc-1-r0.apk"
"${apk_build[@]}" -I "name:$name" -I "version:$version" -I "repo-commit:$revision" -I depends:glibc \
  -I license:Zlib -I 'description:zlib development snapshot with ELF32 and ELF64 libraries' \
  -F "$payload" -o "$package"
"$apk" mkndx --keys-dir "$keys" --sign-key "$work/signing.pem" \
  --description 'MLFS zlib development package' -o "$index" "$package"
"$apk" verify --keys-dir "$keys" "$package" "$index" "$work/mlfs-zlib-probe-glibc-1-r0.apk"

apk_root=("$apk" --root "$root" --arch x86_64 --keys-dir "$keys" --no-interactive)
"${apk_root[@]}" add --initdb "$work/mlfs-zlib-probe-glibc-1-r0.apk"
"${apk_root[@]}" --repository "file://$index" add "$name=$version"
"${apk_root[@]}" list --installed --manifest "$name" | grep -qxF "$name $version"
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

install -m644 "$keys/zlib-probe.pem" "$artifacts/zlib-probe.pem"
(
  cd "$artifacts"
  sha256sum "$name-$version.apk" index.adb zlib-probe.pem > SHA256SUMS
)
