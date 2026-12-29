# AGENTS.md — 個人向けタスク管理・勉強計画自動化システム ルール定義

このリポジトリで活動するすべてのエージェントおよび `/automation` ジョブは、以下のルールを必ず遵守してください。

---

## 1. システムの基本方針
- **フェーズ1（現行）**: Notion（無料プラン・2DB構成）を普段の閲覧・編集UIとし、ローカル SQLite（`data/planner.db`）を高速計算・重複防止・バックアップの裏方として運用する。
- **フェーズ2（将来拡張）**: すべてのコア処理は `scripts/core/` に集約し、外部I/O（Notion / Discord / LINE / iPhoneカレンダー）は `scripts/adapters/` に分離する。将来の Web ダッシュボード連携用に `data/exports/dashboard_snapshot.json` を出力する。
- **既存 PWA の保護**: ルートに存在するオフライン PWA ファイル（`index.html`, `manifest.webmanifest`, `sw.js`, `icon-*.png`, `apple-touch-icon.png`, `.nojekyll`, `robots.txt`）は、明示的な指示がない限り変更・削除しない。

---

## 2. タスク・勉強のカテゴリ定義（厳守）
すべてのタスクおよび勉強テーマは、以下の5カテゴリのいずれかに必ず分類する。

| カテゴリ | サブカテゴリ | 主な対象例 |
| :--- | :--- | :--- |
| `大学IDその他課題` | なし | 情報デザイン（ID）系課題、レポート、制作物、その他大学の課題 |
| `大学音響課題` | なし | 音響工学・信号処理・物理計算・実験レポート・音響系課題 |
| `大学自習復習` | なし | テスト対策、講義の予習・復習、演習問題、暗記、資格・専門自習 |
| `サークル仕事` | `3研` / `TRP` / `5研` / `その他` | サークル運営、機材準備、企画・広報・会計・連絡などのタスク |
| `家事バイト等その他` | なし | アルバイト関連、家事、手続き、買い物、生活タスク |

- **種別**: `タスク` または `勉強テーマ` の2択とする。
- **優先度**: `高` / `中` / `低` の3段階。
- **ステータス**: `未着手` / `進行中` / `完了` / `保留` の4状態。
- **時間単位（分単位統一）**: 見積り・配分・完了実績・見積もり誤差補正・ストリーク判定（15分以上）・通知文面はすべて **分単位**（15分刻み配分、表示は `45分`・`90分 / 1時間30分` 等）に統一し、ユーザー向け表示にポモドーロ表記を使わない。

---

## 3. 日時・タイムゾーン解釈ルール（`Asia/Tokyo` 固定）
1. すべての日付・時刻・スケジュール・cron 計算は **`Asia/Tokyo`（JST / UTC+09:00）** を基準とする。
2. 明確な相対日付（「今日」「明日」「明後日」「今週金曜」「来週月曜」「12/30」「3日後」など）は `Asia/Tokyo` の現在日時から決定論的に `scripts/core/parser.py` で解決する。
3. **曖昧な期限の推測禁止**: 「来週くらい」「そのうち」「テスト前まで」「今月中」「なるはや」など特定の日付に確定できない表現が含まれる場合、**勝手に仮の締切日を決めて登録してはならない**。`pending_clarification` 状態として記録し、Discord またはチャットで具体的な日付（・時刻）を確認する質問を返すこと。

---

## 4. Notion DB 構造（2DB構成・分単位互換）
既存の Notion DB 列を勝手に削除・変更せず、分単位の列を優先使用する（`GET /databases/{id}` で存在する列のみ安全に書き込み、旧ポモドーロ列が残っていても壊れない）。
### DB①：タスク＆勉強マスター（`NOTION_TASKS_DB_ID`）
- `タイトル` (Title)
- `種別` (Select: `タスク`, `勉強テーマ`)
- `カテゴリ` (Select: 上記5カテゴリ)
- `サブカテゴリ` (Select: `3研`, `TRP`, `5研`, `その他`)
- `期限・テスト日` (Date)
- `ステータス` (Select: `未着手`, `進行中`, `完了`, `保留`)
- `優先度` (Select: `高`, `中`, `低`)
- `推定所要時間(分)` (Number・メイン)
- `完了時間(分)` または `実績時間(分)` (Number・任意追加時に自動連携)
- `必要量メモ` (Rich Text)
- `おすすめ勉強法` (Rich Text)
- `次回リマインド` (Date)
- `入力元` (Select: `Discord`, `Notion`, `Antigravity`, `Web`)
- `ローカルID` (Rich Text: SQLite `tasks.id` と 1:1 対応)

### DB②：日別ミッション＆ログ（`NOTION_DAILY_DB_ID`）
- `ミッション名` (Title)
- `実施日` (Date)
- `対象タスク` (Relation → DB①)
- `カテゴリ` (Select)
- `最初の一手` (Checkbox)
- `割当時間(分)` (Number・メイン)
- `実績時間(分)` (Number・任意追加時に自動連携)
- `実施ステータス` (Select: `予定`, `進行中`, `完了`, `一部残し`, `翌日繰越`)
- `今日の勉強法ガイド` (Rich Text)
- `繰越回数` (Number)
- `空き時間メモ` (Rich Text)
- `ミッションキー` (Rich Text: `YYYY-MM-DD::<task_id>`)

---

## 5. 決定論的スクリプト優先原則
以下の計算・処理は LLM の暗算や手作業で行わず、必ず `scripts/` 配下の Python スクリプトを実行して結果を使用すること。
- 残り日数・5段階余力モード（30/90/150/210/240分）・分単位配分の計算（`scripts/plan.py`, `scripts/core/capacity.py`, `scripts/core/schedule_hint_parser.py`）
- 本人指定の今日の宣言（手動ロック `user_locked`）の登録・変更・取消および自動再計算からの保護（`scripts/declare.py`, `scripts/core/daily_declaration.py`）
- テスト勉強ハブの詳細周回計画・予備日配分・進捗再編成（`scripts/roadmap.py`）
- 重複タスク判定・SQLite 登録・バックアップ（`scripts/intake.py`, `scripts/core/db.py`）
- `.ics` / CalDAV の解析・繰り返し予定（RRULE）展開（`scripts/sync_calendar.py`）
- Notion 同期・テスト勉強ハブ3階層更新・Discord/LINE/Gemini Notebook への API 送信（`scripts/sync_notion.py`, `scripts/roadmap.py`, `scripts/notify.py`）

---

## 6. 絶対禁止事項・安全対策
1. **既存データの無断削除・アーカイブ禁止**: ローカル SQLite のレコード、Notion ページ（DB①/DB②およびテスト勉強ハブ階層）、既存ファイル（特に PWA 関連）をユーザーの明示的許可なく削除・アーカイブしないこと。また既存 DB①・DB② のプロパティ構造を無断変更しないこと。
2. **一括更新・変更前のバックアップ必須**: 一括同期や状態更新の前には必ず `data/backups/` へタイムスタンプ付きバックアップ（DBコピー＋JSONスナップショット）を保存すること。
3. **iPhoneカレンダーへの書き込み禁止**: カレンダー連携は **完全読み取り専用（一方向）** とする。`PUT` / `POST` / `DELETE` / `MKCALENDAR` 等の書き込み操作は一切行わない。
4. **LINE Notify の使用禁止**: サービス終了済みの LINE Notify は使用せず、必ず **LINE Messaging API**（`/v2/bot/message/push`）を使用する。
5. **シークレット保護**: API トークン、Webhook URL、CalDAV App用パスワード、`.ics` 秘密URL、Gemini Notebook OAuth JSON/トークンはすべて `.env` または `data/state/`（`.gitignore` 対象）に分離し、コード・ログ・Gitコミットに絶対に出力・保存しない。
6. **Skills の活用**: 定型タスクは `.agents/skills/` 配下のスキル（`intake-task`, `plan-study`, `study-roadmap`, `sync-calendar-readonly`, `daily-notify`）の手順に従って実行すること。
7. **Gemini Notebook 公式範囲の遵守**: 公式 API（Public Preview / MCP）でサポートされる「ノートブック作成・ソース追加」のみを自動化し、未対応の質問・クイズ生成に非公式 Cookie ツールを使用しないこと。
