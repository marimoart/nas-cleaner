"""Проверка обновлений через выпуски (Releases) на GitHub."""
from __future__ import annotations

import json
import os
import re
import subprocess
import tempfile
import urllib.request

from version import UPDATE_REPO, VERSION


def _v(s: str) -> tuple:
    return tuple(int(x) for x in re.findall(r"\d+", s)[:3])


def check() -> dict | None:
    """Возвращает {'version', 'url', 'notes'} если есть новая версия, иначе None."""
    if not UPDATE_REPO:
        return None
    req = urllib.request.Request(
        f"https://api.github.com/repos/{UPDATE_REPO}/releases/latest",
        headers={"Accept": "application/vnd.github+json", "User-Agent": "NAS-Cleaner"})
    with urllib.request.urlopen(req, timeout=15) as r:
        data = json.load(r)
    tag = data.get("tag_name", "")
    if not tag or _v(tag) <= _v(VERSION):
        return None
    for a in data.get("assets", []):
        if a.get("name", "").lower().endswith(".exe"):
            return {"version": tag.lstrip("v"), "url": a["browser_download_url"],
                    "notes": data.get("body") or ""}
    return None


def download_and_run(url: str, progress=None) -> None:
    path = os.path.join(tempfile.gettempdir(), "NAS-Cleaner-Setup.exe")
    req = urllib.request.Request(url, headers={"User-Agent": "NAS-Cleaner"})
    with urllib.request.urlopen(req, timeout=60) as r, open(path, "wb") as f:
        total = int(r.headers.get("Content-Length") or 0)
        done = 0
        while chunk := r.read(1024 * 1024):
            f.write(chunk)
            done += len(chunk)
            if progress:
                progress(done, total)
    # Установщик сам закроет старую версию и запустит новую после установки.
    subprocess.Popen([path, "/S", "/UPDATE"], close_fds=True)
