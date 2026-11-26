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
from datetime import datetime, timezone

from src import timeline
from tests.conftest import TL_ROWS, make_tl_db


def test_parse_time():
    utc = timezone.utc
    assert timeline.parse_time("2024-08-01 12:30:00") == datetime(2024, 8, 1, 12, 30, tzinfo=utc)
    assert timeline.parse_time("2024-08-01T14:00:05+02:00") == datetime(2024, 8, 1, 12, 0, 5, tzinfo=utc)
    assert timeline.parse_time("2024-08-01 12:30:00", "Europe/Copenhagen") == datetime(
        2024, 8, 1, 10, 30, tzinfo=utc
    )
    assert timeline.parse_time("") is None
    assert timeline.parse_time("N/A") is None


def test_read_events(tmp_path):
    tl_db = make_tl_db(tmp_path / "tl.db", TL_ROWS)
    events = list(timeline.read_events(tl_db))
    assert events[2] is None
    call, sms = events[0], events[1]
    assert call.artifact == "Call History"
    assert call.timestamp_desc == "Start Time"
    # The time column and empty values are left out.
    assert call.fields == {"phone_number": "+4512345678", "direction": "Outgoing"}
    assert sms.datetime == datetime(2024, 8, 1, 12, 0, 5, tzinfo=timezone.utc)


def test_records(tmp_path):
    tl_db = make_tl_db(tmp_path / "tl.db", TL_ROWS)
    call = next(timeline.read_events(tl_db))
    record = timeline.timesketch_record(call, "iphone")
    assert record["message"] == "Call History: +4512345678 | Outgoing"
    assert record["datetime"] == record["@timestamp"] == "2024-08-01T12:30:00+00:00"
    assert record["timestamp"] == 1722515400000000
    assert record["data_type"] == "ileapp:call_history"
    assert record["phone_number"] == "+4512345678"
    document = timeline.elasticsearch_record(call, "iphone")
    assert document["event"]["dataset"] == "ileapp.call_history"
    assert document["ileapp"]["source_file"] == "iphone"


def test_writer_rotates_elasticsearch_files(tmp_path):
    tl_db = make_tl_db(tmp_path / "tl.db", TL_ROWS[:2] * 10)
    paths = []

    def new_file(part):
        paths.append(tmp_path / f"part{part}.ndjson")
        return paths[-1]

    writer = timeline.Writer(timeline.FORMAT_ELASTICSEARCH, "My iPhone", new_file, max_bytes=1000)
    for event in timeline.read_events(tl_db):
        writer.write(event)
    writer.close()
    assert writer.events == 20 and len(paths) > 1
    lines = [json.loads(l) for p in paths for l in p.read_text().splitlines()]
    assert lines[0] == {"index": {"_index": "ileapp-my-iphone"}}
    assert len(lines) == 40
