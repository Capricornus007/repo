#!/bin/sh
set -eu

apk_src=aca59ada0d4c7fb9a9383aa61d0958c4d5796819
git init -q apk-fetch
if git -C apk-fetch fetch --depth 1 https://git.alpinelinux.org/apk-tools "$apk_src"; then
  git -C apk-fetch checkout -q --detach FETCH_HEAD
  test "$(git -C apk-fetch rev-parse HEAD)" = "$apk_src"
  mv apk-fetch apk-upstream
else
  curl -fSsL --retry 3 "https://gitlab.alpinelinux.org/alpine/apk-tools/-/archive/$apk_src/apk-tools-$apk_src.tar.gz" -o apk-tools.tar.gz
  printf '%s\n' 'a424eab0236496f1fbe89b8c01fe7fb6edaa4b5e628c27f8bbc1ba6c014091ea  apk-tools.tar.gz' | sha256sum -c -
  mkdir apk-upstream
  tar -xzf apk-tools.tar.gz --strip-components=1 -C apk-upstream
fi
meson setup apk-build apk-upstream -Dlua=disabled -Ddocs=disabled -Dhelp=enabled -Dlua_bin=lua -Dpython=disabled
meson compile -C apk-build
meson test -C apk-build --print-errorlogs
