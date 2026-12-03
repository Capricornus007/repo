#!/bin/sh
# Arch 基座的中國鏡像 + 國際備援鏡清單。
#
# 為什麼放在 ci/ 而不是 workflow 裡：這個倉庫的 reusable workflow
# （build-packages.yml）超過 37 萬位元組，run: 區塊裡多放幾行複雜引號/大括號
# 就踩過 GitHub 的解析上限，症狀是「零 job 起跑、三條 workflow 連坐全紅」
# （本檔自身註解記載的 run #924，以及 2026-11-30 的實錘）。同一套對策在
# ci/patch-abseil-crc.sh、ci/clang-znver3.sh 已先用過。
#
# 2026-11-30 #791 實錘：mirrors.ustc.edu.cn 開始對 GitHub runner 回 403
# （"The requested URL returned error: 403"），且 .sig 檔被回成 16KB 的 HTML
# 錯誤頁 → pacman 報 "Exceeded the maximum allowed file size (16384)"。
# 單一鏡故障就讓 `pacman -Syu` 連續 4 次失敗，整顆 nvidia-beta-dkms 紅掉。
#
# 對策：備援鏡从 2 面擴到 7 面，並把國際鏡放在尾端——中國鏡全數不可用時
# 至少還能從 geo.mirror.pkgbuild.com / mirrors.kernel.org 拉到貨，
# 不會整鍋端。ustc 降到第 4 順位而不是整支拔掉：規則 42 要求境外站優先
# 用鏡像，它恢復正常後仍是有效的一份。
#
# Artix 基座不動：它用自己的 mirrorlist（unbound world.db 404 實錘）。

set -eu

_kind="${1:-}"
if [ "$_kind" = "artix" ] || grep -q '^ID=artix' /etc/os-release 2>/dev/null || [ -f /etc/artix-release ]; then
	# 原本這支只印一行就離開，容器自帶的 mirrorlist 原封不動。
	# run 47134023081 實測：那個 mirrorlist 裡有死鏡像 → lib32-gstreamer-git
	# 的「Artix 倉同步」連續 5 次 curl 404、整輪紅（發生在裝 lib32 依賴之前，
	# 所以不是 multilib/lib32 的問題，是鏡像源本身）。
	# 這些鏡像已逐顆實探過 /lib32/os/x86_64/lib32.db（HTTP 200，
	# artix 的倉庫路徑是 <mirror>/$repo/os/$arch，與 Arch 的 $repo/os/$arch 同型）。
	# 順序照 status.artixlinux.org 2026-12-03 的健康度（100% + 低延遲優先）。
	printf '%s\n' \
		'Server = https://mirror.keiminem.com/artix/$repo/os/$arch' \
		'Server = https://mirror3.artixlinux.org/repos/$repo/os/$arch' \
		'Server = https://tools.sphnet.in/mirror/artix/$repo/os/$arch' \
		'Server = https://mirrors.lug.mtu.edu/artixlinux/$repo/os/$arch' \
		'Server = https://artix-linux.mirrors.prairievoice.ca/$repo/os/$arch' \
		'Server = https://mirror.sanin.dev/artix-linux/$repo/os/$arch' \
		> /tmp/artix-mirrors.txt
	echo "arch-mirrors: kind=artix，寫入 6 顆已實測健康的鏡像（含 [lib32]）"
	cat /tmp/artix-mirrors.txt
	exit 0
fi

out=/tmp/cn-mirrors.txt
: > "$out"
for url in \
	'https://mirrors.tuna.tsinghua.edu.cn/archlinux/$repo/os/$arch' \
	'https://mirrors.bfsu.edu.cn/archlinux/$repo/os/$arch' \
	'https://mirrors.aliyun.com/archlinux/$repo/os/$arch' \
	'https://mirrors.ustc.edu.cn/archlinux/$repo/os/$arch' \
	'https://mirror.nju.edu.cn/archlinux/$repo/os/$arch' \
	'https://geo.mirror.pkgbuild.com/$repo/os/$arch' \
	'https://mirrors.kernel.org/archlinux/$repo/os/$arch'
do
	printf '%s\n' "Server = $url" >> "$out"
done

cat "$out" /etc/pacman.d/mirrorlist > /tmp/mirrorlist.new
mv /tmp/mirrorlist.new /etc/pacman.d/mirrorlist
echo "arch-mirrors: $(wc -l < "$out") 個中國/國際鏡像已前置（ustc 403 時其餘 6 面接棒）"