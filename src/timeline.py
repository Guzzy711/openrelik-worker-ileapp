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
"""Turn the iLEAPP timeline (_Timeline/tl.db) into Timesketch or Elasticsearch files."""

import json
import re
import sqlite3
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Callable, Iterator
from zoneinfo import ZoneInfo

FORMAT_TIMESKETCH = "Timesketch JSONL"
FORMAT_ELASTICSEARCH = "Elasticsearch bulk NDJSON"
FORMATS = [FORMAT_TIMESKETCH, FORMAT_ELASTICSEARCH]

MESSAGE_FIELDS = 4
MESSAGE_MAX = 500


@dataclass
class Event:
    datetime: datetime
    artifact: str
    timestamp_desc: str
    fields: dict


def slug(text: str) -> str:
    return re.sub(r"[^a-z0-9]+", "_", text.lower()).strip("_")


def parse_time(value: str, tz: str = "UTC") -> datetime | None:
    """A timeline key as UTC. Times without an offset are in the report timezone."""
    value = (value or "").strip()
    if not value:
        return None
    try:
        parsed = datetime.fromisoformat(value)
    except ValueError:
        return None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=ZoneInfo(tz))
    return parsed.astimezone(timezone.utc)


def read_events(tl_db: str, tz: str = "UTC") -> Iterator[Event | None]:
    """The rows of tl.db as events; None for a row whose time can't be read."""
    db = sqlite3.connect(f"file:{tl_db}?mode=ro", uri=True)
    try:
        for key, activity, datalist in db.execute("SELECT key, activity, datalist FROM data"):
            when = parse_time(key, tz)
            if when is None:
                yield None
                continue
            row = json.loads(datalist)
            headers = list(row)
            fields = {
                slug(name): value
                for name, value in list(row.items())[1:]
                if value not in ("", None) and slug(name)
            }
            yield Event(
                datetime=when,
                artifact=activity,
                timestamp_desc=headers[0] if headers else "Time",
                fields=fields,
            )
    finally:
        db.close()


def message(event: Event) -> str:
    values = [str(v) for v in list(event.fields.values())[:MESSAGE_FIELDS]]
    text = f"{event.artifact}: " + " | ".join(values) if values else event.artifact
    return text[:MESSAGE_MAX]


def _iso(when: datetime) -> str:
    return when.isoformat(timespec="seconds" if not when.microsecond else "microseconds")


def timesketch_record(event: Event, source: str) -> dict:
    """Timesketch JSONL, with @timestamp so Kibana can use it as well."""
    record = {
        "message": message(event),
        "datetime": _iso(event.datetime),
        "@timestamp": _iso(event.datetime),
        "timestamp": int(event.datetime.timestamp() * 1_000_000),
        "timestamp_desc": event.timestamp_desc,
        "data_type": f"ileapp:{slug(event.artifact)}",
        "artifact": event.artifact,
        "source_file": source,
    }
    for key, value in event.fields.items():
        record.setdefault(key, value)
    return record


def elasticsearch_record(event: Event, source: str) -> dict:
    """An ECS-style document; the artifact's columns go under "ileapp"."""
    return {
        "@timestamp": _iso(event.datetime),
        "message": message(event),
        "event": {
            "action": event.timestamp_desc,
            "dataset": f"ileapp.{slug(event.artifact)}",
            "module": "ileapp",
        },
        "ileapp": {"artifact": event.artifact, "source_file": source, **event.fields},
    }


def index_name(source: str) -> str:
    """An Elasticsearch index name: lowercase, without the characters ES rejects."""
    name = re.sub(r"[^a-z0-9_.-]+", "-", source.lower()).strip("-_.")
    return f"ileapp-{name or 'unknown'}"


class Writer:
    """Writes events to output files.

    new_file(part) returns the path of a new output file; it's called for the
    first event, and for Elasticsearch again whenever a file reaches max_bytes so
    each file can be sent in one _bulk request.
    """

    def __init__(
        self,
        output_format: str,
        source: str,
        new_file: Callable[[int], str],
        max_bytes: int = 50 * 1024 * 1024,
    ):
        self.output_format = output_format
        self.source = source
        self.action = json.dumps({"index": {"_index": index_name(source)}}) + "\n"
        self.new_file = new_file
        self.max_bytes = max_bytes
        self.events = 0
        self.part = 0
        self._handle = None
        self._written = 0

    def write(self, event: Event) -> None:
        if self.output_format == FORMAT_ELASTICSEARCH:
            line = self.action + json.dumps(elasticsearch_record(event, self.source)) + "\n"
        else:
            line = json.dumps(timesketch_record(event, self.source)) + "\n"
        data = line.encode("utf-8")
        rotate = (
            self.output_format == FORMAT_ELASTICSEARCH
            and self._written
            and self._written + len(data) > self.max_bytes
        )
        if self._handle is None or rotate:
            self.close()
            self.part += 1
            self._handle = open(self.new_file(self.part), "wb")
            self._written = 0
        self._handle.write(data)
        self._written += len(data)
        self.events += 1

    def close(self) -> None:
        if self._handle:
            self._handle.close()
            self._handle = None
