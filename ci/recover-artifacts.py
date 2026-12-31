#!/usr/bin/env python3
"""Restore verified pkg-* archives from this repository's completed shard builds."""
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import tempfile
import zipfile


def api(path):
    return json.loads(subprocess.check_output(["gh", "api", f"repos/{os.environ['GH_REPO']}/actions/{path}"]))


def restore(run, ids, dest):
    meta = api(f"runs/{run}")
    if not (meta["status"] == "completed" and meta["event"] in {"schedule", "workflow_dispatch", "push"}
            and meta["head_repository"]["full_name"] == os.environ["GH_REPO"]
            and meta["head_branch"] in {"apk", "pacman"}
            and re.fullmatch(r"\.github/workflows/build-git-packages(-[2-4])?\.yml", meta["path"])):
        raise ValueError(f"Untrusted build run {run}")
    artifacts = {}
    page = 1
    while True:
        data = api(f"runs/{run}/artifacts?per_page=100&page={page}")
        for item in data["artifacts"]:
            if not item["expired"] and item["name"].startswith("pkg-"):
                artifacts[item["id"]] = item
        if page * 100 >= data["total_count"]:
            break
        page += 1
    for aid in ids:
        item = artifacts[aid]
        print(f"Checking {run}/{aid} {item['name']}", flush=True)
        with tempfile.TemporaryDirectory() as temp:
            archive = Path(temp) / "build.zip"
            for attempt in range(3):
                with archive.open("wb") as out:
                    result = subprocess.run(["gh", "api", f"repos/{os.environ['GH_REPO']}/actions/artifacts/{aid}/zip"], stdout=out)
                with archive.open("rb") as src:
                    digest = "sha256:" + hashlib.file_digest(src, "sha256").hexdigest()
                if result.returncode == 0 and digest == item["digest"]:
                    break
            else:
                raise ValueError(f"Unverified artifact {aid}")
            with zipfile.ZipFile(archive) as z:
                if not z.namelist():
                    raise ValueError(f"Empty artifact {aid}")
                for name in z.namelist():
                    if Path(name).name != name or not name.endswith(".pkg.tar.zst") or name.startswith(("-", ".")):
                        raise ValueError("Unexpected archive member")
                    target = dest / name
                    if target.exists():  # Prefer the first selected artifact for a filename.
                        continue
                    with z.open(name) as src, target.open("xb") as out:
                        shutil.copyfileobj(src, out)
                    subprocess.run(["bsdtar", "-tf", target], stdout=subprocess.DEVNULL, check=True)


if __name__ == "__main__":
    dest = Path("recovered-artifacts")
    dest.mkdir(exist_ok=True)
    for run, ids in json.loads(os.environ["RECOVER_ARTIFACTS"]).items():
        if not run.isdecimal() or not isinstance(ids, list) or not all(type(n) is int for n in ids):
            raise ValueError("Expected a map from run ID to artifact IDs")
        restore(run, ids, dest)
