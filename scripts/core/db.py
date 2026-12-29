"""SQLite storage layer, automatic backup manager, and Phase-2 JSON snapshot exporter."""

from __future__ import annotations

import json
import shutil
import sqlite3
import uuid
from datetime import date, datetime
from pathlib import Path
from typing import Any

from .config import (
    BACKUPS_DIR,
    EXPORTS_DIR,
    JST,
    ensure_dirs,
    get_db_path,
    load_schedule_rules,
    now_jst,
)

def format_minutes_ja(minutes: int) -> str:
    """Format minutes into natural Japanese duration (e.g. 45分, 1時間30分, 2時間)."""
    m = max(0, int(minutes))
    if m < 60:
        return f"{m}分"
    h, rem = divmod(m, 60)
    return f"{h}時間" if rem == 0 else f"{h}時間{rem}分"


def format_minutes_detail(minutes: int) -> str:
    """Format minutes with hour conversion when >= 60 (e.g. 150分 / 2時間30分)."""
    m = max(0, int(minutes))
    if m < 60:
        return f"{m}分"
    return f"{m}分 / {format_minutes_ja(m)}"


SCHEMA_SQL = """
PRAGMA foreign_keys = ON;

CREATE TABLE IF NOT EXISTS tasks (
    id TEXT PRIMARY KEY,
    dedupe_hash TEXT UNIQUE NOT NULL,
    notion_page_id TEXT,
    title TEXT NOT NULL,
    item_type TEXT NOT NULL CHECK(item_type IN ('タスク', '勉強テーマ')),
    category TEXT NOT NULL,
    subcategory TEXT,
    due_at TEXT,
    due_ambiguous INTEGER NOT NULL DEFAULT 0,
    estimated_pomodoros INTEGER NOT NULL DEFAULT 2,
    completed_pomodoros INTEGER NOT NULL DEFAULT 0,
    estimated_minutes INTEGER NOT NULL DEFAULT 45,
    completed_minutes INTEGER NOT NULL DEFAULT 0,
    volume_note TEXT NOT NULL DEFAULT '',
    priority TEXT NOT NULL DEFAULT '中' CHECK(priority IN ('高', '中', '低')),
    status TEXT NOT NULL DEFAULT '未着手' CHECK(status IN ('未着手', '進行中', '完了', '保留')),
    study_method TEXT NOT NULL DEFAULT '',
    reminders_json TEXT NOT NULL DEFAULT '[]',
    source TEXT NOT NULL DEFAULT 'Antigravity',
    source_ref TEXT,
    raw_input TEXT NOT NULL DEFAULT '',
    notion_archived INTEGER NOT NULL DEFAULT 0,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS daily_plans (
    id TEXT PRIMARY KEY,
    mission_key TEXT UNIQUE NOT NULL,
    plan_date TEXT NOT NULL,
    task_id TEXT NOT NULL REFERENCES tasks(id),
    notion_page_id TEXT,
    allocated_pomodoros INTEGER NOT NULL DEFAULT 0,
    allocated_minutes INTEGER NOT NULL,
    completed_pomodoros INTEGER NOT NULL DEFAULT 0,
    completed_minutes INTEGER NOT NULL DEFAULT 0,
    is_first_step INTEGER NOT NULL DEFAULT 0,
    study_guide TEXT NOT NULL DEFAULT '',
    status TEXT NOT NULL DEFAULT '予定'
        CHECK(status IN ('予定', '進行中', '完了', '一部残し', '翌日繰越')),
    carryover_count INTEGER NOT NULL DEFAULT 0,
    adjustment_reason TEXT NOT NULL DEFAULT '',
    plan_origin TEXT NOT NULL DEFAULT 'auto'
        CHECK(plan_origin IN ('user_locked', 'auto', 'optional')),
    user_goal_note TEXT NOT NULL DEFAULT '',
    lock_order INTEGER NOT NULL DEFAULT 0,
    notion_archived INTEGER NOT NULL DEFAULT 0,
    updated_at TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_daily_plans_date ON daily_plans(plan_date);
CREATE INDEX IF NOT EXISTS idx_daily_plans_task ON daily_plans(task_id);

CREATE TABLE IF NOT EXISTS calendar_events (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    uid TEXT NOT NULL,
    recurrence_id TEXT NOT NULL DEFAULT '',
    calendar_name TEXT NOT NULL DEFAULT 'iPhone',
    summary TEXT NOT NULL,
    start_at TEXT NOT NULL,
    end_at TEXT NOT NULL,
    all_day INTEGER NOT NULL DEFAULT 0,
    source_type TEXT NOT NULL DEFAULT 'ics',
    source_key TEXT NOT NULL DEFAULT '',
    fetched_at TEXT NOT NULL,
    UNIQUE(uid, recurrence_id, start_at)
);

CREATE INDEX IF NOT EXISTS idx_calendar_events_start ON calendar_events(start_at);

CREATE TABLE IF NOT EXISTS daily_availability (
    plan_date TEXT PRIMARY KEY,
    busy_minutes INTEGER NOT NULL DEFAULT 0,
    fixed_blocked_minutes INTEGER NOT NULL DEFAULT 0,
    available_minutes INTEGER NOT NULL DEFAULT 0,
    available_pomodoros INTEGER NOT NULL DEFAULT 0,
    free_slots_json TEXT NOT NULL DEFAULT '[]',
    busy_summary_json TEXT NOT NULL DEFAULT '[]',
    computed_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS intake_logs (
    id TEXT PRIMARY KEY,
    source TEXT NOT NULL,
    source_ref TEXT,
    raw_text TEXT NOT NULL,
    status TEXT NOT NULL CHECK(status IN ('registered', 'duplicate', 'pending_clarification', 'resolved')),
    task_id TEXT,
    parsed_payload_json TEXT NOT NULL DEFAULT '{}',
    clarification_question TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_intake_source_ref ON intake_logs(source, source_ref);

CREATE TABLE IF NOT EXISTS notification_logs (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    slot TEXT NOT NULL,
    target_date TEXT NOT NULL,
    channel TEXT NOT NULL,
    dry_run INTEGER NOT NULL DEFAULT 0,
    payload_preview TEXT NOT NULL DEFAULT '',
    sent_at TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_notification_slot_date
    ON notification_logs(slot, target_date, channel, dry_run);

CREATE TABLE IF NOT EXISTS study_hub_nodes (
    id TEXT PRIMARY KEY,
    node_type TEXT NOT NULL CHECK(node_type IN ('hub', 'term', 'subject')),
    node_key TEXT UNIQUE NOT NULL,
    parent_node_id TEXT,
    term_name TEXT NOT NULL DEFAULT '',
    title TEXT NOT NULL,
    notion_page_id TEXT,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS study_roadmaps (
    id TEXT PRIMARY KEY,
    term_name TEXT NOT NULL,
    subject_name TEXT NOT NULL,
    task_id TEXT REFERENCES tasks(id),
    exam_date TEXT NOT NULL,
    goal_text TEXT NOT NULL DEFAULT '',
    unit_type TEXT NOT NULL DEFAULT 'page' CHECK(unit_type IN ('page', 'problem', 'chapter')),
    total_units INTEGER NOT NULL,
    current_unit INTEGER NOT NULL DEFAULT 0,
    current_round INTEGER NOT NULL DEFAULT 1,
    rounds_count INTEGER NOT NULL DEFAULT 3,
    round_plan_json TEXT NOT NULL DEFAULT '[]',
    goals_json TEXT NOT NULL DEFAULT '[]',
    notebook_id TEXT NOT NULL DEFAULT '',
    notebook_url TEXT NOT NULL DEFAULT '',
    hub_subject_node_id TEXT,
    notion_page_id TEXT,
    status TEXT NOT NULL DEFAULT '進行中' CHECK(status IN ('未着手', '進行中', '完了', '保留')),
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    UNIQUE(term_name, subject_name)
);

CREATE TABLE IF NOT EXISTS study_roadmap_days (
    id TEXT PRIMARY KEY,
    roadmap_id TEXT NOT NULL REFERENCES study_roadmaps(id),
    plan_date TEXT NOT NULL,
    round_no INTEGER NOT NULL DEFAULT 1,
    range_start INTEGER,
    range_end INTEGER,
    range_label TEXT NOT NULL DEFAULT '',
    study_procedure TEXT NOT NULL DEFAULT '',
    estimated_minutes INTEGER NOT NULL DEFAULT 0,
    is_buffer_day INTEGER NOT NULL DEFAULT 0,
    low_energy_menu TEXT NOT NULL DEFAULT '',
    status TEXT NOT NULL DEFAULT '予定'
        CHECK(status IN ('予定', '進行中', '完了', '一部残し', 'スキップ')),
    actual_end_unit INTEGER,
    note TEXT NOT NULL DEFAULT '',
    updated_at TEXT NOT NULL,
    UNIQUE(roadmap_id, plan_date)
);

CREATE INDEX IF NOT EXISTS idx_roadmap_days_date ON study_roadmap_days(plan_date);

CREATE TABLE IF NOT EXISTS study_weak_points (
    id TEXT PRIMARY KEY,
    roadmap_id TEXT NOT NULL REFERENCES study_roadmaps(id),
    item_label TEXT NOT NULL,
    detail TEXT NOT NULL DEFAULT '',
    resolved INTEGER NOT NULL DEFAULT 0,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_weak_points_roadmap ON study_weak_points(roadmap_id);

CREATE TABLE IF NOT EXISTS study_notebook_sources (
    id TEXT PRIMARY KEY,
    roadmap_id TEXT NOT NULL REFERENCES study_roadmaps(id),
    source_type TEXT NOT NULL CHECK(source_type IN ('web', 'youtube', 'text', 'file')),
    display_name TEXT NOT NULL,
    source_ref TEXT NOT NULL,
    remote_source_name TEXT NOT NULL DEFAULT '',
    state TEXT NOT NULL DEFAULT 'added',
    added_at TEXT NOT NULL,
    UNIQUE(roadmap_id, source_type, source_ref)
);

CREATE TABLE IF NOT EXISTS daily_achievement_logs (
    log_date TEXT PRIMARY KEY,
    completed_pomodoros INTEGER NOT NULL DEFAULT 0,
    completed_minutes INTEGER NOT NULL DEFAULT 0,
    completed_tasks_count INTEGER NOT NULL DEFAULT 0,
    low_energy_completed INTEGER NOT NULL DEFAULT 0,
    touched_goal INTEGER NOT NULL DEFAULT 0,
    category_minutes_json TEXT NOT NULL DEFAULT '{}',
    top_highlight TEXT NOT NULL DEFAULT '',
    updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS task_triage_sessions (
    id TEXT PRIMARY KEY,
    task_id TEXT NOT NULL REFERENCES tasks(id),
    carryover_count INTEGER NOT NULL DEFAULT 3,
    status TEXT NOT NULL DEFAULT 'pending'
        CHECK(status IN ('pending', 'applied', 'awaiting_deadline', 'awaiting_delete_confirm', 'dismissed')),
    chosen_option TEXT NOT NULL DEFAULT '',
    note TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_triage_task_status ON task_triage_sessions(task_id, status);

CREATE TABLE IF NOT EXISTS recurring_occurrences (
    occurrence_key TEXT PRIMARY KEY,
    rule_id TEXT NOT NULL,
    due_date TEXT NOT NULL,
    task_id TEXT REFERENCES tasks(id),
    generated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS estimation_history (
    id TEXT PRIMARY KEY,
    task_id TEXT UNIQUE NOT NULL REFERENCES tasks(id),
    category TEXT NOT NULL,
    item_type TEXT NOT NULL,
    initial_estimated_pomodoros INTEGER NOT NULL DEFAULT 0,
    actual_completed_pomodoros INTEGER NOT NULL DEFAULT 0,
    initial_estimated_minutes INTEGER NOT NULL DEFAULT 0,
    actual_completed_minutes INTEGER NOT NULL DEFAULT 0,
    ratio REAL NOT NULL,
    recorded_at TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_estimation_history_cat ON estimation_history(category, recorded_at);

CREATE TABLE IF NOT EXISTS task_estimation_meta (
    task_id TEXT PRIMARY KEY REFERENCES tasks(id),
    raw_estimated_pomodoros INTEGER NOT NULL DEFAULT 0,
    calibrated_estimated_pomodoros INTEGER NOT NULL DEFAULT 0,
    raw_estimated_minutes INTEGER NOT NULL DEFAULT 0,
    calibrated_estimated_minutes INTEGER NOT NULL DEFAULT 0,
    calibration_factor REAL NOT NULL DEFAULT 1.0,
    calibration_basis TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS daily_capacity_meta (
    plan_date TEXT PRIMARY KEY,
    capacity_level INTEGER NOT NULL DEFAULT 3,
    capacity_mode TEXT NOT NULL DEFAULT '普通日',
    raw_free_minutes INTEGER NOT NULL DEFAULT 0,
    effective_minutes INTEGER NOT NULL DEFAULT 0,
    is_override INTEGER NOT NULL DEFAULT 0,
    all_day_classifications_json TEXT NOT NULL DEFAULT '[]',
    ambiguous_all_day_json TEXT NOT NULL DEFAULT '[]',
    reason TEXT NOT NULL DEFAULT '',
    updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS daily_capacity_overrides (
    plan_date TEXT PRIMARY KEY,
    level INTEGER NOT NULL CHECK(level BETWEEN 1 AND 5),
    mode_name TEXT NOT NULL,
    target_pomodoros INTEGER NOT NULL DEFAULT 0,
    target_minutes INTEGER NOT NULL DEFAULT 150,
    source TEXT NOT NULL DEFAULT 'Discord',
    note TEXT NOT NULL DEFAULT '',
    hint_events_json TEXT NOT NULL DEFAULT '[]',
    updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS daily_declarations (
    plan_date TEXT PRIMARY KEY,
    exclusive_only INTEGER NOT NULL DEFAULT 0,
    raw_text TEXT NOT NULL DEFAULT '',
    source TEXT NOT NULL DEFAULT 'Discord',
    updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS nightly_checkins (
    target_date TEXT PRIMARY KEY,
    asked_at TEXT NOT NULL,
    prompt_message_id TEXT NOT NULL DEFAULT '',
    status TEXT NOT NULL DEFAULT 'pending' CHECK(status IN ('pending', 'answered', 'skipped')),
    reply_text TEXT NOT NULL DEFAULT '',
    updated_at TEXT NOT NULL
);
"""


class PlannerDB:
    """SQLite database manager with built-in backup safety and JSON snapshot export."""

    def __init__(self, db_path: str | Path | None = None, backups_dir: Path | None = None) -> None:
        ensure_dirs()
        self.db_path = get_db_path(db_path)
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self.backups_dir = backups_dir or BACKUPS_DIR
        self.backups_dir.mkdir(parents=True, exist_ok=True)
        self.init_schema()

    def connect(self) -> sqlite3.Connection:
        conn = sqlite3.connect(str(self.db_path))
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA foreign_keys = ON;")
        return conn

    def init_schema(self) -> None:
        with self.connect() as conn:
            conn.executescript(SCHEMA_SQL)
            self._run_migrations(conn)

    @staticmethod
    def _table_columns(conn: sqlite3.Connection, table: str) -> set[str]:
        return {row["name"] for row in conn.execute(f"PRAGMA table_info({table})").fetchall()}

    def _run_migrations(self, conn: sqlite3.Connection) -> None:
        """Idempotently migrate existing SQLite DBs to minute-primary columns, 5-tier overrides, and daily declarations."""
        # 1. tasks.completed_minutes + notion_archived
        task_cols = self._table_columns(conn, "tasks")
        if "completed_minutes" not in task_cols:
            conn.execute("ALTER TABLE tasks ADD COLUMN completed_minutes INTEGER NOT NULL DEFAULT 0")
            conn.execute("UPDATE tasks SET completed_minutes = completed_pomodoros * 25 WHERE completed_minutes = 0 AND completed_pomodoros > 0")
            conn.execute("UPDATE tasks SET estimated_minutes = estimated_pomodoros * 25 WHERE estimated_minutes <= 0 AND estimated_pomodoros > 0")
        if "notion_archived" not in task_cols:
            conn.execute("ALTER TABLE tasks ADD COLUMN notion_archived INTEGER NOT NULL DEFAULT 0")

        # 2. daily_plans.completed_minutes + semi-auto declaration lock columns + notion_archived
        plan_cols = self._table_columns(conn, "daily_plans")
        if "completed_minutes" not in plan_cols:
            conn.execute("ALTER TABLE daily_plans ADD COLUMN completed_minutes INTEGER NOT NULL DEFAULT 0")
            conn.execute("UPDATE daily_plans SET completed_minutes = completed_pomodoros * 25 WHERE completed_minutes = 0 AND completed_pomodoros > 0")
        if "plan_origin" not in plan_cols:
            conn.execute("ALTER TABLE daily_plans ADD COLUMN plan_origin TEXT NOT NULL DEFAULT 'auto'")
        if "user_goal_note" not in plan_cols:
            conn.execute("ALTER TABLE daily_plans ADD COLUMN user_goal_note TEXT NOT NULL DEFAULT ''")
        if "lock_order" not in plan_cols:
            conn.execute("ALTER TABLE daily_plans ADD COLUMN lock_order INTEGER NOT NULL DEFAULT 0")
        if "notion_archived" not in plan_cols:
            conn.execute("ALTER TABLE daily_plans ADD COLUMN notion_archived INTEGER NOT NULL DEFAULT 0")

        # 3. estimation_history minute columns
        eh_cols = self._table_columns(conn, "estimation_history")
        if "initial_estimated_minutes" not in eh_cols:
            conn.execute("ALTER TABLE estimation_history ADD COLUMN initial_estimated_minutes INTEGER NOT NULL DEFAULT 0")
            conn.execute("UPDATE estimation_history SET initial_estimated_minutes = initial_estimated_pomodoros * 25 WHERE initial_estimated_minutes = 0")
        if "actual_completed_minutes" not in eh_cols:
            conn.execute("ALTER TABLE estimation_history ADD COLUMN actual_completed_minutes INTEGER NOT NULL DEFAULT 0")
            conn.execute("UPDATE estimation_history SET actual_completed_minutes = actual_completed_pomodoros * 25 WHERE actual_completed_minutes = 0")

        # 4. task_estimation_meta minute columns
        tem_cols = self._table_columns(conn, "task_estimation_meta")
        if "raw_estimated_minutes" not in tem_cols:
            conn.execute("ALTER TABLE task_estimation_meta ADD COLUMN raw_estimated_minutes INTEGER NOT NULL DEFAULT 0")
            conn.execute("UPDATE task_estimation_meta SET raw_estimated_minutes = raw_estimated_pomodoros * 25 WHERE raw_estimated_minutes = 0")
        if "calibrated_estimated_minutes" not in tem_cols:
            conn.execute("ALTER TABLE task_estimation_meta ADD COLUMN calibrated_estimated_minutes INTEGER NOT NULL DEFAULT 0")
            conn.execute("UPDATE task_estimation_meta SET calibrated_estimated_minutes = calibrated_estimated_pomodoros * 25 WHERE calibrated_estimated_minutes = 0")

        # 5. daily_capacity_overrides: upgrade CHECK(1..4) -> CHECK(1..5), target_minutes, hint_events_json
        ov_sql_row = conn.execute(
            "SELECT sql FROM sqlite_master WHERE type='table' AND name='daily_capacity_overrides'"
        ).fetchone()
        ov_sql = (ov_sql_row["sql"] or "") if ov_sql_row else ""
        ov_cols = self._table_columns(conn, "daily_capacity_overrides")
        if "IN (1, 2, 3, 4)" in ov_sql or "target_minutes" not in ov_cols or "hint_events_json" not in ov_cols:
            old_rows = [dict(r) for r in conn.execute("SELECT * FROM daily_capacity_overrides").fetchall()]
            conn.execute("DROP TABLE daily_capacity_overrides")
            conn.execute(
                """
                CREATE TABLE daily_capacity_overrides (
                    plan_date TEXT PRIMARY KEY,
                    level INTEGER NOT NULL CHECK(level BETWEEN 1 AND 5),
                    mode_name TEXT NOT NULL,
                    target_pomodoros INTEGER NOT NULL DEFAULT 0,
                    target_minutes INTEGER NOT NULL DEFAULT 150,
                    source TEXT NOT NULL DEFAULT 'Discord',
                    note TEXT NOT NULL DEFAULT '',
                    hint_events_json TEXT NOT NULL DEFAULT '[]',
                    updated_at TEXT NOT NULL
                )
                """
            )
            for r in old_rows:
                t_min = int(r.get("target_minutes") or (int(r.get("target_pomodoros", 0)) * 25) or 150)
                conn.execute(
                    """
                    INSERT INTO daily_capacity_overrides (
                        plan_date, level, mode_name, target_pomodoros, target_minutes,
                        source, note, hint_events_json, updated_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        r["plan_date"],
                        int(r["level"]),
                        r["mode_name"],
                        int(r.get("target_pomodoros", 0)),
                        t_min,
                        r.get("source", "Discord"),
                        r.get("note", ""),
                        r.get("hint_events_json", "[]"),
                        r["updated_at"],
                    ),
                )

    def backup(self, reason: str = "auto") -> dict[str, str] | None:
        """Create a timestamped SQLite + JSON backup before bulk mutations."""
        if not self.db_path.exists():
            return None
        self.backups_dir.mkdir(parents=True, exist_ok=True)
        stamp = now_jst().strftime("%Y%m%d_%H%M%S_%f")[:18]
        safe_reason = "".join(c if c.isalnum() or c in ("-", "_") else "_" for c in reason)
        db_backup = self.backups_dir / f"{stamp}_{safe_reason}.db"
        json_backup = self.backups_dir / f"{stamp}_{safe_reason}.json"

        shutil.copy2(self.db_path, db_backup)
        snapshot = self.build_snapshot()
        json_backup.write_text(
            json.dumps(snapshot, ensure_ascii=False, indent=2),
            encoding="utf-8",
        )
        self._prune_backups()
        return {"db_backup": str(db_backup), "json_backup": str(json_backup)}

    def _prune_backups(self) -> None:
        rules = load_schedule_rules()
        keep = int(rules.get("backup_retention_count", 30))
        db_files = sorted(self.backups_dir.glob("*.db"), reverse=True)
        for old in db_files[keep:]:
            old.unlink(missing_ok=True)
            json_pair = old.with_suffix(".json")
            json_pair.unlink(missing_ok=True)

    # ------------------------------------------------------------------
    # Tasks
    # ------------------------------------------------------------------
    def find_task_by_dedupe_hash(self, dedupe_hash: str) -> dict[str, Any] | None:
        with self.connect() as conn:
            row = conn.execute(
                "SELECT * FROM tasks WHERE dedupe_hash = ?",
                (dedupe_hash,),
            ).fetchone()
            return self._row_to_task(row) if row else None

    def find_task_by_notion_page_id(self, notion_page_id: str) -> dict[str, Any] | None:
        with self.connect() as conn:
            row = conn.execute(
                "SELECT * FROM tasks WHERE notion_page_id = ?",
                (notion_page_id,),
            ).fetchone()
            return self._row_to_task(row) if row else None

    def get_task(self, task_id: str) -> dict[str, Any] | None:
        with self.connect() as conn:
            row = conn.execute("SELECT * FROM tasks WHERE id = ?", (task_id,)).fetchone()
            return self._row_to_task(row) if row else None

    def list_tasks(
        self,
        statuses: list[str] | None = None,
        category: str | None = None,
    ) -> list[dict[str, Any]]:
        query = "SELECT * FROM tasks WHERE 1=1"
        params: list[Any] = []
        if statuses:
            placeholders = ",".join("?" for _ in statuses)
            query += f" AND status IN ({placeholders})"
            params.extend(statuses)
        if category:
            query += " AND category = ?"
            params.append(category)
        query += " ORDER BY CASE WHEN due_at IS NULL THEN 1 ELSE 0 END, due_at ASC, created_at ASC"
        with self.connect() as conn:
            rows = conn.execute(query, params).fetchall()
            return [self._row_to_task(r) for r in rows]

    def upsert_task(self, task_data: dict[str, Any]) -> tuple[dict[str, Any], bool]:
        """Insert or update a task by dedupe_hash or id. Returns (task, created)."""
        now_str = now_jst().isoformat()
        existing = None
        if task_data.get("id"):
            existing = self.get_task(task_data["id"])
        if not existing and task_data.get("dedupe_hash"):
            existing = self.find_task_by_dedupe_hash(task_data["dedupe_hash"])

        def _resolve_minutes_pair(src: dict[str, Any], fallback_est: int = 45) -> tuple[int, int, int, int]:
            if src.get("estimated_minutes") is not None and int(src["estimated_minutes"]) > 0:
                est_m = max(15, int(src["estimated_minutes"]))
            elif src.get("estimated_pomodoros") is not None and int(src["estimated_pomodoros"]) > 0:
                est_m = max(15, int(src["estimated_pomodoros"]) * 25)
            else:
                est_m = max(15, fallback_est)

            if src.get("completed_minutes") is not None:
                comp_m = max(0, int(src["completed_minutes"]))
            elif src.get("completed_pomodoros") is not None:
                comp_m = max(0, int(src["completed_pomodoros"]) * 25)
            else:
                comp_m = 0

            est_p = max(1, (est_m + 24) // 25)
            comp_p = (comp_m // 25) if comp_m > 0 else 0
            return est_m, comp_m, est_p, comp_p

        if existing:
            task_id = existing["id"]
            # If caller explicitly updates estimated_minutes without estimated_pomodoros, clear stale pomo key
            incoming = {k: v for k, v in task_data.items() if v is not None}
            merged = {**existing, **incoming}
            if "estimated_minutes" in incoming and "estimated_pomodoros" not in incoming:
                merged["estimated_pomodoros"] = max(1, (int(incoming["estimated_minutes"]) + 24) // 25)
            elif "estimated_pomodoros" in incoming and "estimated_minutes" not in incoming:
                merged["estimated_minutes"] = max(15, int(incoming["estimated_pomodoros"]) * 25)
            if "completed_minutes" in incoming and "completed_pomodoros" not in incoming:
                merged["completed_pomodoros"] = int(incoming["completed_minutes"]) // 25
            elif "completed_pomodoros" in incoming and "completed_minutes" not in incoming:
                merged["completed_minutes"] = max(0, int(incoming["completed_pomodoros"]) * 25)

            est_min, comp_min, est_pomo, comp_pomo = _resolve_minutes_pair(merged, existing["estimated_minutes"])
            reminders = merged.get("reminders", [])
            reminders_json = (
                json.dumps(reminders, ensure_ascii=False)
                if isinstance(reminders, list)
                else str(merged.get("reminders_json", "[]"))
            )
            with self.connect() as conn:
                conn.execute(
                    """
                    UPDATE tasks SET
                        notion_page_id = ?,
                        title = ?,
                        item_type = ?,
                        category = ?,
                        subcategory = ?,
                        due_at = ?,
                        due_ambiguous = ?,
                        estimated_pomodoros = ?,
                        completed_pomodoros = ?,
                        estimated_minutes = ?,
                        completed_minutes = ?,
                        volume_note = ?,
                        priority = ?,
                        status = ?,
                        study_method = ?,
                        reminders_json = ?,
                        source = ?,
                        source_ref = ?,
                        raw_input = ?,
                        updated_at = ?
                    WHERE id = ?
                    """,
                    (
                        merged.get("notion_page_id"),
                        merged["title"],
                        merged["item_type"],
                        merged["category"],
                        merged.get("subcategory"),
                        merged.get("due_at"),
                        int(bool(merged.get("due_ambiguous", False))),
                        est_pomo,
                        comp_pomo,
                        est_min,
                        comp_min,
                        merged.get("volume_note", ""),
                        merged.get("priority", "中"),
                        merged.get("status", "未着手"),
                        merged.get("study_method", ""),
                        reminders_json,
                        merged.get("source", "Antigravity"),
                        merged.get("source_ref"),
                        merged.get("raw_input", ""),
                        now_str,
                        task_id,
                    ),
                )
            return self.get_task(task_id), False  # type: ignore[return-value]

        task_id = task_data.get("id") or f"task_{uuid.uuid4().hex[:10]}"
        est_min, comp_min, est_pomo, comp_pomo = _resolve_minutes_pair(task_data, 45)
        reminders = task_data.get("reminders", [])
        reminders_json = json.dumps(reminders, ensure_ascii=False)

        with self.connect() as conn:
            conn.execute(
                """
                INSERT INTO tasks (
                    id, dedupe_hash, notion_page_id, title, item_type, category, subcategory,
                    due_at, due_ambiguous, estimated_pomodoros, completed_pomodoros,
                    estimated_minutes, completed_minutes, volume_note, priority, status, study_method,
                    reminders_json, source, source_ref, raw_input, created_at, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    task_id,
                    task_data["dedupe_hash"],
                    task_data.get("notion_page_id"),
                    task_data["title"],
                    task_data["item_type"],
                    task_data["category"],
                    task_data.get("subcategory"),
                    task_data.get("due_at"),
                    int(bool(task_data.get("due_ambiguous", False))),
                    est_pomo,
                    comp_pomo,
                    est_min,
                    comp_min,
                    task_data.get("volume_note", ""),
                    task_data.get("priority", "中"),
                    task_data.get("status", "未着手"),
                    task_data.get("study_method", ""),
                    reminders_json,
                    task_data.get("source", "Antigravity"),
                    task_data.get("source_ref"),
                    task_data.get("raw_input", ""),
                    now_str,
                    now_str,
                ),
            )
        return self.get_task(task_id), True  # type: ignore[return-value]

    def update_task_progress(
        self,
        task_id: str,
        add_completed_minutes: int = 0,
        set_completed_minutes: int | None = None,
        add_completed_pomodoros: int = 0,
        set_completed_pomodoros: int | None = None,
        status: str | None = None,
    ) -> dict[str, Any]:
        task = self.get_task(task_id)
        if not task:
            raise KeyError(f"Task not found: {task_id}")

        if set_completed_minutes is not None:
            new_comp_min = max(0, int(set_completed_minutes))
        elif set_completed_pomodoros is not None:
            new_comp_min = max(0, int(set_completed_pomodoros) * 25)
        else:
            delta_min = int(add_completed_minutes) + int(add_completed_pomodoros) * 25
            new_comp_min = max(0, int(task["completed_minutes"]) + delta_min)

        new_comp_pomo = new_comp_min // 25
        new_status = status
        if new_status is None:
            if new_comp_min >= int(task["estimated_minutes"]):
                new_status = "完了"
            elif new_comp_min > 0:
                new_status = "進行中"
            else:
                new_status = task["status"]

        now_str = now_jst().isoformat()
        with self.connect() as conn:
            conn.execute(
                """
                UPDATE tasks
                SET completed_minutes = ?, completed_pomodoros = ?, status = ?, updated_at = ?
                WHERE id = ?
                """,
                (new_comp_min, new_comp_pomo, new_status, now_str, task_id),
            )
        updated = self.get_task(task_id)
        if updated and updated["status"] == "完了" and updated["completed_minutes"] > 0:
            self.record_estimation_completion(updated)
        return updated  # type: ignore[return-value]

    def set_task_notion_id(self, task_id: str, notion_page_id: str) -> None:
        with self.connect() as conn:
            conn.execute(
                "UPDATE tasks SET notion_page_id = ?, notion_archived = 0, updated_at = ? WHERE id = ?",
                (notion_page_id, now_jst().isoformat(), task_id),
            )

    def set_task_notion_archived(self, task_id: str, archived: bool = True) -> None:
        with self.connect() as conn:
            conn.execute(
                "UPDATE tasks SET notion_archived = ?, updated_at = ? WHERE id = ?",
                (int(bool(archived)), now_jst().isoformat(), task_id),
            )

    def set_daily_plan_notion_archived(self, mission_key: str, archived: bool = True) -> None:
        with self.connect() as conn:
            conn.execute(
                "UPDATE daily_plans SET notion_archived = ?, updated_at = ? WHERE mission_key = ?",
                (int(bool(archived)), now_jst().isoformat(), mission_key),
            )

    def mark_task_completed_from_notion(
        self,
        task_id: str,
        notion_archived: bool = False,
        completed_minutes: int | None = None,
        completed_date: date | None = None,
    ) -> dict[str, Any]:
        """
        Mark a local task completed when user deletes/archives it OR sets ステータス=完了 in Notion.
        Also marks today's (or latest pending) daily_plan for this task as 完了 so 18:00/23:00/streaks reflect it!
        """
        task = self.get_task(task_id)
        if not task:
            raise KeyError(f"Task not found: {task_id}")

        target_d = completed_date or now_jst().date()
        now_str = now_jst().isoformat()

        est_min = int(task["estimated_minutes"])
        existing_comp = int(task["completed_minutes"])
        final_comp = max(existing_comp, int(completed_minutes) if completed_minutes is not None else est_min)
        if final_comp <= 0:
            final_comp = max(15, est_min)
        final_pomo = final_comp // 25

        with self.connect() as conn:
            conn.execute(
                """
                UPDATE tasks
                SET status = '完了',
                    completed_minutes = ?,
                    completed_pomodoros = ?,
                    notion_archived = CASE WHEN ? = 1 THEN 1 ELSE notion_archived END,
                    updated_at = ?
                WHERE id = ?
                """,
                (final_comp, final_pomo, int(bool(notion_archived)), now_str, task_id),
            )

            # Update today's daily_plan for this task (or most recent uncompleted plan on/before today)
            today_key = f"{target_d.isoformat()}::{task_id}"
            plan_row = conn.execute(
                "SELECT mission_key, allocated_minutes, completed_minutes FROM daily_plans WHERE mission_key = ?",
                (today_key,),
            ).fetchone()
            if not plan_row:
                plan_row = conn.execute(
                    """
                    SELECT mission_key, allocated_minutes, completed_minutes
                    FROM daily_plans
                    WHERE task_id = ? AND plan_date <= ? AND status != '完了'
                    ORDER BY plan_date DESC
                    LIMIT 1
                    """,
                    (task_id, target_d.isoformat()),
                ).fetchone()
            if plan_row:
                p_done = max(int(plan_row["completed_minutes"] or 0), int(plan_row["allocated_minutes"] or 0))
                conn.execute(
                    """
                    UPDATE daily_plans
                    SET status = '完了', completed_minutes = ?, completed_pomodoros = ?, updated_at = ?
                    WHERE mission_key = ?
                    """,
                    (p_done, p_done // 25, now_str, plan_row["mission_key"]),
                )
            else:
                # If task was finished on a day it wasn't scheduled yet, add a clean completed log row for today
                # so 23:00 achievement log, streak (>=15 min), and weekly summary accurately credit the user!
                alloc_credit = max(15, final_comp - existing_comp) if final_comp > existing_comp else min(est_min, 60)
                conn.execute(
                    """
                    INSERT OR IGNORE INTO daily_plans (
                        id, mission_key, plan_date, task_id, notion_page_id,
                        allocated_pomodoros, allocated_minutes, completed_pomodoros, completed_minutes,
                        is_first_step, study_guide, status, carryover_count,
                        adjustment_reason, plan_origin, user_goal_note, lock_order, notion_archived, updated_at
                    ) VALUES (?, ?, ?, ?, NULL, ?, ?, ?, ?, 0, ?, '完了', 0, ?, 'auto', '', 0, ?, ?)
                    """,
                    (
                        f"plan_{uuid.uuid4().hex[:10]}",
                        today_key,
                        target_d.isoformat(),
                        task_id,
                        max(1, (alloc_credit + 24) // 25),
                        alloc_credit,
                        alloc_credit // 25,
                        alloc_credit,
                        "Notionで完了検知",
                        "Notion削除/完了より自動記録",
                        int(bool(notion_archived)),
                        now_str,
                    ),
                )

            # Remove untouched future planned rows for this already-completed task
            conn.execute(
                """
                DELETE FROM daily_plans
                WHERE task_id = ? AND plan_date > ? AND status = '予定' AND completed_minutes = 0
                """,
                (task_id, target_d.isoformat()),
            )

        updated = self.get_task(task_id)
        if updated and updated["completed_minutes"] > 0:
            self.record_estimation_completion(updated)
        return updated  # type: ignore[return-value]

    def mark_daily_plan_completed_from_notion(
        self,
        mission_key: str,
        notion_archived: bool = False,
        completed_minutes: int | None = None,
    ) -> dict[str, Any] | None:
        """Mark a daily_plans row completed from Notion DB② deletion/status change and credit parent task."""
        now_str = now_jst().isoformat()
        with self.connect() as conn:
            row = conn.execute(
                "SELECT * FROM daily_plans WHERE mission_key = ?",
                (mission_key,),
            ).fetchone()
            if not row:
                return None
            prev_comp = int(row["completed_minutes"] or 0)
            alloc_min = int(row["allocated_minutes"] or 0)
            new_comp = max(prev_comp, int(completed_minutes) if completed_minutes is not None else alloc_min)
            delta_min = max(0, new_comp - prev_comp)
            conn.execute(
                """
                UPDATE daily_plans
                SET status = '完了',
                    completed_minutes = ?,
                    completed_pomodoros = ?,
                    notion_archived = CASE WHEN ? = 1 THEN 1 ELSE notion_archived END,
                    updated_at = ?
                WHERE mission_key = ?
                """,
                (new_comp, new_comp // 25, int(bool(notion_archived)), now_str, mission_key),
            )
            task_id = row["task_id"]
            plan_d = date.fromisoformat(row["plan_date"])

        if delta_min > 0:
            self.update_task_progress(task_id=task_id, add_completed_minutes=delta_min)

        for p in self.list_daily_plans(plan_d, plan_d):
            if p["mission_key"] == mission_key:
                return p
        return None

    @staticmethod
    def _row_to_task(row: sqlite3.Row) -> dict[str, Any]:
        d = dict(row)
        d["due_ambiguous"] = bool(d["due_ambiguous"])
        d["notion_archived"] = bool(d.get("notion_archived", 0))
        try:
            d["reminders"] = json.loads(d.get("reminders_json") or "[]")
        except json.JSONDecodeError:
            d["reminders"] = []
        est_min = int(d.get("estimated_minutes") or (int(d.get("estimated_pomodoros", 2)) * 25))
        comp_min = int(d.get("completed_minutes") or 0)
        d["estimated_minutes"] = est_min
        d["completed_minutes"] = comp_min
        d["remaining_minutes"] = max(0, est_min - comp_min)
        d["remaining_pomodoros"] = (d["remaining_minutes"] + 24) // 25 if d["remaining_minutes"] > 0 else 0
        return d

    # ------------------------------------------------------------------
    # Intake & Clarifications
    # ------------------------------------------------------------------
    def has_processed_source_ref(self, source: str, source_ref: str) -> bool:
        if not source_ref:
            return False
        with self.connect() as conn:
            row = conn.execute(
                "SELECT 1 FROM intake_logs WHERE source = ? AND source_ref = ? LIMIT 1",
                (source, source_ref),
            ).fetchone()
            return row is not None

    def record_intake(
        self,
        source: str,
        raw_text: str,
        status: str,
        parsed_payload: dict[str, Any],
        source_ref: str | None = None,
        task_id: str | None = None,
        clarification_question: str = "",
    ) -> str:
        intake_id = f"in_{uuid.uuid4().hex[:10]}"
        now_str = now_jst().isoformat()
        with self.connect() as conn:
            conn.execute(
                """
                INSERT INTO intake_logs (
                    id, source, source_ref, raw_text, status, task_id,
                    parsed_payload_json, clarification_question, created_at, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    intake_id,
                    source,
                    source_ref,
                    raw_text,
                    status,
                    task_id,
                    json.dumps(parsed_payload, ensure_ascii=False),
                    clarification_question,
                    now_str,
                    now_str,
                ),
            )
        return intake_id

    def get_intake(self, intake_id: str) -> dict[str, Any] | None:
        with self.connect() as conn:
            row = conn.execute("SELECT * FROM intake_logs WHERE id = ?", (intake_id,)).fetchone()
            if not row:
                return None
            d = dict(row)
            d["parsed_payload"] = json.loads(d.get("parsed_payload_json") or "{}")
            return d

    def list_pending_clarifications(self) -> list[dict[str, Any]]:
        with self.connect() as conn:
            rows = conn.execute(
                "SELECT * FROM intake_logs WHERE status = 'pending_clarification' ORDER BY created_at DESC"
            ).fetchall()
            out = []
            for r in rows:
                d = dict(r)
                d["parsed_payload"] = json.loads(d.get("parsed_payload_json") or "{}")
                out.append(d)
            return out

    def resolve_clarification(self, intake_id: str, task_id: str, updated_payload: dict[str, Any]) -> None:
        with self.connect() as conn:
            conn.execute(
                """
                UPDATE intake_logs
                SET status = 'resolved', task_id = ?, parsed_payload_json = ?, updated_at = ?
                WHERE id = ?
                """,
                (task_id, json.dumps(updated_payload, ensure_ascii=False), now_jst().isoformat(), intake_id),
            )

    # ------------------------------------------------------------------
    # Calendar events & availability
    # ------------------------------------------------------------------
    def replace_calendar_events(
        self,
        events: list[dict[str, Any]],
        source_key: str,
        window_start: date,
        window_end: date,
    ) -> int:
        """Replace cached read-only calendar events for a source within a date window."""
        now_str = now_jst().isoformat()
        start_iso = f"{window_start.isoformat()}T00:00:00+09:00"
        end_iso = f"{window_end.isoformat()}T23:59:59+09:00"
        with self.connect() as conn:
            conn.execute(
                """
                DELETE FROM calendar_events
                WHERE source_key = ? AND start_at >= ? AND start_at <= ?
                """,
                (source_key, start_iso, end_iso),
            )
            inserted = 0
            for ev in events:
                conn.execute(
                    """
                    INSERT OR REPLACE INTO calendar_events (
                        uid, recurrence_id, calendar_name, summary,
                        start_at, end_at, all_day, source_type, source_key, fetched_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        ev["uid"],
                        ev.get("recurrence_id", ""),
                        ev.get("calendar_name", "iPhone"),
                        ev["summary"],
                        ev["start_at"],
                        ev["end_at"],
                        int(bool(ev.get("all_day", False))),
                        ev.get("source_type", "ics"),
                        source_key,
                        now_str,
                    ),
                )
                inserted += 1
            return inserted

    def list_calendar_events(self, start_date: date, end_date: date) -> list[dict[str, Any]]:
        start_iso = f"{start_date.isoformat()}T00:00:00+09:00"
        end_iso = f"{end_date.isoformat()}T23:59:59+09:00"
        with self.connect() as conn:
            rows = conn.execute(
                """
                SELECT * FROM calendar_events
                WHERE end_at >= ? AND start_at <= ?
                ORDER BY start_at ASC
                """,
                (start_iso, end_iso),
            ).fetchall()
            out = []
            for r in rows:
                d = dict(r)
                d["all_day"] = bool(d["all_day"])
                out.append(d)
            return out

    def save_daily_availability(self, avail: dict[str, Any]) -> None:
        now_str = now_jst().isoformat()
        with self.connect() as conn:
            conn.execute(
                """
                INSERT OR REPLACE INTO daily_availability (
                    plan_date, busy_minutes, fixed_blocked_minutes,
                    available_minutes, available_pomodoros,
                    free_slots_json, busy_summary_json, computed_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    avail["plan_date"],
                    int(avail["busy_minutes"]),
                    int(avail["fixed_blocked_minutes"]),
                    int(avail["available_minutes"]),
                    int(avail["available_pomodoros"]),
                    json.dumps(avail.get("free_slots", []), ensure_ascii=False),
                    json.dumps(avail.get("busy_summary", []), ensure_ascii=False),
                    now_str,
                ),
            )
            if "capacity_level" in avail:
                conn.execute(
                    """
                    INSERT OR REPLACE INTO daily_capacity_meta (
                        plan_date, capacity_level, capacity_mode, raw_free_minutes,
                        effective_minutes, is_override, all_day_classifications_json,
                        ambiguous_all_day_json, reason, updated_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        avail["plan_date"],
                        int(avail["capacity_level"]),
                        str(avail.get("capacity_mode", "ふつう日")),
                        int(avail.get("raw_free_minutes", avail["available_minutes"])),
                        int(avail.get("effective_minutes", avail["available_minutes"])),
                        int(bool(avail.get("is_override", False))),
                        json.dumps(avail.get("all_day_classifications", []), ensure_ascii=False),
                        json.dumps(avail.get("ambiguous_all_day_events", []), ensure_ascii=False),
                        str(avail.get("capacity_reason", "")),
                        now_str,
                    ),
                )

    def get_daily_availability(self, plan_date: date) -> dict[str, Any] | None:
        iso = plan_date.isoformat()
        with self.connect() as conn:
            row = conn.execute(
                "SELECT * FROM daily_availability WHERE plan_date = ?",
                (iso,),
            ).fetchone()
            if not row:
                return None
            d = dict(row)
            d["free_slots"] = json.loads(d.get("free_slots_json") or "[]")
            d["busy_summary"] = json.loads(d.get("busy_summary_json") or "[]")
            meta = conn.execute(
                "SELECT * FROM daily_capacity_meta WHERE plan_date = ?",
                (iso,),
            ).fetchone()
            if meta:
                d["capacity_level"] = int(meta["capacity_level"])
                d["capacity_mode"] = meta["capacity_mode"]
                d["raw_free_minutes"] = int(meta["raw_free_minutes"])
                d["effective_minutes"] = int(meta["effective_minutes"])
                d["is_override"] = bool(meta["is_override"])
                d["all_day_classifications"] = json.loads(meta["all_day_classifications_json"] or "[]")
                d["ambiguous_all_day_events"] = json.loads(meta["ambiguous_all_day_json"] or "[]")
                d["capacity_reason"] = meta["reason"]
            return d

    def save_capacity_override(
        self,
        plan_date: date,
        level: int,
        mode_name: str,
        target_minutes: int | None = None,
        target_pomodoros: int | None = None,
        source: str = "Discord",
        note: str = "",
        hint_events: list[dict[str, Any]] | None = None,
    ) -> dict[str, Any]:
        now_str = now_jst().isoformat()
        iso = plan_date.isoformat()
        t_min = int(target_minutes) if target_minutes is not None else max(30, int(target_pomodoros or 6) * 25)
        t_pomo = int(target_pomodoros) if target_pomodoros is not None else max(1, (t_min + 24) // 25)
        hints_json = json.dumps(hint_events or [], ensure_ascii=False)
        with self.connect() as conn:
            conn.execute(
                """
                INSERT OR REPLACE INTO daily_capacity_overrides (
                    plan_date, level, mode_name, target_pomodoros, target_minutes,
                    source, note, hint_events_json, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (iso, int(level), mode_name, t_pomo, t_min, source, note, hints_json, now_str),
            )
        return self.get_capacity_override(plan_date)  # type: ignore[return-value]

    def get_capacity_override(self, plan_date: date) -> dict[str, Any] | None:
        with self.connect() as conn:
            row = conn.execute(
                "SELECT * FROM daily_capacity_overrides WHERE plan_date = ?",
                (plan_date.isoformat(),),
            ).fetchone()
            if not row:
                return None
            d = dict(row)
            try:
                d["hint_events"] = json.loads(d.get("hint_events_json") or "[]")
            except json.JSONDecodeError:
                d["hint_events"] = []
            if not d.get("target_minutes") and d.get("target_pomodoros"):
                d["target_minutes"] = int(d["target_pomodoros"]) * 25
            return d

    def clear_capacity_override(self, plan_date: date) -> bool:
        with self.connect() as conn:
            cur = conn.execute(
                "DELETE FROM daily_capacity_overrides WHERE plan_date = ?",
                (plan_date.isoformat(),),
            )
            return cur.rowcount > 0

    def list_capacity_overrides(self) -> list[dict[str, Any]]:
        with self.connect() as conn:
            out = []
            for r in conn.execute("SELECT * FROM daily_capacity_overrides ORDER BY plan_date ASC").fetchall():
                d = dict(r)
                try:
                    d["hint_events"] = json.loads(d.get("hint_events_json") or "[]")
                except json.JSONDecodeError:
                    d["hint_events"] = []
                out.append(d)
            return out

    # ------------------------------------------------------------------
    # Daily User Declarations (Semi-Auto Mode)
    # ------------------------------------------------------------------
    def save_daily_declaration(
        self,
        plan_date: date,
        exclusive_only: bool = False,
        raw_text: str = "",
        source: str = "Discord",
    ) -> dict[str, Any]:
        now_str = now_jst().isoformat()
        iso = plan_date.isoformat()
        with self.connect() as conn:
            conn.execute(
                """
                INSERT OR REPLACE INTO daily_declarations (
                    plan_date, exclusive_only, raw_text, source, updated_at
                ) VALUES (?, ?, ?, ?, ?)
                """,
                (iso, int(bool(exclusive_only)), raw_text, source, now_str),
            )
        return self.get_daily_declaration(plan_date)  # type: ignore[return-value]

    def get_daily_declaration(self, plan_date: date) -> dict[str, Any] | None:
        with self.connect() as conn:
            row = conn.execute(
                "SELECT * FROM daily_declarations WHERE plan_date = ?",
                (plan_date.isoformat(),),
            ).fetchone()
            if not row:
                return None
            d = dict(row)
            d["exclusive_only"] = bool(d["exclusive_only"])
            return d

    def clear_daily_declaration(self, plan_date: date) -> bool:
        iso = plan_date.isoformat()
        with self.connect() as conn:
            cur = conn.execute("DELETE FROM daily_declarations WHERE plan_date = ?", (iso,))
            # Convert untouched locked plans back or remove so auto-planner takes over cleanly
            conn.execute(
                """
                DELETE FROM daily_plans
                WHERE plan_date = ? AND plan_origin = 'user_locked'
                  AND status = '予定' AND completed_minutes = 0
                """,
                (iso,),
            )
            conn.execute(
                """
                UPDATE daily_plans
                SET plan_origin = 'auto', user_goal_note = '', lock_order = 0, updated_at = ?
                WHERE plan_date = ? AND plan_origin = 'user_locked'
                """,
                (now_jst().isoformat(), iso),
            )
            return cur.rowcount > 0

    def list_daily_declarations(self) -> list[dict[str, Any]]:
        with self.connect() as conn:
            out = []
            for r in conn.execute("SELECT * FROM daily_declarations ORDER BY plan_date ASC").fetchall():
                d = dict(r)
                d["exclusive_only"] = bool(d["exclusive_only"])
                out.append(d)
            return out

    # ------------------------------------------------------------------
    # Nightly 23:00 Check-in ("明日何する〜？") State
    # ------------------------------------------------------------------
    def save_nightly_checkin(
        self,
        target_date: date,
        prompt_message_id: str = "",
        status: str = "pending",
        reply_text: str = "",
        asked_at: str | None = None,
    ) -> dict[str, Any]:
        now_str = now_jst().isoformat()
        iso = target_date.isoformat()
        existing = self.get_nightly_checkin(target_date)
        asked = asked_at or (existing["asked_at"] if existing else now_str)
        msg_id = prompt_message_id or (existing["prompt_message_id"] if existing else "")
        with self.connect() as conn:
            conn.execute(
                """
                INSERT OR REPLACE INTO nightly_checkins (
                    target_date, asked_at, prompt_message_id, status, reply_text, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?)
                """,
                (iso, asked, msg_id, status, reply_text, now_str),
            )
        return self.get_nightly_checkin(target_date)  # type: ignore[return-value]

    def get_nightly_checkin(self, target_date: date) -> dict[str, Any] | None:
        with self.connect() as conn:
            row = conn.execute(
                "SELECT * FROM nightly_checkins WHERE target_date = ?",
                (target_date.isoformat(),),
            ).fetchone()
            return dict(row) if row else None

    def find_nightly_checkin_by_message_id(self, message_id: str) -> dict[str, Any] | None:
        if not message_id:
            return None
        with self.connect() as conn:
            row = conn.execute(
                "SELECT * FROM nightly_checkins WHERE prompt_message_id = ? LIMIT 1",
                (str(message_id),),
            ).fetchone()
            return dict(row) if row else None

    def get_latest_pending_nightly_checkin(self) -> dict[str, Any] | None:
        with self.connect() as conn:
            row = conn.execute(
                """
                SELECT * FROM nightly_checkins
                WHERE status = 'pending'
                ORDER BY asked_at DESC
                LIMIT 1
                """
            ).fetchone()
            return dict(row) if row else None

    def save_user_locked_plans(
        self,
        plan_date: date,
        locked_plans: list[dict[str, Any]],
        replace_existing: bool = True,
    ) -> list[dict[str, Any]]:
        """Persist user-declared locked plans for `plan_date` (optionally replacing prior locked rows)."""
        iso = plan_date.isoformat()
        now_str = now_jst().isoformat()
        incoming_keys = {p["mission_key"] for p in locked_plans}

        with self.connect() as conn:
            existing_rows = conn.execute(
                """
                SELECT mission_key, status, completed_minutes, completed_pomodoros, carryover_count, plan_origin
                FROM daily_plans
                WHERE plan_date = ?
                """,
                (iso,),
            ).fetchall()
            existing_map = {r["mission_key"]: dict(r) for r in existing_rows}

            if replace_existing:
                for mkey, old in existing_map.items():
                    if mkey not in incoming_keys:
                        old_done = int(old.get("completed_minutes") or 0)
                        if old["status"] == "予定" and old_done == 0:
                            conn.execute("DELETE FROM daily_plans WHERE mission_key = ?", (mkey,))
                        elif old.get("plan_origin") == "user_locked":
                            conn.execute(
                                "UPDATE daily_plans SET plan_origin = 'auto', user_goal_note = '', lock_order = 0, updated_at = ? WHERE mission_key = ?",
                                (now_str, mkey),
                            )

            for idx, plan in enumerate(locked_plans, 1):
                mkey = plan["mission_key"]
                alloc_min = max(15, int(plan["allocated_minutes"]))
                alloc_pomo = max(1, (alloc_min + 24) // 25)
                goal_note = str(plan.get("user_goal_note", ""))
                lock_order = int(plan.get("lock_order") or idx)
                old = existing_map.get(mkey)
                if old:
                    comp_min = int(old.get("completed_minutes") or 0)
                    status = old["status"]
                    if status == "予定" and comp_min > 0:
                        status = "進行中"
                    if comp_min >= alloc_min and status != "完了":
                        status = "完了"
                    conn.execute(
                        """
                        UPDATE daily_plans SET
                            allocated_pomodoros = ?,
                            allocated_minutes = ?,
                            is_first_step = ?,
                            study_guide = ?,
                            status = ?,
                            plan_origin = 'user_locked',
                            user_goal_note = ?,
                            lock_order = ?,
                            adjustment_reason = ?,
                            updated_at = ?
                        WHERE mission_key = ?
                        """,
                        (
                            alloc_pomo,
                            alloc_min,
                            int(bool(plan.get("is_first_step", idx == 1))),
                            plan.get("study_guide", ""),
                            status,
                            goal_note,
                            lock_order,
                            plan.get("adjustment_reason", "本人指定（固定）"),
                            now_str,
                            mkey,
                        ),
                    )
                else:
                    plan_id = f"plan_{uuid.uuid4().hex[:10]}"
                    conn.execute(
                        """
                        INSERT INTO daily_plans (
                            id, mission_key, plan_date, task_id, notion_page_id,
                            allocated_pomodoros, allocated_minutes, completed_pomodoros, completed_minutes,
                            is_first_step, study_guide, status, carryover_count,
                            adjustment_reason, plan_origin, user_goal_note, lock_order, updated_at
                        ) VALUES (?, ?, ?, ?, ?, ?, ?, 0, 0, ?, ?, '予定', ?, ?, 'user_locked', ?, ?, ?)
                        """,
                        (
                            plan_id,
                            mkey,
                            iso,
                            plan["task_id"],
                            plan.get("notion_page_id"),
                            alloc_pomo,
                            alloc_min,
                            int(bool(plan.get("is_first_step", idx == 1))),
                            plan.get("study_guide", ""),
                            int(plan.get("carryover_count", 0)),
                            plan.get("adjustment_reason", "本人指定（固定）"),
                            goal_note,
                            lock_order,
                            now_str,
                        ),
                    )
        return [p for p in self.list_daily_plans(plan_date, plan_date) if p["plan_origin"] == "user_locked"]

    # ------------------------------------------------------------------
    # Daily plans
    # ------------------------------------------------------------------
    def save_daily_plans_for_horizon(
        self,
        start_date: date,
        end_date: date,
        plans: list[dict[str, Any]],
    ) -> list[dict[str, Any]]:
        """Upsert planned missions for [start_date, end_date] while strictly protecting user_locked & completed logs."""
        now_str = now_jst().isoformat()
        new_keys = {p["mission_key"] for p in plans}
        with self.connect() as conn:
            existing_rows = conn.execute(
                """
                SELECT id, mission_key, status, completed_minutes, completed_pomodoros,
                       notion_page_id, carryover_count, plan_origin, user_goal_note, lock_order
                FROM daily_plans
                WHERE plan_date >= ? AND plan_date <= ?
                """,
                (start_date.isoformat(), end_date.isoformat()),
            ).fetchall()
            existing_map = {r["mission_key"]: dict(r) for r in existing_rows}

            for mkey, old in existing_map.items():
                # NEVER auto-delete user_locked missions!
                if (old.get("plan_origin") or "auto") == "user_locked":
                    continue
                old_done = int(old.get("completed_minutes") or (int(old.get("completed_pomodoros", 0)) * 25))
                if mkey not in new_keys and old["status"] == "予定" and old_done == 0:
                    conn.execute("DELETE FROM daily_plans WHERE mission_key = ?", (mkey,))

            for plan in plans:
                mkey = plan["mission_key"]
                origin = plan.get("plan_origin") or "auto"
                alloc_min = int(plan.get("allocated_minutes") or (int(plan.get("allocated_pomodoros", 0)) * 25))
                alloc_pomo = int(plan.get("allocated_pomodoros") or ((alloc_min + 24) // 25 if alloc_min > 0 else 0))
                old = existing_map.get(mkey)
                if old:
                    # NEVER let auto/optional planner overwrite a user_locked row!
                    if (old.get("plan_origin") or "auto") == "user_locked" and origin != "user_locked":
                        continue
                    comp_min = int(old.get("completed_minutes") or (int(old.get("completed_pomodoros", 0)) * 25))
                    status = old["status"]
                    if status == "予定" and comp_min > 0:
                        status = "進行中"
                    if alloc_min > 0 and comp_min >= alloc_min and status != "完了":
                        status = "完了"
                    conn.execute(
                        """
                        UPDATE daily_plans SET
                            allocated_pomodoros = ?,
                            allocated_minutes = ?,
                            is_first_step = ?,
                            study_guide = ?,
                            status = ?,
                            carryover_count = ?,
                            adjustment_reason = ?,
                            plan_origin = ?,
                            user_goal_note = ?,
                            lock_order = ?,
                            updated_at = ?
                        WHERE mission_key = ?
                        """,
                        (
                            alloc_pomo,
                            alloc_min,
                            int(bool(plan.get("is_first_step", False))),
                            plan.get("study_guide", ""),
                            status,
                            max(old["carryover_count"], int(plan.get("carryover_count", 0))),
                            plan.get("adjustment_reason", ""),
                            origin,
                            str(plan.get("user_goal_note", old.get("user_goal_note", ""))),
                            int(plan.get("lock_order", old.get("lock_order", 0))),
                            now_str,
                            mkey,
                        ),
                    )
                else:
                    plan_id = f"plan_{uuid.uuid4().hex[:10]}"
                    comp_min = int(plan.get("completed_minutes") or (int(plan.get("completed_pomodoros", 0)) * 25))
                    comp_pomo = comp_min // 25
                    conn.execute(
                        """
                        INSERT INTO daily_plans (
                            id, mission_key, plan_date, task_id, notion_page_id,
                            allocated_pomodoros, allocated_minutes, completed_pomodoros, completed_minutes,
                            is_first_step, study_guide, status, carryover_count,
                            adjustment_reason, plan_origin, user_goal_note, lock_order, updated_at
                        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                        """,
                        (
                            plan_id,
                            mkey,
                            plan["plan_date"],
                            plan["task_id"],
                            plan.get("notion_page_id"),
                            alloc_pomo,
                            alloc_min,
                            comp_pomo,
                            comp_min,
                            int(bool(plan.get("is_first_step", False))),
                            plan.get("study_guide", ""),
                            plan.get("status", "予定"),
                            int(plan.get("carryover_count", 0)),
                            plan.get("adjustment_reason", ""),
                            origin,
                            str(plan.get("user_goal_note", "")),
                            int(plan.get("lock_order", 0)),
                            now_str,
                        ),
                    )
        return self.list_daily_plans(start_date, end_date)

    def list_daily_plans(
        self,
        start_date: date,
        end_date: date | None = None,
    ) -> list[dict[str, Any]]:
        end = end_date or start_date
        with self.connect() as conn:
            rows = conn.execute(
                """
                SELECT dp.*, t.title AS task_title, t.category, t.subcategory,
                       t.item_type, t.due_at, t.priority, t.study_method,
                       t.estimated_minutes AS task_estimated_minutes,
                       t.completed_minutes AS task_completed_minutes,
                       t.estimated_pomodoros AS task_estimated_pomodoros,
                       t.completed_pomodoros AS task_completed_pomodoros,
                       t.notion_page_id AS task_notion_page_id
                FROM daily_plans dp
                JOIN tasks t ON dp.task_id = t.id
                WHERE dp.plan_date >= ? AND dp.plan_date <= ?
                ORDER BY dp.plan_date ASC,
                         CASE dp.plan_origin WHEN 'user_locked' THEN 0 WHEN 'auto' THEN 1 ELSE 2 END ASC,
                         dp.lock_order ASC,
                         dp.is_first_step DESC,
                         dp.allocated_minutes DESC
                """,
                (start_date.isoformat(), end.isoformat()),
            ).fetchall()
            out = []
            for r in rows:
                d = dict(r)
                d["is_first_step"] = bool(d["is_first_step"])
                alloc_min = int(d.get("allocated_minutes") or (int(d.get("allocated_pomodoros", 0)) * 25))
                comp_min = int(d.get("completed_minutes") or 0)
                d["allocated_minutes"] = alloc_min
                d["completed_minutes"] = comp_min
                d["remaining_minutes"] = max(0, alloc_min - comp_min)
                d["remaining_pomodoros"] = (d["remaining_minutes"] + 24) // 25 if d["remaining_minutes"] > 0 else 0
                d["plan_origin"] = d.get("plan_origin") or "auto"
                d["user_goal_note"] = d.get("user_goal_note") or ""
                d["lock_order"] = int(d.get("lock_order") or 0)
                d["notion_archived"] = bool(d.get("notion_archived", 0))
                out.append(d)
            return out

    def update_daily_plan_progress(
        self,
        plan_date: date,
        task_id: str,
        completed_minutes: int | None = None,
        completed_pomodoros: int | None = None,
        status: str | None = None,
        increment_carryover: bool = False,
        adjustment_reason: str | None = None,
    ) -> dict[str, Any] | None:
        mkey = f"{plan_date.isoformat()}::{task_id}"
        with self.connect() as conn:
            row = conn.execute(
                "SELECT * FROM daily_plans WHERE mission_key = ?",
                (mkey,),
            ).fetchone()
            if not row:
                return None
            if completed_minutes is not None:
                new_comp_min = max(0, int(completed_minutes))
            elif completed_pomodoros is not None:
                new_comp_min = max(0, int(completed_pomodoros) * 25)
            else:
                new_comp_min = int(row["completed_minutes"] or 0)
            new_comp_pomo = new_comp_min // 25
            alloc_min = int(row["allocated_minutes"] or (int(row["allocated_pomodoros"]) * 25))
            new_status = status
            if new_status is None:
                if alloc_min > 0 and new_comp_min >= alloc_min:
                    new_status = "完了"
                elif new_comp_min > 0:
                    new_status = "進行中"
                else:
                    new_status = "予定"
            carry = row["carryover_count"] + (1 if increment_carryover else 0)
            reason = adjustment_reason if adjustment_reason is not None else row["adjustment_reason"]
            conn.execute(
                """
                UPDATE daily_plans
                SET completed_minutes = ?, completed_pomodoros = ?, status = ?, carryover_count = ?,
                    adjustment_reason = ?, updated_at = ?
                WHERE mission_key = ?
                """,
                (new_comp_min, new_comp_pomo, new_status, carry, reason, now_jst().isoformat(), mkey),
            )
        plans = self.list_daily_plans(plan_date, plan_date)
        for p in plans:
            if p["mission_key"] == mkey:
                return p
        return None

    def set_daily_plan_notion_id(self, mission_key: str, notion_page_id: str) -> None:
        with self.connect() as conn:
            conn.execute(
                "UPDATE daily_plans SET notion_page_id = ?, updated_at = ? WHERE mission_key = ?",
                (notion_page_id, now_jst().isoformat(), mission_key),
            )

    def get_task_carryover_count(self, task_id: str) -> int:
        with self.connect() as conn:
            row = conn.execute(
                "SELECT COALESCE(MAX(carryover_count), 0) AS c FROM daily_plans WHERE task_id = ?",
                (task_id,),
            ).fetchone()
            return int(row["c"]) if row else 0

    # ------------------------------------------------------------------
    # Notifications
    # ------------------------------------------------------------------
    def has_sent_notification(self, slot: str, target_date: date, channel: str) -> bool:
        with self.connect() as conn:
            row = conn.execute(
                """
                SELECT 1 FROM notification_logs
                WHERE slot = ? AND target_date = ? AND channel = ? AND dry_run = 0
                LIMIT 1
                """,
                (slot, target_date.isoformat(), channel),
            ).fetchone()
            return row is not None

    def record_notification(
        self,
        slot: str,
        target_date: date,
        channel: str,
        payload_preview: str,
        dry_run: bool = False,
    ) -> None:
        with self.connect() as conn:
            conn.execute(
                """
                INSERT INTO notification_logs (slot, target_date, channel, dry_run, payload_preview, sent_at)
                VALUES (?, ?, ?, ?, ?, ?)
                """,
                (
                    slot,
                    target_date.isoformat(),
                    channel,
                    int(dry_run),
                    payload_preview[:500],
                    now_jst().isoformat(),
                ),
            )

    # ------------------------------------------------------------------
    # Study Hub Nodes & Detailed Study Roadmaps
    # ------------------------------------------------------------------
    def get_hub_node(self, node_key: str) -> dict[str, Any] | None:
        with self.connect() as conn:
            row = conn.execute("SELECT * FROM study_hub_nodes WHERE node_key = ?", (node_key,)).fetchone()
            return dict(row) if row else None

    def upsert_hub_node(
        self,
        node_type: str,
        node_key: str,
        title: str,
        term_name: str = "",
        parent_node_id: str | None = None,
        notion_page_id: str | None = None,
    ) -> dict[str, Any]:
        now_str = now_jst().isoformat()
        existing = self.get_hub_node(node_key)
        if existing:
            with self.connect() as conn:
                conn.execute(
                    """
                    UPDATE study_hub_nodes
                    SET title = ?, term_name = ?, parent_node_id = COALESCE(?, parent_node_id),
                        notion_page_id = COALESCE(?, notion_page_id), updated_at = ?
                    WHERE node_key = ?
                    """,
                    (title, term_name, parent_node_id, notion_page_id, now_str, node_key),
                )
            return self.get_hub_node(node_key)  # type: ignore[return-value]

        node_id = f"hub_{uuid.uuid4().hex[:10]}"
        with self.connect() as conn:
            conn.execute(
                """
                INSERT INTO study_hub_nodes (
                    id, node_type, node_key, parent_node_id, term_name, title,
                    notion_page_id, created_at, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (node_id, node_type, node_key, parent_node_id, term_name, title, notion_page_id, now_str, now_str),
            )
        return self.get_hub_node(node_key)  # type: ignore[return-value]

    @staticmethod
    def _row_to_roadmap(row: sqlite3.Row) -> dict[str, Any]:
        d = dict(row)
        try:
            d["round_plan"] = json.loads(d.get("round_plan_json") or "[]")
        except json.JSONDecodeError:
            d["round_plan"] = []
        try:
            d["goals"] = json.loads(d.get("goals_json") or "[]")
        except json.JSONDecodeError:
            d["goals"] = []
        return d

    def get_roadmap(self, roadmap_id: str) -> dict[str, Any] | None:
        with self.connect() as conn:
            row = conn.execute("SELECT * FROM study_roadmaps WHERE id = ?", (roadmap_id,)).fetchone()
            return self._row_to_roadmap(row) if row else None

    def find_roadmap_by_subject(self, subject_name: str, term_name: str | None = None) -> dict[str, Any] | None:
        with self.connect() as conn:
            if term_name:
                row = conn.execute(
                    "SELECT * FROM study_roadmaps WHERE term_name = ? AND subject_name = ?",
                    (term_name, subject_name),
                ).fetchone()
            else:
                row = conn.execute(
                    """
                    SELECT * FROM study_roadmaps
                    WHERE subject_name = ?
                    ORDER BY CASE WHEN status = '進行中' THEN 0 ELSE 1 END, updated_at DESC
                    LIMIT 1
                    """,
                    (subject_name,),
                ).fetchone()
            return self._row_to_roadmap(row) if row else None

    def list_roadmaps(self, statuses: list[str] | None = None, term_name: str | None = None) -> list[dict[str, Any]]:
        query = "SELECT * FROM study_roadmaps WHERE 1=1"
        params: list[Any] = []
        if statuses:
            placeholders = ",".join("?" for _ in statuses)
            query += f" AND status IN ({placeholders})"
            params.extend(statuses)
        if term_name:
            query += " AND term_name = ?"
            params.append(term_name)
        query += " ORDER BY exam_date ASC, subject_name ASC"
        with self.connect() as conn:
            rows = conn.execute(query, params).fetchall()
            return [self._row_to_roadmap(r) for r in rows]

    def upsert_roadmap(self, data: dict[str, Any]) -> tuple[dict[str, Any], bool]:
        now_str = now_jst().isoformat()
        existing = None
        if data.get("id"):
            existing = self.get_roadmap(data["id"])
        if not existing and data.get("term_name") and data.get("subject_name"):
            existing = self.find_roadmap_by_subject(data["subject_name"], data["term_name"])

        if existing:
            rid = existing["id"]
            merged = {**existing, **{k: v for k, v in data.items() if v is not None}}
            rp_json = (
                json.dumps(merged["round_plan"], ensure_ascii=False)
                if "round_plan" in merged
                else existing["round_plan_json"]
            )
            goals_json = (
                json.dumps(merged["goals"], ensure_ascii=False)
                if "goals" in merged
                else existing["goals_json"]
            )
            with self.connect() as conn:
                conn.execute(
                    """
                    UPDATE study_roadmaps SET
                        task_id = ?, exam_date = ?, goal_text = ?, unit_type = ?,
                        total_units = ?, current_unit = ?, current_round = ?, rounds_count = ?,
                        round_plan_json = ?, goals_json = ?, notebook_id = ?, notebook_url = ?,
                        hub_subject_node_id = ?, notion_page_id = ?, status = ?, updated_at = ?
                    WHERE id = ?
                    """,
                    (
                        merged.get("task_id"),
                        merged["exam_date"],
                        merged.get("goal_text", ""),
                        merged.get("unit_type", "page"),
                        int(merged["total_units"]),
                        int(merged.get("current_unit", 0)),
                        int(merged.get("current_round", 1)),
                        int(merged.get("rounds_count", 3)),
                        rp_json,
                        goals_json,
                        merged.get("notebook_id", ""),
                        merged.get("notebook_url", ""),
                        merged.get("hub_subject_node_id"),
                        merged.get("notion_page_id"),
                        merged.get("status", "進行中"),
                        now_str,
                        rid,
                    ),
                )
            return self.get_roadmap(rid), False  # type: ignore[return-value]

        rid = data.get("id") or f"rm_{uuid.uuid4().hex[:10]}"
        rp_json = json.dumps(data.get("round_plan", []), ensure_ascii=False)
        goals_json = json.dumps(data.get("goals", []), ensure_ascii=False)
        with self.connect() as conn:
            conn.execute(
                """
                INSERT INTO study_roadmaps (
                    id, term_name, subject_name, task_id, exam_date, goal_text,
                    unit_type, total_units, current_unit, current_round, rounds_count,
                    round_plan_json, goals_json, notebook_id, notebook_url,
                    hub_subject_node_id, notion_page_id, status, created_at, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    rid,
                    data["term_name"],
                    data["subject_name"],
                    data.get("task_id"),
                    data["exam_date"],
                    data.get("goal_text", ""),
                    data.get("unit_type", "page"),
                    int(data["total_units"]),
                    int(data.get("current_unit", 0)),
                    int(data.get("current_round", 1)),
                    int(data.get("rounds_count", 3)),
                    rp_json,
                    goals_json,
                    data.get("notebook_id", ""),
                    data.get("notebook_url", ""),
                    data.get("hub_subject_node_id"),
                    data.get("notion_page_id"),
                    data.get("status", "進行中"),
                    now_str,
                    now_str,
                ),
            )
        return self.get_roadmap(rid), True  # type: ignore[return-value]

    def replace_roadmap_days_from(
        self,
        roadmap_id: str,
        from_date: date,
        days_rows: list[dict[str, Any]],
        preserve_completed: bool = True,
    ) -> list[dict[str, Any]]:
        """Upsert roadmap day rows from `from_date` onward while preserving completed past logs."""
        now_str = now_jst().isoformat()
        with self.connect() as conn:
            if preserve_completed:
                conn.execute(
                    """
                    DELETE FROM study_roadmap_days
                    WHERE roadmap_id = ? AND plan_date >= ? AND status IN ('予定', '進行中')
                    """,
                    (roadmap_id, from_date.isoformat()),
                )
            else:
                conn.execute(
                    "DELETE FROM study_roadmap_days WHERE roadmap_id = ? AND plan_date >= ?",
                    (roadmap_id, from_date.isoformat()),
                )

            for row in days_rows:
                existing = conn.execute(
                    "SELECT id, status FROM study_roadmap_days WHERE roadmap_id = ? AND plan_date = ?",
                    (roadmap_id, row["plan_date"]),
                ).fetchone()
                if existing and preserve_completed and existing["status"] in ("完了", "一部残し", "スキップ"):
                    continue
                if existing:
                    conn.execute(
                        """
                        UPDATE study_roadmap_days SET
                            round_no = ?, range_start = ?, range_end = ?, range_label = ?,
                            study_procedure = ?, estimated_minutes = ?, is_buffer_day = ?,
                            low_energy_menu = ?, status = ?, actual_end_unit = ?, note = ?, updated_at = ?
                        WHERE id = ?
                        """,
                        (
                            int(row["round_no"]),
                            row.get("range_start"),
                            row.get("range_end"),
                            row.get("range_label", ""),
                            row.get("study_procedure", ""),
                            int(row.get("estimated_minutes", 0)),
                            int(bool(row.get("is_buffer_day", False))),
                            row.get("low_energy_menu", ""),
                            row.get("status", "予定"),
                            row.get("actual_end_unit"),
                            row.get("note", ""),
                            now_str,
                            existing["id"],
                        ),
                    )
                else:
                    did = f"rmd_{uuid.uuid4().hex[:10]}"
                    conn.execute(
                        """
                        INSERT INTO study_roadmap_days (
                            id, roadmap_id, plan_date, round_no, range_start, range_end,
                            range_label, study_procedure, estimated_minutes, is_buffer_day,
                            low_energy_menu, status, actual_end_unit, note, updated_at
                        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                        """,
                        (
                            did,
                            roadmap_id,
                            row["plan_date"],
                            int(row["round_no"]),
                            row.get("range_start"),
                            row.get("range_end"),
                            row.get("range_label", ""),
                            row.get("study_procedure", ""),
                            int(row.get("estimated_minutes", 0)),
                            int(bool(row.get("is_buffer_day", False))),
                            row.get("low_energy_menu", ""),
                            row.get("status", "予定"),
                            row.get("actual_end_unit"),
                            row.get("note", ""),
                            now_str,
                        ),
                    )
        return self.list_roadmap_days(roadmap_id)

    def list_roadmap_days(
        self,
        roadmap_id: str | None = None,
        plan_date: date | None = None,
    ) -> list[dict[str, Any]]:
        query = """
            SELECT d.*, r.term_name, r.subject_name, r.exam_date, r.goal_text,
                   r.unit_type, r.total_units, r.task_id, r.notebook_url, r.notion_page_id AS subject_notion_page_id
            FROM study_roadmap_days d
            JOIN study_roadmaps r ON d.roadmap_id = r.id
            WHERE 1=1
        """
        params: list[Any] = []
        if roadmap_id:
            query += " AND d.roadmap_id = ?"
            params.append(roadmap_id)
        if plan_date:
            query += " AND d.plan_date = ?"
            params.append(plan_date.isoformat())
        query += " ORDER BY d.plan_date ASC, r.exam_date ASC"
        with self.connect() as conn:
            rows = conn.execute(query, params).fetchall()
            out = []
            for r in rows:
                d = dict(r)
                d["is_buffer_day"] = bool(d["is_buffer_day"])
                out.append(d)
            return out

    def update_roadmap_day(
        self,
        roadmap_id: str,
        plan_date: date,
        updates: dict[str, Any],
    ) -> dict[str, Any] | None:
        allowed = {
            "round_no", "range_start", "range_end", "range_label", "study_procedure",
            "estimated_minutes", "is_buffer_day", "low_energy_menu", "status",
            "actual_end_unit", "note",
        }
        filtered = {k: v for k, v in updates.items() if k in allowed}
        if not filtered:
            return None
        if "is_buffer_day" in filtered:
            filtered["is_buffer_day"] = int(bool(filtered["is_buffer_day"]))
        filtered["updated_at"] = now_jst().isoformat()
        set_clause = ", ".join(f"{k} = ?" for k in filtered)
        vals = list(filtered.values()) + [roadmap_id, plan_date.isoformat()]
        with self.connect() as conn:
            conn.execute(
                f"UPDATE study_roadmap_days SET {set_clause} WHERE roadmap_id = ? AND plan_date = ?",
                vals,
            )
        rows = self.list_roadmap_days(roadmap_id=roadmap_id, plan_date=plan_date)
        return rows[0] if rows else None

    def add_weak_point(self, roadmap_id: str, item_label: str, detail: str = "") -> dict[str, Any]:
        now_str = now_jst().isoformat()
        with self.connect() as conn:
            existing = conn.execute(
                "SELECT * FROM study_weak_points WHERE roadmap_id = ? AND item_label = ?",
                (roadmap_id, item_label.strip()),
            ).fetchone()
            if existing:
                conn.execute(
                    "UPDATE study_weak_points SET detail = ?, resolved = 0, updated_at = ? WHERE id = ?",
                    (detail or existing["detail"], now_str, existing["id"]),
                )
                row = conn.execute("SELECT * FROM study_weak_points WHERE id = ?", (existing["id"],)).fetchone()
                d = dict(row)
                d["resolved"] = bool(d["resolved"])
                return d

            wid = f"wp_{uuid.uuid4().hex[:10]}"
            conn.execute(
                """
                INSERT INTO study_weak_points (id, roadmap_id, item_label, detail, resolved, created_at, updated_at)
                VALUES (?, ?, ?, ?, 0, ?, ?)
                """,
                (wid, roadmap_id, item_label.strip(), detail.strip(), now_str, now_str),
            )
            row = conn.execute("SELECT * FROM study_weak_points WHERE id = ?", (wid,)).fetchone()
            d = dict(row)
            d["resolved"] = bool(d["resolved"])
            return d

    def list_weak_points(self, roadmap_id: str, include_resolved: bool = True) -> list[dict[str, Any]]:
        query = "SELECT * FROM study_weak_points WHERE roadmap_id = ?"
        params: list[Any] = [roadmap_id]
        if not include_resolved:
            query += " AND resolved = 0"
        query += " ORDER BY resolved ASC, created_at ASC"
        with self.connect() as conn:
            rows = conn.execute(query, params).fetchall()
            out = []
            for r in rows:
                d = dict(r)
                d["resolved"] = bool(d["resolved"])
                out.append(d)
            return out

    def record_notebook_source(
        self,
        roadmap_id: str,
        source_type: str,
        display_name: str,
        source_ref: str,
        remote_source_name: str = "",
        state: str = "added",
    ) -> dict[str, Any]:
        now_str = now_jst().isoformat()
        sid = f"nbs_{uuid.uuid4().hex[:10]}"
        with self.connect() as conn:
            conn.execute(
                """
                INSERT OR REPLACE INTO study_notebook_sources (
                    id, roadmap_id, source_type, display_name, source_ref,
                    remote_source_name, state, added_at
                ) VALUES (
                    COALESCE((SELECT id FROM study_notebook_sources WHERE roadmap_id = ? AND source_type = ? AND source_ref = ?), ?),
                    ?, ?, ?, ?, ?, ?, ?
                )
                """,
                (
                    roadmap_id, source_type, source_ref, sid,
                    roadmap_id, source_type, display_name, source_ref, remote_source_name, state, now_str,
                ),
            )
            row = conn.execute(
                "SELECT * FROM study_notebook_sources WHERE roadmap_id = ? AND source_type = ? AND source_ref = ?",
                (roadmap_id, source_type, source_ref),
            ).fetchone()
            return dict(row)

    def list_notebook_sources(self, roadmap_id: str) -> list[dict[str, Any]]:
        with self.connect() as conn:
            rows = conn.execute(
                "SELECT * FROM study_notebook_sources WHERE roadmap_id = ? ORDER BY added_at ASC",
                (roadmap_id,),
            ).fetchall()
            return [dict(r) for r in rows]

    # ------------------------------------------------------------------
    # Streaks & Daily Achievement Logs
    # ------------------------------------------------------------------
    def upsert_achievement_log(self, log: dict[str, Any]) -> dict[str, Any]:
        now_str = now_jst().isoformat()
        cat_json = (
            json.dumps(log.get("category_minutes", {}), ensure_ascii=False)
            if isinstance(log.get("category_minutes"), dict)
            else str(log.get("category_minutes_json", "{}"))
        )
        with self.connect() as conn:
            conn.execute(
                """
                INSERT OR REPLACE INTO daily_achievement_logs (
                    log_date, completed_pomodoros, completed_minutes, completed_tasks_count,
                    low_energy_completed, touched_goal, category_minutes_json, top_highlight, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    log["log_date"],
                    int(log.get("completed_pomodoros", 0)),
                    int(log.get("completed_minutes", 0)),
                    int(log.get("completed_tasks_count", 0)),
                    int(bool(log.get("low_energy_completed", False))),
                    int(bool(log.get("touched_goal", False))),
                    cat_json,
                    str(log.get("top_highlight", "")),
                    now_str,
                ),
            )
        return self.get_achievement_log(date.fromisoformat(log["log_date"]))  # type: ignore[return-value]

    def get_achievement_log(self, log_date: date) -> dict[str, Any] | None:
        with self.connect() as conn:
            row = conn.execute(
                "SELECT * FROM daily_achievement_logs WHERE log_date = ?",
                (log_date.isoformat(),),
            ).fetchone()
            if not row:
                return None
            d = dict(row)
            d["low_energy_completed"] = bool(d["low_energy_completed"])
            d["touched_goal"] = bool(d["touched_goal"])
            d["category_minutes"] = json.loads(d.get("category_minutes_json") or "{}")
            return d

    def list_achievement_logs(
        self,
        start_date: date | None = None,
        end_date: date | None = None,
    ) -> list[dict[str, Any]]:
        query = "SELECT * FROM daily_achievement_logs WHERE 1=1"
        params: list[Any] = []
        if start_date:
            query += " AND log_date >= ?"
            params.append(start_date.isoformat())
        if end_date:
            query += " AND log_date <= ?"
            params.append(end_date.isoformat())
        query += " ORDER BY log_date ASC"
        with self.connect() as conn:
            rows = conn.execute(query, params).fetchall()
            out = []
            for r in rows:
                d = dict(r)
                d["low_energy_completed"] = bool(d["low_energy_completed"])
                d["touched_goal"] = bool(d["touched_goal"])
                d["category_minutes"] = json.loads(d.get("category_minutes_json") or "{}")
                out.append(d)
            return out

    # ------------------------------------------------------------------
    # Chronic Postponement Triage Sessions
    # ------------------------------------------------------------------
    def get_active_triage_session(self, task_id: str) -> dict[str, Any] | None:
        with self.connect() as conn:
            row = conn.execute(
                """
                SELECT ts.*, t.title AS task_title, t.category, t.due_at, t.priority, t.status AS task_status
                FROM task_triage_sessions ts
                JOIN tasks t ON ts.task_id = t.id
                WHERE ts.task_id = ? AND ts.status IN ('pending', 'awaiting_deadline', 'awaiting_delete_confirm')
                ORDER BY ts.updated_at DESC
                LIMIT 1
                """,
                (task_id,),
            ).fetchone()
            return dict(row) if row else None

    def upsert_triage_session(
        self,
        task_id: str,
        carryover_count: int,
        status: str = "pending",
        chosen_option: str = "",
        note: str = "",
    ) -> dict[str, Any]:
        now_str = now_jst().isoformat()
        existing = self.get_active_triage_session(task_id)
        if existing:
            with self.connect() as conn:
                conn.execute(
                    """
                    UPDATE task_triage_sessions
                    SET carryover_count = ?, status = ?, chosen_option = ?, note = ?, updated_at = ?
                    WHERE id = ?
                    """,
                    (
                        max(existing["carryover_count"], int(carryover_count)),
                        status,
                        chosen_option or existing["chosen_option"],
                        note or existing["note"],
                        now_str,
                        existing["id"],
                    ),
                )
            with self.connect() as conn:
                row = conn.execute(
                    """
                    SELECT ts.*, t.title AS task_title, t.category, t.due_at, t.priority, t.status AS task_status
                    FROM task_triage_sessions ts JOIN tasks t ON ts.task_id = t.id
                    WHERE ts.id = ?
                    """,
                    (existing["id"],),
                ).fetchone()
                return dict(row)

        sid = f"tri_{uuid.uuid4().hex[:10]}"
        with self.connect() as conn:
            conn.execute(
                """
                INSERT INTO task_triage_sessions (
                    id, task_id, carryover_count, status, chosen_option, note, created_at, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (sid, task_id, int(carryover_count), status, chosen_option, note, now_str, now_str),
            )
            row = conn.execute(
                """
                SELECT ts.*, t.title AS task_title, t.category, t.due_at, t.priority, t.status AS task_status
                FROM task_triage_sessions ts JOIN tasks t ON ts.task_id = t.id
                WHERE ts.id = ?
                """,
                (sid,),
            ).fetchone()
            return dict(row)

    def list_triage_sessions(
        self,
        statuses: list[str] | None = None,
    ) -> list[dict[str, Any]]:
        query = """
            SELECT ts.*, t.title AS task_title, t.category, t.due_at, t.priority,
                   t.status AS task_status, t.estimated_pomodoros, t.completed_pomodoros
            FROM task_triage_sessions ts
            JOIN tasks t ON ts.task_id = t.id
            WHERE 1=1
        """
        params: list[Any] = []
        if statuses:
            placeholders = ",".join("?" for _ in statuses)
            query += f" AND ts.status IN ({placeholders})"
            params.extend(statuses)
        query += " ORDER BY ts.carryover_count DESC, ts.updated_at DESC"
        with self.connect() as conn:
            return [dict(r) for r in conn.execute(query, params).fetchall()]

    def delete_task_safely(self, task_id: str, reason: str = "triage_delete") -> dict[str, Any]:
        """Explicitly user-confirmed local deletion ONLY, always preceded by automatic backup."""
        task = self.get_task(task_id)
        if not task:
            raise KeyError(f"Task not found: {task_id}")
        backup_info = self.backup(reason=reason)
        with self.connect() as conn:
            conn.execute("UPDATE study_roadmaps SET task_id = NULL WHERE task_id = ?", (task_id,))
            conn.execute("UPDATE recurring_occurrences SET task_id = NULL WHERE task_id = ?", (task_id,))
            conn.execute("DELETE FROM daily_plans WHERE task_id = ?", (task_id,))
            conn.execute("DELETE FROM task_triage_sessions WHERE task_id = ?", (task_id,))
            conn.execute("DELETE FROM estimation_history WHERE task_id = ?", (task_id,))
            conn.execute("DELETE FROM task_estimation_meta WHERE task_id = ?", (task_id,))
            conn.execute("DELETE FROM tasks WHERE id = ?", (task_id,))
        self.export_dashboard_snapshot()
        return {"deleted_task": task, "backup": backup_info}

    # ------------------------------------------------------------------
    # Recurring Task Occurrences (Deduplication)
    # ------------------------------------------------------------------
    def has_recurring_occurrence(self, occurrence_key: str) -> bool:
        with self.connect() as conn:
            row = conn.execute(
                "SELECT 1 FROM recurring_occurrences WHERE occurrence_key = ? LIMIT 1",
                (occurrence_key,),
            ).fetchone()
            return row is not None

    def record_recurring_occurrence(
        self,
        occurrence_key: str,
        rule_id: str,
        due_date: str,
        task_id: str,
    ) -> None:
        with self.connect() as conn:
            conn.execute(
                """
                INSERT OR IGNORE INTO recurring_occurrences (
                    occurrence_key, rule_id, due_date, task_id, generated_at
                ) VALUES (?, ?, ?, ?, ?)
                """,
                (occurrence_key, rule_id, due_date, task_id, now_jst().isoformat()),
            )

    # ------------------------------------------------------------------
    # Estimation Calibration History & Metadata
    # ------------------------------------------------------------------
    def save_task_estimation_meta(
        self,
        task_id: str,
        raw_estimated_minutes: int | None = None,
        calibrated_estimated_minutes: int | None = None,
        calibration_factor: float = 1.0,
        calibration_basis: str = "",
        raw_estimated_pomodoros: int | None = None,
        calibrated_estimated_pomodoros: int | None = None,
    ) -> None:
        raw_m = max(15, int(raw_estimated_minutes if raw_estimated_minutes is not None else (raw_estimated_pomodoros or 2) * 25))
        cal_m = max(15, int(calibrated_estimated_minutes if calibrated_estimated_minutes is not None else (calibrated_estimated_pomodoros or 2) * 25))
        raw_p = int(raw_estimated_pomodoros) if raw_estimated_pomodoros is not None else max(1, (raw_m + 24) // 25)
        cal_p = int(calibrated_estimated_pomodoros) if calibrated_estimated_pomodoros is not None else max(1, (cal_m + 24) // 25)
        with self.connect() as conn:
            conn.execute(
                """
                INSERT OR REPLACE INTO task_estimation_meta (
                    task_id, raw_estimated_pomodoros, calibrated_estimated_pomodoros,
                    raw_estimated_minutes, calibrated_estimated_minutes,
                    calibration_factor, calibration_basis, created_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    task_id,
                    raw_p,
                    cal_p,
                    raw_m,
                    cal_m,
                    float(calibration_factor),
                    calibration_basis,
                    now_jst().isoformat(),
                ),
            )

    def get_task_estimation_meta(self, task_id: str) -> dict[str, Any] | None:
        with self.connect() as conn:
            row = conn.execute(
                "SELECT * FROM task_estimation_meta WHERE task_id = ?",
                (task_id,),
            ).fetchone()
            return dict(row) if row else None

    def record_estimation_completion(
        self,
        task: dict[str, Any],
        initial_estimated_minutes: int | None = None,
        initial_estimated_pomodoros: int | None = None,
    ) -> dict[str, Any] | None:
        actual_min = int(task.get("completed_minutes") or (int(task.get("completed_pomodoros", 0)) * 25))
        if actual_min <= 0:
            return None
        meta = self.get_task_estimation_meta(task["id"])
        if initial_estimated_minutes is not None:
            initial_min = int(initial_estimated_minutes)
        elif initial_estimated_pomodoros is not None:
            initial_min = int(initial_estimated_pomodoros) * 25
        elif meta and int(meta.get("raw_estimated_minutes") or 0) > 0:
            initial_min = int(meta["raw_estimated_minutes"])
        elif meta and int(meta.get("raw_estimated_pomodoros") or 0) > 0:
            initial_min = int(meta["raw_estimated_pomodoros"]) * 25
        else:
            initial_min = int(task.get("estimated_minutes") or (int(task.get("estimated_pomodoros", 2)) * 25))

        initial_min = max(15, initial_min)
        initial_p = max(1, (initial_min + 24) // 25)
        actual_p = max(1, (actual_min + 24) // 25)
        ratio = round(actual_min / initial_min, 4)
        now_str = now_jst().isoformat()
        eid = f"est_{uuid.uuid4().hex[:10]}"
        with self.connect() as conn:
            conn.execute(
                """
                INSERT INTO estimation_history (
                    id, task_id, category, item_type,
                    initial_estimated_pomodoros, actual_completed_pomodoros,
                    initial_estimated_minutes, actual_completed_minutes,
                    ratio, recorded_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(task_id) DO UPDATE SET
                    actual_completed_pomodoros = excluded.actual_completed_pomodoros,
                    actual_completed_minutes = excluded.actual_completed_minutes,
                    ratio = excluded.ratio,
                    recorded_at = excluded.recorded_at
                """,
                (eid, task["id"], task["category"], task["item_type"], initial_p, actual_p, initial_min, actual_min, ratio, now_str),
            )
            row = conn.execute(
                "SELECT * FROM estimation_history WHERE task_id = ?",
                (task["id"],),
            ).fetchone()
            return dict(row) if row else None

    def list_estimation_history(
        self,
        category: str | None = None,
        item_type: str | None = None,
        limit: int = 15,
    ) -> list[dict[str, Any]]:
        query = "SELECT * FROM estimation_history WHERE 1=1"
        params: list[Any] = []
        if category:
            query += " AND category = ?"
            params.append(category)
        if item_type:
            query += " AND item_type = ?"
            params.append(item_type)
        query += " ORDER BY recorded_at DESC LIMIT ?"
        params.append(int(limit))
        with self.connect() as conn:
            return [dict(r) for r in conn.execute(query, params).fetchall()]

    # ------------------------------------------------------------------
    # Phase-2 Web Dashboard Snapshot Export
    # ------------------------------------------------------------------
    def build_snapshot(self) -> dict[str, Any]:
        with self.connect() as conn:
            tasks = [self._row_to_task(r) for r in conn.execute("SELECT * FROM tasks ORDER BY created_at ASC")]
            plans = [dict(r) for r in conn.execute("SELECT * FROM daily_plans ORDER BY plan_date ASC")]
            events = [dict(r) for r in conn.execute("SELECT * FROM calendar_events ORDER BY start_at ASC")]
            avails = [dict(r) for r in conn.execute("SELECT * FROM daily_availability ORDER BY plan_date ASC")]
            pending = self.list_pending_clarifications()
            hub_nodes = [dict(r) for r in conn.execute("SELECT * FROM study_hub_nodes ORDER BY created_at ASC")]
            roadmaps = [self._row_to_roadmap(r) for r in conn.execute("SELECT * FROM study_roadmaps ORDER BY exam_date ASC")]
            roadmap_days = [dict(r) for r in conn.execute("SELECT * FROM study_roadmap_days ORDER BY plan_date ASC")]
            weak_points = [dict(r) for r in conn.execute("SELECT * FROM study_weak_points ORDER BY created_at ASC")]
            nb_sources = [dict(r) for r in conn.execute("SELECT * FROM study_notebook_sources ORDER BY added_at ASC")]
            ach_logs = self.list_achievement_logs()
            triage_sessions = self.list_triage_sessions()
            est_history = [dict(r) for r in conn.execute("SELECT * FROM estimation_history ORDER BY recorded_at DESC")]
            cap_meta = [dict(r) for r in conn.execute("SELECT * FROM daily_capacity_meta ORDER BY plan_date ASC")]
            cap_overrides = self.list_capacity_overrides()
            declarations = self.list_daily_declarations()

        return {
            "schema_version": "1.4",
            "generated_at": now_jst().isoformat(),
            "timezone": "Asia/Tokyo",
            "summary": {
                "total_tasks": len(tasks),
                "active_tasks": sum(1 for t in tasks if t["status"] in ("未着手", "進行中")),
                "completed_tasks": sum(1 for t in tasks if t["status"] == "完了"),
                "pending_clarifications": len(pending),
                "active_roadmaps": sum(1 for r in roadmaps if r["status"] in ("未着手", "進行中")),
                "unresolved_weak_points": sum(1 for w in weak_points if not w["resolved"]),
                "pending_triage_tasks": sum(1 for s in triage_sessions if s["status"] in ("pending", "awaiting_deadline")),
                "estimation_samples": len(est_history),
                "capacity_overrides": len(cap_overrides),
                "active_declarations": len(declarations),
            },
            "tasks": tasks,
            "daily_plans": plans,
            "calendar_events": events,
            "daily_availability": avails,
            "daily_capacity_meta": cap_meta,
            "daily_capacity_overrides": cap_overrides,
            "daily_declarations": declarations,
            "pending_clarifications": pending,
            "study_hub_nodes": hub_nodes,
            "study_roadmaps": roadmaps,
            "study_roadmap_days": roadmap_days,
            "study_weak_points": weak_points,
            "study_notebook_sources": nb_sources,
            "daily_achievement_logs": ach_logs,
            "task_triage_sessions": triage_sessions,
            "estimation_history": est_history,
        }

    def export_dashboard_snapshot(self, output_path: Path | None = None) -> Path:
        EXPORTS_DIR.mkdir(parents=True, exist_ok=True)
        target = output_path or (EXPORTS_DIR / "dashboard_snapshot.json")
        target.parent.mkdir(parents=True, exist_ok=True)
        snapshot = self.build_snapshot()
        target.write_text(json.dumps(snapshot, ensure_ascii=False, indent=2), encoding="utf-8")
        return target
