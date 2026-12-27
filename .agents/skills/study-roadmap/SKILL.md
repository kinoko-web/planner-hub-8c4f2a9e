---
name: study-roadmap
description: >-
  Use this skill when creating or updating detailed multi-round exam study roadmaps
  with daily page/problem ranges, automatic buffer days, Notion Study Hub 3-tier pages,
  low-energy 25-minute mode, progress/weak-point feedback replanning, or optional
  Gemini Notebook (formerly NotebookLM) creation and source ingestion.
---

# Study Roadmap Skill

既存の Notion 2DB（`タスク＆勉強マスター` / `日別ミッション＆ログ`）の構造・プロパティを一切変更せずに、科目別の詳細テスト勉強計画・Notion「テスト勉強ハブ（3階層）」・Gemini Notebook 連携を実行するスキルです。

## 絶対遵守ルール
- **既存 Notion DB①・DB② のスキーマは変更しない**。当日の詳細範囲・周回・勉強手順は DB② の既存カラム `今日の勉強法ガイド` と `07:30` 朝通知へ自動差し込みする。
- **Notion ページの無断削除・アーカイブ禁止**。[scripts/adapters/notion_study_hub.py](../../../scripts/adapters/notion_study_hub.py) の安全なインプレース `PATCH` 更新のみを使用する。
- **Gemini Notebook の API 未対応機能（質問・クイズ自動生成）は非公式ツールでハックしない**。公式 API（Public Preview）でノートブック作成＋ソース追加を行い、Notion 科目ページに URL とワンクリックコピー用プロンプトを保存する。

## 実行手順

### 1. 科目別の詳細テスト勉強計画を作成（予備日・周回プラン・到達ゴール自動生成）
```bash
python3 scripts/roadmap.py create \
  --term "2026後期" \
  --subject "音響信号処理" \
  --exam-date "2027-01-18" \
  --total-units 120 \
  --unit-type page \
  --rounds 3 \
  --goal "過去問8割以上＆フーリエ変換を自力導出" \
  --sync-notion
```
- Gemini Notebook も同時に作成したい場合は `--create-notebook` を追加する（未認証でも手動 `--notebook-url` で設定可能）。
- 事前に `python3 scripts/sync_calendar.py --days 30` を実行しておくと、iPhoneカレンダーの空き時間比率で日毎のページ数／問題数が自動按分される。

### 2. Gemini Notebook へ学習資料（Web / YouTube / テキスト / PDF）を追加
```bash
python3 scripts/roadmap.py add-source --subject "音響信号処理" --type file --file "/path/to/slides.pdf"
python3 scripts/roadmap.py add-source --subject "音響信号処理" --type web --url "https://example.com/fft-notes"
python3 scripts/roadmap.py add-source --subject "音響信号処理" --type youtube --url "https://www.youtube.com/watch?v=..."
```

### 3. 進捗報告・つまずき（×印）・低エネルギー日モードの反映＆自動再編成
Discord に普段どおり1行送るか、CLI で実行する：
```bash
# 進捗反映＆残り日割りの自動再編成
python3 scripts/roadmap.py feedback --text "音響信号処理 P.18まで終わった" --sync-notion

# つまずき・×印メモ追加＆3周目/予備日への自動組込＋Notebook質問プロンプト生成
python3 scripts/roadmap.py feedback --text "音響信号処理 問5が無理だった" --sync-notion

# 疲れた日の低エネルギー日モード（25分以内へ自動縮小＆残りを翌日以降へ再配分）
python3 scripts/roadmap.py low-energy --sync-notion
```

### 4. Notion「テスト勉強ハブ」への手動同期・プレビュー
```bash
python3 scripts/roadmap.py sync-hub --dry-run
python3 scripts/roadmap.py sync-hub
```

## 検証ステップ
1. `python3 scripts/roadmap.py show --subject "<科目名>"` で、予備日（週1日＋テスト2日前）・中間締切・日毎テーブル・×印リスト・Notebook プロンプトが揃っていることを確認する。
2. `python3 scripts/notify.py --slot morning --channel both --dry-run` で、07:30 通知に当日の詳細範囲・周回・低エネルギー日メニューが反映されていることを確認する。
