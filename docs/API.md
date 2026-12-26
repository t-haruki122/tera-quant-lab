# API Guide

プロジェクト全体説明へ戻る: [README.md](../README.md)

## 概要

バックエンドは FastAPI ベースの REST API で、株式データ・為替・ユーザー管理・統計情報を提供します。

## エンドポイント一覧

| 分類 | 主な機能 | 主なエンドポイント |
|---|---|---|
| 銘柄検索 | 銘柄名・ティッカー・協会コードから日米株・投資信託を検索 | `GET /symbols/search` |
| 投資信託 | 基準価額・統計・蓄積済みの日次履歴 | `GET /stock/{symbol}/fund` |
| 株価 | 現在価格、過去価格の取得 | `GET /stock/{symbol}`、`GET /stock/{symbol}/history` |
| 企業分析 | 財務情報、企業プロフィール、投資指標の取得 | `GET /stock/{symbol}/financials`、`GET /stock/{symbol}/profile`、`GET /stock/{symbol}/indicators` |
| 株価水準 | 同業種の指標比較と年次 PER・PBR | `GET /stock/{symbol}/peers`、`GET /stock/{symbol}/valuation-history` |
| ニュース | 銘柄関連ニュースの取得 | `GET /stock/{symbol}/news` |
| 為替 | 通貨ペアの現在レート取得 | `GET /forex/{pair}` |
| 経済指標 | 主要な市況データと日次終値の推移 | `GET /market/overview` |
| J-Quants | 日本株の決算短信サマリーと同期状況 | `GET /stock/{symbol}/jq-financials`、`GET /jquants/status` |
| ユーザー機能 | ユーザー登録/ログイン、銘柄リスト管理、タグ管理 | `POST /user/register`、`POST /user/login`、`/user/{user_id}/lists...` |
| Claude 連携 | APIトークンの発行・無効化、読み取り専用 MCP | `/user/{user_id}/api-tokens`、`/mcp` |
| ウォッチリストの保有資産 | 株数・現金の設定、円換算評価、構成比 | `GET /user/{user_id}/lists/{list_id}/summary` |
| ポートフォリオ分析 | 現在の保有比率でのリスク指標、記録した日次評価額 | `GET /user/{user_id}/lists/{list_id}/risk`、`GET /user/{user_id}/lists/{list_id}/history` |
| 運用 | API利用統計と稼働状態の取得 | `GET /stats`、`GET /health` |

## 主な機能詳細

### 銘柄検索

`GET /symbols/search?q=トヨタ&limit=10` は認証不要です。`q` は前後の空白を除いて1〜50文字、`limit` は1〜20件（既定10件）です。全角と半角、英字の大小、ひらがなとカタカナの違いを揃え、ティッカー・日本の銘柄コードの完全一致、ティッカーの前方一致、会社名の前方一致・部分一致・類似一致の順に候補を返します。

```json
{"items":[{"symbol":"7203.T","name":"トヨタ自動車","market":"JP","segment":"プライム","sector":"輸送用機器","is_etf":false,"source":"jpx"}]}
```

`market` は `JP` または `US` です。`segment` と `sector` は情報がない場合に `null` になります。`source` は JPX の `jpx`、Nasdaq Trader の `nasdaqtrader`、キャッシュ済みの企業プロフィールの `profile`、Yahoo Finance の `yahoo`、投資信託の `fund` のいずれかです。株式のローカル候補が弱い検索では Yahoo Finance で候補を補います。Yahoo Finance が応答できない場合も HTTP `200` でローカル候補を返します。

投資信託の検索結果は `segment: "投資信託"`、`source: "fund"` です。`オルカン`、`S&P500`、`TOPIX` などで組み込みの3本が見つかります。`03317172` のような協会コードや `FUND-03317172` を指定すると提供元のデータで照合します。未対応のコードは日本語のエラーを含む `404` を返します。

### 投資信託の基準価額と統計

`GET /stock/FUND-0331418A/fund` は `association_code`、`fund_cd`、`isin`、`name`、`base_date`（YYYY-MM-DD）、`nav`、`cancellation_price`、`net_assets`、`change`、`change_pct` を返します。基準価額はJPYの1万口あたりです。`stats` には期間別の騰落率（`returns`）、リスク（`risk`）、リスク・リターン比（`risk_return`）、最高・最低基準価額と日付（`max_nav`、`min_nav`）が入ります。`history` は `base_date` と `nav` の日次データです。`source_credit` を表示時に添えてください。

データ: 三菱UFJアセットマネジメント 投信情報API。対応するシンボルは `FUND-` に8桁の英数字を続けます。基準価額は営業日の夕方（日本時間）に更新され、約6時間キャッシュします。提供元の一時的な障害時は、利用可能なキャッシュを `stale` と `cached_at` 付きで返します。マイグレーション `0012` で作成する `fund_navs` に、初回利用以降に取得した日付ごとの値を蓄積します。データは自ホストするアプリの画面とMCPでの個人利用に限り、公開・再配布は禁止です。[投信情報API利用規約](https://www.am.mufg.jp/tool/webapi/agreement.html)

### 1. 株価・分析データ

- 現在株価: `GET /stock/{symbol}`
  - 取引通貨を取得できた場合は `currency` も返します。
- 過去株価: `GET /stock/{symbol}/history`
- 財務情報: `GET /stock/{symbol}/financials`
- 財務履歴: `GET /stock/{symbol}/financials/history`
  - 財務情報と財務履歴の `currency` は売上高・純利益の報告通貨です。報告通貨が不明な場合は取引通貨を使用し、どちらも不明な場合は `null` を返します。
- 企業プロフィール: `GET /stock/{symbol}/profile`
- 投資指標: `GET /stock/{symbol}/indicators`
  - D/Eレシオ（`debt_to_equity`）はパーセント単位です。たとえば `133.16` は自己資本に対する負債の比率が 133.16%（約1.33倍）であることを示します。
  - PER または PBR が 0 以下の場合、投資指標とウォッチリスト概要のミックス指数（`mix_index`）は `null` になります。
- 関連ニュース: `GET /stock/{symbol}/news`

東証銘柄は「7203 株価」のような語句で日本語ニュースを検索します。検索期間は全市場で `NEWS_PERIOD`（既定 `30d`、空欄で無期限）を使い、該当記事が0件なら期間を外して一度だけ再検索します。配信元は `publisher` で返し、既存クライアント向けの `source` にも同じ値が入ります。

`history` の主なクエリパラメータ:

| パラメータ | 説明 | 例 |
|---|---|---|
| `start_date` | 開始日 (`YYYY-MM-DD`) | `2025-01-01` |
| `end_date` | 終了日 (`YYYY-MM-DD`) | `2025-01-31` |
| `interval` | 取得間隔 | `1d`, `1wk`, `1mo` |

開始日は終了日以前にしてください。開始日だけを指定した場合は UTC の当日までの期間を検証します。`HISTORY_MAX_SPAN_YEARS` の既定は20年で、上限を超える期間は HTTP `422` です。
株価やウォッチリストの銘柄は前後の空白を除いて大文字に揃えます。英数字または `^` で始め、英数字と `^ . = -` を使って20文字以内で指定してください。

`history` の各行には日付 `date`、四本値 `open`、`high`、`low`、`close`、出来高 `volume`、および次のテクニカル指標が含まれます。

| フィールド | 計算方法 |
|---|---|
| `sma_25`, `sma_50`, `sma_75`, `sma_200` | 指定本数の終値の単純移動平均 |
| `rsi_14` | 14本の RSI（Wilder 方式） |
| `macd` | 終値の EMA(12) − EMA(26) |
| `macd_signal` | MACD の EMA(9) |
| `macd_hist` | MACD − シグナル |
| `bb_upper`, `bb_middle`, `bb_lower` | 20本の終値の単純移動平均と、そこから母標準偏差（`ddof=0`）の ±2 倍に当たる上下限 |

EMA は最初の N 本の単純平均で開始し、以降は重み `2 / (N + 1)` で更新します。週足・月足では集約後の終値で各指標を計算します。開始日を指定すると、計算に必要な過去のバーも取得し、レスポンスは指定期間に絞ります。上場間もない銘柄などで必要本数が揃わない値は `null` です。ボリンジャーバンドは20本目、MACD は26本目、シグナルとヒストグラムは34本目から値が入ります。
レスポンスでは MACD とボリンジャーバンドを小数第4位に、SMA と RSI を小数第2位に丸めます。

### 同業種比較と年次 PER・PBR

`GET /stock/{symbol}/peers` は `symbol`、`sector_name`、`sector_source`、`peer_count`、`as_of`、`metrics`、`peers`、`notes` を返します。`as_of` は集計対象の最新開示日または指標キャッシュ日です。株価の取得日は含みません。企業以外の銘柄では比較結果が空になります。

- 日本株は JPX 33業種（`jpx33`）の保存済み決算を使います。通期を優先し、ROE、営業利益率、自己資本比率、売上高成長率を比較します。売上高成長率は直近2期の通期実績を使います。J-Quants の無料プランでは決算データが12週間遅れです。
- `prices=false` を指定すると、JPX 33業種の比較では株価を使う指標を省きます。既定では PER、PBR、ミックス指数、配当利回りも返します。株価は保存済みの値を優先し、不足分は業種ごとに1回まとめて取得し、日本時間の当日中は同じアプリプロセスで再利用します。PER は通期 EPS、PBR は BPS を使い、分母が0以下の場合は `null` です。
- 米国株などと J-Quants の比較データがない日本株は、保存済みプロフィール・投資指標だけで比較します。キャッシュに同じ業種の銘柄が5件以上あれば `yahoo_industry`、それ以外は `yahoo_sector` です。
- `metrics` の各行に `key`、`label`、`value`、`rank`、`percentile`、`median`、`count`、`higher_is` が入ります。指標別に欠損値を除き、`count` は対象銘柄を含む有効値の件数です。5件以上で対象銘柄の値があるとき、数値の降順で順位を付けます。同じ値は同順位で、最高値のパーセンタイルは100です。ROE、利益率、自己資本比率、成長率、配当利回りはパーセント単位です。`higher_is` は `better`、`cheaper`、`neutral` のいずれかで、PER・PBR は値が高いほど倍率が高いため `cheaper` の指標では値の低い側が割安です。
- `peers` は比較対象の銘柄を時価総額順に最大10件返します。各行に `symbol`、`name`、`per`、`pbr`、`roe`、`mix_index`、`dividend_yield`、`market_cap` が入ります。`peer_count` は対象銘柄を含む母集団の件数です。

`GET /stock/{symbol}/valuation-history` は `symbol`、`price_currency`、`points`、`current`、`band`、`notes` を返します。`points` は最大5期で、各点に `period_end`、`eps`、`bps`、`price`、`price_date`、`per`、`pbr`、`mix_index`、`roe`、`statement_currency`、`source` が入ります。日本株は同じ期の J-Quants を優先し、Yahoo Finance の年次損益計算書と貸借対照表で期間を補います。その他は Yahoo Finance の年次データを使います。

株価は期末当日から7日以内で最初の日足終値です。既存の履歴キャッシュと価格調整方式を使います。決算通貨と取引通貨の間に換算が必要な場合、米ドル・円は価格日以前7日以内の保存済み USD/JPY を使います。必要な通貨やレートを確認できない場合は倍率を `null` にし、`notes` に理由を返します。EPS・BPS は報告通貨のまま返し、0以下の分母に対応する倍率は `null` です。`current` は現在の投資指標、`band.per` と `band.pbr` は履歴の有効値の `min`、`median`、`max` です。

### J-Quants の決算短信サマリー

両方とも公開の読み取り専用 API です。読み取り専用 API トークンも利用できます。決算短信は SQLite に保存されたデータから返し、無料プランでは12週間遅れです。

- `GET /jquants/status` は `enabled`、キーの設定有無を表す `configured`、`issues_count`、`summaries_count`、`window`（`start`、`end`）、`last_synced_date`、`backfill_complete`、`last_error`、`last_success_at` を返します。日付は日本時間、成功時刻は UTC です。`progress.synced_days` と `progress.total_days` は処理済みと対象の平日数です。取得範囲外と明示されて処理を進めた直近の日が `last_rejected_date` に入ります。無効時は件数が0で `window` は `null` になります。キーの値は応答に含まれません。
- `GET /stock/7203.T/jq-financials` は `symbol`、`source`、`currency`、`delay_weeks`、`delay_note`、`summaries` を返します。決算の年次・四半期データは開示日・時刻の降順です。各行には `disc_no`、`doc_type`、`consolidated`、`period_type`、対象期間、業績・配当・予想などの開示値が含まれます。金額は円、欠損値は `null` です。海外銘柄、未取得銘柄、無効時は `200` で空の `summaries` と理由の `note` を返します。

`roe_calc` は通期の純利益を当期・前期末の平均自己資本で割った値で、比較可能な前期末の値がなければ当期末の自己資本を使います。`operating_margin` は営業利益を売上高で割った値です。`equity_ratio` は開示値を優先し、欠損時には自己資本を総資産で割ります。計算した比率は小数（`0.12` は12%）で、除数が0または計算に必要な値が欠ける場合は `null` です。配当性向や ROE などの開示比率は提供値を保持します。

### 2. 為替データ

- 為替レート: `GET /forex/{pair}`
- 通貨コードを英字6文字で指定します。`USDJPY` は内部で `USDJPY=X` に補完されます。
- 為替レートはSQLiteに保存し、TTLは1時間です。キャッシュはアプリの再起動後も利用できます。

### 経済指標

`GET /market/overview?cached=false` は認証不要で、株価履歴などと同じデータ読み取りレート制限が適用されます。既定の `cached=false` では、株価・為替・日次履歴の既存キャッシュと有効期間を利用し、必要なデータを更新します。ドル円（`JPY=X`）の現在値は `GET /forex/USDJPY` とキャッシュを共有します。`cached=true` は SQLite に保存済みのデータだけを返し、有効期限を過ぎたデータも `stale: true` で返します。

レスポンスの `as_of` は生成時刻（UTC）です。`indicators` には日本、米国、為替、商品、金利・リスク、暗号資産の指標が固定順で入ります。各要素のフィールドは次のとおりです。

| フィールド | 説明 |
|---|---|
| `symbol`、`name`、`group`、`note` | Yahoo のティッカー、日本語名、分類、補足。TOPIX は連動ETF `1306.T` の価格を使用します。 |
| `unit`、`currency` | 表示単位は `points`、`jpy`、`usd`、`usd_per_oz`、`usd_per_barrel`、`yield_pct` のいずれか。通貨のない指標の `currency` は `null`。 |
| `value`、`previous_close`、`change` | 現在値、前日終値、前日比の値幅。欠損時は `null`。 |
| `change_pct` または `change_pt` | 通常は百分率、米10年国債利回り（`^TNX`）ではパーセントポイント。利回りの `value: 4.25` は 4.25% を表します。 |
| `as_of`、`sparkline` | 各指標の市場時刻（取得できなければ取得時刻）と、日次終値の最大30件（古い順）。未取得時は `null` と `[]`。 |
| `stale`、`error` | 有効期限の過ぎたデータを含むかどうかと、更新できなかったデータの説明。個別の取得失敗でも一覧は HTTP `200` で返ります。 |

経済指標の `GET /stock/{symbol}` は日本語名 `name` と表示単位 `unit` を、`GET /stock/{symbol}/history` は `unit` を追加で返します。

### 3. ユーザー・ウォッチリスト

- ユーザー登録: `POST /user/register`
- 新規登録の可否: `GET /user/registration-status`
- ログイン: `POST /user/login`
- パスワード変更 `POST /user/{user_id}/password`
- 全セッションの失効 `POST /user/{user_id}/logout-all`
- アカウント削除 `DELETE /user/{user_id}`
- JSONバックアップ `GET /user/{user_id}/export`、`POST /user/{user_id}/import`
- デフォルトリスト取得: `GET /user/{user_id}/default-list`
- リスト一覧/作成: `GET/POST /user/{user_id}/lists`
- リスト詳細/更新/削除: `GET/PUT/DELETE /user/{user_id}/lists/{list_id}`
- ウォッチリスト概要 `GET /user/{user_id}/lists/{list_id}/summary`
- リストのCSV出力 `GET /user/{user_id}/lists/{list_id}/export.csv`
- 銘柄追加: `POST /user/{user_id}/lists/{list_id}/items`
- 銘柄削除: `DELETE /user/{user_id}/lists/{list_id}/items/{symbol}`
- 銘柄の株数・リストの現金を設定するAPIは「ウォッチリストの保有株数と現金」を参照してください。
- タグ更新: `PUT /user/{user_id}/lists/{list_id}/items/{symbol}/tags`
- 銘柄メモ取得/保存: `GET/PUT /user/{user_id}/memo/{symbol}`

#### 認証トークン

`POST /user/register` と `POST /user/login` は JSON の `username`、`password` を受け取り、次の形式を返します。
新規登録のパスワードは8文字以上です。8文字未満の場合は HTTP `400` と `detail: "パスワードは8文字以上にしてください"` を返します。既存ユーザーのログインにはこの最小文字数を適用しません。

`GET /user/registration-status` は認証不要で、現在の登録可否を `{"enabled":true}` または `{"enabled":false}` で返します。`REGISTRATION_MODE=first_user`（既定）ではユーザーが0件の間だけ、`open` では常に登録可能です。`closed` では登録を無効にします。無効時の `POST /user/register` は `403` と `{"detail":"新規登録は無効になっています"}` を返します。

```json
{"id": 1, "username": "taro", "access_token": "<JWT>", "token_type": "bearer"}
```

`/user/{user_id}/...` の操作には、取得したセッション JWT を `Authorization: Bearer <JWT>` ヘッダーで送信してください。後述する読み取り専用 API では APIトークンも使えます。
未指定・不正・期限切れのトークンは `401`、トークンのユーザーとURLの `user_id` が異なる場合は `403` です。
自分の `user_id` を指定しても、他人の `list_id` は読み書きできません。メモもユーザーごとに分離されます。
株価・分析・為替・統計の取得には認証不要です。

#### 読み取り専用 APIトークン

次の管理 API は本人のセッション JWT が必要です。

| メソッドとパス | 動作 |
| --- | --- |
| `GET /user/{user_id}/api-tokens` | トークン一覧を返します。 |
| `POST /user/{user_id}/api-tokens` | `{"name":"Claude Code","expires_in_days":90,"current_password":"your-password"}` を受け取り、`201` で作成します。 |
| `DELETE /user/{user_id}/api-tokens/{token_id}` | トークンを即時に無効化して `204` を返します。本人の一覧にない ID は `404` です。 |

`current_password` は必須です。不一致の場合は `403` と日本語の `detail` を返し、ログインと同じユーザー名と IP の失敗回数に加算します。上限に達すると `429` を返します。

`name` は前後の空白を除いて1〜50文字、`expires_in_days` は `null`（期限なし）、`30`、`90`、`365` のいずれかです。作成時に有効なトークンが10件ある場合は `409` です。作成・一覧で返すメタデータは `id`、`name`、`token_prefix`、`created_at`、`last_used_at`、`expires_at`、`expired` です。日時は UTC で、最終使用と有効期限は `null` の場合があります。作成レスポンスに限り `token` として全文を返します。トークンは全端末ログアウトとアカウント削除で削除され、JSON バックアップの対象外です。

`Authorization: Bearer <APIトークン>` を使える REST エンドポイントは次のとおりです。無効化済み・期限切れのトークンは `401` です。`GET /user/me` は `{"id": 1}` の形式で認証中のユーザー ID を返します。

- `GET /user/me`
- `GET /user/{user_id}/lists`
- `GET /user/{user_id}/lists/{list_id}/summary`
- `GET /user/{user_id}/lists/{list_id}/risk`
- `GET /user/{user_id}/lists/{list_id}/history`
- `GET /symbols/search`
- `GET /jquants/status`
- `GET /stock/{symbol}`
- `GET /stock/{symbol}/history`
- `GET /stock/{symbol}/fund`
- `GET /stock/{symbol}/profile`
- `GET /stock/{symbol}/indicators`
- `GET /stock/{symbol}/financials`
- `GET /stock/{symbol}/financials/history`
- `GET /stock/{symbol}/jq-financials`
- `GET /stock/{symbol}/peers`
- `GET /stock/{symbol}/valuation-history`
- `GET /stock/{symbol}/news`
- `GET /forex/{pair}`
- `GET /market/overview`

#### Streamable HTTP MCP

`/mcp` と `/mcp/` は APIトークンで認証する MCP の接続先です。毎回 `Authorization: Bearer <APIトークン>` を送信します。未指定、無効なトークン、セッション JWT は `401` と `WWW-Authenticate: Bearer` を返します。異なる `Origin` は `403` です。クライアントの設定手順は [MCP ガイド](MCP.md) にあります。

```bash
curl -X POST http://localhost:8000/user/login \
  -H "Content-Type: application/json" \
  -d '{"username":"taro","password":"your-password"}'

# レスポンスの access_token と id を使用
curl http://localhost:8000/user/1/lists \
  -H "Authorization: Bearer <access_token>"
```

JWTの署名方式はHS256、有効期間は既定で1440分（24時間）です。期限切れ後は再ログインしてください。
JWT の `ver` がアカウントのトークンバージョンと一致する間だけ認証できます。従来の `ver` がないトークンはバージョン 0 として扱います。失効したトークンも `WWW-Authenticate: Bearer` ヘッダー付きの `401` を返します。
`.env` の `SECRET_KEY` には、運用前に十分長いランダムな秘密値を必ず設定してください（例: `uv run python -c "import secrets; print(secrets.token_urlsafe(48))"`）。
ループバックでの開発起動では、既定値または32文字未満のキーで警告が出ます。本番またはループバック以外の待ち受けでは起動に失敗します。有効期間は `ACCESS_TOKEN_EXPIRE_MINUTES` で変更できます。
パスワードはArgon2で保存し、旧SHA-256形式のパスワードはログイン成功時に自動移行します。

フロントエンドはユーザー情報とトークンをlocalStorageに保存して送信します。トークンを送信したリクエストの `401` 時は保存情報とキャッシュを消去してログイン画面を表示します。未ログイン時の認証失敗では入力内容を保持してエラーを表示します。
ログイン・ログアウト時にもGETキャッシュを消去します。

#### アカウント管理

以下の操作は所有者の Bearer トークンが必要です。認証失敗は `401`、別のユーザーへのアクセスは `403` です。

| リクエスト | JSON 本文の例 | 成功時 |
|---|---|---|
| `POST /user/1/password` | `{"current_password":"old-password","new_password":"new-password"}` | `200`。変更前のセッション JWT をすべて失効させ、新しい JWT を返します。APIトークンは引き続き使用できます。 |
| `POST /user/1/logout-all` | なし | `204`。操作に使用したセッション JWT を含め、本人の全セッションと全APIトークンを失効させます。 |
| `DELETE /user/1` | `{"current_password":"current-password"}` | `204`。ユーザー、リスト（株数・現金を含む）、タグ、メモ、APIトークンをまとめて削除します。 |

パスワードの不一致や新しいパスワードの文字数不足は日本語の `detail` を含む `400`、必須項目の欠落や型違いは `422` です。現在のパスワードを検証する操作はログインと同じ失敗回数・IP 試行回数の制限を使い、上限到達時に `429` を返します。

#### リストの管理と概要

`POST /user/1/lists` と `PUT /user/1/lists/2` は `{"name":"配当株"}` を受け取り、`200` で `id`、`name`、`created_at`、`updated_at` を返します。名前の前後の空白を除き、1〜50文字を受け付けます。範囲外は `400`、同じユーザーの別のリストと名前が一致する場合は `409` です。

`GET /user/1/lists` は `lists` と `default_list_id` を返します。デフォルトは最も早く作成されたリストです。デフォルトリスト（最後の1件を含む）を `DELETE /user/1/lists/2` で削除しようとすると `400` です。ほかのリストを削除すると `200` と `{"message":"リストを削除しました"}` を返します。対象が見つからない場合は `404` です。

#### ウォッチリストの保有株数と現金

| メソッドとパス | 本文と応答 |
|---|---|
| `PUT /user/{user_id}/lists/{list_id}/items/{symbol}/shares` | `{"shares":1.2345}`。0より大きく10億以下で、小数第4位まで。消去は `{"shares":null}` |
| `PUT /user/{user_id}/lists/{list_id}/cash` | `{"cash_jpy":50000}`。0円以上10兆円以下の整数。消去は `{"cash_jpy":null}` |

更新できた場合は保存した値を `200` で返します。対象のリストや銘柄が見つからなければ `404`、入力が不正なら日本語のメッセージと `422` を返します。

`GET /user/1/lists/2/summary` は、リストの `cash_jpy`、銘柄ごとの `shares`（株数または口数）、`value_jpy`（円換算評価額）、`weight_pct`（現金を含む合計に対する比率）、タグ、メモとマーケットデータを返します。投資信託の `price` は基準価額です。`shares` が `null` の銘柄はウォッチ対象です。株数・口数が未入力で現金が `null` または `0` なら `portfolio` は `null` です。

| フィールド | 内容 |
|---|---|
| `total_value_jpy`、`stocks_value_jpy`、`funds_value_jpy`、`cash_jpy`、`cash_ratio_pct` | 円換算合計、株式評価額、投資信託評価額、現金（未入力は集計上0円）、現金比率 |
| `by_asset_class` | 個別株、投資信託、現金の `label`、`value_jpy`、`pct` |
| `by_region` | 地域別の `label`、`value_jpy`、`pct`。現金も別枠で表示 |
| `by_currency` | 通貨エクスポージャー別の `label`、`value_jpy`、`pct`。現金は JPY に含む |
| `by_sector` | 評価額の大きい順の `label`、`value_jpy`、`pct`。比率は評価できた株式が分母。企業プロフィールのセクターがなければ「不明」 |
| `concentration` | 最大保有銘柄 `largest`（`symbol`、`pct`）、上位5銘柄の合計比率 `top_5_pct`、除外も含む保有銘柄数 `holding_count` |
| `usd_jpy` | 使用した為替の `rate`、`stale`、`cached_at`。使用可能なレートがなければ `null` |
| `excluded` | 株価、取引通貨、為替の欠損などで集計から除外した `symbol` と `reason` |

株式はJPY建てなら株数×株価、USD建てなら株数×株価×USD/JPYで評価します。その他の取引通貨の株式は `value_jpy` と `weight_pct` が `null` になり、`warning` を返します。投資信託は口数×基準価額÷10,000で評価します。TOPIXは日本株・JPY、S&P500は米国株・USDとして集計します。オルカンは全世界株・外貨（複数）に一括計上します。そのほかの対応ファンドは地域が「投資信託（その他）」、通貨エクスポージャーが「不明」です。構成比と集中度の分母は評価できた株式・投資信託と現金の合計です。分母が0の比率と、評価済み銘柄が0件の場合の最大保有比率・上位5銘柄比率は `null` です。取得原価、取得日、損益は設計上管理対象外です。

`?cached=true` を付けるとDBのキャッシュだけを読みます。期限切れのデータは `stale: true` と `cached_at` 付きで返し、株価・企業プロフィール・投資指標のいずれかのキャッシュがなければ `pending: true` を返します。キャッシュのない項目は `null` です。通常の概要取得では銘柄に応じて外部取得を試み、一部の失敗は各行の `error` に表示します。通常取得のデータ取得枠の消費は銘柄数にかかわらず1回です。 `WATCHLIST_SUMMARY_CONCURRENCY`（既定値8）で1リクエスト内の同時取得銘柄数を設定します。

`GET /stock/{symbol}/snapshot` は株価・会社情報・投資指標を並行取得し、ダッシュボード用の項目をまとめて返します。株式の部分取得時は `200` と行の `error` を返します。投資信託は `asset_class`、`association_code`、`base_date`、`price`（基準価額）、`unit`、`currency`、`source_credit` を返します。キャッシュのみの概要で基準価額が未取得の場合は `pending: true` です。ダッシュボードは保存済みの概要を描画してからこのAPIで銘柄を順次更新し、円換算の集計はキャッシュの概要を再取得して反映します。

旧 `/user/{user_id}/portfolio` 配下のAPIは廃止しました。マイグレーション `0007` は旧保有銘柄を各ユーザーのデフォルトリストに追加するか、登録済み銘柄の株数に合算します。株数は旧データの精度を保ったまま移行します。旧保有銘柄の取得単価、取得日、保有メモを破棄してテーブルを削除します。ダウングレードでは旧テーブルを空で再作成し、新しい株数・現金列を削除します。


#### ポートフォリオのリスク分析と評価額履歴

リスク応答の `requested_from_date` は選択期間の開始日、`from_date` と `to_date` は実際に使った観測期間です。価格データの開始日が、選択期間の開始から期間の10%を超えて遅い銘柄は時系列指標から除き、`excluded_holdings` と `coverage_notes` に示します。時系列指標は、除外した銘柄の評価額を合計から引いた残りで計算します。除外額が投資額の半分を超える場合、または対象が残らない場合は除外せず、期間が短い理由を `coverage_notes` に示します。HHI、実効保有数、ストレス分析、合計評価額は全保有銘柄を使います。

| エンドポイント | パラメーターと応答 |
|---|---|
| `GET /user/{user_id}/lists/{list_id}/risk` | `period=1y`（既定）または `3y`。JST の集計日 `as_of`、要求期間 `requested_from_date`、実際の観測期間・件数、`coverage_notes`、`excluded_holdings`、現在の円換算合計、`metrics`、`holdings`、`stress`、`correlation`、`notes` を返します。 |
| `GET /user/{user_id}/lists/{list_id}/history` | `days=365`（既定、1〜1096）。当日を含む直近の暦日範囲を検索し、`list_id` と日付昇順の `history` を返します。各点は `date`（JST）、`total_value_jpy`、`cash_jpy`、`provisional` を持ちます。 |

いずれも本人のセッション JWT または読み取り専用 API トークンが使えます。存在しないリスト、または他のユーザーが所有するリスト ID は `404` です。評価額履歴は保有銘柄すべてを評価できた通常の概要取得時と、18:30 JST 以降の日次処理で記録します。1リストについて同じ JST 日付の最後の記録を残し、海外市場や基準価額の更新時刻が異なるため各点を暫定値（`provisional: true`）として扱います。記録前の日付は空欄です。リストを削除すると履歴も削除されます。評価額の変化には株数・口数や現金の変更も含まれます。

**日次リターン。** JST の前日までを対象とし、株式は既存の価格履歴の終値を使います。米ドル建ての銘柄と代替指標は日付ごとの `JPY=X` を掛けます。円建ての現金は日次リターンを 0 とします。保有銘柄に値がある日付の和集合上で、各終値と為替をそれぞれ最大3暦日だけ前方補完し、共通する有効な日次リターンを内部結合します。欠損をまたぐ組や、4暦日を超える間隔は除きます。日米の時差による終値時刻の差は残ります。

**価格データの品質。** 株価・基準価額・為替の一時的な異常値は、補完とリターン計算の前に除外します。`holdings[].excluded_price_points` は銘柄の履歴（代替指標を含む）から期間内に除外した件数です。`holdings[].data_notes` は除外理由、円換算に使う為替の異常値、元の水準への反転を確認できない40%超の価格変動を伝えます。反転を確認できない変動は計算に含めます。

**投資信託。** 期間の両端から7暦日以内にデータがあり、期間内の平日数の75%以上の基準価額を取得済みの場合は、その円建て履歴を使います。条件を満たさないオルカンは米ドル建て ETF の ACWI、S&P500 は米ドル建て ETF の SPY、TOPIX は円建て ETF の 1306.T で期間全体を代用します。`holdings[].data_source` に「実データ」または「代替指標: ACWI」などを返します。信託報酬、指数への連動差、基準日のずれなどにより実際の基準価額と差が出ます。代替指標の設定がないファンドは取得済みの基準価額を使います。

**時系列指標。** 現在の円換算評価額と現金から算出した比率を、期間内の各日次リターンに固定して適用します。年率ボラティリティは標本標準偏差に √252 を掛けます。銘柄別リスク寄与度は、当該銘柄の比率とポートフォリオとの共分散の積をポートフォリオ分散で割った値です。負値を含み得ます。分散が正なら現金を除く寄与度の合計は100%です。最大ドローダウンは複利系列でのピークから谷までの下落率と両日付、最悪の1か月は連続する21観測リターンの最小値です。95% VaR（1日）は過去の日次リターンの線形補間による下位5%点を損失率に換算し、下限を0とした値です。円額は現在の評価額合計を掛けます。

日経平均（`^N225`）と全世界株（`ACWI`、円換算）について、それぞれ共通する観測でベータとピアソン相関を算出します。相関行列は評価額上位15銘柄を表示し、対象外は `omitted_count` に数えます。観測が60件未満の時系列指標や、分散が0で算出できない相関などは `null` です。集中度 HHI は現金を除いた保有比率の二乗和で、実質銘柄数はその逆数です。時系列データが不足しても、評価に必要な価格があれば集中度と感応度を返します。リスク応答は JST 日付・リスト・期間ごとにキャッシュし、株数・口数や現金の変更後は再計算します。

**ストレスシナリオ。** 相関を用いない瞬時の単純感応度です。個別株は取引通貨で地域を分類します。オルカンの想定配分は米国株65%、日本株5%、その他株式30%、外貨95%で固定します。金額と比率は評価額全体と資産クラス別に返します。比率の分母には現金を含みます。

| シナリオ | ショックの範囲 |
|---|---|
| 円高10% | USD/JPY を10%引き下げます。米ドル建て株式、S&P500ファンド、オルカンの外貨部分95%に適用します。 |
| 米国株−20% | 米ドル建て株式、S&P500ファンド、オルカンの米国部分65%に適用します。 |
| 日本株−20% | 円建て株式、TOPIXファンド、オルカンの日本部分5%に適用します。 |
| 全世界株−20% | 日米株式、オルカン、S&P500ファンド、TOPIXファンドの全体に適用します。 |
| 米国株−20% かつ 円高10% | 両ショックが重なる米国株部分は `0.8 × 0.9 = 0.72` 倍、それ以外の外貨部分は0.9倍とします。 |

現金と配分の仮定がないファンドのシナリオ上の変動は0です。一部の銘柄を評価できない場合、感応度は評価できた銘柄と現金に限り、時系列のポートフォリオ指標は `null` になります。取得原価は記録しないため、これらの指標は実際の損益を再現しません。過去の値動きに基づく参考値です。将来の結果を示すものではありません。

#### JSONバックアップとCSV出力

`GET /user/1/export` は `200` と `Content-Disposition: attachment; filename="watchlists-2026-11-25.json"` を返します。ファイル名の日付は UTC です。JSON にはリスト、銘柄、タグ、メモ、株数・口数、現金が含まれます。評価額履歴の保存には SQLite データベースのバックアップを使います。

```json
{
  "version": 5,
  "exported_at": "2026-11-25T12:00:00Z",
  "username": "taro",
  "lists": [{
    "name": "配当株",
    "cash_jpy": 50000,
    "items": [{"symbol": "7203.T", "shares": 10, "tags": ["自動車"], "added_at": "2026-11-25T08:00:00Z"}]
  }],
  "memos": [{"symbol": "7203.T", "memo": "決算を確認", "updated_at": "2026-11-25T09:00:00Z"}]
}
```

追加日時を記録する前から存在した銘柄の `added_at` は `null` です。銘柄メモはリストに入っていない銘柄も含めます。

`POST /user/1/import?mode=merge` の本文には、エクスポートした JSON をそのまま指定できます。データはURLのアカウントに取り込みます。本文の `username` はバックアップ元の記録です。

- `merge`（既定）は未登録のデータを追加します。同じリスト名の内容を統合し、既存の空でないメモを保持します。既存メモが空（空白のみを含む）の場合、取り込むメモが空でなければ更新します。株数・口数と現金は未入力欄に取り込み、設定済みの値を保持します。
- `replace` はリストとメモをバックアップの内容で置き換えます。どちらのモードも1回のトランザクションで確定します。
- バージョン2・3の旧 `holdings` はデフォルトリストに取り込み、同じティッカーの株数を合算します。旧取得単価・取得日・保有メモは破棄します。同じ旧バックアップを複数回 `merge` するとその都度株数が加算されます。
- 銘柄の表記を正規化します。リストや銘柄メモの項目が銘柄形式やリスト名の条件を満たさない場合は、理由付きでスキップします。
- バージョン1〜4も取り込めます。廃止済みの項目は取り込みから除外し、件数を `ignored` に返します。

```json
{
  "imported": {"lists": 1, "items": 1, "tags": 1, "memos": 1, "holdings": 1},
  "ignored": {},
  "skipped": [{"entry": "配当株 / A/B", "reason": "symbol は英数字または ^ . = - で20文字以内にしてください"}]
}
```

上記は `200` の応答例です。`USER_IMPORT_MAX_BYTES`（既定値 `33554432`、正の整数）を超える本文は `413` です。JSON の構文、必須項目、型、バージョン、モードが正しくない場合や、定義外の項目がある場合は `422` です。

`GET /user/1/lists/2/export.csv` は `200` と `Content-Disposition: attachment; filename="watchlist-2-2026-11-25.csv"` を返します。UTF-8 BOM付きで、列は `symbol,name,tags,memo,shares` の順です。企業名はキャッシュにあれば出力します。表計算ソフトで数式として解釈される値には、引用符の内側にタブを付けます。リストが見つからない場合は `404` です。

```csv
"symbol","name","tags","memo","shares"
"7203.T","Toyota","自動車, 高配当","決算を確認","10.0"
```

#### ログイン・登録のレート制限

`POST /user/login` は、接続元IPと小文字化したユーザー名の組み合わせごとに300秒間で失敗5回まで許可し、6回目はパスワード検証前に拒否します。成功するとこの失敗カウンターをリセットします。
さらにユーザー名にかかわらず、IPごとに300秒間で20回まで試行できます（成功・失敗とユーザー名制限で拒否された試行を含む）。IP上限到達後の試行では待機時間を延長しません。
`POST /user/register` は、登録が有効な間はIPごとに3600秒間で5回まで許可します。登録失敗も回数に含みます。

上限到達時はHTTP `429`、`{"detail":"試行回数が多すぎます。しばらくしてから再試行してください。"}`、および次の試行までの秒数を表す整数の `Retry-After` ヘッダー（1以上）を返します。
フロントエンドは認証モーダル内にこのメッセージを表示し、429ではログアウトしません。

| 環境変数 | 既定値 | 意味 |
|---|---:|---|
| `RATE_LIMIT_ENABLED` | `true` | `false` で全制限を無効化 |
| `RATE_LIMIT_LOGIN_FAILURES` | `5` | IP・ユーザー名ごとの失敗上限 |
| `RATE_LIMIT_LOGIN_WINDOW_SECONDS` | `300` | 失敗を数える期間（秒） |
| `RATE_LIMIT_LOGIN_IP_ATTEMPTS` | `20` | IPごとのログイン試行上限 |
| `RATE_LIMIT_LOGIN_IP_WINDOW_SECONDS` | `300` | IP試行を数える期間（秒） |
| `RATE_LIMIT_REGISTER_ATTEMPTS` | `5` | IPごとの登録試行上限 |
| `RATE_LIMIT_REGISTER_WINDOW_SECONDS` | `3600` | 登録試行を数える期間（秒） |
| `RATE_LIMIT_DATA_REQUESTS` | `600` | 銘柄検索・株価・分析・為替・ウォッチリスト概要の共通リクエスト上限 |
| `RATE_LIMIT_DATA_WINDOW_SECONDS` | `60` | データリクエストを数える期間（秒） |

回数・期間は正の整数を指定してください。データ取得ルートは、有効なトークンがあればユーザー ID、なければ接続元 IP で同じ枠を使用します。キャッシュから応答した場合も枠を消費します。プロキシ経由で接続元 IP を判定するには `TRUSTED_PROXIES` を設定してください。接続元が取得できない場合は共通の `unknown` キーを使います。 [デプロイ手順](DEPLOY.md)

既定の60秒あたり600リクエストは乱用防止の上限です。ウォッチリストの再取得時に HTTP `429` が返った場合は、表示中の項目を保持します。
状態はロックで保護したプロセス内メモリに保持し、リクエストと認証完了時に期限切れの時刻・空キーを削除します。再起動でリセットされ、複数ワーカー間では共有されません。並行して検証中のログインはまだ失敗に数えず、IP試行上限が同時実行数も制限します。

### 4. 統計・キャッシュ

- 利用統計: `GET /stats` で API 呼び出し回数やキャッシュヒット情報を取得
- SQLite を使ったキャッシュで外部APIアクセスを最適化

株価は15分、ニュースは1時間キャッシュします。市場が閉まっている間（夜間と週末）は、TTLを過ぎても株価と日足履歴を取得し直しません。財務履歴・配当履歴・年次の財務諸表は7日間、データがない銘柄の結果は1日間キャッシュします。キャッシュはテーブルごとに `CACHE_RETENTION_DAYS`（既定180日）と「そのテーブルで最長のTTL + `CACHE_STALE_MAX_DAYS`」（既定の猶予は30日）の長い方を保持期間とします。データ提供元の通信障害、レート制限、5xx応答時に猶予内のキャッシュを返す場合は、`stale: true` と取得日時 `cached_at` を付けます。

データ提供元の失敗を HTTP `502`、`503`、`429` で返す場合、応答には日本語の案内が入り、エラーの詳細はリクエストID付きのサーバーログに記録されます。

`GET /stats` は認証不要です。従来の `api_calls`、`cache_hits`、`total_requests`、`hit_rate_percent`、`server_requests`、`server_errors`、`error_rate_percent`、`avg_response_time_ms`、`top_endpoints`、`uptime_seconds` に加え、次の項目を返します。

| フィールド | 内容 |
|---|---|
| `today` | UTC当日の `date`、`hits`、`errors`（HTTP 400以上）、`total_ms`（総応答時間） |
| `last_7_days` | 当日を含む7日分の日次集計。UTC日付の昇順で、アクセスのない日も0で埋めます |
| `cache_hit_rate` | 既存カウンターから算出した `cache_hits / (cache_hits + api_calls)`（0～1）。取得実績が0件の場合は `null` |

日次集計は保存済みの値と今回のプロセスで未保存の増分を合算します。集計を返す `GET /stats` 自体は次回の集計から反映されます。`/`、`/health`、`/static/` の配信リクエストは集計から除外します。その他のアクセス先は `/stock/{symbol}/history` などのルートテンプレートで集計され、テンプレートのないURLは `unmatched` にまとめられます。増分は `STATS_FLUSH_SECONDS`（既定60秒）ごとと正常終了時に保存し、90日より古い日次行を削除します。

`GET /health` は認証不要でレート制限の対象外です。データベース接続を確認し、正常時は HTTP `200`、接続失敗時は HTTP `503` を返します。応答に `status`、`version`、`uptime_seconds`、`database`、`migration` が含まれます。

全応答に `X-Request-ID` が付きます。リクエスト側で `A–Z`、`a–z`、数字、`._-` を使った64文字以内の値を送れば同じIDが返ります。5xxを調べるときは応答のIDでサーバーログを検索してください。

`GET /stats` のレスポンス例（追加項目）です。

```json
{
  "today": {"date": "2026-01-07", "hits": 8, "errors": 1, "total_ms": 160.5},
  "last_7_days": [
    {"date": "2026-01-01", "hits": 0, "errors": 0, "total_ms": 0},
    {"date": "2026-01-02", "hits": 0, "errors": 0, "total_ms": 0},
    {"date": "2026-01-03", "hits": 0, "errors": 0, "total_ms": 0},
    {"date": "2026-01-04", "hits": 0, "errors": 0, "total_ms": 0},
    {"date": "2026-01-05", "hits": 0, "errors": 0, "total_ms": 0},
    {"date": "2026-01-06", "hits": 3, "errors": 0, "total_ms": 18.4},
    {"date": "2026-01-07", "hits": 8, "errors": 1, "total_ms": 160.5}
  ],
  "cache_hit_rate": 0.75
}
```

## APIドキュメントUI

- OpenAPI 定義: `http://localhost:8000/openapi.json`

## クイック利用例

```bash
# 現在株価
curl http://localhost:8000/stock/AAPL

# 過去株価
curl "http://localhost:8000/stock/AAPL/history?start_date=2025-01-01&end_date=2025-01-31&interval=1d"

# 会社プロフィール
curl http://localhost:8000/stock/AAPL/profile

# 財務履歴（年次）
curl "http://localhost:8000/stock/AAPL/financials/history?limit=8"

# 投資指標
curl http://localhost:8000/stock/AAPL/indicators

# 為替
curl http://localhost:8000/forex/USDJPY

# API統計
curl http://localhost:8000/stats
```
