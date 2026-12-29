# 個人向けタスク管理・勉強計画自動化システム（Phase 1）

Notion（無料プラン・2DB構成）・Discord・LINE Messaging API・iPhoneカレンダー（読み取り専用自動同期）を連携し、**「1行メモからの自動登録 → テスト・締切からの逆算ポモドーロ計画＆勉強法提案 → 毎日07:30 / 18:00 / 23:00 の定時通知＆自動繰り越し」** を実現する個人向け自動化システムです。

> 既存のオフライン PWA（`index.html`, `manifest.webmanifest`, `sw.js` 等）はそのまま温存されており、Phase 2 でローカル JSON スナップショット／コアAPIを通じて専用 Web ダッシュボードへ拡張できる構成になっています。

---

## 目次
1. [クイック動作確認（外部APIキー不要のE2Eデモ）](#1-クイック動作確認外部apiキー不要のe2eデモ)
2. [環境変数（`.env`）の準備](#2-環境変数envの準備)
3. [Notion（無料プラン・2DB）接続手順](#3-notion無料プラン2db接続手順)
4. [Discord（通知＆1行メモ取り込み）接続手順](#4-discord通知1行メモ取り込み接続手順)
5. [LINE Messaging API 接続手順（※LINE Notify不使用）](#5-line-messaging-api-接続手順line-notify不使用)
6. [iPhoneカレンダー（読み取り専用）接続手順](#6-iphoneカレンダー読み取り専用接続手順)
7. [定時実行（`/automation`・`sidecar.json`）の設定](#7-定時実行automationsidecarjsonの設定)
8. [日常コマンド一覧・ルールカスタマイズ](#8-日常コマンド一覧ルールカスタマイズ)
9. [Phase 2（自分専用Webダッシュボード）への拡張方法](#9-phase-2自分専用webダッシュボードへの拡張方法)

---

## 1. クイック動作確認（外部APIキー不要のE2Eデモ）

コア機能はすべて **Python 3.12+ 標準ライブラリのみ** で動作します（追加インストール不要）。

```bash
python3 scripts/run_demo.py
```

以下の一連の動作が `data/demo/` 内で安全に検証されます：
- サンプル iPhone カレンダー（`data/samples/sample_calendar.ics`）の読み取り専用同期＆空き時間計算
- サンプル課題・テスト3件の自然文登録、重複防止、曖昧期限（「来週くらい」）の確認質問＆確定登録
- 逆算勉強計画＆勉強法の自動提案
- `07:30` / `18:00` / `23:00` の Discord ＆ LINE 通知プレビュー
- 自動バックアップ（`backups/`）と Phase-2 用 JSON スナップショット出力

---

## 2. 環境変数（`.env`）の準備

```bash
cp .env.example .env
```

`.env` は `.gitignore` 対象のため Git にはコミットされません。以下の手順で各サービスのトークン・IDを取得して `.env` に記入してください。

---

## 3. Notion（無料プラン・2DB）接続手順

### 手順 A: Notion インテグレーション作成
1. [Notion My Integrations](https://www.notion.so/profile/integrations) を開き、「新しいインテグレーション」を作成（種類：内部）。
2. 発行されたトークン（`secret_...` / `ntn_...`）を `.env` の `NOTION_API_TOKEN` に設定。

### 手順 B: 2つのデータベースを作成
Notion 上に以下2つのフルページデータベースを作成し、それぞれの右上メニュー `...` → **「接続（Connections）」** から手順 A のインテグレーションを追加してください。

#### DB①：`タスク＆勉強マスター`（`NOTION_TASKS_DB_ID`）
| プロパティ名 | 種類 | 選択肢・備考 |
| :--- | :--- | :--- |
| `タイトル` | タイトル | 既定のタイトル列をリネーム |
| `種別` | セレクト | `タスク`, `勉強テーマ` |
| `カテゴリ` | セレクト | `大学IDその他課題`, `大学音響課題`, `大学自習復習`, `サークル仕事`, `家事バイト等その他` |
| `サブカテゴリ` | セレクト | `3研`, `TRP`, `5研`, `その他` |
| `期限・テスト日` | 日付 | `Asia/Tokyo` |
| `ステータス` | セレクト | `未着手`, `進行中`, `完了`, `保留` |
| `優先度` | セレクト | `高`, `中`, `低` |
| `必要ポモドーロ数` | 数値 | 25分単位 |
| `完了ポモドーロ数` | 数値 | 実績コマ数 |
| `推定所要時間(分)` | 数値 | 自動同期 |
| `必要量メモ` | テキスト | 例：`第1〜3章 過去問15問` |
| `おすすめ勉強法` | テキスト | 自動提案を同期 |
| `次回リマインド` | 日付 | 自動同期 |
| `入力元` | セレクト | `Discord`, `Notion`, `Antigravity`, `Web` |
| `ローカルID` | テキスト | SQLite 紐付けキー |

#### DB②：`日別ミッション＆ログ`（`NOTION_DAILY_DB_ID`）
| プロパティ名 | 種類 | 選択肢・備考 |
| :--- | :--- | :--- |
| `ミッション名` | タイトル | 例：`[12/25] 音響信号処理レポート` |
| `実施日` | 日付 | `YYYY-MM-DD` |
| `対象タスク` | リレーション | DB① `タスク＆勉強マスター` を指定 |
| `カテゴリ` | セレクト | DB①と同じ5カテゴリ |
| `最初の一手` | チェックボックス | 朝の「最初の25分でやる1個」 |
| `割当ポモドーロ数` | 数値 | 今日の目標コマ数 |
| `割当時間(分)` | 数値 | 自動同期 |
| `実績ポモドーロ数` | 数値 | 完了コマ数 |
| `実施ステータス` | セレクト | `予定`, `進行中`, `完了`, `一部残し`, `翌日繰越` |
| `今日の勉強法ガイド` | テキスト | フェーズ別の具体手順 |
| `繰越回数` | 数値 | 自動カウント |
| `空き時間メモ` | テキスト | その日の空き枠サマリー |
| `ミッションキー` | テキスト | `YYYY-MM-DD::<task_id>` |

### 手順 C: Database ID の取得＆テスト
- 各DBを開いた URL `https://www.notion.so/<workspace>/<32桁ID>?v=...` の **32桁ID** を `.env` の `NOTION_TASKS_DB_ID` / `NOTION_DAILY_DB_ID` に記入。
- 確認（書き込みなし）：
```bash
python3 scripts/sync_notion.py --mode sync --dry-run
```

---

## 4. Discord（通知＆1行メモ取り込み）接続手順

### A. 定時通知用 Webhook（必須）
1. 自分の個人 Discord サーバーに `#daily-planner` チャンネルを作成。
2. チャンネル設定 → **連携サービス** → **ウェブフック** → 新しいウェブフック作成 → URL をコピー。
3. `.env` の `DISCORD_WEBHOOK_URL` に貼り付け。

### B. 1行メモ入力＆自動返信 Bot（推奨）
1. [Discord Developer Portal](https://discord.com/developers/applications) で新規 Application → **Bot** を作成し、Token を `.env` の `DISCORD_BOT_TOKEN` に設定。
2. Bot 画面で **MESSAGE CONTENT INTENT** を ON にする。
3. OAuth2 → URL Generator で `bot` スコープ、権限に `View Channels` / `Read Message History` / `Send Messages` を選択し、自分のサーバーへ招待。
4. メモ投稿用チャンネル（例：`#task-inbox`）のチャンネルIDをコピーし、`.env` の `DISCORD_INTAKE_CHANNEL_ID` に設定。
5. 取り込み方法（環境に合わせて選択）：
   - **非定常ポーリング（追加パッケージ不要・`/automation` 対応）**：`python3 scripts/discord_poll.py --replan`
   - **リアルタイム常駐Bot**：`pip install -r requirements.txt` 後、`python3 scripts/discord_bot.py`

> **曖昧な期限の確認返信方法**: Bot から `❓ 期限の確認が必要です（ID: in_xxxxxxxxxx）` と返信が来たら、そのメッセージにリプライで `12/30 23:59` と送るか、`in_xxxxxxxxxx 12/30 23:59` と投稿すると確定登録されます。

---

## 5. LINE Messaging API 接続手順（※LINE Notify不使用）

> サービス終了済みの LINE Notify は使用しません。1日3通 × 31日 ＝ 月93通のため、Messaging API の**無料プラン（月200通）**に余裕で収まります。

1. [LINE Developers Console](https://developers.line.biz/console/) でプロバイダーを作成し、**Messaging API チャネル**を新規作成。
2. 「Messaging API設定」タブで以下を取得：
   - **チャネルアクセストークン（長期）** → `.env` の `LINE_CHANNEL_ACCESS_TOKEN`
   - 画面の QR コードを自分のスマホ LINE で読み取り、公式アカウントを**友だち追加**。
3. **自分の User ID（`U` から始まる33文字）** を確認：
   - LINE Developers Console の「チャネル基本設定」→ **あなたのユーザーID**（`Uxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxx`）をコピーし、`.env` の `LINE_USER_ID` に設定。
4. 疎通テスト（プレビュー → 本送信）：
```bash
python3 scripts/notify.py --slot morning --channel line --dry-run
python3 scripts/notify.py --slot morning --channel line
```

---

## 6. iPhoneカレンダー（読み取り専用）接続手順

システム側から iPhone カレンダーへの書き込みは**一切行いません**。普段どおり iPhone のカレンダーアプリに予定を入れるだけで自動同期されます。

### 方式 A（最も簡単・推奨）：iCloud 共有カレンダー URL（`webcal://` / `.ics`）
1. iPhone「カレンダー」アプリ → 画面下「カレンダー」→ 同期したいカレンダー右の `i` をタップ。
2. **「公開カレンダー」** を ON →「リンクを共有」→ URL（`webcal://...`）をコピー。
3. `.env` の `ICLOUD_ICS_URLS` に貼り付け（複数カレンダーはカンマ区切り可）。

### 方式 B（非公開カレンダーのまま同期）：iCloud CalDAV 読み取り専用
1. [Apple Account 管理画面](https://account.apple.com/) → サインインとセキュリティ → **App用パスワード** を生成（通常の Apple ID パスワードは使わないこと）。
2. `.env` に以下を設定：
   - `ICLOUD_CALDAV_URL=https://caldav.icloud.com/`
   - `ICLOUD_CALDAV_USERNAME=あなたのApple IDメール`
   - `ICLOUD_CALDAV_APP_PASSWORD=生成したApp用パスワード`
   - `ICLOUD_CALDAV_CALENDARS=`（特定カレンダーのみに絞る場合はカンマ区切りで名前指定）

### 同期テスト
```bash
python3 scripts/sync_calendar.py --days 14
```

---

## 7. 定時実行（Mac `launchd` または `/automation`・`sidecar.json`）の設定

### 方法 A（Mac 運用・おすすめ）：1コマンドで全自動化（定時3回＋リアルタイム Discord Bot）
Mac のターミナルで以下を実行すると、`.venv` 作成＋`discord.py` 導入＋4つの `launchd` エージェント登録まで一気に完了します：

```bash
bash scripts/mac_launchd/install_mac_automation.sh
```

- **毎日 07:30 / 18:00 / 23:00（JST）**: `scripts/run_scheduled_slot.py` を自動実行（カレンダー同期 → 差分取込 → 通知 → Notion同期）
- **リアルタイム Discord 取り込み Bot**: Mac 起動中は Discord への1行メモ投稿から **1〜2秒で即登録・即返信・即 Notion 反映**（スリープ中の投稿も復帰時に自動キャッチアップ）
- 稼働確認：`bash scripts/mac_launchd/status_mac_automation.sh`
- 停止・解除：`bash scripts/mac_launchd/uninstall_mac_automation.sh`
- （※常駐Botではなく10分おきポーリングにしたい場合は `--poll-only` を付けて実行）

### 方法 B：Antigravity `/automation`（`sidecar.json`）
リポジトリルートの [sidecar.json](sidecar.json) に、日本時間（`CRON_TZ=Asia/Tokyo`）固定の3つの定時ジョブと最小権限（`agent_permissions`）を定義しています。

| 時刻（JST） | ジョブID | 実行内容 |
| :--- | :--- | :--- |
| **毎日 07:30** | `morning-briefing-0730` | カレンダー同期 → 差分取込 → 逆算計画＆勉強法＆最初の25分を Discord/LINE 送信 → Notion 反映 |
| **毎日 18:00** | `evening-check-1800` | Notion 進捗取込 → 期限要注意・残タスク・明日へ回す調整案を Discord/LINE 送信 |
| **毎日 23:00** | `night-wrapup-2300` | カレンダー同期 → 達成ログ集計・未消化分の翌日自動繰越・明日の予定＆ミッションを送信 → Notion 反映 |

- 無人実行時に不要な確認プロンプトで止まらないよう、`agent_permissions` で必要なスクリプト実行・`data/` 読み書き・4サービスへの通信のみ許可し、`rm` や既存 PWA ファイル削除・カレンダー書き込みを禁止しています。

---

## 8. 日常コマンド一覧・ルールカスタマイズ

```bash
# タスク登録（Antigravityチャット／CLIから）
python3 scripts/intake.py --text "12/28 音響工学レポート 2000字 3時間" --source Antigravity

# 曖昧期限の保留リスト確認・確定
python3 scripts/intake.py --list-pending
python3 scripts/intake.py --resolve-id "in_xxxxxxxxxx" --due-text "12/30 23:59"

# 逆算計画の再計算
python3 scripts/plan.py generate --days 14

# ポモドーロ実績の記録
python3 scripts/plan.py log-progress --task-id "task_xxxxxxxxxx" --done-pomodoros 2

# 通知プレビュー（外部送信なし）
python3 scripts/notify.py --slot morning --channel both --dry-run
python3 scripts/notify.py --slot evening --channel both --dry-run
python3 scripts/notify.py --slot night --channel both --dry-run
```

- **固定ルール変更**（稼働時間帯・食事ブロック・1日の上限ポモドーロ数）：[config/schedule_rules.json](config/schedule_rules.json)
- **カテゴリ／キーワード調整**：[config/categories.json](config/categories.json)
- **勉強法テンプレート調整**：[config/study_methods.json](config/study_methods.json)

---

## 9. Phase 2（自分専用Webダッシュボード）への拡張方法

- すべての更新処理のたびに、ローカル SQLite から統一スキーマの JSON スナップショット `data/exports/dashboard_snapshot.json`（`tasks`, `daily_plans`, `calendar_events`, `daily_availability`, `pending_clarifications`, `study_roadmaps`, `study_roadmap_days`, `study_weak_points`, `summary`）が自動生成されます。
- コアロジック（`scripts/core/`）は Notion / Discord / LINE から完全に分離されているため、将来 FastAPI や既存の [index.html](index.html) に接続する際も、`intake_memo()` / `generate_study_plan()` / `create_or_update_roadmap()` をそのまま再利用できます。

---

## 10. 詳細テスト勉強計画（`study-roadmap`）＆テスト勉強ハブ＆Gemini Notebook 連携

既存の Notion 2DB（`タスク＆勉強マスター` / `日別ミッション＆ログ`）の構造は一切変更せず、科目ごとの詳細ロードマップと Notion 3階層ページを自動生成できます。

### A. Notion「テスト勉強ハブ」の設定
1. Notion に空のページ **`テスト勉強ハブ`** を1枚作成し、右上メニュー `...` → **接続（Connections）** から既存のインテグレーションを追加します。
2. ページ URL 末尾の 32桁 ID を `.env` の `NOTION_STUDY_HUB_PAGE_ID=` に記入します（既存の親ページ配下に自動作成したい場合は `NOTION_ROOT_PAGE_ID=` でも可）。
3. 以下のコマンドで `テスト勉強ハブ → 2026後期 → 音響信号処理` の3階層と5ブロック（基本情報・周回プラン・到達ゴール・日毎テーブル・×印＆確認テストプロンプト）が自動生成されます：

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

### B. Discord からの進捗・つまずき（×印）・低エネルギー日モード
常駐 Bot が動いていれば、普段の Discord チャンネルに以下を送るだけで自動反映＆残り日割りの再編成＆Notion 科目ページ更新が行われます：
- 進捗報告：`音響信号処理 P.18まで終わった`（登録中が1科目だけなら `P.18まで終わった` でもOK）
- つまずき・×印メモ：`音響信号処理 問5が無理だった` → ×印リスト追記＋Gemini Notebook にそのまま貼れる解説プロンプトを即返信
- 疲れた日の省エネ切替：`今日は疲れた` → 本日を25分以内の最低限メニューへ縮小し、残りを翌日以降へ自動再配分

### C. Gemini Notebook（旧NotebookLM）公式 API / MCP 連携（オプション）
- **未設定でも問題なく動作**します（手動で `--notebook-url "https://notebook.google/notebook/..."` を渡せば Notion リンク＆ワンクリックコピー用プロンプトが使えます）。
- 自動でノートブック作成＆Web/YouTube/テキスト/PDF 追加まで行いたい場合（個人Googleアカウント・Public Preview 無料）：
  1. Google Auth Platform（Personal モード）でデスクトップ OAuth クライアント JSON を取得し、`data/state/gemini_notebook_client_secret.json` へ配置（`.gitignore` 対象）。
  2. Google Cloud コンソールで **Gemini Notebook API** を有効化。
  3. 初回認証を実行：
     ```bash
     python3 scripts/roadmap.py auth-notebook
     ```
  4. 科目作成時に `--create-notebook` を付けるとノートブックが自動作成され、以降 `python3 scripts/roadmap.py add-source --subject "音響信号処理" --type file --file slides.pdf` 等で資料を追加できます。
- **公式 MCP サーバー**（`https://notebook.googleapis.com/mcp`）を使うクライアントから直接接続して利用することも可能です。
- 質問応答・確認テスト生成は公式 Public Preview API 未対応のため非公式ハックは行わず、Notion 科目ページ内に配置した **ワンクリックコピー用プロンプト（Codeブロック）** からすぐ実行できる設計にしています。

### D. テスト勉強ハブ E2E デモ（外部API送信なし）
```bash
python3 scripts/run_roadmap_demo.py
```

---

## 11. 習慣化＆自動最適化 4機能（ストリーク・先延ばし仕分け・定期タスク・見積もり自動補正）

既存の Notion DB 構造・3回定時通知枠はそのまま維持し、以下4機能を裏方で自動稼働させています。

1. **連続記録（ストリーク）＆日曜23:00 週次達成まとめ**（`scripts/core/streak.py`）
   - 1ポモドーロ以上完了または低エネルギー日完走で連続日数をカウントし、毎日 `23:00` 通知の末尾に `🔥 連続4日目` を1行追加します。
   - 毎週日曜 `23:00` の通知には「今週の達成まとめ（完了タスク数・総作業時間・カテゴリ別内訳・一番頑張ったこと・ひとこと労い）」が自動追記されます。
2. **先延ばし常習タスクの仕分け（繰越3回以上）**（`scripts/core/triage.py`, `scripts/triage.py`）
   - `繰越回数 >= 3` の未完了タスクを `18:00` / `23:00` 通知で自動提示し、Discord 等から自然文で返信するだけで反映＆再計算できます：
     - `〇〇は①で`（2分着手→25分のミニタスクへ分解）
     - `〇〇は②で 1/10 23:59`（締切・優先度の見直し）
     - `〇〇は③で`（安全に `保留` へ移動。完全削除は `削除確定 <task_id>` でバックアップ取得後に実行）
3. **定期タスクの自動発生**（`scripts/core/recurring.py`, `scripts/recurring.py`）
   - `data/recurring_rules.json`（テンプレート：`config/recurring_rules.example.json`）で毎週・隔週・毎月・特定日のルールを管理し、毎朝 `07:30` に重複防止キー付きで自動生成します。
   - Discord から `毎月20日にシフト提出を追加` / `定期タスク シフト提出を停止` / `定期タスク一覧` の自然文操作にも対応します。
4. **見積もり誤差の自動補正**（`scripts/core/estimation_calibrator.py`）
   - 完了実績がカテゴリ（または種別）ごとに **3件以上** たまると、外れ値に強い**中央値**で補正係数（`0.7〜2.0倍` に安全制限）を自動算出し、次回以降の新規登録・逆算計画に反映します。

### 4機能一括 E2E デモ（外部API送信なし）
```bash
python3 scripts/run_habits_demo.py
```

---

## 12. 柔軟な4段階余力モード・終日予定スマート判定・Discord 1文字上書き

厳密な分単位計算ではなく、食事・休憩・移動などの余白を見込んだ **55%換算＋4段階余力モード** で現実的な1日の上限ポモドーロ数を自動推定します（[config/schedule_rules.json](config/schedule_rules.json) でいつでも編集可能）。

| 1文字 | モード名 | 目安時間 | ポモドーロ上限 |
| :---: | :--- | :--- | :--- |
| `1` | `ほぼ無理日` | 0〜25分 | **1ポモ**（低エネルギー25分メニューへ自動連動） |
| `2` | `バタバタ日` | 26〜59分 | **2ポモ**（50分） |
| `3` | `ふつう日` | 60〜119分 | **3〜4ポモ**（75〜100分） |
| `4` | `がっつり日` | 120〜180分 | **5〜7ポモ**（125〜175分） |

### 終日予定のスマート判定（`config/schedule_rules.json` の `all_day_event_rules`）
- **重い予定**（ライブ、公演、旅行、帰省、イベント 等）→ `ほぼ無理日`（1ポモ上限）
- **一部消費**（ご飯、飲み、遊び、買い物、病院、美容院、打ち合わせ 等）→ 余力モードを1段階下げる
- **メモ・締切系**（締切、提出、振込、シフト、誕生日 等）→ 空き時間は減らさない
- **判定に迷う終日予定** → `23:00`（翌日分）または `07:30`（当日分）の通知で軽く確認メモを表示

### Discord からの1文字上書き
- `07:30` / `23:00` の通知を見て変更したい時だけ Discord に `1` / `2` / `3` / `4`（または `今日ムリ` / `明日2` / `余力リセット`）と送ると、その日の割当ポモドーロ数とテスト勉強範囲を即再計算して Notion へ自動反映します（返信しなければカレンダー推定値をそのまま使用）。
- `21:00〜23:59` に数字1文字だけ送った場合は翌日分、それ以外の時間帯は当日分として自動判定します。

### 柔軟余力 E2E デモ（外部API送信なし）
```bash
python3 scripts/run_capacity_demo.py
```
