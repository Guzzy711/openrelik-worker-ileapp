# OpenRelik worker: iLEAPP

Runs [iLEAPP](https://github.com/abrignoni/iLEAPP) (iOS Logs, Events, And Plists Parser)
on iOS extractions in [OpenRelik](https://openrelik.org). The image has iLEAPP 2026.4.7
and the Unified Log parser it uses.

## Inputs

| Input | Files | iLEAPP |
| --- | --- | --- |
| Full file system extraction | `.tar`, `.tar.gz`/`.tgz`, `.zip` | `-t tar`, `-t gz`, `-t zip` |
| Disk image | `.E01`, `.dd`, `.img`, `.raw`, `.001`, `.dmg`, `.vmdk`, `.aff4`, ... | `-t raw` |
| iTunes / Finder backup | a `.zip`, `.tar` or `.tar.gz` of the backup folder | unpacked, `-t itunes` |

The *Input type* setting is `auto` by default: an archive with `Manifest.db` at its top
(or one folder down, as when the backup folder itself was zipped) is an iTunes backup,
anything else a full file system extraction. Set it to force one or the other.

### Encrypted iTunes backups

A backup made with Finder's or iTunes' *Encrypt local backup* needs its password: zip the
backup folder, upload the zip, and enter the password in *iTunes backup password*. The
worker reads `IsEncrypted` from `Manifest.plist` and stops before running iLEAPP when the
password is missing; a wrong password fails with "wrong iTunes backup password". The task
report says whether the backup was encrypted; the password is not written to it.

## Task: iLEAPP: iOS artifacts

Settings:

- **Artifacts**: iLEAPP artifacts to run (all when empty), such as `sms`, `callHistory`.
- **Profile**: one of the profiles that ship with iLEAPP (`CallHistory`, `IOSSystemHistory`, ...).
- **Timezone**: for the times in the HTML report and TSVs (default UTC).
- **Timeline format**: Timesketch JSONL (default) or Elasticsearch bulk NDJSON.
- **HTML report** and **TSV per artifact**: switches, on by default.

Outputs:

- `<input>_ileapp_report.zip`: the iLEAPP HTML report; open `ileapp_report/index.html`.
- One TSV per artifact with data (`ileapp:tsv:<artifact>`), for grep or other workers.
- `<input>_ileapp_timeline.jsonl`: iLEAPP's timeline as Timesketch JSONL, in UTC:
  `message`, `datetime`, `timestamp`, `timestamp_desc` (the time column), `data_type`
  (`ileapp:<artifact>`), the artifact's columns, and `@timestamp` so the same file works in
  Kibana through the Elasticsearch worker. As Elasticsearch bulk NDJSON it is split in
  50 MB parts with `index` actions for `ileapp-<input>`.
- A task report with the input type, run time, and the artifacts that returned data.

## Task: iLEAPP: Extract artifact files

Pulls out the files that selected iLEAPP artifacts read, such as `sms` (sms.db and its attachments), `callHistory`, `knowledgeC_AppUsage`, each as
its own OpenRelik file with its original path, for other workers: a SQLite viewer,
Plaso, YARA, hashing. SQLite `-wal` and `-shm` files come along.

- **Artifacts** or **Profile**: what to extract; one of them is required.
- Input: a full file system extraction (tar, tar.gz, zip) or an iTunes backup; an encrypted backup is decrypted with the *iTunes backup password*. Disk images are not supported here.
- Data type `ileapp:file:<artifact>`; the task report counts the files per artifact.

The files are found with iLEAPP's own file search, so they are the files the
iLEAPP task would read.

## Deploy

Add the worker to the OpenRelik `docker-compose.yml`:

```yaml
  openrelik-worker-ileapp:
    container_name: openrelik-worker-ileapp
    image: ghcr.io/guzzy711/openrelik-worker-ileapp:latest
    restart: always
    environment:
      - REDIS_URL=redis://openrelik-redis:6379
    volumes:
      - ./data:/usr/share/openrelik/data
    command: "celery --app=src.app worker --task-events --concurrency=1 --loglevel=INFO -Q openrelik-worker-ileapp"
```

Then `docker compose up -d openrelik-worker-ileapp`. To build the image yourself:
`docker build -t openrelik-worker-ileapp .`

## The module list

`src/modules.json` lists the iLEAPP artifacts and profiles for the task form. After
changing `ILEAPP_VERSION` in the Dockerfile, regenerate it from that release:

```bash
git clone --depth 1 -b v2026.4.7 https://github.com/abrignoni/iLEAPP.git /tmp/iLEAPP
python3 tools/build_modules.py /tmp/iLEAPP
```

## Test

```bash
uv sync --group test
uv run pytest -s --cov=.
```

## License

Apache 2.0, see [LICENSE](LICENSE). iLEAPP is MIT licensed.
