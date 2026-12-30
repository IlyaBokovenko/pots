"""Проверка и загрузка обновлений из GitHub Releases (без Qt)."""
from __future__ import annotations

import hashlib
import json
import os
import re
import subprocess
import tempfile
import urllib.request
from dataclasses import dataclass
from pathlib import Path

VERSION = "1.0.0"  # единственное место, где задаётся версия программы
REPO = "IlyaBokovenko/pots"
API = f"https://api.github.com/repos/{REPO}/releases/latest"
PAGE = f"https://github.com/{REPO}/releases/latest"
DOWNLOADS = f"https://github.com/{REPO}/releases/download/"


class UpdateError(Exception):
    pass


@dataclass
class Release:
    version: str
    notes: str
    url: str
    size: int
    sha256: str


def parse_version(text: str) -> tuple[int, ...]:
    m = re.fullmatch(r"v?(\d+)\.(\d+)\.(\d+)", text.strip())
    if not m:
        raise UpdateError(f"Непонятный номер версии: {text}")
    return tuple(map(int, m.groups()))


def _open(url, timeout):
    return urllib.request.urlopen(
        urllib.request.Request(url, headers={"User-Agent": "Pots-Updater"}), timeout=timeout)


def parse_release(data: dict) -> Release | None:
    """Описание релиза, если он новее текущей версии."""
    version = ".".join(map(str, parse_version(data["tag_name"])))
    if parse_version(version) <= parse_version(VERSION):
        return None
    name = f"Pots-Setup-{version}.exe"
    for a in data["assets"]:
        if a["name"] == name:
            digest = a.get("digest") or ""
            if not a["browser_download_url"].startswith(DOWNLOADS) \
                    or not digest.startswith("sha256:"):
                break
            return Release(version, data.get("body") or "", a["browser_download_url"],
                           a["size"], digest[7:].lower())
    raise UpdateError(f"В релизе {version} нет пригодного установщика.")


def check() -> Release | None:
    with _open(API, 10) as r:
        return parse_release(json.load(r))


def download(rel: Release, progress=lambda done, total: None,
             cancelled=lambda: False) -> Path | None:
    """Скачать установщик и сверить контрольную сумму. None - отменено."""
    path = Path(tempfile.mkdtemp(prefix="pots-update-")) / f"Pots-Setup-{rel.version}.exe"
    digest, done, ok = hashlib.sha256(), 0, False
    try:
        with _open(rel.url, 30) as r, open(path, "wb") as f:
            while chunk := r.read(1 << 18):
                if cancelled():
                    return None
                f.write(chunk)
                digest.update(chunk)
                done += len(chunk)
                progress(done, rel.size)
        if digest.hexdigest() != rel.sha256:
            raise UpdateError("Файл обновления повреждён: контрольная сумма не совпала.")
        ok = True
        return path
    finally:
        if not ok:
            path.unlink(missing_ok=True)
            path.parent.rmdir()


def run_installer(path: Path):
    """Запустить установку; по завершении установщик снова откроет программу."""
    # Служебные переменные PyInstaller не должны достаться новой версии.
    env = {k: v for k, v in os.environ.items() if not k.startswith(("_PYI", "_MEI"))}
    env["PYINSTALLER_RESET_ENVIRONMENT"] = "1"
    subprocess.Popen([str(path), "/SILENT", "/NORESTART", "/RELAUNCH=1"],
                     env=env, cwd=path.parent, close_fds=True)
