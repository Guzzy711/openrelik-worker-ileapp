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

import io
import json
import plistlib
import sqlite3
import sys
import tarfile
import textwrap
import zipfile

import pytest

from src import ileapp

FFS_FILES = {
    "private/var/mobile/Library/CallHistoryDB/CallHistory.storedata": b"sqlite",
    "private/var/mobile/Library/SMS/sms.db": b"sqlite",
    "System/Library/CoreServices/SystemVersion.plist": b"plist",
}
BACKUP_FILES = {
    "Manifest.db": b"sqlite",
    "Manifest.plist": b"plist",
    "Info.plist": b"plist",
    "3d/3d0d7e5fb2ce288813306e4d4636395e047a3d28": b"sms",
}


def _tar(path, files, mode="w"):
    with tarfile.open(path, mode) as archive:
        for name, data in files.items():
            info = tarfile.TarInfo(name)
            info.size = len(data)
            archive.addfile(info, io.BytesIO(data))
    return str(path)


def _zip(path, files):
    with zipfile.ZipFile(path, "w") as archive:
        for name, data in files.items():
            archive.writestr(name, data)
    return str(path)


@pytest.fixture
def ffs_tar(tmp_path):
    return _tar(tmp_path / "ffs.tar", FFS_FILES)


@pytest.fixture
def ffs_tgz(tmp_path):
    return _tar(tmp_path / "ffs.tar.gz", FFS_FILES, "w:gz")


@pytest.fixture
def ffs_zip(tmp_path):
    return _zip(tmp_path / "ffs.zip", FFS_FILES)


@pytest.fixture
def backup_zip(tmp_path):
    """A Finder backup zipped with its folder, as in the public iOS images."""
    udid = "00008030-001259123E50802E"
    return _zip(tmp_path / f"{udid}.zip", {f"{udid}/{k}": v for k, v in BACKUP_FILES.items()})


@pytest.fixture
def encrypted_backup_zip(tmp_path):
    """A backup made with 'Encrypt local backup': IsEncrypted in Manifest.plist."""
    files = dict(BACKUP_FILES, **{"Manifest.plist": plistlib.dumps({"IsEncrypted": True})})
    return _zip(tmp_path / "encrypted.zip", {f"udid/{k}": v for k, v in files.items()})


@pytest.fixture
def backup_tar(tmp_path):
    """A backup tarred from inside its folder: Manifest.db at the root."""
    return _tar(tmp_path / "backup.tar.gz", {f"./{k}": v for k, v in BACKUP_FILES.items()}, "w:gz")


def make_tl_db(path, rows):
    db = sqlite3.connect(path)
    db.execute("CREATE TABLE data(key TEXT, activity TEXT, datalist TEXT)")
    db.executemany(
        "INSERT INTO data VALUES(?,?,?)",
        [(key, activity, json.dumps(fields)) for key, activity, fields in rows],
    )
    db.commit()
    db.close()
    return str(path)


TL_ROWS = [
    (
        "2024-08-01 12:30:00",
        "Call History",
        {"Start Time": "2024-08-01 12:30:00", "Phone Number": "+4512345678", "Direction": "Outgoing", "Duration": ""},
    ),
    (
        "2024-08-01 14:00:05+02:00",
        "SMS - iMessage",
        {"Message Timestamp": "2024-08-01 14:00:05+02:00", "Message": "hello", "Service": "iMessage"},
    ),
    ("", "Installed Apps", {"Install Date": "", "Bundle ID": "com.example"}),
]

FAKE_ILEAPP = textwrap.dedent(
    """
    import json, os, sqlite3, sys
    args = sys.argv[1:]
    def arg(flag):
        return args[args.index(flag) + 1] if flag in args else None
    with open(os.environ["FAKE_ILEAPP_ARGS"], "w") as fh:
        json.dump(args, fh)
    if os.environ.get("FAKE_ILEAPP_PROMPT"):
        input("iTunes Backup password: ")
    report = os.path.join(arg("-o"), arg("--custom_output_folder"))
    # Like iLEAPP: the report folder exists before the input is read, and an input
    # it can't read ends the run with exit code 0.
    os.makedirs(os.path.join(report, "_HTML"))
    if os.environ.get("FAKE_ILEAPP_WRONG_PASSWORD"):
        print("Detected encrypted iTunes backup")
        print("Could not unwrap a protection class key, likely due to an incorrect passcode. Exiting.")
        sys.exit(0)
    if os.environ.get("FAKE_ILEAPP_SEEKER_ERROR"):
        print("Had an exception in Seeker - see details below. Terminating Program!")
        print("zipfile.BadZipFile: File is not a zip file")
        sys.exit(0)
    if os.environ.get("FAKE_ILEAPP_FAIL"):
        print("Error: could not read input")
        sys.exit(2)
    for folder in ("_TSV Exports", "_Timeline"):
        os.makedirs(os.path.join(report, folder))
    open(os.path.join(report, "_HTML", "index.html"), "w").write("<html></html>")
    open(os.path.join(report, "_lava_artifacts.db"), "w").write("lava")
    with open(os.path.join(report, "_TSV Exports", "Call History.tsv"), "w") as fh:
        fh.write("Start Time\\tPhone Number\\n2024-08-01 12:30:00\\t+4512345678\\n")
    db = sqlite3.connect(os.path.join(report, "_Timeline", "tl.db"))
    db.execute("CREATE TABLE data(key TEXT, activity TEXT, datalist TEXT)")
    db.execute("INSERT INTO data VALUES(?,?,?)", ("2024-08-01 12:30:00", "Call History",
               json.dumps({"Start Time": "2024-08-01 12:30:00", "Phone Number": "+4512345678"})))
    db.commit()
    print("Processing done")
    """
)


FAKE_SEARCH_FILES = textwrap.dedent(
    """
    import fnmatch, os, plistlib, shutil, tarfile, zipfile

    class _Seeker:
        def search(self, pattern):
            found = []
            for name in self.names():
                clean = name.lstrip("./")
                if fnmatch.fnmatch("/" + clean, pattern):
                    dest = os.path.join(self.data, clean)
                    os.makedirs(os.path.dirname(dest), exist_ok=True)
                    self.copy(name, dest)
                    found.append(dest)
            return found

    class FileSeekerTar(_Seeker):
        def __init__(self, path, data):
            self.archive, self.data = tarfile.open(path, "r:*"), data
        def names(self):
            return [m.name for m in self.archive.getmembers() if m.isfile()]
        def copy(self, name, dest):
            with self.archive.extractfile(name) as src, open(dest, "wb") as dst:
                shutil.copyfileobj(src, dst)

    class FileSeekerZip(_Seeker):
        def __init__(self, path, data):
            self.archive, self.data = zipfile.ZipFile(path), data
        def names(self):
            return [n for n in self.archive.namelist() if not n.endswith("/")]
        def copy(self, name, dest):
            with self.archive.open(name) as src, open(dest, "wb") as dst:
                shutil.copyfileobj(src, dst)

    def get_itunes_backup_type(folder):
        return "Manifest.db" if os.path.exists(os.path.join(folder, "Manifest.db")) else None

    def check_itunes_backup_status(folder, backup_type):
        with open(os.path.join(folder, "Manifest.plist"), "rb") as fh:
            return True, bool(plistlib.load(fh).get("IsEncrypted")), ""

    def decrypt_itunes_backup(folder, password):
        if password != "right":
            return None, "Incorrect password" if password else "No password provided"
        print(f"Manifest.db was successfully decrypted with passcode {password}")
        return ["key"], "Decryption successful"

    class FileSeekerItunes(_Seeker):
        # Backup files are hashed; this fake keeps one: 3d/... is sms.db.
        def __init__(self, folder, data, backup_type, keys):
            self.folder, self.data = folder, data
        def names(self):
            return ["private/var/mobile/Library/SMS/sms.db"]
        def copy(self, name, dest):
            shutil.copyfile(os.path.join(self.folder, "3d", "3d0d7e5fb2ce288813306e4d4636395e047a3d28"), dest)
    """
)


@pytest.fixture
def fake_ileapp(tmp_path, monkeypatch):
    """A stand-in ileapp.py that writes a small report; returns its argv file."""
    folder = tmp_path / "ileapp"
    folder.mkdir()
    (folder / "ileapp.py").write_text(FAKE_ILEAPP)
    (folder / "scripts").mkdir()
    (folder / "scripts" / "search_files.py").write_text(FAKE_SEARCH_FILES)
    args_file = tmp_path / "args.json"
    monkeypatch.setattr(ileapp, "ILEAPP_DIR", str(folder))
    monkeypatch.setattr(ileapp, "ILEAPP_PYTHON", sys.executable)
    monkeypatch.setenv("FAKE_ILEAPP_ARGS", str(args_file))
    return args_file
