from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import sqlite3
import sys
import urllib.error
import urllib.request
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from pathlib import Path
import yaml

BANKED_JSON_RE = re.compile(r"^3_([a-z0-9]+(?:-[a-z0-9]+)*)_(bs|ma)\.json$")

# Exit codes aligned with moirai / lolth contract
RC_OK = 0
RC_STAGE_FAIL = 1
RC_USAGE = 2
RC_CADENCE_HOLD = 11
RC_QUEUE_EMPTY = 12
RC_CONFIG_MISSING = 20
RC_SCHEMA_INVALID = 21
RC_DB_FAULT = 22

TELEMETRY_DDL = """
CREATE TABLE IF NOT EXISTS publish_ledger (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    filename TEXT NOT NULL,
    precursor_id TEXT NOT NULL,
    dest TEXT NOT NULL,
    payload_sha256 TEXT NOT NULL,
    status TEXT NOT NULL,            -- 'dispatched' | 'failed' | 'dry_run'
    remote_post_id TEXT,
    remote_uri TEXT,
    http_status INTEGER,
    error_reason TEXT,
    recorded_at_utc TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_ledger_dest_status_time
    ON publish_ledger (dest, status, recorded_at_utc);
"""


@dataclass(frozen=True)
class BankedFile:
    path: Path
    precursor_id: str
    dest: str  # "bs" | "ma"


def utc_now() -> datetime:
    return datetime.now(timezone.utc)


def sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def parse_banked_name(path: Path) -> BankedFile:
    m = BANKED_JSON_RE.match(path.name)
    if not m:
        raise ValueError(
            f"Filename '{path.name}' violates 3_<precursor_id>_(bs|ma).json (no underscores in precursor_id)"
        )
    return BankedFile(path=path, precursor_id=m.group(1), dest=m.group(2))


def atomic_write_json(target: Path, payload: dict) -> None:
    tmp = target.parent / f".tmp.{target.name}.{os.getpid()}"
    tmp.write_text(json.dumps(payload, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    os.replace(tmp, target)


def quarantine_file(
    failed_dir: Path,
    src: Path,
    dest_code: str | None,
    precursor_id: str | None,
    digest: str,
    reason: str,
    http_status: int | None = None,
    exit_code: int = RC_SCHEMA_INVALID,
) -> None:
    failed_dir.mkdir(parents=True, exist_ok=True)
    err_meta = {
        "failed_at_utc": utc_now().isoformat(),
        "precursor_id": precursor_id,
        "dest": dest_code,
        "exit_code": exit_code,
        "http_status": http_status,
        "payload_sha256": digest,
        "reason": reason,
    }
    atomic_write_json(failed_dir / f"{src.name}.err.json", err_meta)
    os.replace(src, failed_dir / src.name)


def init_db(db_path: Path) -> sqlite3.Connection:
    try:
        db_path.parent.mkdir(parents=True, exist_ok=True)
        conn = sqlite3.connect(str(db_path), timeout=10.0)
        conn.execute("PRAGMA journal_mode=WAL;")
        conn.execute("PRAGMA busy_timeout=10000;")
        conn.executescript(TELEMETRY_DDL)
        conn.commit()
        return conn
    except sqlite3.Error as exc:
        raise RuntimeError(f"SQLite telemetry init error: {exc}") from exc


def record_ledger(
    conn: sqlite3.Connection,
    filename: str,
    precursor_id: str,
    dest: str,
    digest: str,
    status: str,
    remote_post_id: str | None = None,
    remote_uri: str | None = None,
    http_status: int | None = None,
    error_reason: str | None = None,
) -> None:
    conn.execute(
        """
        INSERT INTO publish_ledger (
            filename, precursor_id, dest, payload_sha256, status,
            remote_post_id, remote_uri, http_status, error_reason, recorded_at_utc
        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        """,
        (
            filename,
            precursor_id,
            dest,
            digest,
            status,
            remote_post_id,
            remote_uri,
            http_status,
            error_reason,
            utc_now().isoformat(),
        ),
    )
    conn.commit()


def check_cadence(conn: sqlite3.Connection, dest: str, min_gap_sec: int, daily_cap: int) -> tuple[bool, str]:
    now = utc_now()
    rows = conn.execute(
        """
        SELECT recorded_at_utc FROM publish_ledger
        WHERE dest = ? AND status = 'dispatched'
        ORDER BY id DESC LIMIT 200
        """,
        (dest,),
    ).fetchall()

    if not rows:
        return True, "ok"

    latest_dt = datetime.fromisoformat(rows[0][0])
    elapsed = (now - latest_dt).total_seconds()
    if elapsed < min_gap_sec:
        return False, f"cooldown active for {dest}: {int(elapsed)}s < {min_gap_sec}s"

    cutoff_24h = now - timedelta(hours=24)
    count_24h = sum(1 for (ts_str,) in rows if datetime.fromisoformat(ts_str) >= cutoff_24h)
    if count_24h >= daily_cap:
        return False, f"daily cap reached for {dest}: {count_24h}/{daily_cap} in 24h"

    return True, "ok"


def validate_payload_schema(data: object, dest: str) -> str:
    if not isinstance(data, dict):
        raise ValueError("Payload root must be a JSON object")
    text = data.get("text")
    if not isinstance(text, str) or not text.strip():
        raise ValueError("Payload missing non-empty 'text' string")
    if dest == "bs" and len(text) > 300:
        raise ValueError(f"Bluesky text exceeds 300 chars ({len(text)})")
    if dest == "ma" and len(text) > 500:
        raise ValueError(f"Mastodon text exceeds 500 chars ({len(text)})")
    return text.strip()


def post_json(url: str, payload: dict, headers: dict[str, str]) -> tuple[int, dict]:
    req = urllib.request.Request(
        url=url,
        data=json.dumps(payload).encode("utf-8"),
        headers={"Content-Type": "application/json", **headers},
        method="POST",
    )
    try:
        with urllib.request.urlopen(req, timeout=20) as resp:
            body = json.loads(resp.read().decode("utf-8") or "{}")
            return resp.status, body
    except urllib.error.HTTPError as exc:
        err_body = exc.read().decode("utf-8", errors="replace")
        raise RuntimeError(f"HTTP {exc.code}: {err_body}") from exc
    except urllib.error.URLError as exc:
        raise RuntimeError(f"Network error: {exc.reason}") from exc


def dispatch_bs(text: str, creds: dict) -> tuple[str, str | None, int]:
    bs_cfg = creds.get("bluesky") or {}
    service = bs_cfg.get("service_url", "https://bsky.social").rstrip("/")
    handle = bs_cfg.get("handle")
    app_password = bs_cfg.get("app_password")
    if not handle or not app_password:
        raise RuntimeError("Missing bluesky.handle or bluesky.app_password in api_credentials.yml")

    _, session = post_json(
        f"{service}/xrpc/com.atproto.server.createSession",
        {"identifier": handle, "password": app_password},
        headers={},
    )
    did = session["did"]
    jwt = session["accessJwt"]

    now_iso = utc_now().strftime("%Y-%m-%dT%H:%M:%SZ")
    status, created = post_json(
        f"{service}/xrpc/com.atproto.repo.createRecord",
        {
            "repo": did,
            "collection": "app.bsky.feed.post",
            "record": {
                "$type": "app.bsky.feed.post",
                "text": text,
                "createdAt": now_iso,
            },
        },
        headers={"Authorization": f"Bearer {jwt}"},
    )
    uri = created.get("uri", "")
    rkey = uri.rsplit("/", 1)[-1] if "/" in uri else uri
    return rkey, uri, status


def dispatch_ma(text: str, creds: dict) -> tuple[str, str | None, int]:
    ma_cfg = creds.get("mastodon") or {}
    instance = (ma_cfg.get("instance_url") or "").rstrip("/")
    token = ma_cfg.get("access_token")
    if not instance or not token:
        raise RuntimeError("Missing mastodon.instance_url or mastodon.access_token in api_credentials.yml")

    status, created = post_json(
        f"{instance}/api/v1/statuses",
        {"status": text},
        headers={"Authorization": f"Bearer {token}"},
    )
    post_id = str(created.get("id", ""))
    url = created.get("url")
    return post_id, url, status


def main() -> int:
    parser = argparse.ArgumentParser(prog="publish")
    parser.add_argument("--data-root", type=Path, default=Path("/home/kuro/data"))
    parser.add_argument("--platform", choices=["all", "bs", "ma"], default="all")
    parser.add_argument("--min-gap-sec", type=int, default=900)
    parser.add_argument("--daily-cap", type=int, default=4)
    parser.add_argument("--dry-run", action="store_true")
    args = parser.parse_args()

    platform_filter = args.platform.lower()
    creds_path = args.data_root / "api_credentials.yml"
    ready_dir = args.data_root / "depot" / "ready"
    dispatched_dir = args.data_root / "depot" / "dispatched"
    failed_dir = args.data_root / "depot" / "failed"
    telemetry_db = args.data_root / "telemetry.db"

    if not creds_path.is_file() and not args.dry_run:
        print(f"Missing credentials file: {creds_path}", file=sys.stderr)
        return RC_CONFIG_MISSING

    for d in (ready_dir, dispatched_dir, failed_dir):
        d.mkdir(parents=True, exist_ok=True)

    try:
        conn = init_db(telemetry_db)
    except RuntimeError as exc:
        print(str(exc), file=sys.stderr)
        return RC_DB_FAULT

    creds: dict = {}
    if creds_path.is_file():
        creds = yaml.safe_load(creds_path.read_text(encoding="utf-8")) or {}

    candidates = sorted(ready_dir.glob("3_*.json"))
    eligible: list[BankedFile] = []

    for p in candidates:
        raw_bytes = p.read_bytes()
        digest = sha256_bytes(raw_bytes)
        try:
            parsed = parse_banked_name(p)
        except ValueError as exc:
            quarantine_file(failed_dir, p, None, None, digest, str(exc), exit_code=RC_SCHEMA_INVALID)
            record_ledger(conn, p.name, "unknown", "unknown", digest, "failed", error_reason=str(exc))
            continue

        if platform_filter != "all" and parsed.dest != platform_filter:
            continue

        try:
            obj = json.loads(raw_bytes.decode("utf-8"))
            validate_payload_schema(obj, parsed.dest)
        except Exception as exc:
            quarantine_file(
                failed_dir, p, parsed.dest, parsed.precursor_id, digest, str(exc), exit_code=RC_SCHEMA_INVALID
            )
            record_ledger(
                conn, p.name, parsed.precursor_id, parsed.dest, digest, "failed", error_reason=str(exc)
            )
            continue

        eligible.append(parsed)

    if not eligible:
        return RC_QUEUE_EMPTY

    held_any = False
    for item in eligible:
        allowed, reason = check_cadence(conn, item.dest, args.min_gap_sec, args.daily_cap)
        if not allowed:
            held_any = True
            continue

        raw_bytes = item.path.read_bytes()
        digest = sha256_bytes(raw_bytes)
        text = validate_payload_schema(json.loads(raw_bytes.decode("utf-8")), item.dest)

        if args.dry_run:
            record_ledger(conn, item.path.name, item.precursor_id, item.dest, digest, "dry_run")
            print(f"[DRY-RUN] would publish {item.path.name} -> {item.dest} ({len(text)} chars)")
            continue

        try:
            if item.dest == "bs":
                post_id, uri, http_status = dispatch_bs(text, creds)
            else:
                post_id, uri, http_status = dispatch_ma(text, creds)

            receipt = {
                "filename": item.path.name,
                "precursor_id": item.precursor_id,
                "dest": item.dest,
                "payload_sha256": digest,
                "remote_post_id": post_id,
                "remote_uri": uri,
                "http_status": http_status,
                "dispatched_at_utc": utc_now().isoformat(),
            }
            atomic_write_json(dispatched_dir / f"{item.path.name}.receipt.json", receipt)
            os.replace(item.path, dispatched_dir / item.path.name)
            record_ledger(
                conn,
                item.path.name,
                item.precursor_id,
                item.dest,
                digest,
                "dispatched",
                remote_post_id=post_id,
                remote_uri=uri,
                http_status=http_status,
            )
            print(f"[DISPATCHED] {item.path.name} -> {item.dest} id={post_id}")
        except Exception as exc:
            quarantine_file(
                failed_dir,
                item.path,
                item.dest,
                item.precursor_id,
                digest,
                str(exc),
                exit_code=RC_STAGE_FAIL,
            )
            record_ledger(
                conn,
                item.path.name,
                item.precursor_id,
                item.dest,
                digest,
                "failed",
                error_reason=str(exc),
            )
            print(f"[FAILED] {item.path.name} -> {exc}", file=sys.stderr)
            return RC_STAGE_FAIL

    if args.dry_run:
        return RC_OK
    if held_any:
        return RC_CADENCE_HOLD
    return RC_OK


if __name__ == "__main__":
    sys.exit(main())