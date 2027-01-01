# ci/docs/初始化容器環境-notes.md

本檔是 `.github/workflows/build-packages.yml` 的「初始化容器環境（Arch／Artix）」
步驟註解的完整版。註解從 workflow 搬過來的原因：該 `run: |` block 已達
**20,725 / 21,000 位元組**（GitHub 對單一 expression 的上限），diagnostic
段與未來的修正都需要空間。中文每字 3 bytes，162 行註解佔 13,320 bytes。

（以下為原註解，逐字保留）

```
set -euo pipefail
# 2026-11-30：Arch 基座前置中國鏡像（fastly 常 connect timeout，規則 42）；
# Artix 基座保留自己的 mirrorlist（unbound world.db 404 實錘）。
curl -fsSL --retry 3 "https://raw.githubusercontent.com/${{ github.repository }}/${{ github.sha }}/ci/setup-arch-mirrors.sh" | bash -s -- '${{ matrix.kind }}'
# 鏡像常瞬斷：run #232 的 openai-codex-git 就紅在這裡
# （failed retrieving file 'python-configobj-…sig' from fastly.mirror.pkgbuild.com
#  → failed to commit transaction）。這一步在 makepkg 之前，吃不到後面
# 那套重試迴圈，所以自己包一層。
_pi=0
# --disable-download-timeout 才是這類的正解：實測死因都是
# `failed retrieving file … from fastly.mirror.pkgbuild.com :
#  OpenSSL SSL_read: unexpected eof / SSL_ERROR_SYSCALL`（#305 kglobalaccel-git、
# #306 kdbusaddons-git），pacman 預設的 low-speed 逾時會把 CDN 抖動直接判成失敗。
# devtools 是 Arch 專有的 chroot 建置工具鏈（makechrootpkg 等），Artix 倉裡
# 沒有這顆：實測 kind=artix 的 job 在換成 artixlinux/artixlinux:base-devel 之後，
# 這一步會 `error: target not found: devtools` 並連重試 4 次全紅（run #356 的
# qt6ct-git job，紅在「初始化容器環境（Arch／Artix）」，根本還沒走到我的 artix 區塊）。
# 我們這裡是直接 makepkg、不走 chroot，所以 artix 基座下跳過它是對的，
# 不是繞過問題。
# doas 取代 sudo（用戶 2026-10-20 裁定：本機與自動構建倉一致，不准再出現 sudo）。
# 實查：本倉全 workflows 沒有任何一處真的呼叫 sudo——容器是 root 直接跑
# （`container:` 未設 `options: --user`），所以這顆純粹是歷史殘留。
# 換成 doas 是規則對齊、不改變行為；同時本機 /etc/makepkg.conf 已設
# PACMAN_AUTH=(doas)，因為 makepkg 未設該變數時會退回 `sudo -k`，
# 在無 sudo 的機器上直接「su: 驗證記號處理錯誤」全軍覆沒（實測過）。
_init_pkgs='git jq curl doas pacman-contrib gnupg github-cli glib2-devel'
if [ '${{ matrix.kind }}' != 'artix' ]; then _init_pkgs="$_init_pkgs devtools"; fi
# --assume-installed libclang：Arch 2026-10-21 起沒有任何套件提供 `libclang`
# （clang 23.1.3 的 PROVIDES 只剩 clang-analyzer／clang-tools-extra），
# 而 shiboken6-generator 仍 depends=libclang → -Syu 的升級交易解不開。
# libclang.so 實際由 clang 本體提供，這裡只讓求解器放行。
until pacman -Syu --noconfirm --disable-download-timeout --assume-installed libclang $_init_pkgs; do
  _pi=$((_pi + 1))
  # 必須用 if，不能用 `[ … ] && { … ; exit 1; }`：本步驟的 shell 是 `sh -e`
  # （runner 上就是 dash），而 dash 的 errexit 對「AND-OR 清單裡最後被執行的那條
  # 失敗」會直接退出——測試為假時 [ ] 就是最後執行的命令，於是 set -e 殺掉整個腳本，
  # 重試迴圈變成死碼（2026-09-30 實測：run #306 kdbusaddons-git 與 #305
  # kglobalaccel-git 都是第一次 pacman 失敗後 7 秒內結束、日誌 0 條 ::warning::）。
  # bash 會豁免這種寫法，所以本地測不出來。
  if [ "$_pi" -ge 4 ]; then
    exit 1
  fi
  echo "::warning::鏡像瞬斷，初始化依賴重試（第 ${_pi} 次）"
  sleep $((_pi * 20))
done
# 2026-10-21：所有 -Syu 一律走這個重試。lib32-glib2 那次就是下載抖一下
# 直接「Errors occurred, no packages were upgraded」→ 整個 job 紅
# （run 39581360908 實測）。10 次、退避封頂 60 秒，重試用盡才判紅。
# 本步驟是 `sh -e`（dash）：判斷式一律用 if，不可用 `[ … ] && …`。
_syu_retry() {
  _sy=0
  until pacman -Syu --noconfirm; do
    _sy=$((_sy + 1))
    if [ "$_sy" -ge 10 ]; then
      echo "::error::pacman -Syu 连续 ${_sy} 次失败"
      exit 1
    fi
    _b=$((_sy * 10))
    if [ "$_b" -gt 60 ]; then _b=60; fi
    echo "::warning::pacman -Syu 第 ${_sy}/10 次失败，退避重试"
    sleep $_b
  done
}
# pi 的 rust natives 用 cmake+Ninja，makedepends 漏列 ninja → 補裝
if [ "${{ matrix.repo_name }}" = 'oh-my-pi-git' ] || [ "${{ matrix.repo_name }}" = 'pi-coding-agent-git' ] || [ "${{ matrix.repo_name }}" = 'pi-git' ]; then
  pacman -Sy --noconfirm --needed ninja
fi

# ffmpeg-full-git 原本在這裡自己掛一份第三方倉（chaotic/archlinuxcn/arch4edu/
# ownstuff）；2026-10-21 起改由本步驟**末尾**的統一區塊提供（同一組倉 + andontie-aur
# + herecura，依使用者指示對齊本機 pacman.conf），避免同一份 pacman.conf 出現
# 重複的 [arch4edu] 區段（pacman 會直接報 duplicate repository）。

if [ "${{ matrix.kind }}" = 'kde' ] || [ "${{ matrix.kind }}" = 'wayland' ] || [ "${{ matrix.kind }}" = 'aur' ] \
   || [ "${{ matrix.repo_name }}" = 'tk-git' ] \
   || [ "${{ matrix.repo_name }}" = 'mesa-tkg-git' ] \
   || [ "${{ matrix.repo_name }}" = 'spirv-llvm-translator-git' ] \
   || [ "${{ matrix.repo_name }}" = 'doxygen-git' ] \
   || [ "${{ matrix.repo_name }}" = 'librime-git' ] \
   || [ "${{ matrix.repo_name }}" = 'spirv-tools-git' ] \
   || [ "${{ matrix.repo_name }}" = 'spirv-headers-git' ] \
   || [ "${{ matrix.repo_name }}" = 'fcitx5-qt-git' ] \
   || [ "${{ matrix.repo_name }}" = 'mpv-git' ] \
   || [ "${{ matrix.repo_name }}" = 'ffmpeg-full-git' ]; then
  # mpv-git 點名掛源（2026-10-28）：它的 depends 有裸名 libplacebo，同步庫那顆
  # 只有 7.360.1 而 mpv 的 meson 閘門要 >= 7.387.0；要先查得到/裝得上本倉的
  # libplacebo-git，plan 的依賴閘門與「換 libplacebo」那步才走得通。
  # ffmpeg-full-git 點名掛源（2026-10-28）：plan 步的兄弟依賴閘門
  # （mpeghdec-git/quirc-git/svt-jpeg-xs-git/astc-encoder-git 四顆）靠
  # `pacman -Si` 查 feed；不掛源就恆查無 → 恆跳過 → ffmpeg-full-git
  # 永遠不重編（run 40676135750／40678866674 兩輪實測都卡在
  # 「mpeghdec-git 尚未發佈」——它明明 2026-09-23 就在 feed 裡）。
  # 把自有 junlin03-musl 掛成匿名 pacman 源。矩陣 job 並行，靠它看見
  # 兄弟 job 已發布的 KDE 依賴產物（release 資產公開可取，實測
  # …/current-musl-repo/junlin03-musl.db 與包檔均 HTTP 200）。冷啟動時
  # 依賴尚未發布 → plan 步跳過，靠每小時排程按依賴 DAG 逐層收斂。
  #
  # nashira-git 原本也點名掛源（2026-10-07，因為 makedepends 要吃本倉的
  # jbr21）；2026-11-04 起它改從 JBR SDK tarball 直接取建置用 JDK，
  # jbr21 也退役了，所以這條掛源已拿掉。
  #
  # 2026-10-12 再點名三顆，同一個理由（兄弟包只存在於本倉）：
  #   · tk-git  depends=tcl-git → run #462 實測
  #     `error: target not found: tcl-git` → Could not resolve all dependencies。
  #   · spirv-llvm-translator-git 必須建在自有 llvm-*-git 之上（要拿到
  #     trunk 的 llvm-config／頭檔），不掛源就會去配容器的穩定版 llvm，
  #     產物 soname 與 mesa 對不上。
  #   · mesa-tkg-git 同上，而且它還要多吃一顆自有 translator（實測
  #     libRusticlOpenCL.so NEEDED libLLVMSPIRVLib.so.<llvm soname>）。
  #
  # 2026-10-15 再點名三顆，同一種「裸名會被 [extra] 的同名實包搶走」的病灶：
  #   · librime-git  depends 已翻成 opencc-git（1.3→1.4 是跨 soname 換代）：
  #     不掛源就是 `target not found: opencc-git`。
  #   · spirv-tools-git  depends=spirv-headers-git，而 headers-git 只在
  #     本倉（這條 SPIR-V 鏈整條源碼直出，理由見 translator 那份 PKGBUILD）。
  #   · spirv-headers-git：它也要吃自家兄弟（本倉建、本倉發）。
  {
    echo ''
    echo '[junlin03-musl]'
    echo 'SigLevel = Never'
    echo "Server = https://github.com/${{ github.repository }}/releases/download/current-musl-repo"
  } >> /etc/pacman.conf
  # 27 個 kde job 同時抓同一個 release 資產端點，GitHub 偶發 500
  # （2026-09-15 冷啟動 kcompletion-git 實測）。重試幾次；仍失敗就
  # 放過——junlin03-musl 沒同步到，plan 步的依賴門檻會把「查無依賴」
  # 判成未就緒而跳過，正好是安全的冷啟動行為，不該讓整個 job 紅。
  for _try in 1 2 3 4 5; do
    # 只同步資料庫：`pacman -Sy <target>` 會把 target 當「要安裝的包名」，
    # 寫 repo 名會恆報 `target not found: junlin03-musl`（2026-09-16 CI 實測
    # 5 次全紅、白燒 74 秒/job，27 個 kde job 並行合計浪費大量 runner）。
    # 這裡要的只是同步 DB，沒有任何要安裝的包，所以不帶目標。
    pacman -Sy --noconfirm && break
    echo "同步 junlin03-musl 失敗（第 ${_try}/5 次），退避重試"
    sleep $(( _try * 5 + RANDOM % 10 ))
  done
  true
fi

if [ "${{ matrix.kind }}" = 'kde' ] \
   || [ "${{ matrix.repo_name }}" = 'kwallet-git' ] \
   || [ "${{ matrix.repo_name }}" = 'kjobwidgets-git' ] \
   || [ "${{ matrix.repo_name }}" = 'exo-git' ]; then
  # 2026-11-22 shard2 #83 實測:這三顆在 matrix 標 kind:aur,
  # 但它們是 KDE 框架(CMake find_package KF6Crash/Shiboken6),
  # 沒有 kde kind 的預裝 → configure 紅。比照 kde 分支整套預裝。
  # 帶 Python bindings 的 KDE 框架（上游 CMakeLists 預設 BUILD_PYTHON_BINDINGS=ON）
  # 在 configure 要的、以及 build() 生成 bindings 要的，一整套：
  #   configure: find_package(Shiboken6)  → shiboken6（提供 Shiboken6Config.cmake）
  #              find_package(PySide6)    → pyside6（提供 PySide6Config.cmake）
  #   build:     /usr/bin/shiboken6       → shiboken6-generator
  #              python3 -m build         → python-build
  #              setuptools 後端          → python-setuptools
  # AUR 的 makedepends 只有 kguiaddons 列全，kcoreaddons/kwidgetsaddons 一個都沒列，
  # 2026-09-15/16 CI 逐層實測：缺 generator→find_package(Shiboken6) 紅；
  # 補 shiboken6→find_package(PySide6) 紅；全補後 build() 才在
  # 「python3 -m build」因缺 python-build 紅。整套一起預裝；無 bindings 的包多裝無害。
  # ⚠️ 2026-10-21：Arch 把 `libclang` 這個 provides 從 clang 拿掉了
  # （extra.db 全庫已無任何套件提供它；`clang 23.1.3` 的 PROVIDES 只剩
  # clang-analyzer／clang-tools-extra），而 shiboken6-generator 仍
  # `depends=libclang` → 求解器直接解不開，全部 KDE job 紅在這一歩
  # （run 39577674582 實測）。libclang.so 其實由 clang 本體提供，所以用
  # --assume-installed 讓求解器放行：不造假套件、也不動真實依賴。
  pacman -S --noconfirm --needed --assume-installed libclang \
    shiboken6 shiboken6-generator pyside6 python-build python-setuptools
  # kwallet-git 需要 KF6Crash → kcrash-git(matrix 已有);其餘包多裝無害。
  pacman -S --noconfirm --needed kcrash-git || true
fi

if [ "${{ matrix.kind }}" = 'multilib' ] \
   || [ "${{ matrix.repo_name }}" = 'spirv-llvm-translator-git' ] \
   || [ "${{ matrix.repo_name }}" = 'lib32-libnghttp3' ] 
   ; then
  # spirv-llvm-translator-git 現在多切一顆 lib32-spirv-llvm-translator-git，
  # 而容器預設不啟用 [multilib]（run #471 實測 target not found: lib32-spirv-tools）。
  # lib32-* 需要 [multilib] 倉：容器預設只有 core/extra 且 [multilib] 是註解掉的。
  # 與 kind:tkg 那段同一手法（mesa-tkg 早就在吃 lib32-* 依賴），但這裡不跟
  # tkg 共用分支：tkg 還要做 LLVM 對齊與 customization.cfg，混在一起會把
  # mesa 專有的東西帶進 lib32 建置。
  # lib32-gstreamer-git 是唯一 kind=artix 的 lib32-* 包（要用 artix 容器做
  # openrc 相依判定），所以必須逐條列名，不能把整個 lib32- 前綴都納入——
  # 那會把 artix 無 [multilib] 鏡像的問題帶給其他 lib32 包（run 47067660260
  # 實測：16 個 lib32-* 依賴全 target not found）。
  printf '\n[multilib]\nInclude = /etc/pacman.d/mirrorlist\n' >> /etc/pacman.conf
  # 必須 -Syu 全量升級：容器鏡像是建置快照日的舊庫，跨倉依賴（glibc/gcc-libs）
  # 不同步會導致 makepkg 的依賴解析直接失敗。
  _syu_retry
  # 先預裝 lib32 底層鏈：lib32-glib2 的 makedepends 會拉這些，但 bootstrap
  # 迴圈（checkdepends 含 lib32-glib2 自己）在乾淨容器裡要靠這幾顆先站穩。
  pacman -S --noconfirm --needed \
    lib32-gcc-libs lib32-glibc lib32-libffi lib32-pcre2 lib32-util-linux \
    lib32-zlib lib32-dbus lib32-libelf
  # ⚠️ Arch 官方 [multilib] 現在只有 182 顆、而且**一顆 gstreamer 相關都沒有**
  # （2026-10-13 把 mirror.rackspace.com 的 multilib.db 解開逐檔數過；
  #  lib32-aalib／cdparanoia／libavc1394／libcaca／libcap／libdv／
  #  libiec61883／libraw1394／libshout／libsoup3／libtheora／libvpx／
  #  mpg123／orc／sdl2／speex／taglib／twolame／v4l-utils／wavpack
  #  二十顆全數查無 → run #476 的 lib32-gstreamer-git 就紅在這裡）。
  # 目標機是 Artix，而 Artix 的 [lib32] 有 234 顆、上面那二十顆**全都有**
  # （同一手法解 lib32.db 逐條核對，用戶機上那兩顆舊的 lib32-gstreamer
  #  1.28.1-3 正是這個倉的產物）。→ 補當依賴來源，不砍任何插件。
  # 放在 [multilib] **之後**：同名的由 pacman 取先出現的倉，
  # 所以 Arch 較新的那批照舊吃 Arch，Artix 只補 Arch 缺的那個洞。
  # ⚠️ 這個補法對 **lib32-gstreamer-git 不夠**，那一行已改走 Artix 容器
  # （kind: artix + matrix.image，run #477 實測）：Artix 的 lib32-libcap／
  # lib32-v4l-utils 依賴 lib32-pam→lib32-elogind→elogind＋lib32-udev→libudev，
  # 這條鏈只有 Artix [system]（elogind／eudev）提供的了；在 Arch 容器裡插
  # Artix 倉就會卡「cannot resolve libudev／elogind」，而把 [system] 整條搬進
  # Arch 容器會在 build 中途換掉 glibc/gcc——這正是本檔 kind=artix 那段註解
  # 記過的同一個教訓（qt6ct-git 當時也這樣解）。
  printf '\n[lib32]\nSigLevel = Never\nServer = https://artix.wheaton.edu/repos/lib32/os/$arch\n' >> /etc/pacman.conf
  pacman -Sy --noconfirm || {
    echo "Artix lib32 同步失敗（wheaton 推送窗口），重試"
    sleep 20; pacman -Sy --noconfirm
  }
fi


if [ "${{ matrix.kind }}" = 'multilib' ] || [ "${{ matrix.repo_name }}" = 'gstreamer-git' ]; then
  # 容器沒有 machine-id：CI run #396 實測 glib 的 gdbus 測試报
  # 「GDBus.Error:org.freedesktop.DBus.Error.Failed: Unable to load
  #  /var/lib/dbus/machine-id or /etc/machine-id: ... No such file or directory」
  # → codegen-peer-to-peer FAIL。Arch 的 builder 是 systemd-nspawn，天生帶
  # machine-id，所以他們碰不到。這是我們容器缺環境，補環境，不跳測試。
  if [ ! -s /etc/machine-id ]; then
    head -c 16 /dev/urandom | od -An -tx1 | tr -d ' \n' > /etc/machine-id
    echo >> /etc/machine-id
  fi
  mkdir -p /var/lib/dbus
  ln -sf /etc/machine-id /var/lib/dbus/machine-id
fi

if [ "${{ matrix.repo_name }}" = 'gstreamer-git' ]; then
  # 字體是真的缺（base-devel 鏡像有 fontconfig 卻一顆字體都沒有）。
  pacman -S --noconfirm --needed gnu-free-fonts fontconfig gdk-pixbuf2 libjpeg-turbo libpng shared-mime-info
  # ⚠️ 這整段每一步都要 `|| true`：CI run #399 就是被我这行害紅的——當時寫成
  # `gdk-pixbuf-query-loaders | grep -oE '...' | tr '\n' ' '`，grep 沒命中回 1，
  # 而這個 run 步驟開在 `set -o pipefail` 的 shell 裡，於是**makepkg 根本沒跑到**、
  # job 在容器初始化就 exit 1（日誌：Failed to create file
  # ".../loaders.cache.XXXXXX": No such file or directory → >> gdk-pixbuf loaders: 0
  # → ##[error]Process completed with exit code 1 → 直接拆容器）。
  # 順帶認第二個錯：那個 grep 樣式本來就寫錯了，真實快取標頭是
  # 「# GdkPixbuf Image Loader Modules file」（單 #），模組行以引號開頭，
  # 所以印出來的「0」是我的量測壞了，不是「容器沒有 loader」的證據。
  fc-cache -f >/dev/null 2>&1 || true
  if [ -d /usr/lib/gdk-pixbuf-2.0 ]; then
    \ls -la /usr/lib/gdk-pixbuf-2.0/*/loaders/ 2>&1 | head -20 || true
    gdk-pixbuf-query-loaders --update-cache >/dev/null 2>&1 || true
    cache_file=$(find /usr/lib/gdk-pixbuf-2.0 -name loaders.cache 2>/dev/null | head -1)
    echo ">> loaders.cache=${cache_file:-無}"
    if [ -n "$cache_file" ]; then
      echo ">> 快取內模組數=$(grep -c '^\"' "$cache_file" || true)"
      grep -o 'libpixbufloader-[a-z0-9]*\.so' "$cache_file" 2>/dev/null | sort -u | tr '\n' ' ' || true
      echo
    fi
  else
    echo ">> 容器裡沒有 /usr/lib/gdk-pixbuf-2.0（這才是真缺）"
  fi
fi


# 第三方 Arch 倉（對齊目標機；來源與取捨見 docs/in-tree-packages.md）。
printf '%s\n' \
  'Server = https://geo-mirror.chaotic.cx/$repo/$arch' \
  'Server = https://cdn-mirror.chaotic.cx/$repo/$arch' \
  > /etc/pacman.d/chaotic-mirrorlist
# 多鏡像＋實測排序（官方 CDN 在 runner 上不可達）：見 docs。
printf '%s\n' \
  'Server = https://mirrors.bfsu.edu.cn/archlinuxcn/$arch' \
  'Server = https://mirrors.tuna.tsinghua.edu.cn/archlinuxcn/$arch' \
  'Server = https://mirrors.ustc.edu.cn/archlinuxcn/$arch' \
  'Server = https://repo.archlinuxcn.org/$arch' \
  > /etc/pacman.d/archlinuxcn-mirrorlist
printf '%s\n' \
  'Server = https://repository.arch4edu.org/$arch' \
  'Server = https://mirrors.nju.edu.cn/arch4edu/$arch' \
  > /etc/pacman.d/arch4edu-mirrorlist
printf '%s\n' \
  'Server = https://ftp.f3l.de/~martchus/$repo/os/$arch' \
  'Server = https://martchus.no-ip.biz/repo/arch/$repo/os/$arch' \
  > /etc/pacman.d/ownstuff-mirrorlist
printf '%s\n' 'Server = https://aur.andontie.net/$arch' > /etc/pacman.d/andontie-mirrorlist
printf '%s\n' 'Server = https://repo.herecura.eu/$repo/$arch' > /etc/pacman.d/herecura-mirrorlist
cat >> /etc/pacman.conf <<'PACMAN_THIRD_PARTY'

[chaotic-aur]
SigLevel = Never
Include = /etc/pacman.d/chaotic-mirrorlist
[archlinuxcn]
SigLevel = Never
Include = /etc/pacman.d/archlinuxcn-mirrorlist
[arch4edu]
SigLevel = Never
Include = /etc/pacman.d/arch4edu-mirrorlist
[ownstuff]
SigLevel = Never
Include = /etc/pacman.d/ownstuff-mirrorlist
[andontie-aur]
SigLevel = Never
Include = /etc/pacman.d/andontie-mirrorlist
[herecura]
SigLevel = Never
Include = /etc/pacman.d/herecura-mirrorlist
PACMAN_THIRD_PARTY
# 任一第三方倉連不上時，pacman -Sy 會整體失敗、extra.db 也處於半套狀態，
# 後面的 makepkg -s 就變成「libxkbcommon / qt5-base 都 target not found」
# （2026-10-21 run 39565140324 實測：repo.archlinuxcn.org 在 runner 上
# 不可達 → 連累 100+ job）。改成自我修復：哪個倉的 .db 抓不到就把它整段
# 從 pacman.conf 摘掉再重試，其餘倉照常可用。
for _try in 1 2 3 4 5 6 7; do
  if pacman -Sy --noconfirm >/tmp/_sy.log 2>&1; then break; fi
  _bad=$(grep -oE "failed retrieving file '[^']+\.db'" /tmp/_sy.log | head -1 | sed "s/.*'\(.*\)\.db'/\1/")
  if [ -z "$_bad" ]; then
    echo "::warning::pacman -Sy 失敗但抓不到是哪個倉，照原樣繼續"; cat /tmp/_sy.log; break
  fi
  echo "::warning::第三方倉 $_bad 的鏡像全都不通（前一層已列多個 Server），本次才摘掉它"
  awk -v r="[$_bad]" '/^\[/{skip=($0==r)} skip==0' /etc/pacman.conf > /tmp/_pacman.conf && cp /tmp/_pacman.conf /etc/pacman.conf
done
echo "第三方倉已就緒：$(pacman -Sl chaotic-aur archlinuxcn arch4edu ownstuff andontie-aur herecura 2>/dev/null | wc -l) 個條目"
# GitHub release CDN 讓 pacman 內置下載器存壞包(checksum 恆不符,2026-11-23 #94)→ 用 curl
printf '#!/bin/sh\nexec curl -fL --remove-on-error --retry 5 --connect-timeout 30 --max-time 300 -o "$1" "$2"\n' > /usr/local/bin/pacman-xfer
chmod +x /usr/local/bin/pacman-xfer

if [ "${{ matrix.repo_name }}" = 'fcitx5-qt-git' ]; then
  # fcitx5-qt-git 開了 ENABLE_QT4=On（用戶 2026-10-21：「請給三版 qt 都提供
  # 處理，不能無 qt4」）。qt4 只在 arch4edu／andontie-aur（本步驟開頭已全域
  # 掛好第三方倉），這裡只負責「確定裝得到」並把版本印出來：
  # 裝不到就在這裡明講，別拖到 cmake 找 Qt4 才紅（那時的訊息看起來像
  # 「上游不支援 Qt4」，會把人帶錯方向）。
  command -v qmake-qt4 >/dev/null && echo "  qt4 已在容器裡" || \
    pacman -S --noconfirm --needed qt4 \
      || { echo "::error::容器裝不到 qt4（arch4edu 掛點或依賴解不开）"; exit 1; }
  echo "  qmake-qt4 = $(qmake-qt4 -query QT_VERSION 2>/dev/null || echo '查不到')"
fi

```
