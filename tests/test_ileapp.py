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

import json
import os
import plistlib

import pytest

from src import ileapp


@pytest.mark.parametrize(
    "name, kind",
    [
        ("ffs.tar", "tar"),
        ("FFS.TAR.GZ", "gz"),
        ("ffs.tgz", "gz"),
        ("backup.zip", "zip"),
        ("iphone.E01", "raw"),
        ("disk.dmg", "raw"),
        ("disk.001", "raw"),
        ("notes.txt", None),
    ],
)
def test_archive_type(name, kind):
    assert ileapp.archive_type(name) == kind


def test_backup_root():
    assert ileapp.backup_root(["Manifest.db", "00/abc"]) == ""
    assert ileapp.backup_root(["./Manifest.db"]) == ""
    assert ileapp.backup_root(["udid/", "udid/Manifest.db"]) == "udid"
    # A Manifest.db deep inside a file system is not a backup.
    assert ileapp.backup_root(["private/var/mobile/Manifest.db"]) is None
    assert ileapp.backup_root(["private/var/mobile/sms.db"]) is None


@pytest.mark.parametrize("fixture", ["ffs_tar", "ffs_tgz", "ffs_zip"])
def test_detect_full_file_system(fixture, request):
    path = request.getfixturevalue(fixture)
    source = ileapp.detect_input(path, os.path.basename(path))
    assert source.kind == ileapp.INPUT_FFS
    assert source.archive == ileapp.archive_type(os.path.basename(path))


def test_detect_backup_zip_one_folder_deep(backup_zip):
    source = ileapp.detect_input(backup_zip, os.path.basename(backup_zip))
    assert source == ileapp.Input(ileapp.INPUT_ITUNES, "zip", "00008030-001259123E50802E")


def test_detect_backup_tar_at_root(backup_tar):
    source = ileapp.detect_input(backup_tar, "backup.tar.gz")
    assert source == ileapp.Input(ileapp.INPUT_ITUNES, "gz", "")


def test_detect_image_is_full_file_system(tmp_path):
    image = tmp_path / "iphone.E01"
    image.write_bytes(b"EVF")
    assert ileapp.detect_input(str(image), image.name).kind == ileapp.INPUT_FFS
    with pytest.raises(RuntimeError, match="zip or tar of the backup"):
        ileapp.detect_input(str(image), image.name, ileapp.INPUT_ITUNES)


def test_detect_forced_types(ffs_zip, backup_zip):
    assert ileapp.detect_input(backup_zip, "b.zip", ileapp.INPUT_FFS).kind == ileapp.INPUT_FFS
    with pytest.raises(RuntimeError, match="not an iTunes backup"):
        ileapp.detect_input(ffs_zip, "ffs.zip", ileapp.INPUT_ITUNES)
    with pytest.raises(RuntimeError, match="not a tar"):
        ileapp.detect_input(ffs_zip, "ffs.txt")


def test_detect_truncated_archive(ffs_tgz, tmp_path):
    # An upload that stopped early: the gzip stream ends without its end marker.
    data = open(ffs_tgz, "rb").read()
    truncated = tmp_path / "cut.tar.gz"
    truncated.write_bytes(data[: len(data) // 2])
    with pytest.raises(RuntimeError, match="cut.tar.gz: the archive is truncated or damaged"):
        ileapp.detect_input(str(truncated), truncated.name)
    broken = tmp_path / "broken.zip"
    broken.write_bytes(b"not a zip")
    with pytest.raises(RuntimeError, match="broken.zip: the archive is truncated or damaged"):
        ileapp.detect_input(str(broken), broken.name)


@pytest.mark.parametrize("fixture", ["backup_zip", "backup_tar"])
def test_extract_backup(fixture, request, tmp_path):
    path = request.getfixturevalue(fixture)
    source = ileapp.detect_input(path, os.path.basename(path))
    folder = ileapp.extract_backup(path, source, str(tmp_path / "out"))
    assert sorted(os.listdir(folder)) == ["3d", "Info.plist", "Manifest.db", "Manifest.plist"]


def test_selected_plugins():
    some = sorted(ileapp.MODULES)[:2]
    assert ileapp.selected_plugins(some + some[:1], "CallHistory") == some
    assert ileapp.selected_plugins([], "CallHistory") == ileapp.PROFILES["CallHistory"]
    assert ileapp.selected_plugins(None, ileapp.PROFILE_ALL) is None
    assert ileapp.selected_plugins(None, None) is None
    with pytest.raises(RuntimeError, match="Unknown iLEAPP artifacts: nope"):
        ileapp.selected_plugins(["nope"], None)
    with pytest.raises(RuntimeError, match="Unknown iLEAPP profile"):
        ileapp.selected_plugins(None, "nope")


def test_write_profile(tmp_path):
    path = ileapp.write_profile(["sms", "callHistory"], str(tmp_path / "p.ilprofile"))
    assert json.load(open(path)) == {
        "leapp": "ileapp", "format_version": 1, "plugins": ["sms", "callHistory"],
    }


def test_command():
    cmd = ileapp.command("itunes", "/in", "/out", "Europe/Copenhagen", "/p.ilprofile", "pw", True)
    assert cmd[1].endswith("ileapp.py")
    assert cmd[2:] == [
        "-t", "itunes", "-i", "/in", "-o", "/out",
        "--custom_output_folder", ileapp.REPORT_FOLDER, "-tz", "Europe/Copenhagen",
        "-m", "/p.ilprofile", "--itunes_password", "pw",
        "--image_password_env", ileapp.IMAGE_PASSWORD_ENV,
    ]
    assert "-m" not in ileapp.command("tar", "/in", "/out")


def test_catalog():
    assert ileapp.ILEAPP_VERSION
    assert len(ileapp.MODULES) > 1000
    assert all(set(info) == {"name", "category", "paths"} for info in ileapp.MODULES.values())
    assert ileapp.MODULES["sms"]["paths"][0] == "*/Library/SMS/sms.db*"
    # Every profile names known modules.
    for plugins in ileapp.PROFILES.values():
        assert set(plugins) <= set(ileapp.MODULES)


def test_backup_encrypted(tmp_path):
    folder = tmp_path / "backup"
    folder.mkdir()
    assert not ileapp.backup_encrypted(str(folder))
    (folder / "Manifest.plist").write_bytes(plistlib.dumps({"IsEncrypted": False}))
    assert not ileapp.backup_encrypted(str(folder))
    (folder / "Manifest.plist").write_bytes(plistlib.dumps({"IsEncrypted": True}))
    assert ileapp.backup_encrypted(str(folder))
