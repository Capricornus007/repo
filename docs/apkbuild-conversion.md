# PKGBUILD → APKBUILD 轉換紀錄（2026-12-23）

本倉切成兩個配方分支：

| 分支 | 內容 |
|---|---|
| `apk`（預設／主分支） | 每個套件目錄只有 `APKBUILD`（外加原本的補丁、install 檔、hook、conf 等附屬檔）；不再有 `PKGBUILD`。 |
| `pacman` | 原本的 Arch／Artix pacman 配方（`PKGBUILD` 與附屬檔）；不含 `APKBUILD`。 |

轉換工具：`scripts/pkgbuild2apkbuild.py`（本倉內，純 Python 3 標準庫；PKGBUILD 頂層有 shell 程式碼時需要系統有 `bash`，正規化版本時若有 `apk` 會用 `apk version --check` 驗證）。

## 統計

- 掃描並轉換 **308 / 308** 個 PKGBUILD → APKBUILD，全部成功。
- 轉換後套件目錄：**308 個 APKBUILD、0 個 PKGBUILD**。
- 另有 1 個手寫配方 `apk-tools/`（非轉換來源，內含 `aur-style-version.patch`，讓 apk 接受 AUR 風格版本號如 `2.0.r6.ga17a017`），全倉共 **309 個 APKBUILD**。
- 20 個 split pkgname（含 64 個子套件）轉成 `subpackages="<子名>:package_<子名> …"`。
- 12 個 `.install` 檔轉成 **27** 個 apk install scripts（`<pkg>.<pre-install|post-install|pre-upgrade|post-upgrade|pre-deinstall|post-deinstall>`）。
- 232 個套件的 git+ 來源移出 `source=`，改成 `prepare()` 開頭的 `git clone` 區塊；`hg+` 來源（nss／nss-git）改成 `hg clone`。
- 逐包明細（原版本、apk 版本、警告）見 `docs/apkbuild-conversion-report.json`。

## 轉換規則

| Arch PKGBUILD | APKBUILD |
|---|---|
| `pkgname=(a b c)` | `pkgname="a"`＋`subpackages="b:package_b c:package_c"`；`package_a()` 改名 `package()` |
| `pkgver=1.2.3.r4.gabcdef` | `pkgver="1.2.3_p4"`（apk 版本格式，且不含提交哈希；原值寫在上一行註解與報告） |
| `pkgrel=1`、`epoch=1` | `pkgrel="1"`；`epoch` 保留變數並註解（apk 沒有 epoch） |
| `pkgdesc`／`url`／`license` | 同名字段；缺少時補上轉換器預設值並記錄警告（見下表） |
| `arch=('x86_64')` | `arch="x86_64"`（`any`→`all`、`i686`/`pentium4`→`x86`、`armv6h`→`armhf`、`armv7h`→`armv7`、`loong64`→`loongarch64`） |
| `depends`／`makedepends`／`checkdepends`／`replaces` | 空白分隔字串；Arch 版本限制 `1.19.3-2`→`1.19.3-r2`，含哈希的版本會正規化 |
| `provides` | 同上；移除與本套件同名的項目（abuild 不允許 `provides` 含 `$pkgname`） |
| `conflicts` | 併入 `depends` 的 `!包名`（abuild 不接受 `$conflicts`） |
| `depends_x86_64` 等架構專屬欄位 | `x86_64` 的併入主欄位（本倉只有 `gstreamer-git` 的 `makedepends_x86_64=(svt-hevc)`） |
| `optdepends`／`groups`／`backup`／`validpgpkeys`／`noextract` | 註解保留（abuild／apk 沒有對應欄位） |
| `options` | 映射 `!strip`、`!debug`→`!dbg`、`!check`、`libtool`、`emptydirs`→`keepdirs`、`!tracedeps`；其餘註解說明 |
| `install=foo.install` | 讀出 `.install` 的 `pre_install`／`post_install`／`pre_upgrade`／`post_upgrade`／`pre_remove`／`post_remove`，各產一個 apk install script，並寫 `install="…"` |
| `source=('git+…')` | 移出 `source=`，在 `prepare()` 開頭加 `git clone`／`fetch`／`checkout`；`makedepends` 自動補 `git` |
| `source=('hg+…')` | 同上但用 `hg clone`／`pull`／`update`；`makedepends` 補 `mercurial` |
| `sha512sums`／`sha256sums` | 對齊轉成 abuild 的 `"<hash>  <檔名>"` 多行字串 |
| `b2sums`／`md5sums`／`sha1sums` | 無法換算，產生 `SKIP  檔名` 佔位並註明要跑 `abuild checksum` |
| `source_x86_64`、`source_<其他架構>` | x86_64 合併處理；其他架構以註解保留 |

### 函式本體（讓 abuild 的 busybox ash 能解析）

- `local x=(…)`／`x=(…)`／`x+=(…)`：轉成以空白分隔的純量字串；`"${x[@]}"`／`"${x[*]}"` 改成 `$x`。
- 含空白元素的陣列（`gstreamer-git`、`lib32-gstreamer-git` 的 `meson_options`）：轉成 eval 樣式字串，取用時加 `eval`。
- 函式內的 Arch split metadata（`depends=`、`provides+=`、`conflicts=`、`replaces=`、`optdepends=`、`options=` 等，共 345 處）：abuild 不支援在 `package_*()` 動態設定，改成註解保留，並在原位置放 `:` 避免 `if` 分支變空。
- `local a b=(…)`：拆成多行 `local`（ash 不支援 `local` 一次宣告多個又帶陣列）。
- 引用函式內 `local` 變數的陣列（`out+=("$f")`）：轉成 `out="${out} $f"`，保留執行期展開。
- `<<<` here-string：改成 `< <(printf '%s\n' …)`。
- `mapfile -t NAME < <(cmd)`：改成 `NAME=$(cmd)`。
- `${var@Q}`：改成 `'${var}'`；`${var@U}`：改成 `$(printf '%s' "$var" | tr '[:lower:]' '[:upper:])`。
- `(( expr ))`：改成 `[ $(( expr )) -ne 0 ]`。
- `local -a`／`declare -a`：去掉 `-a`。
- `rm -r dir/!(pattern)`（extglob）：改成 `for … in dir/*; do case … in pattern) ;; *) rm -rf … ;; esac; done`。
- 頂層 shell 程式碼（`mpv-git` 的 `for feature in …; case …`）：轉換時用 bash 實際求值，把最終 `depends`／`makedepends`／`_opt_extra_flags` 寫成靜態值，原程式碼以註解保留；`opencc-git` 的 `shopt -s extglob` 同樣被求值並註解。

## 轉換時的個別處理（請人工覆核）

- **缺少頂層 `pkgdesc`**（6 個：`fcitx5-git`、`lib32-llvm-git`、`llvm-git`、`shiboken6-git`、`vim-git`、`xorg-server-git`）：除 `fcitx5-git` 完全沒有 `pkgdesc`（補 `fcitx5-git（由 Arch PKGBUILD 轉換）`）外，其餘取主 `package_*()` 內的第一個 `pkgdesc=` 補上。
- **缺少 `license`**（1 個：`gtk-layer-shell-git`）：補 `custom`。
- **缺少 `url`**（1 個：`xfce4-genmon-plugin-git`）：補 `https://github.com/Capricornus007/repo`。
- **`provides` 含本套件名被移除**（3 個：`qt6-svg`、`syslog-ng-openrc`、`ttf-font`）。
- **`pkgdesc` 超過 127 bytes 被截斷**（1 個：`zcode-ce-git`）。
- **`nvidia-utils-openrc/nvidia-persistenced.initd`**：shebang 由 Arch／Artix 的 `#!/usr/bin/openrc-run` 改成 Alpine 的 `#!/sbin/openrc-run`。
- **校驗和**：36 包是 b2sums、9 包是 md5sums、3 包是 sha1sums，1 包（`librime-git`）sha512sums 數量與 source 不符且全為 SKIP；這些都輸出 `SKIP` 佔位，需在能取得來源的環境執行 `abuild checksum`。

## 驗證（本次實際執行）

在 Alpine（busybox 1.37、abuild 3.19.0_rc2、apk-tools 3）上對轉換後的 308 個 APKBUILD 逐一執行：

1. `busybox ash -n`（語法檢查）：**308 / 308 通過**。
2. 用 busybox ash 實際 `. ./APKBUILD`（設定 `srcdir`、`pkgdir`、`CARCH=x86_64`、`CHOST=x86_64-pc-linux-gnu`）：**308 / 308 成功 source**。
3. `abuild -F validate`：**308 / 308 通過（0 個 ERROR）**。
4. apk install scripts 全部以 `ash -n` 檢查過。

重現方式：

```sh
python3 scripts/pkgbuild2apkbuild.py --repo <含 PKGBUILD 的檢出> --dry-run --report /tmp/report.json
python3 scripts/pkgbuild2apkbuild.py --repo <檢出> --report /tmp/report.json
```

## 已知限制（機械轉換無法保證可直接用 abuild 建置）

1. **依賴套件名稱仍是 Arch 名稱**：例如 `gcc-libs`、`glib2-devel`、`lib32-glibc`、`systemd-libs`、`pacman-contrib`、`python-*` 等，Alpine 的套件名與拆法不同；要實際 `abuild` 建置前需逐包轉成 Alpine 對應名（或多加 `provides`）。
2. **函式內的動態套件 metadata 已註解**：abuild 不支援在 `package_*()` 改 `depends`／`provides`／`conflicts`／`replaces`／`optdepends`／`options`，這些值保留在原檔註解中，靜態的頂層值是準的。
3. **建置函式仍保留 Arch 專屬慣例**：`$startdir`、`/usr/lib/qt6/bin/qmake`、`pacman`／`libalpm` hook、`makepkg` 變數、32 位元 `lib32` 路徑等沒有逐一改寫成 Alpine 風格。
4. **`pkgver()` 沒有被移除**：abuild 不會自動呼叫它；APKBUILD 的 `pkgver` 是轉換時從 PKGBUILD 靜態值正規化而來。之後更新版本要手動改 `pkgver`／`pkgrel`。
5. **`epoch` 無對應**：只保留變數與註解，版本比較時不生效。
6. **校驗和佔位**：非 sha256／sha512 的套件需要 `abuild checksum` 才有真正的摘要。
7. **沒有逐包實際 `abuild -r` 建置**：本次做到語法、source、`abuild validate` 全部通過；308 個套件的依賴與建置流程仍需在 Alpine 環境逐包驗證。
8. 轉換器為了求值 PKGBUILD 頂層 shell 程式碼會呼叫 `bash`；若環境沒有 `bash`，該類套件會保留註解並在報告中標「頂層指令未求值」。
