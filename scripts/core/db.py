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
    estimated_minutes INTEGER NOT NULL DEFAULT 50,
    volume_note TEXT NOT NULL DEFAULT '',
    priority TEXT NOT NULL DEFAULT '中' CHECK(priority IN ('高', '中', '低')),
    status TEXT NOT NULL DEFAULT '未着手' CHECK(status IN ('未着手', '進行中', '完了', '保留')),
    study_method TEXT NOT NULL DEFAULT '',
    reminders_json TEXT NOT NULL DEFAULT '[]',
    source TEXT NOT NULL DEFAULT 'Antigravity',
    source_ref TEXT,
    raw_input TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS daily_plans (
    id TEXT PRIMARY KEY,
    mission_key TEXT UNIQUE NOT NULL,
    plan_date TEXT NOT NULL,
    task_id TEXT NOT NULL REFERENCES tasks(id),
    notion_page_id TEXT,
    allocated_pomodoros INTEGER NOT NULL,
    allocated_minutes INTEGER NOT NULL,
    completed_pomodoros INTEGER NOT NULL DEFAULT 0,
    is_first_step INTEGER NOT NULL DEFAULT 0,
    study_guide TEXT NOT NULL DEFAULT '',
    status TEXT NOT NULL DEFAULT '予定'
        CHECK(status IN ('予定', '進行中', '完了', '一部残し', '翌日繰越')),
    carryover_count INTEGER NOT NULL DEFAULT 0,
    adjustment_reason TEXT NOT NULL DEFAULT '',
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

        if existing:
            task_id = existing["id"]
            merged = {**existing, **{k: v for k, v in task_data.items() if v is not None}}
            est_pomo = max(1, int(merged.get("estimated_pomodoros", 2)))
            comp_pomo = max(0, int(merged.get("completed_pomodoros", 0)))
            est_min = est_pomo * 25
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
        est_pomo = max(1, int(task_data.get("estimated_pomodoros", 2)))
        comp_pomo = max(0, int(task_data.get("completed_pomodoros", 0)))
        est_min = est_pomo * 25
        reminders = task_data.get("reminders", [])
        reminders_json = json.dumps(reminders, ensure_ascii=False)

        with self.connect() as conn:
            conn.execute(
                """
                INSERT INTO tasks (
                    id, dedupe_hash, notion_page_id, title, item_type, category, subcategory,
                    due_at, due_ambiguous, estimated_pomodoros, completed_pomodoros,
                    estimated_minutes, volume_note, priority, status, study_method,
                    reminders_json, source, source_ref, raw_input, created_at, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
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
        add_completed_pomodoros: int = 0,
        set_completed_pomodoros: int | None = None,
        status: str | None = None,
    ) -> dict[str, Any]:
        task = self.get_task(task_id)
        if not task:
            raise KeyError(f"Task not found: {task_id}")
        if set_completed_pomodoros is not None:
            new_completed = max(0, set_completed_pomodoros)
        else:
            new_completed = max(0, task["completed_pomodoros"] + add_completed_pomodoros)

        new_status = status
        if new_status is None:
            if new_completed >= task["estimated_pomodoros"]:
                new_status = "完了"
            elif new_completed > 0:
                new_status = "進行中"
            else:
                new_status = task["status"]

        now_str = now_jst().isoformat()
        with self.connect() as conn:
            conn.execute(
                "UPDATE tasks SET completed_pomodoros = ?, status = ?, updated_at = ? WHERE id = ?",
                (new_completed, new_status, now_str, task_id),
            )
        return self.get_task(task_id)  # type: ignore[return-value]

    def set_task_notion_id(self, task_id: str, notion_page_id: str) -> None:
        with self.connect() as conn:
            conn.execute(
                "UPDATE tasks SET notion_page_id = ?, updated_at = ? WHERE id = ?",
                (notion_page_id, now_jst().isoformat(), task_id),
            )

    @staticmethod
    def _row_to_task(row: sqlite3.Row) -> dict[str, Any]:
        d = dict(row)
        d["due_ambiguous"] = bool(d["due_ambiguous"])
        try:
            d["reminders"] = json.loads(d.get("reminders_json") or "[]")
        except json.JSONDecodeError:
            d["reminders"] = []
        d["remaining_pomodoros"] = max(0, d["estimated_pomodoros"] - d["completed_pomodoros"])
        d["remaining_minutes"] = d["remaining_pomodoros"] * 25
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
                    now_jst().isoformat(),
                ),
            )

    def get_daily_availability(self, plan_date: date) -> dict[str, Any] | None:
        with self.connect() as conn:
            row = conn.execute(
                "SELECT * FROM daily_availability WHERE plan_date = ?",
                (plan_date.isoformat(),),
            ).fetchone()
            if not row:
                return None
            d = dict(row)
            d["free_slots"] = json.loads(d.get("free_slots_json") or "[]")
            d["busy_summary"] = json.loads(d.get("busy_summary_json") or "[]")
            return d

    # ------------------------------------------------------------------
    # Daily plans
    # ------------------------------------------------------------------
    def save_daily_plans_for_horizon(
        self,
        start_date: date,
        end_date: date,
        plans: list[dict[str, Any]],
    ) -> list[dict[str, Any]]:
        """Upsert planned missions for [start_date, end_date] while preserving completed/carried logs."""
        now_str = now_jst().isoformat()
        new_keys = {p["mission_key"] for p in plans}
        with self.connect() as conn:
            # Preserve completed/in-progress/carried-over rows; only clear untouched future '予定' rows
            existing_rows = conn.execute(
                """
                SELECT id, mission_key, status, completed_pomodoros, notion_page_id, carryover_count
                FROM daily_plans
                WHERE plan_date >= ? AND plan_date <= ?
                """,
                (start_date.isoformat(), end_date.isoformat()),
            ).fetchall()
            existing_map = {r["mission_key"]: dict(r) for r in existing_rows}

            for mkey, old in existing_map.items():
                if mkey not in new_keys and old["status"] == "予定" and old["completed_pomodoros"] == 0:
                    conn.execute("DELETE FROM daily_plans WHERE mission_key = ?", (mkey,))

            for plan in plans:
                mkey = plan["mission_key"]
                old = existing_map.get(mkey)
                if old:
                    comp = old["completed_pomodoros"]
                    status = old["status"]
                    if status == "予定" and comp > 0:
                        status = "進行中"
                    if comp >= plan["allocated_pomodoros"] and status != "完了":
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
                            updated_at = ?
                        WHERE mission_key = ?
                        """,
                        (
                            plan["allocated_pomodoros"],
                            plan["allocated_minutes"],
                            int(bool(plan.get("is_first_step", False))),
                            plan.get("study_guide", ""),
                            status,
                            max(old["carryover_count"], int(plan.get("carryover_count", 0))),
                            plan.get("adjustment_reason", ""),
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
                            allocated_pomodoros, allocated_minutes, completed_pomodoros,
                            is_first_step, study_guide, status, carryover_count,
                            adjustment_reason, updated_at
                        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                        """,
                        (
                            plan_id,
                            mkey,
                            plan["plan_date"],
                            plan["task_id"],
                            plan.get("notion_page_id"),
                            plan["allocated_pomodoros"],
                            plan["allocated_minutes"],
                            int(plan.get("completed_pomodoros", 0)),
                            int(bool(plan.get("is_first_step", False))),
                            plan.get("study_guide", ""),
                            plan.get("status", "予定"),
                            int(plan.get("carryover_count", 0)),
                            plan.get("adjustment_reason", ""),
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
                       t.estimated_pomodoros AS task_estimated_pomodoros,
                       t.completed_pomodoros AS task_completed_pomodoros,
                       t.notion_page_id AS task_notion_page_id
                FROM daily_plans dp
                JOIN tasks t ON dp.task_id = t.id
                WHERE dp.plan_date >= ? AND dp.plan_date <= ?
                ORDER BY dp.plan_date ASC, dp.is_first_step DESC, dp.allocated_pomodoros DESC
                """,
                (start_date.isoformat(), end.isoformat()),
            ).fetchall()
            out = []
            for r in rows:
                d = dict(r)
                d["is_first_step"] = bool(d["is_first_step"])
                d["remaining_pomodoros"] = max(0, d["allocated_pomodoros"] - d["completed_pomodoros"])
                d["remaining_minutes"] = d["remaining_pomodoros"] * 25
                out.append(d)
            return out

    def update_daily_plan_progress(
        self,
        plan_date: date,
        task_id: str,
        completed_pomodoros: int,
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
            new_comp = max(0, completed_pomodoros)
            new_status = status
            if new_status is None:
                if new_comp >= row["allocated_pomodoros"]:
                    new_status = "完了"
                elif new_comp > 0:
                    new_status = "進行中"
                else:
                    new_status = "予定"
            carry = row["carryover_count"] + (1 if increment_carryover else 0)
            reason = adjustment_reason if adjustment_reason is not None else row["adjustment_reason"]
            conn.execute(
                """
                UPDATE daily_plans
                SET completed_pomodoros = ?, status = ?, carryover_count = ?,
                    adjustment_reason = ?, updated_at = ?
                WHERE mission_key = ?
                """,
                (new_comp, new_status, carry, reason, now_jst().isoformat(), mkey),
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
    # Phase-2 Web Dashboard Snapshot Export
    # ------------------------------------------------------------------
    def build_snapshot(self) -> dict[str, Any]:
        with self.connect() as conn:
            tasks = [self._row_to_task(r) for r in conn.execute("SELECT * FROM tasks ORDER BY created_at ASC")]
            plans = [dict(r) for r in conn.execute("SELECT * FROM daily_plans ORDER BY plan_date ASC")]
            events = [dict(r) for r in conn.execute("SELECT * FROM calendar_events ORDER BY start_at ASC")]
            avails = [dict(r) for r in conn.execute("SELECT * FROM daily_availability ORDER BY plan_date ASC")]
            pending = self.list_pending_clarifications()

        return {
            "schema_version": "1.0",
            "generated_at": now_jst().isoformat(),
            "timezone": "Asia/Tokyo",
            "summary": {
                "total_tasks": len(tasks),
                "active_tasks": sum(1 for t in tasks if t["status"] in ("未着手", "進行中")),
                "completed_tasks": sum(1 for t in tasks if t["status"] == "完了"),
                "pending_clarifications": len(pending),
            },
            "tasks": tasks,
            "daily_plans": plans,
            "calendar_events": events,
            "daily_availability": avails,
            "pending_clarifications": pending,
        }

    def export_dashboard_snapshot(self, output_path: Path | None = None) -> Path:
        EXPORTS_DIR.mkdir(parents=True, exist_ok=True)
        target = output_path or (EXPORTS_DIR / "dashboard_snapshot.json")
        target.parent.mkdir(parents=True, exist_ok=True)
        snapshot = self.build_snapshot()
        target.write_text(json.dumps(snapshot, ensure_ascii=False, indent=2), encoding="utf-8")
        return target
