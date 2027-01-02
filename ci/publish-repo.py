#!/usr/bin/env python3
"""Publish repo-add's output without pruning packages used by the live database."""
import hashlib
import json
import os
from pathlib import Path
import shutil
import subprocess
import tarfile
import tempfile
import time

DB = "junlin03-aur.db"
FILES = "junlin03-aur.files"
INDEXES = (FILES + ".tar.gz", FILES, DB + ".tar.gz", DB)
LIMIT = 1000


def digest(path):
    with path.open("rb") as src:
        return "sha256:" + hashlib.file_digest(src, "sha256").hexdigest()


def entries(path):
    result = {}
    with tarfile.open(path, "r:gz") as db:
        for member in db:
            if not member.name.endswith("/desc"):
                continue
            lines = db.extractfile(member).read().decode().splitlines()
            name, filename, size, sha = (lines[lines.index("%" + k + "%") + 1]
                                         for k in ("NAME", "FILENAME", "CSIZE", "SHA256SUM"))
            if name in result or Path(filename).name != filename or not filename.endswith(".pkg.tar.zst"):
                raise ValueError(f"Invalid database entry: {name}")
            result[name] = (filename, int(size), "sha256:" + sha, member.name.rsplit("/", 1)[0])
    if not result:
        raise ValueError("Empty database")
    return result


def snapshot(final, previous, output, deferred):
    # Carry over the old file lists only for the packages deferred to a later batch.
    for index in (DB, FILES):
        with tarfile.open(output / index, "w:gz") as dest:
            for root, old in ((final, False), (previous, True)):
                path = root / (index + ".tar.gz")
                selected = {v[3] for k, v in entries(root / (DB + ".tar.gz")).items()
                            if (k in deferred) == old}
                if not selected:
                    continue
                with tarfile.open(path, "r:gz") as src:
                    for m in src:
                        if m.name.split("/", 1)[0] in selected:
                            dest.addfile(m, src.extractfile(m) if m.isfile() else None)
        shutil.copyfile(output / index, output / (index + ".tar.gz"))


def restore_lists(release, final, packages=None):
    """Recreate missing file lists from verified archives and drop obsolete versions."""
    from concurrent.futures import ThreadPoolExecutor
    packages = final if packages is None else packages
    db = final / (DB + ".tar.gz")
    files = final / (FILES + ".tar.gz")
    expected = entries(db)
    valid = {v[3]: v for v in expected.values()}
    lists = {}
    with tarfile.open(files, "r:gz") as src:
        descs = {}
        for member in src:
            if member.name.endswith("/desc"):
                directory = member.name[:-5]
                if directory in valid:
                    data = src.extractfile(member).read().decode().splitlines()
                    descs[directory] = data[data.index("%SHA256SUM%") + 1]
        for member in src.getmembers():
            if member.name.endswith("/files"):
                directory = member.name[:-6]
                if directory in valid and descs.get(directory) == valid[directory][2][7:]:
                    lists[directory] = src.extractfile(member).read()

    def fetch(directory):
        name, size, sha, _ = valid[directory]
        with tempfile.TemporaryDirectory() as temp:
            pkg = packages / name
            if not pkg.exists():
                if not release.matches(name, size, sha):
                    raise ValueError(f"Missing verified archive: {name}")
                pkg = Path(temp) / name
                aid = release.assets[name]["id"]
                def download():
                    with pkg.open("wb") as out:
                        subprocess.run(["gh", "api", "-H", "Accept: application/octet-stream",
                                        f"{release.path}/assets/{aid}"], check=True, stdout=out, timeout=420)
                retry(download)
            if pkg.stat().st_size != size or digest(pkg) != sha:
                raise ValueError(f"File list source checksum mismatch: {name}")
            paths = subprocess.check_output(["bsdtar", "-tf", pkg]).splitlines()
            return b"%FILES%\n" + b"".join(f + b"\n" for f in sorted(paths) if not f.startswith(b"."))

    missing = sorted(valid.keys() - lists.keys())
    print(f"Rebuilding {len(missing)} missing or stale file lists", flush=True)
    with ThreadPoolExecutor(max_workers=4) as pool:
        for directory, data in zip(missing, pool.map(fetch, missing)):
            lists[directory] = data
    with tarfile.open(files, "w:gz") as dest, tarfile.open(db, "r:gz") as src:
        import io
        for member in src:
            dest.addfile(member, src.extractfile(member) if member.isfile() else None)
            if member.name.endswith("/desc"):
                directory = member.name[:-5]
                data = lists[directory]
                item = tarfile.TarInfo(directory + "/files")
                item.size, item.mtime = len(data), member.mtime
                dest.addfile(item, io.BytesIO(data))
    for index in (DB, FILES):
        path = final / index
        path.unlink(missing_ok=True)  # repo-add creates a symlink, gh needs a regular file
        shutil.copyfile(final / (index + ".tar.gz"), path)


def retry(fn):
    for attempt in range(5):
        try:
            return fn()
        except (OSError, subprocess.CalledProcessError, subprocess.TimeoutExpired, json.JSONDecodeError):
            if attempt == 4:
                raise
            time.sleep(2 ** attempt)


class Release:
    def __init__(self):
        self.repo = os.environ["GH_REPO"]
        self.tag = os.environ["REPO_RELEASE_TAG"]
        self.path = f"repos/{self.repo}/releases"
        self.rid = self.api(f"tags/{self.tag}")["id"]
        self.refresh()

    def api(self, path):
        return retry(lambda: json.loads(subprocess.check_output(
            ["gh", "api", f"{self.path}/{path}"], timeout=120)))

    def refresh(self):
        assets = {}
        for page in range(1, 12):
            rows = self.api(f"{self.rid}/assets?per_page=100&page={page}")
            for row in rows:
                if row["name"] in assets:
                    raise ValueError("Release inventory changed during pagination")
                assets[row["name"]] = row
            if len(rows) < 100:
                self.assets = assets
                return
        raise ValueError("Incomplete inventory")

    def matches(self, name, size, sha):
        item = self.assets.get(name, {})
        return item.get("size") == size and item.get("digest") == sha and item.get("state") == "uploaded"

    def download(self, name, dest):
        def fetch():
            subprocess.run(["gh", "release", "download", self.tag, "--repo", self.repo,
                            "--pattern", name, "--dir", str(dest), "--clobber"],
                           check=True, timeout=600, stdout=subprocess.DEVNULL)
        retry(fetch)

    def remove(self, name):
        # A verified replacement must already be available, or the upload was empty.
        aid = self.assets[name]["id"]
        def delete():
            try:
                subprocess.run(["gh", "api", "-X", "DELETE", f"{self.path}/assets/{aid}"],
                               check=True, timeout=90, stdout=subprocess.DEVNULL)
            except (subprocess.CalledProcessError, subprocess.TimeoutExpired):
                self.refresh()
                if any(a["id"] == aid for a in self.assets.values()):
                    raise
        retry(delete)
        self.assets.pop(name, None)

    def upload(self, path):
        name = path.name
        size, sha = path.stat().st_size, digest(path)
        if self.matches(name, size, sha):
            return
        print("Publishing", name, flush=True)
        # Finish transferring bytes before touching an existing asset. If the
        # response is lost, reconcile by digest instead of deleting blindly.
        pending = "pending-" + sha[7:23] + "-" + name
        staged = pending if name in self.assets or pending in self.assets else name
        def send():
            try:
                with tempfile.TemporaryDirectory() as temp:
                    upload_path = Path(temp) / staged
                    upload_path.symlink_to(path.resolve())
                    subprocess.run(
                        ["gh", "release", "upload", self.tag, str(upload_path), "--repo", self.repo],
                        check=True, timeout=600, stdout=subprocess.DEVNULL,
                    )
            except (OSError, subprocess.CalledProcessError, subprocess.TimeoutExpired):
                self.refresh()
                if not self.matches(staged, size, sha):
                    if self.assets.get(staged, {}).get("state") == "starter":
                        self.remove(staged)
                    raise
            else:
                row = next((asset for asset in self.api(str(self.rid))["assets"]
                            if asset["name"] == staged), None)
                if row is None:
                    self.refresh()
                else:
                    self.assets[staged] = row
                if not self.matches(staged, size, sha):
                    raise OSError(f"Uploaded asset is not yet verified: {staged}")

        if not self.matches(staged, size, sha):
            retry(send)
        if not self.matches(staged, size, sha):
            raise ValueError(f"Unverified uploaded asset: {staged}")
        if staged == name:
            return
        aid = self.assets[staged]["id"]
        if name in self.assets:
            self.remove(name)
        def activate():
            try:
                row = json.loads(subprocess.check_output(
                    ["gh", "api", "-X", "PATCH", f"{self.path}/assets/{aid}", "-f", "name=" + name],
                    timeout=90))
                self.assets[name] = row
                self.assets.pop(staged, None)
            except (subprocess.CalledProcessError, subprocess.TimeoutExpired, json.JSONDecodeError):
                self.refresh()
                if not self.matches(name, size, sha):
                    raise
        retry(activate)
        if not self.matches(name, size, sha):
            raise ValueError(f"Failed to activate {name}")


def discard_published(release, deploy):
    """Drop scheduled builds whose exact filename is still served by the live index."""
    active = {entry[0]: entry for entry in entries(deploy / (DB + ".tar.gz")).values()}
    for artifact in sorted(deploy.glob("*.pkg.tar.zst")):
        previous = active.get(artifact.name)
        if previous is not None and release.matches(*previous[:3]):
            print(f"Keeping the published archive {artifact.name}", flush=True)
            artifact.unlink()


def stage_recovery(release, recovered, deploy):
    active = {entry[0]: entry for entry in entries(deploy / (DB + ".tar.gz")).values()}
    for artifact in sorted(recovered.glob("*.pkg.tar.zst")):
        target = deploy / artifact.name
        previous = active.get(artifact.name)
        if target.exists():
            continue  # A package built by this run takes precedence.
        if previous is not None and release.matches(*previous[:3]):
            continue  # A historical rebuild cannot replace a healthy same-version file.
        artifact.rename(target)


def publish(release, final, previous):
    old = entries(previous / (DB + ".tar.gz"))
    new = entries(final / (DB + ".tar.gz"))
    if entries(final / (FILES + ".tar.gz")) != new:
        raise ValueError("repo-add produced different db and files metadata")
    # Validate the complete candidate set before making ANY remote change.
    # 2027-01-01：recovery 進來的包若 digest 對不上，改為「隔離」而不是中止整輪部署。
    # 一顆舊包卡死全部部署（run 53100093689/53074851097 的 calibre-git），令後續分片
    # 的 pass1 依賴 404 全波潮。政策：
    #   * 本輪剛構建的包（repo-add 剛算的 sha）不可能失敗；失敗照樣中止。
    #   * 線上已有同包且健康 → repo-remove 本輪條目、從 release 拉回線上檔案 repo-add
    #     補回（保留線上版本，丟棄本輪不可驗證的拷貝）。
    #   * 線上沒有（純 recovery 加項）→ db/files 整條移除、檔案刪除。
    #   * 線上版本也對不上 → 照舊中止（線上資產疑似被換包，需人工處理）。
    # repo-add/repo-remove 動 .db 時會同步維護同目錄的 .files（與 workflow 手法一致）。
    quarantined = []
    for package, (filename, size, sha, _) in list(new.items()):
        if release.matches(filename, size, sha):
            continue
        prior = old.get(package)
        if prior is not None and prior[0] == filename and release.matches(*prior[:3]):
            raise ValueError(f"A different archive is already published as {filename}. Increase pkgrel.")
        source = final / filename
        if source.is_file() and source.stat().st_size == size and digest(source) == sha:
            continue
        if prior is not None and release.matches(*prior[:3]):
            if source.is_file():
                source.unlink()
            release.download(prior[0], final)
            if not (final / prior[0]).is_file():
                raise ValueError(f"Quarantine fallback download failed: {prior[0]}")
            for dbfile in (final / (DB + ".tar.gz"), final / (FILES + ".tar.gz")):
                r = subprocess.run(["repo-remove", str(dbfile), package],
                                   capture_output=True, text=True)
                if r.returncode:
                    print(f"::warning::repo-remove {dbfile.name} {package} 退出 {r.returncode}: {r.stderr.strip()[:200]}", flush=True)
            subprocess.run(["repo-add", str(final / (DB + ".tar.gz")), str(final / prior[0])],
                           check=True, capture_output=True)
            quarantined.append(f"{package} ({filename}): 本輪拷貝不可驗證，回補線上健康版本 {prior[0]}")
            continue
        if prior is not None:
            if prior[0] not in release.assets:
                # 線上 DB 仍列著這個檔名、release 卻沒有資產（先前隔離或刪資產留下的懸空條目），
                # 一顆孤兒就會讓之後每次部署都中止；把該套件從 db/files 一併移除。
                new.pop(package, None)
                if source.is_file():
                    source.unlink()
                for dbfile in (final / (DB + ".tar.gz"), final / (FILES + ".tar.gz")):
                    r = subprocess.run(["repo-remove", str(dbfile), package],
                                       capture_output=True, text=True)
                    if r.returncode:
                        print(f"::warning::repo-remove {dbfile.name} {package} 退出 {r.returncode}: {r.stderr.strip()[:200]}", flush=True)
                quarantined.append(f"{package} ({filename}): 線上 DB 有條目但 release 無資產，整條隔離移除")
                continue
            raise ValueError(f"No verified package for {filename}. Recover the original build first.")
        new.pop(package, None)
        if source.is_file():
            source.unlink()
        for dbfile in (final / (DB + ".tar.gz"), final / (FILES + ".tar.gz")):
            r = subprocess.run(["repo-remove", str(dbfile), package],
                               capture_output=True, text=True)
            if r.returncode:
                print(f"::warning::repo-remove {dbfile.name} {package} 退出 {r.returncode}: {r.stderr.strip()[:200]}", flush=True)
        quarantined.append(f"{package} ({filename}): 線上不存在，整條隔離移除")
    if quarantined:
        new = entries(final / (DB + ".tar.gz"))
        for line in quarantined:
            print(f"::warning::quarantined unverifiable package: {line}", flush=True)
    # 清掉 Release 上已不在最終 DB 的孤兒 .pkg.tar.zst（退役包／早期遺留）。
    # 退役包已從 previous 與 final 兩份 DB 同時消失，下面按 old 比對的 remove
    # 永遠摸不到它們，實體資產會永久佔住 GitHub Release 的 1000 硬上限
    # （2026-12-31 實測 16 個退役包令 992 包只剩 3 個可用槽）。以完整 new DB
    # 為白名單，在計算 available 之前先清，槽位才能真實回升。
    live_names = {v[0] for v in new.values()}
    release.refresh()
    for name in sorted(release.assets):
        if name.endswith(".pkg.tar.zst") and name not in live_names and not name.startswith("pending-"):
            print(f"Removing orphaned release asset: {name}", flush=True)
            release.remove(name)
    while True:
        current = set(release.assets)
        needed = {v[0] for v in new.values()} - current
        available = LIMIT - 1 - len(current | set(INDEXES))  # one slot for staged replacements
        # At capacity, change only as many filenames as fit. Keep every other
        # working old version in this batch's two indexes until the next pass.
        movable = sorted(k for k in new.keys() & old.keys()
                         if new[k][0] in needed and release.matches(*old[k][:3]))
        postpone = max(0, len(needed) - available)
        if postpone > len(movable) or (postpone and postpone == len(needed)):
            raise ValueError("Not enough release slots to switch safely; no current files pruned")
        deferred = set(movable[:postpone])
        with tempfile.TemporaryDirectory() as tmp:
            target = final
            if deferred:
                target = Path(tmp)
                snapshot(final, previous, target, deferred)
                restore_lists(release, target, final)
            batch = entries(target / (DB + ".tar.gz"))
            if entries(target / (FILES + ".tar.gz")) != batch:
                raise ValueError("Index pair disagrees")
            for filename, size, sha, _ in batch.values():
                if not release.matches(filename, size, sha):
                    release.upload(final / filename)
            release.refresh()
            for filename, size, sha, _ in batch.values():
                if not release.matches(filename, size, sha):
                    raise ValueError(f"Package verification failed: {filename}")
            for index in INDEXES:
                release.upload(target / index)
            release.refresh()
            for index in INDEXES:
                f = target / index
                if not release.matches(index, f.stat().st_size, digest(f)):
                    raise ValueError(f"Index verification failed: {index}")
            print(f"Verified {len(batch)} packages and all four indexes; deferred {len(deferred)}", flush=True)
            active = {v[0] for v in batch.values()}
            for name, (filename, size, sha, _) in old.items():
                if filename not in active and release.matches(filename, size, sha):
                    if name in batch and "-rc-" in batch[name][0] and "-rc-" not in filename:
                        continue
                    release.remove(filename)
            if not deferred:
                return
            old = batch
            release.refresh()


if __name__ == "__main__":
    release = Release()
    import sys

    if sys.argv[1:] == ["--stage-recovery"]:
        stage_recovery(release, Path("recovered-artifacts"), Path("deploy"))
    elif sys.argv[1:] == ["--discard-published"]:
        discard_published(release, Path("deploy"))
    elif len(sys.argv) == 1:
        restore_lists(release, Path("deploy"))
        publish(release, Path("deploy"), Path("previous"))
    else:
        raise SystemExit("Usage: publish-repo.py [--stage-recovery | --discard-published]")
