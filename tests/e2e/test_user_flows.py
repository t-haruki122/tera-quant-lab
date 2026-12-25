import re
import sqlite3
import time
from contextlib import closing
from datetime import UTC, datetime, timedelta

import pytest
from playwright.sync_api import expect

from app.timeutil import JST

pytestmark = pytest.mark.e2e

ACCOUNT_MENU = re.compile("ユーザーメニュー$")
MARKET_UPDATED = "経済指標を更新しました。"
DRAWN_CANVAS = """canvas => {
    const pixels = canvas.getContext('2d').getImageData(0, 0, canvas.width, canvas.height).data;
    return pixels.some((value, index) => index % 4 === 3 && value !== 0);
}"""


def open_account_menu(page):
    page.get_by_role("button", name=ACCOUNT_MENU).click()
    return page.get_by_role("menu", name="ユーザーメニュー")


def open_account_settings(page):
    open_account_menu(page).get_by_role("menuitem", name="アカウント設定").click()
    dialog = page.get_by_role("dialog", name="アカウント設定")
    expect(dialog).to_be_visible()
    return dialog


def add_symbol(page, query, symbol, *, select_suggestion=False):
    page.get_by_role("button", name="追加", exact=True).click()
    dialog = page.get_by_role("dialog", name=re.compile("銘柄を追加"))
    search = dialog.get_by_role("combobox", name="銘柄名・ティッカー・協会コード")
    search.fill(query)
    if select_suggestion:
        option = dialog.get_by_role("option", name=re.compile(re.escape(symbol)))
        expect(option).to_be_visible()
        search.press("ArrowDown")
        expect(option).to_have_attribute("aria-selected", "true")
    search.press("Enter")
    expect(dialog).to_be_hidden()
    row = page.get_by_role("row").filter(has=page.get_by_role("link", name=symbol, exact=True))
    expect(row).to_be_visible()
    return row


def enter_amount(field, amount):
    field.fill(str(amount))
    field.press("Enter")


def expect_total(page, label, value):
    metric = page.locator(".metric-card").filter(has=page.get_by_text(label, exact=True))
    expect(metric.locator("dd")).to_have_text(value)


def open_market(page):
    page.get_by_role("button", name="経済指標", exact=True).click()
    expect(page.get_by_role("heading", name="経済指標", level=1)).to_be_visible()
    expect(page.locator("#market-status")).to_have_text(MARKET_UPDATED)


def expect_chart(page, name):
    canvas = page.get_by_role("img", name=name, exact=True)
    expect(canvas).to_be_visible()
    page.wait_for_function(DRAWN_CANVAS, arg=canvas.element_handle())


def use_mobile(page):
    page.set_viewport_size({"width": 375, "height": 812})


def expect_no_page_overflow(page):
    widths = page.locator("html").evaluate("el => ({scroll: el.scrollWidth, client: el.clientWidth})")
    assert widths["scroll"] <= widths["client"], f"{page.url}: {widths}"


def expect_accessible_view(page, heading):
    main = page.get_by_role("main")
    expect(main).to_have_count(1)
    title = page.get_by_role("heading", level=1)
    expect(title).to_have_count(1)
    expect(main.get_by_role("heading", level=1, name=heading)).to_be_visible()
    for role in (
        "button", "link", "menuitem", "textbox", "searchbox", "combobox", "option",
        "spinbutton", "checkbox", "radio", "switch", "slider",
    ):
        expect(page.get_by_role(role, name=re.compile(r"^\s*$"))).to_have_count(0)
    # Password inputs have no implicit ARIA role.
    for password in page.locator('input[type="password"]:visible').all():
        expect(password).to_have_accessible_name(re.compile(r"\S"))


def test_first_run_registration_and_login(open_page, first_user_server, password):
    page = open_page(first_user_server)
    menu = open_account_menu(page)
    menu.get_by_role("menuitem", name="新規登録").click()
    registration = page.get_by_role("dialog", name="新規登録")
    registration.get_by_label("ユーザー名").fill("first-user")
    registration.get_by_label("パスワード").fill(password)
    registration.get_by_role("button", name="登録", exact=True).click()
    expect(registration).to_be_hidden()
    expect(page.get_by_role("button", name="first-user、ユーザーメニュー")).to_be_visible()

    open_account_menu(page).get_by_role("menuitem", name="ログアウト").click()
    menu = open_account_menu(page)
    expect(menu.get_by_role("menuitem", name="新規登録")).to_be_hidden()
    menu.get_by_role("menuitem", name="ログイン").click()
    login = page.get_by_role("dialog", name="ログイン")
    expect(login.get_by_role("link", name="新規登録")).to_be_hidden()
    login.get_by_label("ユーザー名").fill("first-user")
    login.get_by_label("パスワード").fill(password)
    login.get_by_role("button", name="ログイン", exact=True).click()
    expect(login).to_be_hidden()
    expect(page.get_by_role("combobox", name="ウォッチリスト")).to_be_visible()


def test_dashboard_add_edit_and_delete(dashboard):
    page = dashboard
    toyota = add_symbol(page, "トヨタ", "7203.T", select_suggestion=True)
    expect(toyota.get_by_role("cell", name=re.compile("2,500"))).to_be_visible()
    expect(toyota.get_by_role("cell", name="12.50%", exact=True)).to_be_visible()
    apple = add_symbol(page, "AAPL", "AAPL")
    expect(apple.get_by_role("cell", name=re.compile("30,000"))).to_be_visible()
    expect(apple.get_by_role("cell", name="12.50%", exact=True)).to_be_visible()

    enter_amount(toyota.get_by_role("spinbutton", name="7203.T の株数"), 10)
    expect(toyota.get_by_role("cell", name="25,000", exact=True)).to_be_visible()
    expect_total(page, "評価額合計", "25,000 円")
    enter_amount(page.get_by_role("textbox", name="現金（円）"), 25_000)
    expect_total(page, "評価額合計", "50,000 円")
    expect_total(page, "現金比率", "50.00%")
    for heading, label, share in (
        ("資産クラス", "個別株", "50.00%"),
        ("地域・現金", "日本株", "50.00%"),
        ("通貨エクスポージャー", "円（JPY）", "100.00%"),
        ("セクター（株式内）", "自動車", "100.00%"),
    ):
        breakdown = page.locator(".watchlist-allocation").filter(has=page.get_by_role("heading", name=heading))
        entry = breakdown.get_by_role("listitem").filter(has_text=label)
        expect(entry).to_contain_text(share)

    toyota.get_by_role("button", name="削除（7203.T）").click()
    toyota.get_by_role("button", name="削除を確定（7203.T）").click()
    expect(toyota).to_have_count(0)
    expect(apple).to_be_visible()
    expect_total(page, "評価額合計", "25,000 円")
    expect_total(page, "現金比率", "100.00%")


def test_fund_nav_values_units_in_portfolio(dashboard):
    page = dashboard
    fund = add_symbol(page, "オルカン", "FUND-0331418A", select_suggestion=True)
    expect(fund.get_by_role("cell", name=re.compile(r"24,680.*10,000口あたり"))).to_be_visible()
    enter_amount(fund.get_by_role("spinbutton", name="FUND-0331418A の口数"), 15_000)
    expect(fund.get_by_role("cell", name="37,020", exact=True)).to_be_visible()
    expect_total(page, "評価額合計", "37,020 円")
    asset_classes = page.locator(".watchlist-allocation").filter(has=page.get_by_role("heading", name="資産クラス"))
    expect(asset_classes.get_by_role("listitem").filter(has_text="投資信託")).to_contain_text("37,020 円 · 100.00%")


def test_portfolio_risk_periods_history_and_mobile_layout(dashboard, app_server, registered_user):
    page = dashboard
    panel = page.locator("#portfolio-risk")
    expect(panel).to_be_hidden()
    toyota = add_symbol(page, "7203.T", "7203.T")
    fund = add_symbol(page, "オルカン", "FUND-0331418A", select_suggestion=True)
    enter_amount(toyota.get_by_role("spinbutton", name="7203.T の株数"), 10)
    expect_total(page, "評価額合計", "25,000 円")
    with page.expect_response(re.compile(r"/lists/\d+/summary\?cached=false$")) as saved:
        enter_amount(fund.get_by_role("spinbutton", name="FUND-0331418A の口数"), 10_000)
        expect_total(page, "評価額合計", "49,680 円")
    assert saved.value.ok
    disclosure = panel.locator("> summary")
    expect(disclosure).to_have_text("リスク分析")
    expect(panel.get_by_role("button", name="1年")).to_be_hidden()
    with page.expect_response(re.compile(r"/risk\?period=1y$")) as first:
        disclosure.press("Enter")
    assert first.value.ok
    risk = first.value.json()
    assert risk["observation_count"] >= 60 and risk["metrics"]["volatility_pct"] > 0
    expect(panel.get_by_text("いまの持ち方で過去1年をすごしていたら", exact=False)).to_be_visible()
    expect(panel.get_by_role("table", name="相場が動いたときの資産額の変化")).to_be_visible()
    expect(panel.get_by_text("年率ボラティリティ", exact=True)).to_be_hidden()
    panel.get_by_text("くわしい数字を見る（専門用語あり）").click()
    expect(panel.get_by_text("年率ボラティリティ", exact=True)).to_be_visible()
    expect(panel.get_by_text("代替指標: ACWI", exact=False)).to_be_visible()
    expect(panel.get_by_role("table", name="円建て日次リターンの相関係数")).to_be_visible()
    region = panel.get_by_role("region", name="保有銘柄の相関行列").last
    region.focus()
    expect(region).to_be_focused()
    expect(panel.get_by_text("評価額の記録は今日から始まります")).to_be_visible()

    today = datetime.now(JST).date()
    with closing(sqlite3.connect(app_server.root / "app.db")) as db, db:
        db.execute(
            "INSERT INTO portfolio_snapshots (list_id, date, user_id, total_value_jpy, cash_jpy, holdings, "
            "provisional, created_at) VALUES (?, ?, ?, 44000, 1000, '{}', 1, CURRENT_TIMESTAMP)",
            (risk["list_id"], (today - timedelta(days=1)).isoformat(), registered_user["id"]),
        )
    with page.expect_response(re.compile(r"/risk\?period=3y$")) as second:
        panel.get_by_role("button", name="3年").click()
    assert second.value.ok and second.value.json()["observation_count"] > risk["observation_count"]
    expect(panel.get_by_role("button", name="3年")).to_have_attribute("aria-pressed", "true")
    expect(panel.get_by_text("過去3年をすごしていたら", exact=False)).to_be_visible()
    expect(panel.get_by_text("年率ボラティリティ", exact=True)).to_be_visible()
    expect_chart(page, "日次の評価額の折れ線グラフ")
    expect(panel.get_by_text("過去の値動きに基づく参考値です。将来の結果を示すものではありません。")).to_be_visible()
    expect_no_page_overflow(page)
    use_mobile(page)
    expect_no_page_overflow(page)
    expect_accessible_view(page, re.compile("銘柄ダッシュボード"))
    page.reload()
    expect(panel).to_have_attribute("open", "")
    expect(panel.get_by_role("button", name="1年")).to_be_visible()
    disclosure.press("Enter")
    page.reload()
    expect(disclosure).to_be_visible()
    expect(panel.get_by_role("button", name="1年")).to_be_hidden()


def test_reload_renders_cache_before_provider_refresh(dashboard, app_server, registered_user):
    page = dashboard
    headers = {"Authorization": f"Bearer {registered_user['access_token']}"}
    user_url = f"{app_server.origin}/user/{registered_user['id']}"
    default_list = page.request.get(f"{user_url}/default-list", headers=headers)
    expect(default_list).to_be_ok()
    added = page.request.post(
        f"{user_url}/lists/{default_list.json()['id']}/items", headers=headers, data={"symbol": "MSFT", "tags": []},
    )
    expect(added).to_be_ok()
    stale_at = (datetime.now(UTC) - timedelta(hours=2)).replace(tzinfo=None).isoformat(sep=" ")
    with closing(sqlite3.connect(app_server.root / "app.db")) as db, db:
        db.execute(
            "INSERT INTO stock_prices (symbol, interval, timestamp, close, quote_name, quote_currency, cached_at) "
            "VALUES ('MSFT', 'quote', ?, 280, 'Microsoft', 'USD', ?)",
            (stale_at, stale_at),
        )

    row = page.get_by_role("row").filter(has=page.get_by_role("link", name="MSFT", exact=True))
    lock = app_server.root / "quote-MSFT.hold"
    lock.touch()
    with page.expect_response(f"{app_server.origin}/stock/MSFT/snapshot") as refreshed:
        try:
            page.reload()
            expect(row.get_by_role("cell", name=re.compile("42,000"))).to_be_visible()
            expect(row.get_by_role("cell", name=re.compile("キャッシュ"))).to_be_visible()
            expect(row.get_by_role("cell", name="12.50%", exact=True)).to_have_count(0)
            expect(page.locator("#watchlist-refresh")).to_have_text("更新中…")
            started = lock.with_suffix(".started")
            deadline = time.monotonic() + 5
            while not started.exists() and time.monotonic() < deadline:
                time.sleep(0.02)
            assert started.exists(), "The quote refresh did not reach the delayed provider"
        finally:
            lock.unlink()
    assert refreshed.value.ok
    expect(row.get_by_role("cell", name=re.compile("45,000"))).to_be_visible()
    expect(row.get_by_role("cell", name="12.50%", exact=True)).to_be_visible()
    expect(page.locator("#watchlist-refresh")).to_be_empty()


def test_stock_detail_chart_periods_valuation_and_index_panels(dashboard):
    page = dashboard
    row = add_symbol(page, "7203.T", "7203.T")
    expect(row.get_by_role("cell", name="12.50%", exact=True)).to_be_visible()
    row.get_by_role("link", name="7203.T").click()
    expect(page.get_by_role("heading", name="トヨタ自動車", level=1)).to_be_visible()
    expect_chart(page, "株価の推移")
    periods = page.get_by_role("group", name="表示期間")
    expect(periods.get_by_role("button", name="3M", exact=True)).to_have_attribute("aria-pressed", "true")
    with page.expect_response(re.compile(r"/stock/7203\.T/history\?")) as history:
        periods.get_by_role("button", name="1M", exact=True).click()
    assert history.value.ok
    expect(periods.get_by_role("button", name="1M", exact=True)).to_have_attribute("aria-pressed", "true")
    expect(page).to_have_url(re.compile(r"period=1M$"))
    expect_chart(page, "株価の推移")

    peers = page.get_by_role("region", name="同業種比較")
    expect(peers.get_by_role("table", name="指標別の業種内比較")).to_be_visible()
    expect(peers.get_by_role("cell", name="12.50%", exact=True).first).to_be_visible()
    expect(page.get_by_role("region", name="PER・PBRの推移")).to_be_visible()
    disclosures = page.get_by_role("region", name="開示（EDINET）")
    disclosure_row = disclosures.get_by_role("row").filter(has_text="サンプル投資家")
    expect(disclosure_row.get_by_text("大量保有", exact=True)).to_be_visible()
    with page.expect_response(re.compile(r"/edinet/documents/S100E2E1/pdf$")) as pdf_response:
        with page.expect_popup() as pdf_page:
            disclosure_row.get_by_role("button", name="PDF").click()
    assert pdf_response.value.status == 200
    assert not pdf_page.value.is_closed()
    expect_chart(page, "PERの推移")
    expect_chart(page, "PBRの推移")
    expect(page.get_by_role("link", name=re.compile("トヨタ自動車のテスト用ニュース"))).to_be_visible()

    open_market(page)
    page.get_by_role("link", name=re.compile("^日経平均")).click()
    expect(page.get_by_role("heading", name="日経平均", level=1)).to_be_visible()
    expect_chart(page, "価格・指標の推移")
    for name in ("会社情報", "財務情報", "投資指数", "同業種比較", "PER・PBRの推移"):
        expect(page.get_by_role("heading", name=re.compile(re.escape(name)))).to_have_count(0)


def test_market_quotes_sparklines_and_refresh(open_page, app_server):
    page = open_page(app_server)
    open_market(page)
    expect(page.locator("#market-groups").get_by_role("link")).to_have_count(12)
    nikkei = page.get_by_role("link", name=re.compile("^日経平均"))
    expect(nikkei.get_by_text("38,500.00", exact=True)).to_be_visible()
    expect(nikkei.get_by_text(re.compile("前日比 ▲ 上昇"))).to_be_visible()
    sparkline = nikkei.get_by_role("img", name="直近30件の日次終値の推移")
    expect(sparkline.locator("polyline")).to_have_attribute("points", re.compile(r"^\d+\.\d+,\d+\.\d+ .+"))
    sp500 = page.get_by_role("link", name=re.compile("^S&P 500"))
    expect(sp500.get_by_text(re.compile("前日比 ▼ 下落"))).to_be_visible()
    expect(page.get_by_role("link", name=re.compile("^ドル円")).get_by_text("150.00円", exact=True)).to_be_visible()

    with page.expect_response(f"{app_server.origin}/market/overview?cached=false") as refreshed:
        page.get_by_role("button", name="更新", exact=True).click()
    assert refreshed.value.ok
    expect(page.locator("#market-status")).to_have_text(MARKET_UPDATED)
    expect(sparkline).to_be_visible()


def test_account_creates_copies_and_revokes_mcp_token(dashboard, app_server, password):
    page = dashboard
    page.evaluate("""() => Object.defineProperty(navigator, 'clipboard', {
        configurable: true, value: { writeText: () => Promise.reject(new Error('Clipboard denied')) }
    })""")
    dialog = open_account_settings(page)
    dialog.get_by_label("トークン名").fill("E2E Claude")
    dialog.locator("#account-token-form").get_by_label("現在のパスワード").fill(password)
    dialog.get_by_role("button", name="トークンを作成").click()
    token_field = dialog.get_by_role("textbox", name="APIトークン", exact=True)
    expect(token_field).to_be_visible()
    token = token_field.input_value()
    assert token.startswith("tql_")
    command = dialog.get_by_role("textbox", name="Claude Code の登録コマンド")
    expect(command).to_have_value(
        f'claude mcp add --transport http --scope user tera-quant-lab {app_server.origin}/mcp '
        f'--header "Authorization: Bearer {token}"',
    )
    dialog.get_by_role("button", name="コマンドをコピー", exact=True).click()
    expect(page.get_by_text(re.compile("選択したテキストをコピーしてください"))).to_be_visible()
    expect(command).to_be_focused()
    assert command.evaluate("el => el.value.substring(el.selectionStart, el.selectionEnd)") == command.input_value()

    def initialize_mcp():
        return page.request.post(f"{app_server.origin}/mcp", headers={
            "Authorization": f"Bearer {token}", "Accept": "application/json, text/event-stream",
        }, data={
            "jsonrpc": "2.0", "id": 1, "method": "initialize",
            "params": {"protocolVersion": "2025-11-25", "capabilities": {}, "clientInfo": {"name": "e2e", "version": "1"}},
        })

    expect(initialize_mcp()).to_be_ok()
    dialog.get_by_role("button", name="トークン表示を閉じる").click()
    expect(token_field).to_be_hidden()
    dialog.get_by_role("button", name=re.compile("E2E Claude.*無効化")).click()
    revoke = page.get_by_role("dialog", name="APIトークンの無効化")
    revoke.get_by_role("button", name="無効化", exact=True).click()
    expect(revoke).to_be_hidden()
    expect(dialog.get_by_text("APIトークンはありません。", exact=True)).to_be_visible()
    assert initialize_mcp().status == 401


def test_mobile_views_and_desktop_table_fit(dashboard):
    page = dashboard
    add_symbol(page, "7203.T", "7203.T")
    fund = add_symbol(page, "オルカン", "FUND-0331418A", select_suggestion=True)
    expect(fund.get_by_role("cell", name=re.compile("24,680"))).to_be_visible()
    enter_amount(fund.get_by_role("spinbutton", name="FUND-0331418A の口数"), 15_000)
    expect_total(page, "評価額合計", "37,020 円")
    table = page.locator("#list-table-section .table-container")
    assert table.evaluate("el => el.scrollWidth - el.clientWidth") <= 0

    use_mobile(page)
    expect_no_page_overflow(page)
    page.get_by_role("link", name="7203.T", exact=True).click()
    expect(page.get_by_role("heading", name="トヨタ自動車", level=1)).to_be_visible()
    expect_chart(page, "PERの推移")
    expect_no_page_overflow(page)
    open_market(page)
    expect_no_page_overflow(page)
    open_account_settings(page)
    expect_no_page_overflow(page)


def test_accessible_landmarks_and_control_names(dashboard):
    page = dashboard
    row = add_symbol(page, "7203.T", "7203.T")
    expect_accessible_view(page, re.compile("銘柄ダッシュボード"))
    row.get_by_role("link", name="7203.T").click()
    expect_chart(page, "PERの推移")
    expect_accessible_view(page, "トヨタ自動車")
    open_market(page)
    expect_accessible_view(page, "経済指標")
    page.get_by_role("button", name="ダッシュボード", exact=True).click()
    dialog = open_account_settings(page)
    expect(dialog.get_by_role("heading", name="アカウント設定")).to_be_visible()
    expect_accessible_view(page, re.compile("銘柄ダッシュボード"))
    dialog.get_by_role("button", name="閉じる", exact=True).click()
    open_account_menu(page).get_by_role("menuitem", name="システム統計").click()
    expect_accessible_view(page, re.compile("システム統計モニター"))


@pytest.mark.parametrize("scheme", ["dark", "light"])
def test_color_scheme_emulation_renders_without_browser_errors(browser_page, open_page, app_server, scheme):
    browser_page.emulate_media(color_scheme=scheme)
    page = open_page(app_server)
    assert page.evaluate("(scheme) => matchMedia(`(prefers-color-scheme: ${scheme})`).matches", scheme)
    expect(page.get_by_role("heading", name=re.compile("銘柄ダッシュボード"), level=1)).to_be_visible()
    open_market(page)
    page.get_by_role("link", name=re.compile("^日経平均")).click()
    expect_chart(page, "価格・指標の推移")
