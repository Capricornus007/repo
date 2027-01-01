# apk-musl 分支（實驗場）

2027-01-01 從 `apk` 分支分出：**musl 用戶態的包構建分支**，與 glibc 主線（`apk`/`pacman`）完全分離。

## 為什麼分開
- xiaoxin 主線：glibc 2.44.9000（PGO＋CVE-2026-136270 修復）＋992 包 repo，不動。
- 本分支：備用筆電（Lenovo ideapad 300S-14ISK，i5-6200U skylake、3.7G RAM）的 **musl mlfs 實驗**。
  CLFS-embedded（busybox+musl）風格重做，源碼全 git 直克隆，不吃 LFS 書 tarball。

## 與 glibc 分支的差異（已全部改好）
| 項目 | apk 分支（glibc） | 本分支（musl） |
|---|---|---|
| Release | current-repo | **current-musl-repo** |
| repo db | junlin03-aur.db | **junlin03-musl.db** |
| workflow 名 | Build Git Packages | **Build Musl Git Packages** |
| 觸發器 | push＋schedule | **僅 workflow_dispatch**（一切手動派） |

## 計畫中的首批包（源 git 直克隆）
- musl-git（musl master；GCC17＋PGO＋`-march=skylake` 調優）
- busybox-git（全靜態；init 也用 busybox）
- apk-tools 靜態（包管理）
- dropbear（sshd）
- 工具鏈：xiaoxin 建 x86_64-linux-musl 交叉（GCC17），筆電上原生自舉。

## 網路
筆電本機 sing-box（127.0.0.1:7890，節點同 xiaoxin dae）——git 克隆走它，實測 5.8MB/s。
