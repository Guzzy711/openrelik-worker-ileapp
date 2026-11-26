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

import os
import shutil
import subprocess
import tempfile
import time
import zipfile
from collections import deque
from pathlib import Path

from openrelik_common import telemetry
from openrelik_worker_common.file_utils import create_output_file
from openrelik_worker_common.reporting import MarkdownTable, Priority, Report
from openrelik_worker_common.task_utils import create_task_result, get_input_files

from . import ileapp, timeline
from .app import celery

TASK_NAME = "openrelik-worker-ileapp.tasks.ileapp"
COMPATIBLE_INPUTS = {
    "data_types": [],
    "mime_types": [],
    "filenames": ileapp.COMPATIBLE_FILENAMES,
}
PROFILE_CHOICES = [ileapp.PROFILE_ALL] + sorted(ileapp.PROFILES)
PROGRESS_SECONDS = 30
LOG_TAIL = 40
# Left out of the report zip: the timeline is its own output, LAVA is not used.
ZIP_SKIP = ("_Timeline", "_lava_artifacts.db", "_lava_data.lava")

TASK_METADATA = {
    "display_name": "iLEAPP: iOS artifacts",
    "description": (
        f"Run iLEAPP {ileapp.ILEAPP_VERSION} on an iOS full file system extraction"
        " (tar, tar.gz, zip or disk image) or an iTunes/Finder backup (zip or tar of"
        " the backup folder). Writes the HTML report, a TSV per artifact, and a"
        " timeline for Timesketch or Elasticsearch."
    ),
    "task_config": [
        {
            "name": "input_type",
            "label": "Input type",
            "description": (
                "auto: an archive with Manifest.db at the top is an iTunes backup,"
                " anything else a full file system extraction."
            ),
            "type": "select",
            "items": ileapp.INPUT_TYPES,
            "required": False,
        },
        {
            "name": "artifacts",
            "label": "Artifacts",
            "description": "iLEAPP artifacts to run; all when empty. Overrides the profile.",
            "type": "autocomplete",
            "items": list(ileapp.MODULES),
            "required": False,
        },
        {
            "name": "profile",
            "label": "Profile",
            "description": "An iLEAPP profile: a set of artifacts that ship with iLEAPP.",
            "type": "select",
            "items": PROFILE_CHOICES,
            "required": False,
        },
        {
            "name": "timezone",
            "label": "Timezone",
            "description": "Timezone of the HTML and TSV times, such as Europe/Copenhagen (default UTC). The timeline is always UTC.",
            "type": "text",
            "required": False,
        },
        {
            "name": "timeline_format",
            "label": "Timeline format",
            "description": (
                "Timesketch JSONL (default, with @timestamp, works with the"
                " Elasticsearch worker too) or Elasticsearch bulk NDJSON."
            ),
            "type": "select",
            "items": timeline.FORMATS,
            "required": False,
        },
        {
            "name": "html_report",
            "label": "HTML report (zip)",
            "description": "Add the iLEAPP HTML report as a zip file.",
            "type": "switch",
            "value": True,
            "required": False,
        },
        {
            "name": "tsv_files",
            "label": "TSV per artifact",
            "description": "Add each artifact's TSV export as a file.",
            "type": "switch",
            "value": True,
            "required": False,
        },
        {
            "name": "itunes_password",
            "label": "iTunes backup password",
            "description": (
                "Required for an encrypted iTunes backup (Finder 'Encrypt local backup')."
            ),
            "type": "text",
            "required": False,
        },
        {
            "name": "image_password",
            "label": "Disk image password",
            "description": "Password of an encrypted disk image.",
            "type": "text",
            "required": False,
        },
    ],
}


def _split(value) -> list[str]:
    """A list from an autocomplete (list) or text (comma separated) field."""
    if not value:
        return []
    if isinstance(value, str):
        value = value.split(",")
    return [v.strip() for v in value if v and v.strip()]


def _switch(value, default: bool = True) -> bool:
    if value is None or value == "":
        return default
    if isinstance(value, str):
        return value.strip().lower() in ("1", "true", "yes", "on")
    return bool(value)


def _base_name(name: str) -> str:
    lower = name.lower()
    for ext in list(ileapp.ARCHIVES) + list(ileapp.IMAGES):
        if lower.endswith(ext):
            return name[: -len(ext)]
    return name


def _rows(tsv: Path) -> int:
    with open(tsv, "rb") as handle:
        return max(sum(1 for _ in handle) - 1, 0)


def run_ileapp(task, cmd: list[str], env: dict, log_path: str) -> deque:
    """Run iLEAPP, sending progress; returns the last lines of its output."""
    tail = deque(maxlen=LOG_TAIL)
    last_progress = time.monotonic()
    with open(log_path, "w", encoding="utf-8") as log, subprocess.Popen(
        cmd,
        cwd=ileapp.ILEAPP_DIR,
        env=env,
        # iLEAPP asks for a missing backup password on stdin; give it none so it can't hang.
        stdin=subprocess.DEVNULL,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
        errors="replace",
    ) as process:
        for line in process.stdout:
            log.write(line)
            if line.strip():
                tail.append(line.rstrip())
            if time.monotonic() - last_progress > PROGRESS_SECONDS:
                task.send_event("task-progress", data={"ileapp": tail[-1] if tail else ""})
                last_progress = time.monotonic()
    if process.returncode:
        raise RuntimeError(
            f"iLEAPP exited with {process.returncode}:\n" + "\n".join(tail)
        )
    return tail


def zip_report(report_dir: Path, zip_path: str) -> None:
    with zipfile.ZipFile(zip_path, "w", zipfile.ZIP_DEFLATED, allowZip64=True) as archive:
        for path in sorted(report_dir.rglob("*")):
            relative = path.relative_to(report_dir)
            if relative.parts[0] in ZIP_SKIP or not path.is_file():
                continue
            archive.write(path, f"{report_dir.name}/{relative.as_posix()}")


def write_timeline(tl_db: Path, output_format: str, source: str, base: str, new_output):
    """Timeline files from tl.db; returns (output files, events, skipped rows)."""
    outputs = []
    suffix = ".ndjson" if output_format == timeline.FORMAT_ELASTICSEARCH else ".jsonl"

    def new_file(part: int) -> str:
        name = f"{base}_ileapp_timeline"
        if output_format == timeline.FORMAT_ELASTICSEARCH:
            name += f"_part{part:03d}"
        output = new_output(name + suffix, "ileapp:timeline")
        outputs.append(output)
        return output.path

    writer = timeline.Writer(output_format, source, new_file)
    skipped = 0
    try:
        for event in timeline.read_events(str(tl_db)):
            if event is None:
                skipped += 1
            else:
                writer.write(event)
    finally:
        writer.close()
    return outputs, writer.events, skipped


@celery.task(bind=True, name=TASK_NAME, metadata=TASK_METADATA)
def ileapp_task(
    self,
    pipe_result: str = None,
    input_files: list = None,
    output_path: str = None,
    workflow_id: str = None,
    task_config: dict = None,
) -> str:
    """Run iLEAPP on each iOS extraction or iTunes backup."""
    task_config = task_config or {}
    input_files = get_input_files(pipe_result, input_files or [], filter=COMPATIBLE_INPUTS)
    telemetry.add_attribute_to_current_span("input_files", input_files)
    telemetry.add_attribute_to_current_span("workflow_id", workflow_id)
    if not input_files:
        raise RuntimeError(
            "No iOS extraction in the input files: a tar, tar.gz, zip or disk image of a"
            " full file system extraction, or a zip or tar of an iTunes backup."
        )

    input_type = task_config.get("input_type") or ileapp.INPUT_AUTO
    plugins = ileapp.selected_plugins(
        _split(task_config.get("artifacts")), task_config.get("profile")
    )
    tz = (task_config.get("timezone") or "UTC").strip()
    output_format = task_config.get("timeline_format") or timeline.FORMAT_TIMESKETCH
    html_report = _switch(task_config.get("html_report"))
    tsv_files = _switch(task_config.get("tsv_files"))
    itunes_password = task_config.get("itunes_password") or None
    image_password = task_config.get("image_password") or None

    output_files = []
    reports = []
    for input_file in input_files:
        name = input_file.get("display_name") or os.path.basename(input_file["path"])
        base = _base_name(name)

        def new_output(display_name, data_type, original_path=None):
            output = create_output_file(
                output_path,
                display_name=display_name,
                data_type=data_type,
                original_path=original_path,
                source_file_id=input_file.get("id"),
            )
            output_files.append(output.to_dict())
            return output

        source = ileapp.detect_input(input_file["path"], name, input_type)
        self.send_event("task-progress", data={"file": name, "input": source.kind})
        work = Path(tempfile.mkdtemp(prefix="ileapp-", dir=output_path))
        started = time.monotonic()
        encrypted = False
        try:
            if source.kind == ileapp.INPUT_ITUNES:
                ileapp_input, ileapp_type = (
                    ileapp.extract_backup(input_file["path"], source, str(work / "backup")),
                    "itunes",
                )
                encrypted = ileapp.backup_encrypted(ileapp_input)
                if encrypted and not itunes_password:
                    raise RuntimeError(
                        f"{name} is an encrypted iTunes backup: enter its password in"
                        " 'iTunes backup password'."
                    )
            else:
                ileapp_input, ileapp_type = input_file["path"], source.archive
            profile_path = (
                ileapp.write_profile(plugins, str(work / "selected.ilprofile"))
                if plugins
                else None
            )
            out_dir = work / "out"
            out_dir.mkdir()
            env = dict(os.environ)
            if image_password:
                env[ileapp.IMAGE_PASSWORD_ENV] = image_password
            cmd = ileapp.command(
                ileapp_type, ileapp_input, str(out_dir), tz, profile_path,
                itunes_password, bool(image_password),
            )
            tail = run_ileapp(self, cmd, env, str(work / "ileapp.log"))
            report_dir = out_dir / ileapp.REPORT_FOLDER
            if any(ileapp.WRONG_PASSWORD in line for line in tail):
                raise RuntimeError(f"{name}: wrong iTunes backup password.")
            produced = (report_dir / "_TSV Exports").is_dir()
            if not produced and any(m in line for line in tail for m in ileapp.INPUT_ERRORS):
                raise RuntimeError(f"iLEAPP could not read {name}:\n" + "\n".join(tail))
            if not report_dir.is_dir():
                raise RuntimeError("iLEAPP wrote no report:\n" + "\n".join(tail))
            run_time = time.monotonic() - started

            artifacts = {}
            for tsv in sorted((report_dir / "_TSV Exports").glob("*.tsv")):
                artifacts[tsv.stem] = _rows(tsv)
                if tsv_files:
                    output = new_output(
                        tsv.name,
                        f"ileapp:tsv:{timeline.slug(tsv.stem)}",
                        f"_TSV Exports/{tsv.name}",
                    )
                    shutil.move(tsv, output.path)

            events = skipped = 0
            tl_db = report_dir / "_Timeline" / "tl.db"
            if tl_db.is_file():
                _, events, skipped = write_timeline(
                    tl_db, output_format, base, base, new_output
                )

            if html_report:
                output = new_output(f"{base}_ileapp_report.zip", "ileapp:report:html")
                zip_report(report_dir, output.path)
        finally:
            shutil.rmtree(work, ignore_errors=True)

        report = Report(f"iLEAPP: {name}")
        report.summary = (
            f"{source.kind}, iLEAPP {ileapp.ILEAPP_VERSION}: {len(artifacts)} artifacts"
            f" with data, {sum(artifacts.values())} rows, {events} timeline events"
        )
        section = report.add_section()
        section.add_header("Run")
        table = MarkdownTable(["Field", "Value"])
        for field, value in (
            ("Input", name),
            ("Input type", source.kind + (f" (-t {ileapp_type})")),
            ("Encrypted backup", "yes" if encrypted else "no"),
            ("iLEAPP", ileapp.ILEAPP_VERSION),
            ("Artifacts selected", str(len(plugins)) if plugins else "all"),
            ("Timezone", tz),
            ("Run time", f"{run_time:.0f} s"),
            ("Timeline", f"{events} events ({output_format})"),
            ("Timeline rows without a readable time", str(skipped)),
        ):
            table.add_row([field, value])
        section.add_table(table)
        section = report.add_section()
        section.add_header(f"Artifacts with data ({len(artifacts)})")
        if artifacts:
            table = MarkdownTable(["Artifact", "Rows"])
            for artifact, rows in sorted(artifacts.items(), key=lambda kv: -kv[1]):
                table.add_row([artifact, str(rows)])
            section.add_table(table)
        else:
            report.priority = Priority.MEDIUM
            section.add_paragraph("No artifact returned data. Last iLEAPP output:")
            section.add_code_block("\n".join(tail))
        reports.append(report)

    task_report = reports[0]
    if len(reports) > 1:
        task_report = Report(f"iLEAPP ({len(reports)} inputs)")
        task_report.summary = "; ".join(r.summary for r in reports)
        for file_report in reports:
            section = task_report.add_section()
            section.add_header(file_report.title)
            section.add_paragraph(file_report.summary)
    return create_task_result(
        output_files=output_files,
        workflow_id=workflow_id,
        task_report=task_report.to_dict(),
    )
