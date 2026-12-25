---
name: daily-notify
description: >-
  Use this skill when running the scheduled 07:30 morning briefing, 18:00 evening
  progress and deadline check, or 23:00 night wrap-up and carryover, and delivering
  formatted notifications to both Discord and LINE Messaging API.
---

# Daily Notify Skill

毎日3回（`07:30` / `18:00` / `23:00` JST）の定時ルーチンを実行し、**Discord** と **LINE Messaging API** の両方へ通知を送信します。

## ルールと前提
- 終了済みの LINE Notify は使用せず、必ず **LINE Messaging API**（`/v2/bot/message/push`）を使用する。
- 1日3回 × 31日 ＝ 月93通のため、LINE は1回の通知を必ず1メッセージに収め、無料枠（月200通）内で運用する。
- 送信前に最新予定（iPhoneカレンダー読み取り専用）と Notion 差分を反映するのが望ましい。

## 実行手順

### 1. 朝（07:30）ルーチン
```bash
python3 scripts/sync_calendar.py --days 14
python3 scripts/notify.py --slot morning --channel both
```
- 含まれる内容：今日の予定＋固定ルール、今日の勉強ミッション（勉強法付き）、**まず最初の25分で手をつける1個**。

### 2. 夕方（18:00）ルーチン
```bash
python3 scripts/notify.py --slot evening --channel both
```
- 含まれる内容：期限が近い・要注意タスク、今日の進捗（残タスク・残分）、終わりきらない場合の**明日へ回す調整案**。

### 3. 夜（23:00）ルーチン
```bash
python3 scripts/sync_calendar.py --days 14
python3 scripts/notify.py --slot night --channel both
```
- 含まれる内容：今日終わらせた達成ログ、やり残しの翌日自動繰り越し結果、明日の予定＋明日の勉強ミッション。
- 続けて Notion の最新化を行う（`.env` 設定済みの場合）：
```bash
python3 scripts/sync_notion.py --mode push --days 7
```

### 4. ローカルプレビュー（外部送信なし）
```bash
python3 scripts/notify.py --slot morning --channel both --dry-run
python3 scripts/notify.py --slot evening --channel both --dry-run
python3 scripts/notify.py --slot night --channel both --dry-run
```

## 検証ステップ
1. `delivery.discord.status` および `delivery.line.status` が `sent`（または `--dry-run` 時は `dry_run`）になっていることを確認する。
2. 二重送信防止のため、同一日付・同一スロット・同一チャネルが既に送信済みの場合は自動で `skipped_already_sent` となる（再送が必要な場合のみ `--force` を指定する）。
