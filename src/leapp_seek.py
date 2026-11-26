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
"""Copy out the files that match glob patterns, with the LEAPP tool's own file seekers.

Runs with the iLEAPP or ALEAPP Python, in its folder (it imports scripts.search_files),
so tar, zip and (iLEAPP) decrypted iTunes backups are read exactly as the tool reads them.

Usage: python leapp_seek.py <request.json>
Request: {"type": tar|gz|zip|itunes, "input": path, "data_folder": path,
          "patterns": [glob, ...], "result": path}
The iTunes backup password comes from the LEAPP_ITUNES_PASSWORD environment variable.
Writes [{"pattern": glob, "path": copied file}, ...] to the result path.
"""

import json
import os
import sys


def main() -> None:
    request = json.load(open(sys.argv[1], encoding="utf-8"))
    sys.path.insert(0, os.getcwd())
    from scripts import search_files as seekers

    kind, source, data = request["type"], request["input"], request["data_folder"]
    os.makedirs(data, exist_ok=True)
    if kind in ("tar", "gz"):
        seeker = seekers.FileSeekerTar(source, data)
    elif kind == "zip":
        seeker = seekers.FileSeekerZip(source, data)
    elif kind == "itunes":
        backup_type = seekers.get_itunes_backup_type(source)
        supported, encrypted, message = seekers.check_itunes_backup_status(source, backup_type)
        if not supported:
            sys.exit(f"Not a supported iTunes backup: {message}")
        keys = None
        if encrypted:
            keys, status = seekers.decrypt_itunes_backup(
                source, os.environ.get("LEAPP_ITUNES_PASSWORD") or ""
            )
            if not keys:
                sys.exit(f"Could not decrypt the iTunes backup: {status}")
        seeker = seekers.FileSeekerItunes(source, data, backup_type, keys)
    else:
        sys.exit(f"Extracting from input type {kind} is not supported")

    found = [
        {"pattern": pattern, "path": str(path)}
        for pattern in request["patterns"]
        for path in seeker.search(pattern)
        if os.path.isfile(path)
    ]
    with open(request["result"], "w", encoding="utf-8") as handle:
        json.dump(found, handle)


if __name__ == "__main__":
    main()
