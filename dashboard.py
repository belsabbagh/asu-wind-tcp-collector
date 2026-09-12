import argparse
import json
import os
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import urlparse, parse_qs

from database import DB_PATH, get_connection

HOST = "0.0.0.0"
DEFAULT_PORT = 8790

FIELD_NAMES = [
    "prefix", "targetPitch", "currentRPM", "currentPower", "maxPower",
    "systemHomed", "brakeStatus", "isAutoMode", "currentWindSpeed",
    "currentVoltage", "currentCurrent",
]

CACHE_TTL = 5

class _Cache:
    def __init__(self, ttl):
        self._ttl = ttl
        self._data = {}
        self._ts = 0

    def get(self, key):
        if self._ts and (time.time() - self._ts) < self._ttl:
            return self._data.get(key)
        return None

    def set(self, key, val):
        self._data[key] = val
        self._ts = time.time()


stats_cache = _Cache(CACHE_TTL)
chart_cache = _Cache(CACHE_TTL * 2)


def parse_data(data: bytes) -> dict:
    try:
        text = data.decode("utf-8", errors="replace").strip()
    except Exception:
        return {}
    parts = [p.strip() for p in text.split(",")]
    if len(parts) < 11:
        return {}
    result = {"prefix": parts[0]}
    try:
        result["targetPitch"] = float(parts[1])
        result["currentRPM"] = float(parts[2])
        result["currentPower"] = float(parts[3])
        result["maxPower"] = float(parts[4])
        result["systemHomed"] = int(parts[5])
        result["brakeStatus"] = int(parts[6])
        result["isAutoMode"] = int(parts[7])
        result["currentWindSpeed"] = float(parts[8])
        result["currentVoltage"] = float(parts[9])
        result["currentCurrent"] = float(parts[10])
    except (ValueError, IndexError):
        return {}
    return result


with open(os.path.join(os.path.dirname(__file__), "dashboard.html")) as f:
    HTML = f.read()


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Realtime dashboard server")
    parser.add_argument(
        "--port", type=int, default=DEFAULT_PORT, help=f"Port to listen on (default: {DEFAULT_PORT})"
    )
    return parser.parse_args()


def get_stats() -> dict:
    cached = stats_cache.get("stats")
    if cached is not None:
        return cached
    conn = get_connection()
    row = conn.execute(
        "SELECT count(*), min(received_at), max(received_at) FROM raw_data"
    ).fetchone()
    conn.close()
    total = row[0] or 0
    oldest = row[1] or 0
    newest = row[2] or 0
    db_size = os.path.getsize(DB_PATH) if DB_PATH.exists() else 0
    db_size_str = (
        f"{db_size / 1024:.1f} KB" if db_size < 1024 * 1024
        else f"{db_size / (1024 * 1024):.1f} MB"
    )
    now = int(time.time())
    elapsed = max(newest - oldest, 1) if newest and oldest else 1
    rate = total / elapsed if elapsed else 0
    result = {"total": total, "rate": rate, "db_size": db_size_str}
    stats_cache.set("stats", result)
    return result


def get_recent_data(limit=20, offset=0) -> list:
    conn = get_connection()
    rows = conn.execute(
        "SELECT id, received_at, data, length(data) as data_len "
        "FROM raw_data ORDER BY id DESC LIMIT ? OFFSET ?",
        (limit, offset),
    ).fetchall()
    conn.close()
    result = []
    for row_id, ts, data, data_len in rows:
        parsed = parse_data(data) if isinstance(data, bytes) else {}
        result.append({
            "id": row_id, "received_at": ts,
            "data": data.decode(errors="replace") if isinstance(data, bytes) else str(data),
            "data_len": data_len, **parsed,
        })
    return result


def get_latest_parsed() -> dict:
    conn = get_connection()
    row = conn.execute(
        "SELECT id, received_at, data FROM raw_data ORDER BY id DESC LIMIT 1"
    ).fetchone()
    conn.close()
    if not row:
        return {}
    row_id, ts, data = row
    parsed = parse_data(data) if isinstance(data, bytes) else {}
    parsed["id"] = row_id
    parsed["received_at"] = ts
    parsed["received_at_iso"] = time.strftime("%Y-%m-%dT%H:%M:%S", time.gmtime(ts))
    return parsed


def get_chart_data(interval_seconds=60, buckets=30) -> dict:
    cached = chart_cache.get("chart")
    if cached is not None:
        return cached
    conn = get_connection()
    rows = conn.execute(
        "SELECT received_at, length(data) FROM raw_data ORDER BY received_at DESC LIMIT 500"
    ).fetchall()
    conn.close()
    if not rows:
        result = {"labels": [], "msg_counts": [], "avg_sizes": []}
        chart_cache.set("chart", result)
        return result

    now_ts = int(time.time())
    bucket_data = {}
    for ts, size in rows:
        bucket = (now_ts - ts) // interval_seconds
        if bucket not in bucket_data:
            bucket_data[bucket] = {"count": 0, "total_size": 0}
        bucket_data[bucket]["count"] += 1
        bucket_data[bucket]["total_size"] += size

    labels = []
    msg_counts = []
    avg_sizes = []
    for i in range(buckets):
        labels.append(f"-{i * interval_seconds}s")
        if i in bucket_data:
            d = bucket_data[i]
            msg_counts.append(d["count"])
            avg_sizes.append(d["total_size"] / d["count"])
        else:
            msg_counts.append(0)
            avg_sizes.append(0)

    labels.reverse()
    msg_counts.reverse()
    avg_sizes.reverse()
    result = {"labels": labels, "msg_counts": msg_counts, "avg_sizes": avg_sizes}
    chart_cache.set("chart", result)
    return result


def get_combined_state(last_id=0) -> dict:
    latest = get_latest_parsed()
    if latest and "id" in latest and latest["id"] <= last_id:
        return {"changed": False}
    stats = get_stats()
    return {"changed": True, "latest": latest, "stats": stats}


class DashboardHandler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.0"

    def log_message(self, format, *args):
        pass

    def do_GET(self):
        parsed = urlparse(self.path)
        path = parsed.path

        if path == "/events":
            self.handle_sse()
        elif path == "/api/stats":
            self.handle_json(get_stats())
        elif path == "/api/data":
            qs = parse_qs(parsed.query)
            limit = int(qs.get("limit", ["20"])[0])
            offset = int(qs.get("offset", ["0"])[0])
            self.handle_json(get_recent_data(limit, offset))
        elif path == "/api/chart":
            self.handle_json(get_chart_data())
        elif path == "/api/latest":
            self.handle_json(get_latest_parsed())
        elif path == "/api/state":
            qs = parse_qs(parsed.query)
            last_id = int(qs.get("last_id", ["0"])[0])
            self.handle_json(get_combined_state(last_id))
        else:
            self.handle_index()

    def handle_index(self):
        body = HTML.encode()
        self.send_response(200)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def handle_json(self, data: dict):
        body = json.dumps(data).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def handle_sse(self):
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream")
        self.send_header("Cache-Control", "no-cache")
        self.send_header("Connection", "close")
        self.end_headers()
        self.wfile.flush()

        last_id = 0
        qs = parse_qs(urlparse(self.path).query)
        if "last_id" in qs:
            last_id = int(qs["last_id"][0])

        conn = get_connection()
        try:
            while True:
                try:
                    rows = conn.execute(
                        "SELECT id, received_at, data FROM raw_data WHERE id > ? ORDER BY id ASC",
                        (last_id,),
                    ).fetchall()

                    for row_id, ts, data in rows:
                        parsed = parse_data(data) if isinstance(data, bytes) else {}
                        payload = json.dumps({
                            "id": row_id, "received_at": ts,
                            "received_at_iso": time.strftime("%Y-%m-%dT%H:%M:%S", time.gmtime(ts)),
                            **parsed,
                        })
                        self.wfile.write(f"data: {payload}\n\n".encode())
                        self.wfile.flush()
                        last_id = row_id

                    time.sleep(0.5)
                except (BrokenPipeError, ConnectionResetError):
                    break
                except Exception:
                    time.sleep(0.5)
        finally:
            conn.close()


def main() -> None:
    args = parse_args()
    server = ThreadingHTTPServer((HOST, args.port), DashboardHandler)
    print(f"Dashboard serving on http://{HOST}:{args.port}")
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("\nShutting down dashboard...")
    finally:
        server.server_close()


if __name__ == "__main__":
    main()
