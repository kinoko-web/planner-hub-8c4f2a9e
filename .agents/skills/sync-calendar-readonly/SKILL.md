---
name: sync-calendar-readonly
description: >-
  Use this skill when syncing events from iPhone/iCloud Calendar in strictly read-only
  mode (webcal/.ics feeds or CalDAV GET/REPORT) and calculating daily available study
  slots and pomodoro capacity in Asia/Tokyo.
---

# Sync Calendar Read-Only Skill

iPhone / iCloud カレンダーから予定を**読み取り専用（一方向）**で自動取得し、固定ルール（[config/schedule_rules.json](../../../config/schedule_rules.json)）と合わせて日別の空き作業時間・ポモドーロ上限を算出します。

## 絶対遵守（安全制約）
- **iPhone カレンダーへの書き込み（作成・編集・削除）は一切禁止**。
- [scripts/adapters/calendar_readonly.py](../../../scripts/adapters/calendar_readonly.py) は `GET` / `PROPFIND` / `REPORT` 以外の HTTP メソッドをコードレベルで拒否する。

## 実行手順

### 1. 設定済みソース（`.env`）からの自動同期
```bash
python3 scripts/sync_calendar.py --days 14
```
- `.env` に `ICLOUD_ICS_URLS`（`webcal://` または `https://`）が設定されていれば自動で `.ics` を取得・`RRULE` 展開する。
- `ICLOUD_CALDAV_USERNAME` および `ICLOUD_CALDAV_APP_PASSWORD` が設定されていれば iCloud CalDAV 読み取り専用同期を実行する。

### 2. ローカル `.ics` ファイルを使ったオフライン確認・デモ
```bash
python3 scripts/sync_calendar.py --ics-file data/samples/sample_calendar.ics --days 14
```

## 検証ステップ
1. 出力 JSON の `errors` が空配列であることを確認する。
2. `today_availability.busy_summary` に当日の予定が `Asia/Tokyo` 時刻で反映され、`available_pomodoros` と `free_slots` が妥当に算出されていることを確認する。
