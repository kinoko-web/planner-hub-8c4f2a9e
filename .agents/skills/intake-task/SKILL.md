---
name: intake-task
description: >-
  Use this skill when capturing, classifying, and registering tasks or study themes
  from Discord 1-line memos, Notion direct additions, Antigravity chat messages, or
  resolving ambiguous deadline clarifications in Asia/Tokyo.
---

# Intake Task Skill

自然文メモからタスク・勉強テーマを自動抽出し、重複チェックのうえローカル SQLite および Notion（DB①）へ安全に登録するための手順書です。

## ルールと前提
- 必ず [AGENTS.md](../../../AGENTS.md) のカテゴリ定義（5カテゴリ＋サークルサブカテゴリ `3研`/`TRP`/`5研`/`その他`）と `Asia/Tokyo` 基準の日付解釈に従うこと。
- **曖昧な期限（例：「来週くらい」「テスト前まで」「そのうち」）は絶対に推測で日付を確定しないこと**。`pending_clarification` として保留し、確認質問を返すこと。

## 実行手順

### 1. 単発メモの登録（Antigravityチャット / 手動入力）
```bash
python3 scripts/intake.py --text "<ユーザーのメモ原文>" --source Antigravity
```
- 出力が `pending_clarification`（❓ 期限の確認が必要です）になった場合は、そのままユーザーへ確認質問を返し、`intake_id` を控える。
- ユーザーから具体的な日付が返ってきたら次で確定登録する：
```bash
python3 scripts/intake.py --resolve-id "<intake_id>" --due-text "<確定した日付表現>"
```

### 2. Discord チャンネルからの一括取り込み（非定常ポーリング）
```bash
python3 scripts/discord_poll.py --replan
```
- `--dry-run` を付けると Discord への返信を送らずに判定結果を確認できる。

### 3. Notion への直接追加分の取り込み＆反映
```bash
python3 scripts/sync_notion.py --mode sync
```
- 事前に自動バックアップが `data/backups/` へ保存される。

## 検証ステップ
1. 登録結果の `category` / `subcategory` / `item_type` / `due_at`（JST）/ `estimated_pomodoros` / `study_method` に不整合がないか確認する。
2. 未解決の曖昧期限が残っていないか確認したい場合は以下を実行する：
```bash
python3 scripts/intake.py --list-pending
```
