# asu-wind-collector

## Run & dev

```bash
uv run server.py               # TCP collector on 21345 + dashboard on 8790
uv run server.py --port 9999   # TCP on 9999, dashboard on 8790
uv run export_csv.py            # prints CSV to stdout
uv run export_csv.py -o out.csv
uv run collect                # same as server.py (project script entry)
```

No deps needed — stdlib only. Dev dep `watchfiles` installed via `uv sync`.

## Project structure

- `server.py` — TCP collector, sync `main()` wrapper around `async def main_async()`
- `database.py` — SQLite with WAL mode, creates `data.db` in project root (gitignored)
- `export_csv.py` — reads `data.db`, writes CSV with iso timestamps and hex data
- `dashboard.py` — HTTP server on port 8790 with realtime dashboard (SSE + charts)
- `dashboard.html` — single-page dashboard UI
- `dev.sh` — `watchfiles` wrapper, auto-restarts on file changes (may race on port, `reuse_address=True` set)

## Schema

```sql
raw_data (id INTEGER PK, received_at INTEGER unix_ts, data BLOB)
```

## Repo & deploy

- `git@github.com:belsabbagh/asu-wind-tcp-collector.git`
- Remote target: `belal@192.168.1.92` pass `0000`, `~/projects/asu-wind-collector`
- No tests, no CI, no lint config
