# Stock Data Platform

株式分析・為替確認・ウォッチリスト管理をまとめて扱える、FastAPI + シンプルなフロントエンドで構成された投資支援アプリです。

## このプロジェクトの目的

このアプリは、以下の目的で作成しています。

- ポートフォリオ管理＆ダッシュボード

## できること（概要）

- 株価・企業情報・財務情報・投資指標・ニュースの取得
- J-Quants 無料プランの API キーを設定すると、日本株の銘柄マスターと決算短信サマリーを同期できます。保存済みの年次・四半期決算を API と MCP から参照でき、システム統計に同期状況が表示されます。
- ウォッチリストで ROE を確認し、銘柄詳細で同業種の中央値・順位や、最大5期の PER・PBR と現在値を比較できます。ミックス指数は ROE と業種によって水準が変わります。
- 「ＮＴＴ」「トヨタ」「apple」のような会社名や銘柄コードからティッカーを検索し、銘柄詳細・ウォッチリストで選択できます。
- 投資信託（三菱UFJアセットマネジメントのファンド）の基準価額と統計を確認できます。「オルカン」「S&P500」「TOPIX」などで検索し、ウォッチリストに口数を入力すると株式や現金と一緒に評価できます。
- 為替レートの取得
- 「経済指標」タブで日米の株価指数、為替、商品先物、金利、VIX、ビットコインの現在値・前日比と推移を確認できます。
- ユーザー登録・ログイン、パスワード変更、全端末のログアウト、アカウント削除
- 複数のウォッチリストを管理。株数・口数と円の現金を任意で入力すると、円換算評価額と資産クラス・地域・通貨エクスポージャー・セクターの構成を確認できます。取得原価と損益の管理は証券会社の口座で行います。
- 「リスク分析」で現在の保有比率を過去1年・3年に当てはめた変動率、最大ドローダウン、VaR、相関、ストレスシナリオと、記録開始後の評価額推移を確認できます。同じ指標は Claude からも取得できます。投資信託の履歴が短い場合は代替指標を使います。 [計算方法](docs/API.md#ポートフォリオのリスク分析と評価額履歴)
- ウォッチリストはキャッシュを先に表示し、株価などを銘柄ごとにバックグラウンドで更新します。
- JSONバックアップとCSV出力。タグと銘柄メモはAPI、バックアップ、MCPから参照できます。
- Claudeの `get_watchlist` で株数・現金・構成比と集計対象から外れた銘柄を参照できます。
- API利用統計の確認

旧ポートフォリオ画面はウォッチリストに統合しました。起動時のマイグレーション `0007` で旧保有銘柄をデフォルトリストに移し、取得単価・取得日・保有メモを破棄します。

投資信託のデータは三菱UFJアセットマネジメントの投信情報APIから取得します。基準価額は営業日の夕方（日本時間）に更新され、アプリは約6時間キャッシュします。日次履歴は初回利用以降に取得した値から蓄積します。データは個人の自ホスト利用向けで、公開・再配布は禁止です。[投信情報API利用規約](https://www.am.mufg.jp/tool/webapi/agreement.html)

## ドキュメント構成

- フロントエンド詳細: [docs/FRONTEND.md](docs/FRONTEND.md)
- バックエンドAPI詳細: [docs/API.md](docs/API.md)
- LXC・systemd・Docker での運用: [docs/DEPLOY.md](docs/DEPLOY.md)
- アカウント設定で読み取り専用 APIトークンを発行し、Claude Code をアプリの `/mcp` に接続できます。Claude Desktop の stdio 接続も利用できます。[Claude 連携手順](docs/MCP.md)

## セットアップ

パッケージ管理には [uv](https://docs.astral.sh/uv/) を使います。

```bash
# uv のインストール（未導入の場合）
# macOS / Linux
curl -LsSf https://astral.sh/uv/install.sh | sh
# Windows (PowerShell)
powershell -ExecutionPolicy ByPass -c "irm https://astral.sh/uv/install.ps1 | iex"

# 仮想環境 (.venv) の作成と依存パッケージ・開発ツールのインストール
uv sync

# サーバー起動（既定は 127.0.0.1:8000、1ワーカー）
uv run python -m app

# 自動リロードを使う場合
uv run uvicorn app.main:app --reload --reload-dir app --workers 1 --no-proxy-headers
```

`uv run` はプロジェクト直下の `.venv` を自動で使うため、仮想環境の有効化（activate）は不要です。
`uv sync` は pytest・ruff などの開発ツールもインストールします。
従来の `uv run uvicorn app.main:app --reload --reload-dir app` でも開発できます。上の例では転送ヘッダーの検証をアプリの `TRUSTED_PROXIES` に任せています。

```bash
uv run pytest
uv run ruff check
uv run basedpyright
# フロントエンド検証（Node.js 22、追加のnpm依存なし）
node --test "tests/frontend/**/*.test.mjs"
```

フロントエンドの `.js` は ES Modules です。Node.js 22.17 以降は構文を自動検出できるため、
`package.json` や追加ローダーなしで上記コマンドを実行できます。
テストのDOM shimはブラウザー向けの描画文字列を検証します。

実ブラウザーでユーザー操作を検証するには、Chromium をインストールして E2E テストを実行します。

```bash
uv run playwright install chromium
uv run pytest -m e2e
```

通常の `uv run pytest` は E2E を除外します。E2E はループバック上の Uvicorn を起動し、
一時 SQLite に通常どおり Alembic マイグレーションを適用します。
`tests/e2e/server.py` がテスト用のプロバイダーをプロセス内で注入し、銘柄検索用のデータを投入します。
通常のアプリ起動にはこのエントリーポイントを使用しません。
ブラウザーからの外部接続も遮断し、CDN の Chart.js はアプリが生成した系列を Canvas に描画するテスト実装で置き換えます。
失敗時のスクリーンショットと Playwright トレースは `tests/e2e/artifacts/` に保存されます。

コミット時に lint・型検査・依存関係の整合性チェックを実行するには、環境作成後に `uv run pre-commit install` を実行します。フックはローカルの開発ツールを使います。

pip を使う場合も `pip install -r requirements.txt` で導入できます。
`requirements.txt` は `uv.lock` から生成されるファイルです。依存関係は `pyproject.toml` で管理します。

設定は `.env.example` を参考に `.env` で指定します。フロントエンドはAPIと同一オリジンで配信されるため、`CORS_ORIGINS` は既定で空欄（CORSミドルウェアなし）です。
別オリジンのフロントエンドを使う場合だけ `CORS_ORIGINS=http://a.example, http://b.example` のように許可先を指定してください。JSON配列も使え、前後の空白と空要素は除去します。
認証はBearerヘッダーを使い、Cookie等のCORS資格情報は許可しません。許可メソッドはGET/POST/PUT/DELETE/OPTIONSで、Authorization、Content-Type、X-Request-IDを送信できます。`*` と資格情報の併用は拒否します。

ログイン・登録とデータ取得のレート制限は既定で有効です。`RATE_LIMIT_*` 設定と429応答の詳細は [APIガイド](docs/API.md) を参照してください。

### セキュリティ設定

- `REGISTRATION_MODE=first_user`（既定）では、ユーザーが0件の間だけ新規登録できます。ユーザーが既にいる環境で新規登録を許可するには `open` を指定します。`closed` は新規登録を常に無効にします。
- `APP_ENV=production` または `HOST` がループバック（`127.0.0.1`、`::1`、`localhost`）以外の場合は、32文字以上のランダムな `SECRET_KEY` を設定してください。[デプロイ手順](docs/DEPLOY.md)
- 「すべての端末からログアウト」ではセッションとAPIトークンが失効します。パスワード変更後もAPIトークンは使用できます。APIトークンの作成には現在のパスワードが必要です。[MCP ガイド](docs/MCP.md)

### J-Quants の設定

J-Quants の無料プランに登録し、ダッシュボードで API キーを発行して、`.env` に `JQUANTS_API_KEY=発行したキー` を設定します。無料プランのデータは12週間遅れで、個人投資家の個人利用向けです。初回同期と各設定の詳細はデプロイ手順を参照してください。[J-Quants の運用設定](docs/DEPLOY.md#j-quants-の設定)

| 設定 | 既定値 | 用途 |
| --- | --- | --- |
| `JQUANTS_API_KEY` | 空欄 | API キー。空欄なら同期とデータの読み取りは無効 |
| `JQUANTS_ENABLED` | `true` | キー設定済みの環境で有効化 |
| `JQUANTS_REQUESTS_PER_MINUTE` | `4` | 連続する60秒間に送る最大リクエスト数 |
| `JQUANTS_BASE_URL` | `https://api.jquants.com/v2` | 接続先。テスト用に変更可能 |
| `JQUANTS_HISTORY_YEARS` | `2` | 初回同期で遡る年数 |
| `JQUANTS_DELAY_WEEKS` | `12` | 同期対象の終了日を当日から遡る週数 |

### EDINET の設定

日本株の詳細画面に、大量保有報告書・自己株券買付状況報告書・公開買付（TOB）関連書類の一覧を表示します（出典: EDINET（金融庁））。EDINET でアカウントを作成し、電話番号の多要素認証のあと API キーを発行して、`.env` に `EDINET_API_KEY=発行したキー` を設定します。キーは個人用のため共有しないでください。初回同期は `EDINET_HISTORY_DAYS × EDINET_MIN_REQUEST_INTERVAL_SECONDS`（既定で約20分）かかります。設定と CLI の詳細はデプロイ手順を参照してください。[EDINET の設定](docs/DEPLOY.md#edinet-の設定)

## アクセス先

- アプリ: `http://localhost:8000/`
- ヘルスチェック: `http://localhost:8000/health`
- OpenAPI 定義: `http://localhost:8000/openapi.json`

## 画面イメージ

### 銘柄リスト比較
![銘柄リスト比較](docs/images/ScreenShots_2.png)

### 詳細ビュー
![詳細ビュー](docs/images/ScreenShots_1.png)

### システム統計
![システム統計](docs/images/ScreenShots_3.png)

## データベースのマイグレーション

起動時に Alembic の `upgrade head` が自動実行されます。従来の `create_all` で作成したDBも移行できます。キャッシュの重複は最新の取得日時（同時刻なら最大ID）を残して整理し、ユーザーデータは保持します。

開発時の手動適用: `uv run alembic upgrade head`

モデル変更時のリビジョン作成: `uv run alembic revision --autogenerate -m "変更内容"`

`CACHE_RETENTION_DAYS`（既定180日）はキャッシュ保持期間の下限です。テーブルごとに、この設定と「そのテーブルで最長のTTL + `CACHE_STALE_MAX_DAYS`」の長い方を適用します。期限を過ぎたキャッシュは起動時と書き込み時（プロセス内で最大1時間に1回）に削除します。ユーザー関連テーブルは削除対象に含みません。

株価は15分、ニュースは1時間キャッシュします。市場が閉まっている間（夜間と週末）は、株価と日足履歴を取得し直しません。データ提供元からの取得に失敗した場合、TTLを過ぎてから `CACHE_STALE_MAX_DAYS`（既定30日、0で無効）以内の保存済みデータを `stale: true` と取得日時 `cached_at` 付きで返します。為替の最終取得レートはSQLiteに保存し、再起動後も参照できます。同時取得の共有はプロセス内に限られます。

`CACHE_WARM_ENABLED=true` で、全ユーザーのウォッチリストに登録された銘柄の株価・基準価額とUSD/JPYをバックグラウンドで更新できます。既定は無効で、有効時は `CACHE_WARM_INTERVAL_MINUTES`（既定60分）ごとに最大 `CACHE_WARM_CONCURRENCY`（既定2件）を並行更新します。提供元のレート制限に達した場合はその回を止め、次の更新まで待機します。

銘柄検索のディレクトリには、個人利用向けに実行時に取得する JPX 上場銘柄一覧と Nasdaq Trader Symbol Directory を使います。銘柄一覧はリポジトリに同梱していません。`SYMBOL_DIRECTORY_ENABLED`（既定 `true`）の場合、起動時に未取得または `SYMBOL_DIRECTORY_MAX_AGE_DAYS`（既定7日）を過ぎた市場をバックグラウンドで更新します。手動更新と設定の詳細はデプロイガイドを参照してください。 [docs/DEPLOY.md](docs/DEPLOY.md)

ニュースは既定で過去30日間を検索します。`NEWS_PERIOD` で期間を変更でき、空欄にすると期間制限がなくなります。指定した期間に記事が見つからない場合は、期間を外して一度だけ検索し直します。公開日時はUTCで返し、旧形式のキャッシュも読み取り時に変換します。
