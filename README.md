<div align="center">

# DBFerry

**Back up, restore and move PostgreSQL databases, or just the tables, views and functions you pick, and watch every step live.**

Self-hosted. Runs from your own machine. Web console, CLI and MCP server for AI agents.

[![Python](https://img.shields.io/badge/python-3.10%2B-3776AB?logo=python&logoColor=white)](#requirements)
[![PostgreSQL](https://img.shields.io/badge/PostgreSQL-ready-4169E1?logo=postgresql&logoColor=white)](#requirements)
[![MCP](https://img.shields.io/badge/MCP-server-6E56CF)](#ai-agents-mcp)
[![Platform](https://img.shields.io/badge/platform-windows%20%7C%20linux%20%7C%20macos-lightgrey)](#requirements)
[![License: MIT](https://img.shields.io/badge/license-MIT-green)](LICENSE)
[![Stars](https://img.shields.io/github/stars/AzizARSLN/DBFerry?style=social)](https://github.com/AzizARSLN/DBFerry/stargazers)

[Quick start](#quick-start) · [Features](#features) · [Backup and restore](#backup-and-restore) · [Table transfer](#table-and-object-transfer) · [AI agents](#ai-agents-mcp) · [Security](#security-notes) · [Türkçe](#türkçe)

<img src="docs/table-transfer.jpg" alt="Table transfer screen: source and target connections, table list with per-table status, and a live log" width="900">

</div>

## Why DBFerry

Moving a PostgreSQL database usually means a chain of `pg_dump`, `scp` and `pg_restore`
commands, and finding out afterwards what went wrong. DBFerry handles the risky parts:

- **See the plan first.** Backup and restore jobs list their steps before anything runs.
- **Whole databases or single tables.** Back up to a file, restore from one, or copy a live
  database to another server.
- **Copy only what you need.** Pick a schema, tick the tables, and stream the rows straight
  from source to target with parallel `COPY`. No dump file in between.
- **No table on the other side? No problem.** Missing tables are created with their columns,
  keys, indexes and foreign keys, then filled.
- **Views, functions and sequences too.** Pick them from the same list.
- **Keep what is already there.** Table transfer never updates or deletes existing target rows,
  and existing views and functions are never overwritten.
- **Bring the defaults too.** Compare column defaults side by side, apply the missing ones, and
  create the sequences they need.
- **Know what happened.** Row counts, speed, warnings and errors appear live, per table.
- **Hand it to an agent.** The MCP server is dry-run by default and asks for confirmation before
  it replaces a database.

There is no server to deploy and no extra database to maintain. Remote hosts are reached over
SSH or a direct PostgreSQL connection.

## Quick start

```bash
git clone https://github.com/AzizARSLN/DBFerry.git
cd DBFerry
python -m pip install -r requirements.txt
python dbf.py web
```

The console opens at `http://127.0.0.1:8787`. Its interface is currently in Turkish;
translations are welcome.

If DBFerry saves you a migration headache, a star helps other people find it.

---

## Features

| | Web console | CLI | MCP |
| --- | :---: | :---: | :---: |
| Back up a remote or local database to `.dump` + `.sha256` | ✓ | ✓ | ✓ |
| Restore a dump to a remote server or this machine | ✓ | ✓ | ✓ |
| Copy a live database from server to server | ✓ | ✓ | |
| Read-only environment check | ✓ | ✓ | ✓ |
| Transfer table rows, creating missing tables | ✓ | | |
| Transfer views, materialized views, sequences and functions | ✓ | | |
| Compare and apply column defaults | ✓ | | |
| Live progress, log and history | ✓ | ✓ | ✓ |

## Backup and restore

<img src="docs/backup.jpg" alt="Local backup: connection form, finished step list and live log" width="900">

| Key | Direction | What it does |
| --- | --- | --- |
| `file_to_server` | local `.dump` → remote host | Restores a dump file into a Docker PostgreSQL on a remote server |
| `file_to_local` | local `.dump` → this machine | Restores a dump file into the PostgreSQL installed locally |
| `server_to_server` | live copy | Dumps on the source, pulls it down, restores on the target |
| `server_to_file` | remote host → local disk | Backs a remote database up to `.dump` + `.sha256` |
| `local_to_file` | this machine → local disk | Backs a local database up to `.dump` + `.sha256` |

Backup jobs are read-only. Restore jobs can drop and recreate the target database,
depending on the chosen restore mode.

- **Plan before action.** Every job produces a numbered step list first. Nothing is
  touched until you approve it. The same list is the progress bar during the run.
- **Live output.** Log lines stream to the console over Server-Sent Events, including
  the exact commands that were executed and their stdout/stderr.
- **Integrity checks.** Dumps are written in PostgreSQL custom format (`pg_dump -Fc`)
  and checksummed with SHA-256. A `.sha256` sidecar file is written next to each backup
  and verified on the way back in.
- **Maintenance window handling.** Optionally stops the application containers before
  dumping a live database, then brings them back when the job is done. Container lists
  are configured per profile.
- **Docker or direct.** PostgreSQL can live inside a container (commands run through
  `docker exec`) or be installed on the host (commands run directly). Both are supported
  for remote and local targets.
- **Safety backup.** Before a destructive restore, the current database is dumped to
  `data/backups/<name>/` so there is a way back.
- **Post-restore verification.** Table counts, `schema_migrations` version and your own
  `SQL | expected` checks are validated after the restore.
- **Profiles and history.** Hosts are stored once and reused; every run is appended to a
  local history file with its status and duration.
- **MCP server.** The same engine is exposed to AI agents as a Model Context Protocol
  server: dry-run by default, destructive calls gated behind a confirmation token, and an
  optional read-only mode that removes restore entirely.

## How it works

```
PLAN ──► approve ──► RUN ──► REPORT
                      │
                      └── events → console (CLI) / SSE (web)
```

A live copy is just a pipeline of shell steps, each one logged as it runs:

```
pg_dump -Fc ──► SHA-256 ──► transfer (SFTP or local copy) ──► DROP + CREATE ──► pg_restore ──► verify
```

A read-only backup stops at the checksum step and writes the file to disk.

## Requirements

- Python 3.10 or newer (the MCP server SDK requires it)
- [`paramiko`](https://www.paramiko.org/) for SSH, [`mcp`](https://pypi.org/project/mcp/) for the
  AI-agent server and [`psycopg`](https://www.psycopg.org/) for table transfer
- PostgreSQL client tools — `pg_dump`, `pg_restore`, `psql`, `sha256sum`
  - in Docker mode they are expected to exist inside the container
  - in direct mode they must be reachable on `PATH` (or pointed to with the profile's
    `PostgreSQL bin` field / `DBFERRY_PG_BIN`)
- For remote jobs: SSH access to the host, and permission to run `docker` on it
- **Windows only:** [Git for Windows](https://git-scm.com/download/win). Local jobs run
  their commands through `bash.exe`; the detection can be overridden with `DBFERRY_BASH`.

## Installation

```bash
git clone https://github.com/AzizARSLN/DBFerry.git
cd DBFerry
python -m pip install -r requirements.txt
```

The repository is also a standard Python package, so it can be installed into its own
environment with the `dbf` and `dbferry-mcp` entry points:

```bash
pipx install .          # or:  uv tool install .
dbf web
```

### Windows executable

To run DBFerry on a machine without Python, such as a Windows Server, build a single file:

```bat
build-exe.bat
```

It rebuilds `dist\DBFerry.exe` from the current code and opens it. The first build sets up its own
`.venv-exe` environment and needs Python 3.10+ and internet access; the finished exe needs neither.

- **Launch password.** The first build asks for the fixed part of a password. At launch the exe
  expects that part, a `+` and today's date as `DDMMYYYY`, for example `secret+31012026`. Only a
  salted hash is stored, in `exe-lock.json`, which is not committed. Change it with
  `build-exe.bat /password`.
- The password guards starting the program, not the web console that is then open on
  `127.0.0.1`. Other users logged on to the same server can reach that address while it runs.
- Profiles, history and backups are kept in a `data` folder next to the exe.
- `build-exe.bat /noopen` builds without opening. The exe also accepts the commands below, except
  `mcp`.
- The exe is not signed, so Windows may warn the first time it is opened.

## Usage

### Web console

```bash
python dbf.py web
```

Opens `http://127.0.0.1:8787` in your browser. Pick a job type from the tabs, fill in the
connection details, use **Planı Göster** to preview the steps, then **Süreci Başlat** to
run it. Everything is logged in the right-hand panel while it runs.

```bash
python dbf.py web --port 9000 --no-browser
```

### Table and object transfer

`http://127.0.0.1:8787/transfer` copies tables and other objects between two PostgreSQL
databases over direct connections. Connect to the source and target, pick a schema on each side
and an object type, select what you need and start. Progress, warnings and errors stream to the
live log.

| Type | What happens in the target |
| --- | --- |
| Table | Missing tables are created, then rows are copied |
| Default values | Column defaults are added or replaced ([details](#column-defaults)) |
| View, materialized view | Created if missing, in dependency order |
| Sequence | Created if missing; moved forward if behind the source, never back |
| Function, procedure | Created if missing |

#### Tables

- Existing target rows are never updated or deleted; rows whose key already exists are skipped.
- Each table is one transaction, and all tables are read from the same source snapshot.
- A table missing in the target is created with its columns, defaults, identity, checks, primary
  and unique keys, indexes, foreign keys, and the enum types and sequences it needs. If anything
  fails, or you cancel, that table is rolled back completely.
- Foreign keys of new tables are added after all rows are loaded. One that cannot be added is
  reported and the table keeps its data.
- Tables that cannot be copied are listed with the reason.
- Sequences are moved forward to the highest copied value.
- Approximate row counts and sizes for both sides are shown in separate source and target tabs.
  They come from the PostgreSQL catalog, so schemas with thousands of tables list quickly.
- Passwords stay in memory; only host, database and user are remembered in `data/transfer.json`.

#### Views, sequences and functions

<img src="docs/functions.jpg" alt="Functions copied to the target with a live log" width="900">

- An object that already exists with a different definition is reported, never overwritten.
- Names in the source schema are rewritten to the target schema. A function body or view that
  spells out the source schema name is flagged so you can check it.
- When something needs an object the target does not have yet, the log says what to copy first.
- Not copied: grants and ownership, triggers, row-level security policies, comments, partitioned
  tables that do not exist in the target, domains, composite types, aggregates and
  extension-owned objects.

#### Column defaults

<img src="docs/default-values.jpg" alt="Column defaults compared between source and target" width="900">

Choose **Default Değerler** (default values) as the object type to list every column that has a
default in the source, next to its current value in the target.

- Apply the ones you select to the same table and column. Existing rows are not changed.
- Sequences missing in the target are created. The last value you enter is used as is; when left
  blank it is taken from the highest value in the column.
- The target user must own the table, and needs `CREATE` on the schema to create sequences.

### Command line

```bash
python dbf.py run --spec job.json            # plan, ask for confirmation, run
python dbf.py run --spec job.json --yes      # skip the confirmation prompt
python dbf.py inspect --spec job.json        # read-only environment check
python dbf.py profiles                       # list saved hosts
python dbf.py history --limit 20             # recent runs
```

### Docker

```bash
docker build -t dbferry .
docker run --rm -i -v "$PWD/data:/data" dbferry                     # MCP server over stdio
docker run --rm -p 8787:8787 -v "$PWD/data:/data" dbferry \
  web --host 0.0.0.0 --no-browser                                   # web console
```

The image keeps its state in the `/data` volume (`DBFERRY_DATA_DIR=/data`), so profiles and
backups survive between runs. `pg_dump` / `pg_restore` still have to exist on the machine
that owns the database — the container drives them over SSH or the local shell.

### Example job spec

`run` and `inspect` take a JSON file. A backup of a local database looks like this:

```json
{
  "type": "local_to_file",
  "source_db": "appdb",
  "local_db_host": "127.0.0.1",
  "local_db_port": 5432,
  "local_db_user": "postgres",
  "local_db_password": "secret",
  "local_pg_mode": "local",
  "local_pg_bin": "C:\\Program Files\\PostgreSQL\\17\\bin",
  "local_copy_dir": ""
}
```

And a restore onto a remote server:

```json
{
  "type": "file_to_server",
  "source_dump": "C:\\backups\\appdb.dump",
  "target_profile": "a1b2c3d4",
  "target_db": "appdb",
  "mode": "replace",
  "take_safety_backup": true,
  "stop_services": true,
  "start_services": true,
  "verify": true,
  "expect_migration": "V068"
}
```

`target_profile` is the `id` of a saved profile (see `python dbf.py profiles`). Leave
`local_copy_dir` empty to write backups under `data/backups/<database>/`.

## AI agents (MCP)

DBFerry also runs as a [Model Context Protocol](https://modelcontextprotocol.io) server, so
an assistant such as Claude Code, Cursor or Codex can back up, transfer and verify
databases through the same plan → approve → run → verify pipeline the console uses.

```bash
python dbf.py mcp                                     # stdio (default, for local agents)
python dbf.py mcp --transport streamable-http --port 8765
python dbf.py mcp --transport sse --port 8765
```

The server speaks the same `data/` directory as the CLI: profiles are read from
`data/profiles.json` and job history is appended to `data/history.jsonl`.

### Registering the server

The server is started by the client, so a full clone is not required — point the client at
the `mcp` subcommand. Claude Desktop / Claude Code (`claude_desktop_config.json` or
`.mcp.json`):

```json
{
  "mcpServers": {
    "dbferry": {
      "command": "python",
      "args": ["dbf.py", "mcp"],
      "cwd": "/absolute/path/to/DBFerry",
      "env": { "DBFERRY_DATA_DIR": "/absolute/path/to/DBFerry/data" }
    }
  }
}
```

Any `command` that runs `python dbf.py mcp` works; the `cwd` (or `DBFERRY_DATA_DIR`) is what
tells the server which profiles to load.

### Tools

| Tool | Kind | Purpose |
| --- | --- | --- |
| `db_profiles` | read | List configured profiles (never returns passwords) |
| `db_inspect` | read | Environment check: databases, size, table count, migration version, disk |
| `db_plan` | read | Step list and risk flags for a `backup` or `restore` operation |
| `db_backup` | read | Dump a database to a local `.dump` + `.sha256` |
| `db_restore` | **destructive** | Restore a dump into a target; gated by dry-run and a confirmation token |
| `db_verify` | read | Prove the result: existence, size, tables, migration version, SQL checks |
| `db_job_status` | read | Progress and recent log lines for running and finished jobs |

### Safety model

The server is built so an agent cannot destroy a database by accident:

- **Dry run is the default.** `db_restore` returns the step list and executes nothing until
  it is called with `dry_run=false`.
- **Destructive steps need a token.** With `mode="replace"` the call is rejected unless
  `confirm` equals the target database name — the agent has to echo the exact name of the
  database it is about to drop.
- **Read-only lockdown.** Setting `DBFERRY_READONLY=1` removes `db_restore` from the server
  entirely, leaving only backup and verification tools.
- **No credentials in arguments.** Connection details come from the locally stored profile;
  passwords are never tool parameters and never returned in tool results.
- **Safety backup first.** Every restore dumps the current database to
  `data/backups/<name>/` before touching it.
- **Verified transfers.** Dumps are SHA-256 checksummed on write and checked on read.

### Environment

| Variable | Default | Effect |
| --- | --- | --- |
| `DBFERRY_DATA_DIR` | `./data` | Where profiles, history and backups live |
| `DBFERRY_READONLY` | unset | `1` disables every data-changing tool |
| `DBFERRY_PG_BIN` | unset | PostgreSQL `bin` directory for direct (non-Docker) targets |
| `DBFERRY_BASH` | auto | `bash.exe` used for local jobs on Windows |

### Relation to `postgres-mcp`

The official PostgreSQL MCP servers expose a SQL connection: they run queries and let the
model reason about a schema. DBFerry's server exposes **operations**: it plans, performs and
verifies a database migration end to end, and it is deliberately unable to serve ad-hoc SQL.
Reach for a SQL-oriented server to inspect data; reach for DBFerry to move a database and
prove the move succeeded.

## Project layout

```
DBFerry/
├── dbf.py                 # CLI entry point (web, mcp, run, inspect, profiles, history)
├── pyproject.toml         # packaging metadata and console entry points
├── requirements.txt
├── build-exe.bat          # builds and opens dist\DBFerry.exe on Windows
├── Dockerfile             # container image for the web console and MCP server
└── dbf_ferry/
    ├── model.py           # ServerProfile, JobSpec, job/restore mode definitions
    ├── store.py           # profiles.json + history.jsonl
    ├── events.py          # event bus used by both the CLI and the web console
    ├── sshx.py            # SSH/SFTP layer and host key handling
    ├── localx.py          # local machine layer (drives Git Bash, mirrors the SSH API)
    ├── pg.py              # PostgreSQL operations: dump, restore, verify, docker exec
    ├── datacopy.py        # table data transfer and column defaults over direct connections
    ├── structure.py       # creates missing tables, views, sequences and functions
    ├── lock.py            # launch password of the Windows executable
    ├── jobs.py            # orchestration: plan, run, step tracking, reporting
    ├── mcp/
    │   └── server.py      # MCP server: 7 tools over stdio / SSE / streamable HTTP
    └── web/
        ├── app.py         # stdlib HTTP server + JSON/SSE API
        └── static/        # console UI (backup/restore and table transfer screens)
```

## HTTP API

The web console is a thin client over a small JSON API. It is useful for scripting too.

| Method | Endpoint | Purpose |
| --- | --- | --- |
| GET | `/api/meta` | version, job types, data directory |
| GET | `/api/profiles` | saved hosts (passwords masked) |
| POST | `/api/profiles` | create or update a profile |
| POST | `/api/profiles/delete` | remove a profile |
| POST | `/api/hostkey` | fetch an SSH host key fingerprint |
| POST | `/api/local/dbs` | connect to the local PostgreSQL and list databases |
| POST | `/api/plan` | build and return the step list for a spec |
| POST | `/api/inspect` | start a read-only environment check |
| POST | `/api/run` | start a job |
| GET | `/api/jobs/<id>/events` | Server-Sent Events stream for a running job |
| POST | `/api/jobs/<id>/cancel` | request cancellation |
| GET | `/api/history` | recent runs |
| POST | `/api/transfer/connect` | open a source or target connection and list its schemas |
| POST | `/api/transfer/disconnect` | forget a connection and its password |
| POST | `/api/transfer/objects` | list tables, defaults, views, sequences or functions |
| POST | `/api/transfer/compare` | match source objects with the target |
| POST | `/api/transfer/run` | start a transfer of the selected objects |

## Security notes

- Profiles — including SSH and database passwords — are kept in `data/profiles.json` on
  the machine running DBFerry. Passwords are currently stored in **plain text** there, so
  treat that file as a secret. It is listed in `.gitignore` and is never sent to the
  browser: the API returns masked profiles with `has_password` flags instead.
- Table transfer passwords are kept in memory only and are dropped when you disconnect or stop
  DBFerry. Host, database and user name are remembered in `data/transfer.json`.
- The web console has **no authentication** and binds to `127.0.0.1` by default. Do not
  expose it to a network you do not control.
- In `replace` mode a restore drops the target database before recreating it. Leave
  `take_safety_backup` enabled unless you have your own copy.
- The MCP server inherits these rules. `db_restore` is dry-run by default, requires
  `confirm=<database>` for `replace`, and disappears entirely when `DBFERRY_READONLY=1`.

## Notes and limitations

- Service startup waits for a container to reach `running`, not `healthy`. Stacks with
  slow dependencies are reported as soon as the container is up, so give them a moment
  before pointing traffic at the API.
- `schema_migrations` verification is skipped (with a warning) when the table does not
  exist in the configured schema.
- Local jobs on Windows need Git Bash; on Linux and macOS the system shell is used.
- Environment overrides: `DBFERRY_DATA_DIR`, `DBFERRY_READONLY`, `DBFERRY_PG_BIN`,
  `DBFERRY_BASH`.

---

## Türkçe

**Yerel web konsolu ve MCP sunucusu olan, kendi sunucunuzda çalışan PostgreSQL taşıma ve
yedekleme aracı.**

DBFerry, bir PostgreSQL veritabanını elle `pg_dump` / `pg_restore` zinciri yazmadan
başka bir ortama taşır. Genelde sorun çıkaran işleri üstlenir: servisleri doğru sırayla
durdurur, önce güvenlik yedeği alır, aktarımı SHA-256 ile doğrular, temiz bir veritabanına
geri yükler ve sonunda ne yaptığını raporlar.

Uzak makinelere SSH (Paramiko) ile, yerel makineye Git Bash üzerinden erişir. Aynı iş
tanımı hem veri merkezindeki bir sunucu hem de yanı başınızdaki PostgreSQL için çalışır.
Kurulacak bir sunucu ya da ayrı bir veritabanı yoktur.

### İş tipleri

| Anahtar | Yön | Açıklama |
| --- | --- | --- |
| `file_to_server` | yerel `.dump` → uzak sunucu | Döküm dosyasını uzaktaki Docker PostgreSQL'e geri yükler |
| `file_to_local` | yerel `.dump` → bu bilgisayar | Döküm dosyasını yereldeki PostgreSQL'e geri yükler |
| `server_to_server` | canlı kopya | Kaynakta döküm alır, indirir, hedefte geri yükler |
| `server_to_file` | uzak sunucu → yerel disk | Uzaktaki veritabanını `.dump` + `.sha256` olarak yedekler |
| `local_to_file` | bu bilgisayar → yerel disk | Yerel veritabanını `.dump` + `.sha256` olarak yedekler |

Yedekleme işleri salt okunurdur; geri yükleme işleri seçilen moda göre hedef veritabanını
silip yeniden oluşturabilir.

### Kurulum

```bash
git clone https://github.com/AzizARSLN/DBFerry.git
cd DBFerry
python -m pip install -r requirements.txt
```

Gereksinimler: Python 3.10+, `paramiko`, `mcp`, `psycopg` ve PostgreSQL istemci araçları (`pg_dump`,
`pg_restore`, `psql`). Windows'ta yerel işlemler için Git for Windows (Git Bash) gerekir.

### Windows exe

`build-exe.bat`, güncel koddan `dist\DBFerry.exe` dosyasını derler ve açar. Exe, Python kurulu
olmayan bir Windows Server'da da çalışır; `data` klasörü exe'nin yanında durur.

- Açılış şifresi: ilk derlemede belirlediğiniz sabit kısım + `+` + günün tarihi (`GGAAYYYY`).
  Değiştirmek için `build-exe.bat /password`.
- Şifre programın açılışını korur; açıkken aynı sunucuda oturumu olan diğer kullanıcılar
  `127.0.0.1` adresindeki konsola erişebilir.

### Kullanım

```bash
python dbf.py web                      # yapılandırma ekranını aç (127.0.0.1:8787)
python dbf.py run --spec job.json      # planı göster, onay iste, çalıştır
python dbf.py inspect --spec job.json  # salt okunur ortam denetimi
python dbf.py profiles                 # kayıtlı sunucular
python dbf.py history                  # iş geçmişi
python dbf.py mcp                      # MCP sunucusu (stdio) — Claude, Cursor, Codex
```

### Tablo ve nesne aktarımı

`http://127.0.0.1:8787/transfer` ekranı iki PostgreSQL veritabanı arasında seçtiğiniz
nesneleri taşır: kaynağa ve hedefe bağlanın, şemaları ve türü seçin, listeden işaretleyip başlatın.

- Hedefteki satırlar silinmez ve değiştirilmez; anahtarı zaten var olan satırlar atlanır.
- Her tablo tek işlemdir: ya tamamı aktarılır ya hiçbiri. İlerleme canlı logda görünür.
- Hedefte olmayan tablo; kolonları, anahtarları, index'leri, default değerleri ve yabancı
  anahtarlarıyla oluşturulur, sonra verisi aktarılır.
- View, materialized view, sequence ve fonksiyonlar da aktarılır. Hedefte farklı tanımla var olan
  view ve fonksiyonun üzerine yazılmaz; sequence yalnızca ileri alınır.
- Yetkiler (GRANT), tetikleyiciler ve satır güvenliği (RLS) kuralları taşınmaz.
- **Default Değerler** türü, kolonların default değerlerini karşılaştırıp hedefe uygular ve eksik
  sequence'leri oluşturur.
- Şifreler yalnızca bellekte tutulur, diske yazılmaz.

### Yapay zeka ajanları (MCP)

DBFerry aynı motoru bir [Model Context Protocol](https://modelcontextprotocol.io) sunucusu
olarak da açar; ajanlar yedekleme, taşıma ve doğrulama işlerini plan → onay → çalıştır →
doğrula akışıyla yürütür. Sunulan araçlar: `db_profiles`, `db_inspect`, `db_plan`,
`db_backup` (salt okunur), `db_restore` (yıkıcı), `db_verify`, `db_job_status`.

Güvenlik: `db_restore` varsayılan olarak yalnızca plan döndürür (`dry_run=false` gerekir),
`replace` modunda hedef veritabanı adının birebir onay belirteci olarak verilmesini ister,
`DBFERRY_READONLY=1` ayarlandığında sunucudan tamamen kaldırılır. Şifreler araç argümanı
olarak alınmaz; bağlantı bilgileri yerel profillerden okunur.

### Notlar

- Her iş önce **plan** üretir; siz onaylamadan hiçbir şey değiştirilmez. Aynı liste
  çalışma sırasında ilerleme göstergesi olarak kullanılır.
- Yedekler PostgreSQL özel formatında (`pg_dump -Fc`) alınır ve SHA-256 ile doğrulanır;
  her yedeğin yanına `.sha256` dosyası yazılır. Boş `local_copy_dir` bırakılırsa dosyalar
  `data/backups/<veritabanı>/` altına gider.
- Profiller (`data/profiles.json`) şifreleri düz metin olarak tutar; bu dosyayı gizli
  veri gibi koruyun. Sürüm kontrolüne dahil edilmez ve tarayıcıya maskelenmiş gönderilir.
- Web konsolunun kimlik doğrulaması yoktur ve varsayılan olarak `127.0.0.1` adresine
  bağlanır; dışarıya açmayın.
- `replace` modunda hedef veritabanı silinip yeniden oluşturulur; güvenlik yedeğini
  kapatmadığınızdan emin olun.

---

## Contributing

Bug reports and pull requests are welcome — please open an issue first for anything
larger than a small fix.

## License

Released under the [MIT License](LICENSE).

## Author

Aziz ARSLAN
