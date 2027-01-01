#!/usr/bin/env python3
"""Prune superseded current-musl-repo release assets before upload.

GitHub caps a release at 1000 assets. The DB names exactly one file per package;
every other file with the same pkgbase prefix is a superseded version left behind
by an earlier upload and can be deleted without changing what pacman can install.

Usage (deploy-repo, after repo-add, before the softprops upload):
  GH_TOKEN=... GH_REPO=Capricornus007/repo REPO_RELEASE_TAG=current-musl-repo \
    python3 ci/prune-release-assets.py deploy/junlin03-musl.db.tar.gz deploy
"""
from __future__ import annotations

import json
import os
import re
import subprocess
import sys
import tarfile
import urllib.parse
import urllib.request

API = "https://api.github.com"


def gh_api(path: str, method: str = "GET") -> bytes:
    req = urllib.request.Request(f"{API}{path}", method=method)
    req.add_header("Authorization", f"Bearer {os.environ['GH_TOKEN']}")
    req.add_header("Accept", "application/vnd.github+json")
    req.add_header("User-Agent", "prune-release-assets")
    with urllib.request.urlopen(req, timeout=60) as resp:
        return resp.read()


def db_filenames(db_path: str) -> set[str]:
    names: set[str] = set()
    with tarfile.open(db_path, "r:gz") as tf:
        for member in tf:
            if not member.name.endswith("/desc"):
                continue
            lines = tf.extractfile(member).read().decode("utf-8", "replace").splitlines()
            for i, line in enumerate(lines):
                if line == "%FILENAME%" and i + 1 < len(lines):
                    names.add(lines[i + 1].replace(":", "."))
                    break
    return names


def pkgbase(filename: str) -> str:
    """Strip the version and architecture from a .pkg.tar.zst filename."""
    stem = filename[: -len(".pkg.tar.zst")] if filename.endswith(".pkg.tar.zst") else filename
    # arch suffix
    stem = re.sub(r"-(?:x86_64|any|aarch64|armv7h)$", "", stem)
    # version+pkgrel: last two dash-separated fields (epoch already colon->dot)
    parts = stem.rsplit("-", 2)
    return parts[0] if len(parts) == 3 else stem


def main() -> None:
    db_path, deploy_dir = sys.argv[1], sys.argv[2]
    repo = os.environ["GH_REPO"]
    tag = os.environ["REPO_RELEASE_TAG"]
    keep = db_filenames(db_path) | {
        "junlin03-musl.db", "junlin03-musl.db.tar.gz",
        "junlin03-musl.files", "junlin03-musl.files.tar.gz",
    }
    # Files the upcoming upload step will add must survive the prune.
    keep |= {
        f for f in os.listdir(deploy_dir)
        if f.endswith(".pkg.tar.zst") or f.startswith("junlin03-musl.")
    }
    keep_bases = {pkgbase(f) for f in keep if f.endswith(".pkg.tar.zst")}

    rel = json.loads(gh_api(f"/repos/{repo}/releases/tags/{urllib.parse.quote(tag)}"))
    rid = rel["id"]
    assets: list[tuple[str, int]] = []
    page = 1
    while True:
        batch = json.loads(gh_api(f"/repos/{repo}/releases/{rid}/assets?per_page=100&page={page}"))
        if not batch:
            break
        assets += [(a["name"], a["id"]) for a in batch]
        page += 1

    removed = 0
    for name, aid in assets:
        if name in keep:
            continue
        # Any .pkg.tar.zst the DB does not name is uninstallable: either a
        # superseded version or an orphan from a removed package. Safe to delete.
        if name.endswith(".pkg.tar.zst"):
            gh_api(f"/repos/{repo}/releases/assets/{aid}", "DELETE")
            removed += 1
    print(f"prune: assets={len(assets)} kept={len(keep)} removed={removed} remain={len(assets)-removed}")


if __name__ == "__main__":
    main()
