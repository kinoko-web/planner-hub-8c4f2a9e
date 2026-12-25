---
name: plan-study
description: >-
  Use this skill when generating or recalculating backward study plans from deadlines
  and exams, proposing concrete study methods, evaluating evening progress adjustments,
  or rolling over unfinished missions to the next day.
---

# Plan Study Skill

締切・テスト日からの逆算ポモドーロ配分、おすすめ勉強法の付与、夕方（18:00）の調整案生成、夜（23:00）の自動繰り越しを決定論的スクリプトで実行します。

## ルールと前提
- 残り日数・空き時間・ポモドーロ配分・優先スコアの計算は LLM の暗算に任せず、必ず [scripts/plan.py](../../../scripts/plan.py) を実行すること。
- 計画生成前には最新の iPhone カレンダー予定（`sync-calendar-readonly`）を反映しておくこと。
- やり残し発生時は無理に1日に詰め込まず、翌日以降の空き枠へ自動再配分すること。

## 実行手順

### 1. 逆算勉強計画の生成（今日から14日先まで）
```bash
python3 scripts/plan.py generate
```
- 特定日基準で生成する場合：`python3 scripts/plan.py generate --date YYYY-MM-DD --days 14`
- 出力に含まれる以下を確認する：
  - `today_availability`（今日の空き枠・上限ポモドーロ数）
  - `today_plans`（今日のミッション・勉強法ガイド・`is_first_step: true` の最初の一手）
  - `overload_warnings`（締切までに空き枠不足が見込まれる場合の警告）

### 2. ポモドーロ実績の記録
```bash
python3 scripts/plan.py log-progress --task-id "<task_id>" --done-pomodoros <完了コマ数>
```

### 3. 夕方（18:00）の進捗チェック＆明日へ回す調整案
```bash
python3 scripts/plan.py evening-check
```

### 4. 夜（23:00）の達成ログ集計＆未消化タスクの翌日自動繰り越し
```bash
python3 scripts/plan.py night-rollover
```

### 5. Notion（DB②：日別ミッション＆ログ）への反映
```bash
python3 scripts/sync_notion.py --mode push --days 7
```

## 検証ステップ
1. 計画実行後、`data/backups/` に実行前バックアップが生成されていることを確認する。
2. `data/exports/dashboard_snapshot.json` が更新され、`overload_warnings` がある場合はユーザーへ明示的に伝える。
