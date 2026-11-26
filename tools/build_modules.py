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
"""Build src/modules.json from an iLEAPP source tree.

Usage (from the repository root):
    python3 tools/build_modules.py /path/to/iLEAPP
"""

import ast
import fnmatch
import json
import sys
from pathlib import Path


def _text(node):
    return node.value if isinstance(node, ast.Constant) and isinstance(node.value, str) else None


def _paths(node) -> list[str]:
    """The file globs of an artifact: a string or a tuple/list of strings."""
    if _text(node):
        return [_text(node)]
    if isinstance(node, (ast.Tuple, ast.List)):
        return [_text(item) for item in node.elts if _text(item)]
    return []


def artifacts_in(source: str) -> dict:
    """The artifacts an iLEAPP plugin file declares in __artifacts_v2__."""
    found = {}
    for node in ast.parse(source).body:
        if not (
            isinstance(node, ast.Assign)
            and any(getattr(t, "id", None) == "__artifacts_v2__" for t in node.targets)
            and isinstance(node.value, ast.Dict)
        ):
            continue
        for key, value in zip(node.value.keys, node.value.values):
            plugin = _text(key)
            if not plugin or not isinstance(value, ast.Dict):
                continue
            fields = {_text(k): v for k, v in zip(value.keys, value.values)}
            found[plugin] = {
                "name": _text(fields.get("name")) or plugin,
                "category": _text(fields.get("category")) or "",
                "paths": _paths(fields.get("paths")),
            }
    return found


def build(root: Path) -> dict:
    config = json.loads((root / "data" / "leapp_config.json").read_text(encoding="utf-8"))
    hidden = config.get("hidden_artifacts", [])
    modules = {}
    for path in sorted((root / "scripts" / "artifacts").glob("*.py")):
        for plugin, info in artifacts_in(path.read_text(encoding="utf-8")).items():
            if not any(fnmatch.fnmatch(plugin, pattern) for pattern in hidden):
                modules[plugin] = info
    profiles = {}
    for path in sorted(root.glob("*.ilprofile")):
        name = path.stem.removeprefix("zProfile")
        profiles[name] = sorted(json.loads(path.read_text(encoding="utf-8"))["plugins"])
    return {
        "ileapp_version": config["version"],
        "modules": dict(sorted(modules.items())),
        "profiles": profiles,
    }


def main():
    catalog = build(Path(sys.argv[1]))
    out = Path(__file__).resolve().parent.parent / "src" / "modules.json"
    out.write_text(json.dumps(catalog, indent=1, sort_keys=True) + "\n", encoding="utf-8")
    print(
        f"iLEAPP {catalog['ileapp_version']}: {len(catalog['modules'])} modules,"
        f" {len(catalog['profiles'])} profiles -> {out}"
    )


if __name__ == "__main__":
    main()
