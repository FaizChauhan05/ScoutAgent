import json
import sqlite3
from datetime import datetime, timezone
from pathlib import Path

DB_PATH = Path(__file__).resolve().parent.parent / "scoutagent.db"


def get_conn() -> sqlite3.Connection:
    conn = sqlite3.connect(DB_PATH, check_same_thread=False)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    return conn


def init_db():
    with get_conn() as conn:
        conn.execute("""
            CREATE TABLE IF NOT EXISTS roles (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                role_title TEXT NOT NULL,
                jd_text TEXT NOT NULL,
                rubric_json TEXT NOT NULL,
                linkedin_post TEXT NOT NULL,
                concise_post TEXT NOT NULL,
                platforms_json TEXT NOT NULL,
                created_at TEXT NOT NULL
            )
        """)
        conn.execute("""
            CREATE TABLE IF NOT EXISTS evaluations (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                role_id INTEGER NOT NULL,
                filename TEXT NOT NULL,
                candidate_name TEXT,
                overall_score INTEGER,
                verdict TEXT,
                status TEXT NOT NULL DEFAULT 'queued',
                evaluation_json TEXT,
                error_msg TEXT,
                recruiter_stage TEXT NOT NULL DEFAULT 'New',
                recruiter_note TEXT DEFAULT '',
                created_at TEXT NOT NULL,
                FOREIGN KEY (role_id) REFERENCES roles (id) ON DELETE CASCADE
            )
        """)
        try:
            conn.execute("ALTER TABLE evaluations ADD COLUMN recruiter_stage TEXT NOT NULL DEFAULT 'New'")
        except sqlite3.OperationalError:
            pass
        try:
            conn.execute("ALTER TABLE evaluations ADD COLUMN recruiter_note TEXT DEFAULT ''")
        except sqlite3.OperationalError:
            pass
        conn.commit()


def create_role(jd_text: str, role_package: dict) -> int:
    now = datetime.now(timezone.utc).isoformat()
    rubric = role_package["rubric"]
    concise = role_package.get("concise_job_board_post") or role_package.get("concise_job_post") or ""
    with get_conn() as conn:
        cur = conn.execute(
            """
            INSERT INTO roles (role_title, jd_text, rubric_json, linkedin_post, concise_post, platforms_json, created_at)
            VALUES (?, ?, ?, ?, ?, ?, ?)
            """,
            (
                rubric["role_title"],
                jd_text,
                json.dumps(rubric),
                role_package.get("linkedin_post", ""),
                concise,
                json.dumps(role_package.get("recommended_platforms", [])),
                now,
            ),
        )
        conn.commit()
        return cur.lastrowid


def list_roles() -> list[dict]:
    with get_conn() as conn:
        rows = conn.execute(
            """
            SELECT r.*, COUNT(e.id) AS candidate_count
            FROM roles r
            LEFT JOIN evaluations e ON e.role_id = r.id
            GROUP BY r.id
            ORDER BY r.id DESC
            """
        ).fetchall()
    return [
        {
            "id": row["id"],
            "role_title": row["role_title"],
            "rubric": json.loads(row["rubric_json"]),
            "linkedin_post": row["linkedin_post"],
            "concise_job_board_post": row["concise_post"],
            "recommended_platforms": json.loads(row["platforms_json"]),
            "candidate_count": row["candidate_count"],
            "created_at": row["created_at"],
        }
        for row in rows
    ]


def get_role(role_id: int) -> dict | None:
    with get_conn() as conn:
        row = conn.execute("SELECT * FROM roles WHERE id = ?", (role_id,)).fetchone()
    if not row:
        return None
    return {
        "id": row["id"],
        "role_title": row["role_title"],
        "jd_text": row["jd_text"],
        "rubric": json.loads(row["rubric_json"]),
        "linkedin_post": row["linkedin_post"],
        "concise_job_board_post": row["concise_post"],
        "recommended_platforms": json.loads(row["platforms_json"]),
        "created_at": row["created_at"],
    }


def create_application(role_id: int, filename: str) -> int:
    now = datetime.now(timezone.utc).isoformat()
    with get_conn() as conn:
        cur = conn.execute(
            """
            INSERT INTO evaluations (role_id, filename, status, created_at)
            VALUES (?, ?, 'queued', ?)
            """,
            (role_id, filename, now),
        )
        conn.commit()
        return cur.lastrowid


def set_application_status(eval_id: int, status: str, error_msg: str | None = None):
    with get_conn() as conn:
        conn.execute(
            "UPDATE evaluations SET status = ?, error_msg = ? WHERE id = ?",
            (status, error_msg, eval_id),
        )
        conn.commit()


def save_evaluation_result(eval_id: int, evaluation: dict):
    with get_conn() as conn:
        conn.execute(
            """
            UPDATE evaluations
            SET candidate_name = ?,
                overall_score = ?,
                verdict = ?,
                status = 'completed',
                evaluation_json = ?,
                error_msg = NULL
            WHERE id = ?
            """,
            (
                evaluation.get("candidate_name", ""),
                evaluation.get("overall_score", 0),
                evaluation.get("verdict", "Human Review"),
                json.dumps(evaluation),
                eval_id,
            ),
        )
        conn.commit()


def update_evaluation_stage(eval_id: int, stage: str, note: str | None = None) -> bool:
    with get_conn() as conn:
        if note is None:
            cur = conn.execute(
                "UPDATE evaluations SET recruiter_stage = ? WHERE id = ?",
                (stage, eval_id),
            )
        else:
            cur = conn.execute(
                "UPDATE evaluations SET recruiter_stage = ?, recruiter_note = ? WHERE id = ?",
                (stage, note, eval_id),
            )
        conn.commit()
        return cur.rowcount > 0


def delete_role(role_id: int) -> bool:
    with get_conn() as conn:
        conn.execute("PRAGMA foreign_keys = ON")
        conn.execute("DELETE FROM evaluations WHERE role_id = ?", (role_id,))
        cur = conn.execute("DELETE FROM roles WHERE id = ?", (role_id,))
        conn.commit()
        return cur.rowcount > 0


def delete_evaluation(eval_id: int) -> bool:
    with get_conn() as conn:
        cur = conn.execute("DELETE FROM evaluations WHERE id = ?", (eval_id,))
        conn.commit()
        return cur.rowcount > 0


def list_candidates_for_role(role_id: int) -> list[dict]:
    with get_conn() as conn:
        rows = conn.execute(
            """
            SELECT * FROM evaluations
            WHERE role_id = ?
            ORDER BY
                CASE status
                    WHEN 'completed' THEN 1
                    WHEN 'processing' THEN 2
                    WHEN 'queued' THEN 3
                    ELSE 4
                END,
                COALESCE(overall_score, -1) DESC,
                id DESC
            """,
            (role_id,),
        ).fetchall()
    out = []
    for row in rows:
        item = {
            "id": row["id"],
            "role_id": row["role_id"],
            "filename": row["filename"],
            "status": row["status"],
            "error_msg": row["error_msg"],
            "created_at": row["created_at"],
        }
        if row["evaluation_json"]:
            item.update(json.loads(row["evaluation_json"]))
        else:
            item.update({
                "candidate_name": row["filename"],
                "overall_score": 0,
                "verdict": row["status"].capitalize(),
                "one_line_summary": "Waiting for background screening worker..." if row["status"] == "queued" else "Evaluating resume against role rubric...",
            })
        item["recruiter_stage"] = row["recruiter_stage"] or "New"
        item["recruiter_note"] = row["recruiter_note"] or ""
        out.append(item)
    return out