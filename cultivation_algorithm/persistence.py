import sqlite3
import json
from pathlib import Path
from typing import Dict, Any, List


def ensure_db(db_path: str):
    p = Path(db_path)
    p.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(db_path)
    try:
        cur = conn.cursor()
        cur.execute(
            """
            CREATE TABLE IF NOT EXISTS records (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                created_at TEXT DEFAULT CURRENT_TIMESTAMP,
                payload_json TEXT NOT NULL
            )
            """
        )
        conn.commit()
    finally:
        conn.close()


def save_record_to_sqlite(rec: Dict[str, Any], db_path: str) -> int:
    """Save a record (as JSON) to sqlite and return inserted row id."""
    ensure_db(db_path)
    conn = sqlite3.connect(db_path)
    try:
        cur = conn.cursor()
        payload_json = json.dumps(rec, ensure_ascii=False, default=str)
        cur.execute("INSERT INTO records (payload_json) VALUES (?)", (payload_json,))
        conn.commit()
        return cur.lastrowid
    finally:
        conn.close()


def read_all_records(db_path: str) -> List[Dict[str, Any]]:
    """Read all records back and return as list of dicts."""
    if not Path(db_path).exists():
        return []
    conn = sqlite3.connect(db_path)
    try:
        cur = conn.cursor()
        cur.execute("SELECT id, created_at, payload_json FROM records ORDER BY id")
        rows = cur.fetchall()
        result = []
        for r in rows:
            id_, created_at, payload_json = r
            try:
                payload = json.loads(payload_json)
            except Exception:
                payload = payload_json
            result.append({"id": id_, "created_at": created_at, "payload": payload})
        return result
    finally:
        conn.close()

