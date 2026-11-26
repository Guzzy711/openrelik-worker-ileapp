# Copyright 2026 Guzzy
#
# Licensed under the Apache License, Version 2.0 (the "License");
# you may not use this file except in compliance with the License.
# You may obtain a copy of the License at
#
#    https://www.apache.org/licenses/LICENSE-2.0
#
# Unless required by applicable law or agreed to in writing, software
# distributed under the License is distributed on an "AS IS" BASIS,
# WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.
# See the License for the specific language governing permissions and
# limitations under the License.
"""iLEAPP inputs, modules and command line."""

import json
import os
import plistlib
import tarfile
import zipfile
from dataclasses import dataclass
from pathlib import Path, PurePosixPath
from typing import Iterable, Iterator

CATALOG = json.loads((Path(__file__).parent / "modules.json").read_text(encoding="utf-8"))
ILEAPP_VERSION = CATALOG["ileapp_version"]
MODULES = CATALOG["modules"]
PROFILES = CATALOG["profiles"]

ILEAPP_DIR = os.environ.get("ILEAPP_DIR", "/ileapp")
ILEAPP_PYTHON = os.environ.get("ILEAPP_PYTHON", "/ileapp/.venv/bin/python")
REPORT_FOLDER = "ileapp_report"
IMAGE_PASSWORD_ENV = "ILEAPP_IMAGE_PASSWORD"

INPUT_AUTO = "auto"
INPUT_FFS = "Full file system"
INPUT_ITUNES = "iTunes backup"
INPUT_TYPES = [INPUT_AUTO, INPUT_FFS, INPUT_ITUNES]

PROFILE_ALL = "all modules"

ARCHIVES = {".tar": "tar", ".tar.gz": "gz", ".tgz": "gz", ".zip": "zip"}
IMAGES = (
    ".e01", ".ex01", ".s01", ".dd", ".img", ".raw", ".bin", ".001", ".dmg",
    ".sparseimage", ".vmdk", ".vhd", ".vhdx", ".qcow2", ".aff", ".aff4",
)
# OpenRelik matches these with fnmatch, case-sensitive: both cases are listed.
COMPATIBLE_FILENAMES = [
    f"*{case(ext)}" for ext in [*ARCHIVES, *IMAGES] for case in (str.lower, str.upper)
]

# How far into a tar to look for Manifest.db: a backup puts it near the hashed
# folders, a full file system extraction never has one at the top.
SCAN_LIMIT = 20000


def archive_type(name: str) -> str | None:
    """iLEAPP's -t value for a file name: tar, gz, zip or raw."""
    lower = name.lower()
    for ext, kind in ARCHIVES.items():
        if lower.endswith(ext):
            return kind
    if lower.endswith(IMAGES):
        return "raw"
    return None


def backup_root(names: Iterable[str]) -> str | None:
    """The folder of an iTunes backup in an archive listing: where Manifest.db is.

    Manifest.db at the root gives "", one folder deep gives that folder.
    """
    for name in names:
        parts = PurePosixPath(name.lstrip("./").strip("/")).parts
        if parts and parts[-1] == "Manifest.db" and len(parts) <= 2:
            return "/".join(parts[:-1])
    return None


def member_names(path: str, kind: str, limit: int = SCAN_LIMIT) -> Iterator[str]:
    if kind == "zip":
        with zipfile.ZipFile(path) as archive:
            yield from archive.namelist()
        return
    with tarfile.open(path, "r:*") as archive:
        for number, member in enumerate(archive):
            if number >= limit:
                return
            yield member.name


@dataclass
class Input:
    kind: str  # INPUT_FFS or INPUT_ITUNES
    archive: str  # tar, gz, zip or raw
    backup_folder: str | None = None  # iTunes: folder in the archive with Manifest.db


def detect_input(path: str, name: str, input_type: str = INPUT_AUTO) -> Input:
    archive = archive_type(name)
    if archive is None:
        raise RuntimeError(f"{name}: not a tar, tar.gz, zip or disk image")
    if archive == "raw":
        if input_type == INPUT_ITUNES:
            raise RuntimeError(f"{name}: an iTunes backup must be a zip or tar of the backup folder")
        return Input(INPUT_FFS, archive)
    if input_type == INPUT_FFS:
        return Input(INPUT_FFS, archive)
    try:
        folder = backup_root(member_names(path, archive))
    except (EOFError, OSError, tarfile.TarError, zipfile.BadZipFile) as error:
        raise RuntimeError(
            f"{name}: the archive is truncated or damaged ({error}). Check that the"
            " upload finished and the file is complete."
        ) from error
    if folder is not None:
        return Input(INPUT_ITUNES, archive, folder)
    if input_type == INPUT_ITUNES:
        raise RuntimeError(f"{name}: no Manifest.db at the top of the archive, not an iTunes backup")
    return Input(INPUT_FFS, archive)


def extract_backup(path: str, source: Input, destination: str) -> str:
    """Unpack the backup folder of an archive; returns the folder holding Manifest.db."""
    prefix = f"{source.backup_folder}/" if source.backup_folder else ""
    if source.archive == "zip":
        with zipfile.ZipFile(path) as archive:
            members = [m for m in archive.namelist() if m.lstrip("./").startswith(prefix)]
            archive.extractall(destination, members)
    else:
        with tarfile.open(path, "r:*") as archive:
            archive.extractall(
                destination,
                members=(m for m in archive if m.name.lstrip("./").startswith(prefix)),
                filter="data",
            )
    return os.path.join(destination, source.backup_folder or "")


# Part of iLEAPP's message when the backup password is wrong.
WRONG_PASSWORD = "incorrect passcode"
# iLEAPP's messages when it can't read the input. It exits with 0 then, after it
# made the report folder, so these lines (with no artifact output) are how a failed
# run shows.
INPUT_ERRORS = (
    "Terminating Program",
    "is not a valid iTunes backup",
    "Exiting.",
)


def backup_encrypted(folder: str) -> bool:
    """Whether a backup was made with 'Encrypt local backup' (Manifest.plist IsEncrypted)."""
    try:
        with open(os.path.join(folder, "Manifest.plist"), "rb") as handle:
            return bool(plistlib.load(handle).get("IsEncrypted"))
    except (OSError, plistlib.InvalidFileException):
        return False


def selected_plugins(artifacts: list[str] | None, profile: str | None) -> list[str] | None:
    """The plugins to run: the artifacts given, else a profile's; None runs all."""
    if artifacts:
        unknown = sorted(set(artifacts) - set(MODULES))
        if unknown:
            raise RuntimeError(f"Unknown iLEAPP artifacts: {', '.join(unknown)}")
        return sorted(set(artifacts))
    if profile and profile != PROFILE_ALL:
        if profile not in PROFILES:
            raise RuntimeError(f"Unknown iLEAPP profile: {profile}")
        return PROFILES[profile]
    return None


def write_profile(plugins: list[str], path: str) -> str:
    with open(path, "w", encoding="utf-8") as handle:
        json.dump({"leapp": "ileapp", "format_version": 1, "plugins": plugins}, handle)
    return path


def command(
    input_type: str,
    input_path: str,
    output_dir: str,
    timezone: str = "UTC",
    profile_path: str | None = None,
    itunes_password: str | None = None,
    image_password: bool = False,
) -> list[str]:
    cmd = [
        ILEAPP_PYTHON, os.path.join(ILEAPP_DIR, "ileapp.py"),
        "-t", input_type, "-i", input_path, "-o", output_dir,
        "--custom_output_folder", REPORT_FOLDER, "-tz", timezone or "UTC",
    ]
    if profile_path:
        cmd += ["-m", profile_path]
    if itunes_password:
        cmd += ["--itunes_password", itunes_password]
    if image_password:
        cmd += ["--image_password_env", IMAGE_PASSWORD_ENV]
    return cmd


def artifact_choices() -> list[dict]:
    return [
        {"value": key, "label": f"{info['category']}: {info['name']} ({key})"}
        for key, info in MODULES.items()
    ]
