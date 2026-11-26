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

import base64
import json
import os
import sys
import zipfile

import pytest

from openrelik_worker_common.task_utils import get_input_files

from src import ileapp, tasks


def run(input_path, tmp_path, **config):
    out = tmp_path / "output"
    out.mkdir(exist_ok=True)
    tasks.ileapp_task.send_event = lambda *a, **k: None
    result = tasks.ileapp_task.run(
        input_files=[{"id": 1, "path": input_path, "display_name": os.path.basename(input_path)}],
        output_path=str(out),
        workflow_id="wf",
        task_config=config,
    )
    return json.loads(base64.b64decode(result)), out


def test_full_file_system(ffs_tgz, fake_ileapp, tmp_path):
    result, out = run(ffs_tgz, tmp_path, artifacts=["sms"], timezone="Europe/Copenhagen")
    args = json.load(open(fake_ileapp))
    assert args[:4] == ["-t", "gz", "-i", ffs_tgz]
    assert args[args.index("-tz") + 1] == "Europe/Copenhagen"
    assert "-m" in args

    files = {f["display_name"]: f for f in result["output_files"]}
    assert set(files) == {"Call History.tsv", "ffs_ileapp_timeline.jsonl", "ffs_ileapp_report.zip"}
    assert files["Call History.tsv"]["data_type"] == "ileapp:tsv:call_history"
    assert files["Call History.tsv"]["original_path"] == "_TSV Exports/Call History.tsv"

    event = json.loads(open(files["ffs_ileapp_timeline.jsonl"]["path"]).readline())
    assert event["@timestamp"] == "2024-08-01T12:30:00+00:00"
    names = zipfile.ZipFile(files["ffs_ileapp_report.zip"]["path"]).namelist()
    assert "ileapp_report/_HTML/index.html" in names
    assert not any("_Timeline" in n or "_lava" in n for n in names)

    report = result["task_report"]
    assert "Full file system" in report["summary"]
    assert "1 artifacts with data, 1 rows, 1 timeline events" in report["summary"]
    # The work folder is gone; only the outputs are left.
    assert not [p for p in os.listdir(out) if p.startswith("ileapp-")]


def test_itunes_backup(backup_zip, fake_ileapp, tmp_path):
    result, _ = run(backup_zip, tmp_path, timeline_format=tasks.timeline.FORMAT_ELASTICSEARCH,
                    html_report=False, tsv_files=False, itunes_password="secret")
    args = json.load(open(fake_ileapp))
    assert args[:2] == ["-t", "itunes"]
    assert os.path.basename(args[3]) == "00008030-001259123E50802E"
    assert args[args.index("--itunes_password") + 1] == "secret"
    assert "-m" not in args
    names = [f["display_name"] for f in result["output_files"]]
    assert names == ["00008030-001259123E50802E_ileapp_timeline_part001.ndjson"]
    assert "iTunes backup (-t itunes)" in result["task_report"]["content"]


def test_encrypted_backup_needs_password(encrypted_backup_zip, fake_ileapp, tmp_path):
    with pytest.raises(RuntimeError, match="encrypted.zip is an encrypted iTunes backup: enter"):
        run(encrypted_backup_zip, tmp_path)
    assert not fake_ileapp.exists()  # iLEAPP never ran


def test_encrypted_backup_with_password(encrypted_backup_zip, fake_ileapp, tmp_path):
    result, _ = run(encrypted_backup_zip, tmp_path, itunes_password="MyPassword123")
    args = json.load(open(fake_ileapp))
    assert args[args.index("--itunes_password") + 1] == "MyPassword123"
    content = result["task_report"]["content"]
    assert "|Encrypted backup|yes|" in content
    assert "MyPassword123" not in json.dumps(result)


def test_encrypted_backup_wrong_password(encrypted_backup_zip, fake_ileapp, tmp_path, monkeypatch):
    monkeypatch.setenv("FAKE_ILEAPP_WRONG_PASSWORD", "1")
    with pytest.raises(RuntimeError, match="encrypted.zip: wrong iTunes backup password"):
        run(encrypted_backup_zip, tmp_path, itunes_password="wrong")


def test_ileapp_input_error_with_exit_code_0(ffs_tar, fake_ileapp, tmp_path, monkeypatch):
    monkeypatch.setenv("FAKE_ILEAPP_SEEKER_ERROR", "1")
    with pytest.raises(RuntimeError, match="(?s)iLEAPP could not read ffs.tar:.*Terminating Program"):
        run(ffs_tar, tmp_path)


def test_ileapp_prompt_does_not_hang(ffs_tar, fake_ileapp, tmp_path, monkeypatch):
    # A password prompt reads stdin; the task gives iLEAPP none, so it ends at once.
    monkeypatch.setenv("FAKE_ILEAPP_PROMPT", "1")
    with pytest.raises(RuntimeError, match="EOFError"):
        run(ffs_tar, tmp_path)


def test_ileapp_failure(ffs_tar, fake_ileapp, tmp_path, monkeypatch):
    monkeypatch.setenv("FAKE_ILEAPP_FAIL", "1")
    with pytest.raises(RuntimeError, match="exited with 2:\nError: could not read input"):
        run(ffs_tar, tmp_path)


def test_no_input(tmp_path):
    with pytest.raises(RuntimeError, match="No iOS extraction"):
        tasks.ileapp_task.run(input_files=[], output_path=str(tmp_path), task_config={})


def test_metadata():
    config = {c["name"]: c for c in tasks.TASK_METADATA["task_config"]}
    assert config["input_type"]["items"] == ileapp.INPUT_TYPES
    assert ileapp.PROFILE_ALL in config["profile"]["items"]


def test_input_filter_takes_both_cases():
    names = ["iPhone.E01", "ffs.tar.gz", "BACKUP.ZIP", "disk.dmg", "notes.txt", "report.md"]
    files = [{"path": f"/x/{n}", "display_name": n} for n in names]
    kept = get_input_files(None, files, filter=tasks.COMPATIBLE_INPUTS)
    assert [f["display_name"] for f in kept] == names[:4]


def extract(input_path, tmp_path, **config):
    out = tmp_path / "output"
    out.mkdir(exist_ok=True)
    tasks.extract.send_event = lambda *a, **k: None
    result = tasks.extract.run(
        input_files=[{"id": 1, "path": input_path, "display_name": os.path.basename(input_path)}],
        output_path=str(out),
        workflow_id="wf",
        task_config=config,
    )
    return json.loads(base64.b64decode(result)), out


@pytest.mark.parametrize("fixture", ["ffs_tar", "ffs_zip"])
def test_extract_full_file_system(fixture, request, fake_ileapp, tmp_path):
    path = request.getfixturevalue(fixture)
    result, out = extract(path, tmp_path, artifacts=["sms", "callHistory"])
    files = {f["original_path"]: f for f in result["output_files"]}
    assert set(files) == {
        "/private/var/mobile/Library/SMS/sms.db",
        "/private/var/mobile/Library/CallHistoryDB/CallHistory.storedata",
    }
    sms = files["/private/var/mobile/Library/SMS/sms.db"]
    assert sms["display_name"] == "sms.db"
    assert sms["data_type"] == "ileapp:file:sms"
    assert open(sms["path"], "rb").read() == b"sqlite"
    assert "|sms|1|" in result["task_report"]["content"]
    assert not [p for p in os.listdir(out) if p.startswith("ileapp-")]


def test_extract_profile(ffs_tar, fake_ileapp, tmp_path, monkeypatch):
    monkeypatch.setitem(ileapp.PROFILES, "Calls", ["callHistory"])
    result, _ = extract(ffs_tar, tmp_path, profile="Calls")
    assert [f["data_type"] for f in result["output_files"]] == ["ileapp:file:callhistory"]


def test_extract_needs_a_selection(ffs_tar, fake_ileapp, tmp_path):
    with pytest.raises(RuntimeError, match="Select artifacts or a profile"):
        extract(ffs_tar, tmp_path)


def test_extract_encrypted_backup(encrypted_backup_zip, fake_ileapp, tmp_path):
    with pytest.raises(RuntimeError, match="encrypted iTunes backup: enter its password"):
        extract(encrypted_backup_zip, tmp_path, artifacts=["sms"])
    with pytest.raises(RuntimeError, match="encrypted.zip: wrong iTunes backup password"):
        extract(encrypted_backup_zip, tmp_path, artifacts=["sms"], itunes_password="nope")
    result, _ = extract(encrypted_backup_zip, tmp_path, artifacts=["sms"], itunes_password="right")
    [sms] = result["output_files"]
    assert sms["original_path"] == "/private/var/mobile/Library/SMS/sms.db"
    assert open(sms["path"], "rb").read() == b"sms"
    assert "right" not in json.dumps(result)


def test_extract_rejects_disk_images(tmp_path, fake_ileapp):
    image = tmp_path / "iphone.E01"
    image.write_bytes(b"EVF")
    with pytest.raises(RuntimeError, match="from a disk image is not supported"):
        extract(str(image), tmp_path, artifacts=["sms"])


def test_run_ileapp_redacts_secrets(tmp_path, fake_ileapp):
    cmd = [sys.executable, "-c", "print('decrypted with passcode hunter2')"]
    tail = tasks.run_ileapp(type("T", (), {"send_event": lambda *a, **k: None})(),
                            cmd, dict(os.environ), str(tmp_path / "log"), ("hunter2",))
    assert list(tail) == ["decrypted with passcode ********"]
    assert "hunter2" not in (tmp_path / "log").read_text()
