import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import test from 'node:test';
import { assertAccessibleControls } from './helpers/a11y.mjs';
import { elements, fromRepo, storage } from './helpers/dom-shim.mjs';

const { state } = await fromRepo('frontend/js/state.js');
const { bindRiskSection, historyMarkup, riskMarkup, roughYen, updateRiskSection } = await fromRepo('frontend/js/portfolio-risk.js');
const byId = id => document.getElementById(id);
const tick = () => new Promise(resolve => setImmediate(resolve));
const response = data => ({ ok: true, status: 200, json: async () => data });
const user = { id: 7, access_token: 'test' };
const positions = [{ symbol: '7203.T', shares: 1 }];
const storageKey = 'stockAnalyzerPortfolioRiskOpen';
const attack = '<img src=x onerror=alert(1)>';
const range = { requested_from_date: '2025-12-01', from_date: '2025-12-01', to_date: '2026-11-30' };
const payload = (observationCount = 241) => ({
    period: '1y', total_value_jpy: 1400000,
    ...range,
    observation_count: observationCount,
    coverage_notes: [],
    metrics: {
        volatility_pct: 14, max_drawdown: { pct: -8, peak_date: range.from_date, trough_date: range.to_date },
        worst_day: { pct: -3, date: '2026-02-01' }, worst_month: { pct: -6, start_date: '2026-02-01', end_date: '2026-02-28' },
        var_95_1d: { loss_jpy: 56000, loss_pct: 4 },
        benchmarks: [{ symbol: '^N225', beta: 0.5, correlation: 0.7 }, { symbol: 'ACWI', beta: 1.5, correlation: -0.7 }],
        hhi: 0.5, effective_holdings: 2,
    },
    holdings: [{ name: attack, symbol: attack, value_jpy: 700000, data_source: attack, risk_contribution_pct: -12, volatility_pct: 18 }],
    stress: [{ label: attack, change_jpy: -100, change_pct: -10 }],
    stress_method: attack,
    correlation: { symbols: [attack, 'AAPL'], values: [[1, -0.75], [-0.75, 1]] },
    notes: [attack],
});

function reset() {
    elements.clear();
    storage.clear();
    state.currentUser = user;
    updateRiskSection(null, null, [], null);
}

const split = markup => markup.split('<details class="portfolio-risk-details"');

test('the summary explains losses in plain words and yen before any technical term', () => {
    const markup = riskMarkup(payload());
    const [summary, details] = split(markup);
    assert.match(summary, /いまの持ち方で過去1年をすごしていたら、一番大きく減ったときで<strong>約11\.2万円のマイナス<\/strong>（8\.0%）でした。/);
    assert.match(summary, /資産の約50%は現金です/);
    assert.match(summary, /月に1回くらいある、下げの大きい日<\/span><strong>約5\.6万円以上 減る[\s\S]*資産の4\.0%<\/small>\s*<meter min="0" max="8" value="4" aria-hidden="true">/);
    assert.match(summary, /一番悪かった1日<\/span><strong>約4\.2万円 減る[\s\S]*資産の3\.0% · 2026年2月1日/);
    assert.match(summary, /一番悪かった1か月<\/span><strong>約8\.4万円 減る[\s\S]*2026年2月1日 ～ 2026年2月28日/);
    assert.match(summary, /一番大きな下落（高いところから底まで）<\/span><strong>約11\.2万円 減る/);
    assert.match(summary, /実際に起きた損ではありません/);
    assert.doesNotMatch(summary, /ボラティリティ|ドローダウン|VaR|ベータ|相関|寄与度|portfolio-risk-coverage/);

    assert.match(details, /^>\s*<summary>くわしい数字を見る（専門用語あり）<\/summary>/);
    assert.match(details, /計算期間 2025-12-01 ～ 2026-11-30（共通観測数 241件）/);
    assert.match(details, /年率ボラティリティ[\s\S]*14\.00%[\s\S]*1年間の値動きの大きさです/);
    assert.match(details, /最大ドローダウン[\s\S]*-8\.00%[\s\S]*2025-12-01 ～ 2026-11-30/);
    assert.match(details, /95% VaR\(1日\)[\s\S]*56,000 円[\s\S]*4\.00% · 過去分布/);
    assert.match(details, /ベータ（日経平均 \/ 全世界株）[\s\S]*0\.50 \/ 1\.50[\s\S]*相関 0\.70 \/ -0\.70/);
    assert.match(details, /実質銘柄数[\s\S]*2\.00[\s\S]*HHI 0\.50/);
    assert.match(details, /リスク寄与度[\s\S]*-12\.00%[\s\S]*年率変動率 18\.00%[\s\S]*meter class="risk-negative"[^>]*\svalue="12" aria-hidden="true"/);
    assert.match(details, /tabindex="0" role="region" aria-labelledby="risk-correlation-heading"/);
    assert.match(details, /aria-describedby="risk-correlation-legend"[\s\S]*scope="col"[\s\S]*scope="row"[\s\S]*>-0\.75</);
    assert.match(split(riskMarkup(payload(), true))[1], /^ open>/);

    assert.equal((markup.match(/&lt;img src=x onerror=alert\(1\)&gt;/g) ?? []).length, 9);
    assert.doesNotMatch(markup, /<img|<script|\sstyle=/);
    const ids = [...markup.matchAll(/\sid="([^"]+)"/g)].map(match => match[1]);
    assert.equal(new Set(ids).size, ids.length);
    const section = readFileSync('frontend/index.html', 'utf8').split('<details class="portfolio-risk')[1].split('</details>')[0];
    assertAccessibleControls(section + markup);
    assert.match(section, /過去の値動きに基づく参考値です。将来の結果を示すものではありません。/);
});

test('the headline follows the period, a shortened window and missing or loss-free data', () => {
    assert.match(riskMarkup({ ...payload(), period: '3y' }), /過去3年をすごしていたら/);
    const noted = { ...payload(), coverage_notes: [attack] };
    assert.match(riskMarkup(noted), /いまの持ち方で 2025年12月1日 ～ 2026年11月30日 をすごしていたら/);
    assert.match(riskMarkup(noted), /<ul class="portfolio-risk-coverage"><li>&lt;img src=x onerror=alert\(1\)&gt;<\/li><\/ul>/);
    assert.match(riskMarkup({ ...noted, excluded_holdings: [{ symbol: 'SHORT' }] }), /過去1年をすごしていたら/);

    const flat = payload();
    flat.metrics.max_drawdown.pct = 0;
    flat.metrics.worst_day.pct = 0.1;
    flat.metrics.worst_month.pct = 0.2;
    flat.metrics.var_95_1d = { loss_jpy: 0, loss_pct: 0 };
    const [summary] = split(riskMarkup(flat));
    assert.match(summary, /資産が減った場面はありませんでした[\s\S]*ほとんど減りません[\s\S]*減った日はありません[\s\S]*減った月はありません[\s\S]*下落はありません/);
    assert.doesNotMatch(summary, /<meter|マイナス/);

    const missing = { ...payload(), from_date: null, to_date: null };
    Object.assign(missing.metrics, { max_drawdown: null, var_95_1d: null, worst_day: null, worst_month: null });
    const [empty, details] = split(riskMarkup(missing));
    assert.match(empty, /減り方の目安はまだ計算できません[\s\S]*まだ計算できません/);
    assert.doesNotMatch(empty, /<meter|NaN|Infinity/);
    assert.match(details, /計算期間 算出できません/);
});

test('main causes rank three holdings against the invested amount without cash or excluded holdings', () => {
    const data = payload();
    data.total_value_jpy = 1000000;
    data.holdings = [
        { name: '三番', symbol: 'C', value_jpy: 100000, risk_contribution_pct: 0.4 },
        { name: '一番', symbol: 'A', value_jpy: 200000, risk_contribution_pct: 75 },
        { name: '二番', symbol: 'B', value_jpy: 100000, risk_contribution_pct: 24.7 },
        { name: '四番', symbol: 'D', value_jpy: 50000, risk_contribution_pct: 0.1 },
        { name: '五番', symbol: 'E', value_jpy: 50000, risk_contribution_pct: -0.2 },
        { name: '新規', symbol: 'NEW', value_jpy: 100000, risk_contribution_pct: null },
    ];
    data.excluded_holdings = [{ symbol: 'NEW' }];
    data.coverage_notes = ['NEWを除きました'];
    const [summary] = split(riskMarkup(data));
    // 8% of 900,000 yen: the excluded holding is not part of the simulation.
    assert.match(summary, /約7\.2万円のマイナス/);
    assert.match(summary, /資産の約40%は現金です/);
    assert.match(summary, /上で除いた銘柄は含みません/);
    const causes = summary.split('id="risk-cause-heading"')[1].split('</section>')[0];
    assert.match(causes, /一番[\s\S]*<strong>約75%[\s\S]*割合は約40%。金額のわりに影響が大きい銘柄です[\s\S]*二番[\s\S]*<strong>約25%[\s\S]*割合は約20%<\/small>[\s\S]*三番[\s\S]*<strong>1%未満/);
    assert.doesNotMatch(causes, /四番|五番|新規/);

    data.holdings[0].value_jpy = null;
    assert.doesNotMatch(riskMarkup(data), /は現金です/);
    const invested = payload();
    invested.holdings[0].value_jpy = 1300000;
    assert.doesNotMatch(riskMarkup(invested), /は現金です/);
});

test('stress rows use plain labels by key and describe the direction in words', () => {
    const data = payload();
    data.stress = [
        { key: 'yen_up', change_jpy: 123456, change_pct: 1.2 },
        { key: 'us_equities', change_jpy: -2500000, change_pct: -25 },
        { key: 'jp_equities', change_jpy: 0.3, change_pct: 0 },
        { key: 'us_equities_yen_up', change_jpy: -500, change_pct: null },
        { key: 'mystery', label: attack, change_jpy: -100, change_pct: -10 },
    ];
    const [summary] = split(riskMarkup(data));
    assert.match(summary, /<caption[^>]*>相場が動いたときの資産額の変化/);
    assert.match(summary, /円高が10%進んだら<\/th>\s*<td><strong>約12\.3万円 増える<\/strong> <small>1\.2%/);
    assert.match(summary, /アメリカ株が20%下がったら<\/th>\s*<td><strong>約250万円 減る<\/strong> <small>25\.0%/);
    assert.match(summary, /日本株が20%下がったら<\/th>\s*<td><strong>ほぼ変わらない/);
    assert.match(summary, /アメリカ株が20%下がり、円高も10%進んだら<\/th>\s*<td><strong>約500円 減る<\/strong> <small>—/);
    assert.match(summary, /&lt;img src=x onerror=alert\(1\)&gt;<\/th>\s*<td><strong>約100円 減る/);
});

test('rough yen amounts switch units without rounding artefacts', () => {
    const cases = [[0, '約0円'], [-3200, '約3,200円'], [9999.4, '約9,999円'], [9999.6, '約1.0万円'], [123456, '約12.3万円'],
        [999499, '約99.9万円'], [999999, '約100万円'], [12345678, '約1,235万円'], [null, '—']];
    for (const [value, expected] of cases) assert.equal(roughYen(value), expected);
});

test('valuation history has an empty state and an accessible chart summary', () => {
    const first = { date: '2026-11-28', total_value_jpy: 2500, cash_jpy: 500 };
    assert.match(historyMarkup([]), /評価額の記録は今日から始まります/);
    assert.doesNotMatch(historyMarkup([first]), /canvas/);
    const chart = historyMarkup([first, { ...first, date: attack, total_value_jpy: 3000, provisional: true }]);
    assert.match(chart, /role="img"[\s\S]*aria-label="日次の評価額の折れ線グラフ" aria-describedby="portfolio-history-description"/);
    assert.match(chart, /直近の評価額 3,000 円（現金 500 円） · 暫定値/);
    assert.match(chart, /&lt;img/);
    assert.doesNotMatch(chart, /<img/);
});

test('holding data quality notes appear under the corresponding source and are escaped', () => {
    const data = payload();
    data.holdings = [{ symbol: 'FUND-03317172', data_source: '代替指標: 1306.T', data_notes: [
        '1306.T：異常値を1件除外しました（株価データの不整合の可能性）。', attack,
    ] }, { symbol: 'AAPL', data_source: '実データ', data_notes: [] }];
    const markup = riskMarkup(data);
    assert.match(markup, /id="risk-sources-heading"[\s\S]*FUND-03317172 · 代替指標: 1306\.T\s*<ul><li>1306\.T：異常値を1件除外しました/);
    assert.match(markup, /&lt;img src=x onerror=alert\(1\)&gt;<\/li><\/ul>/);
    assert.doesNotMatch(markup, /<img/);
});

test('switching period and list aborts prior requests and ignores late data', async () => {
    reset();
    storage.set(storageKey, 'true');
    bindRiskSection();
    const requests = new Map();
    globalThis.fetch = (path, options) => {
        const req = { ...Promise.withResolvers(), signal: options.signal };
        requests.set(path, req);
        return req.promise;
    };
    const root = '/user/7/lists/8';
    updateRiskSection(user, 8, positions, 0);
    assert.equal(byId('portfolio-risk').classList.contains('hidden'), false);
    const detailsEvent = new Event('toggle');
    Object.defineProperty(detailsEvent, 'target', { value: { matches: selector => selector === '.portfolio-risk-details', open: true } });
    byId('portfolio-risk-results').dispatchEvent(detailsEvent);
    assert.match(byId('portfolio-risk-status').textContent, /読み込み中/);
    byId('portfolio-risk-3y').click();
    assert.equal(byId('portfolio-risk-3y').getAttribute('aria-pressed'), 'true');
    assert.equal(byId('portfolio-risk-1y').getAttribute('aria-pressed'), 'false');

    requests.get(`${root}/risk?period=3y`).resolve(response(payload(722)));
    requests.get(`${root}/history?days=1096`).resolve(response({ history: [] }));
    assert.equal(requests.get(`${root}/risk?period=1y`).signal.aborted, true);
    assert.equal(requests.get(`${root}/history?days=365`).signal.aborted, true);
    requests.get(`${root}/risk?period=1y`).resolve(response(payload(219)));
    requests.get(`${root}/history?days=365`).resolve(response({ history: [
        { date: '2026-11-29', total_value_jpy: 1 }, { date: '2026-11-30', total_value_jpy: 2 },
    ] }));
    await tick();
    assert.match(byId('portfolio-risk-results').innerHTML, /722件/);
    assert.match(byId('portfolio-risk-results').innerHTML, /class="portfolio-risk-details" open/);
    assert.doesNotMatch(byId('portfolio-risk-results').innerHTML, /219件/);
    assert.match(byId('portfolio-history-content').innerHTML, /評価額の記録は今日から始まります/);

    updateRiskSection(user, 9, positions, 0);
    const next = requests.get('/user/7/lists/9/risk?period=3y');
    assert.equal(byId('portfolio-risk-results').innerHTML, '');
    updateRiskSection(null, null, [], null);
    assert.equal(next.signal.aborted, true);
    next.resolve(response(payload(666)));
    await tick();
    assert.equal(byId('portfolio-risk').classList.contains('hidden'), true);
    assert.equal(byId('portfolio-risk-results').innerHTML, '');
});

test('open state persists and storage errors leave the section usable', async t => {
    reset();
    const panel = byId('portfolio-risk');
    bindRiskSection();
    globalThis.fetch = async path => response(path.includes('/risk?') ? payload() : { history: [] });
    updateRiskSection(user, 8, [{ symbol: '^N225', shares: 1 }], 100);
    assert.equal(panel.classList.contains('hidden'), true);
    updateRiskSection(user, 8, positions, 100);
    assert.equal(panel.open, false);
    panel.open = true;
    panel.dispatchEvent(new Event('toggle'));
    assert.equal(storage.get(storageKey), 'true');
    await tick();
    assert.match(byId('portfolio-risk-results').innerHTML, /241件/);
    panel.open = false;
    panel.dispatchEvent(new Event('toggle'));
    assert.equal(storage.get(storageKey), 'false');

    const original = globalThis.localStorage;
    t.after(() => { globalThis.localStorage = original; });
    globalThis.localStorage = {
        getItem() { throw new Error('unavailable'); },
        setItem() { throw new Error('unavailable'); },
    };
    elements.clear();
    updateRiskSection(null, null, [], null);
    bindRiskSection();
    const restored = byId('portfolio-risk');
    assert.equal(restored.open, false);
    updateRiskSection(user, 8, positions, 0);
    restored.open = true;
    assert.doesNotThrow(() => restored.dispatchEvent(new Event('toggle')));
    await tick();
    assert.match(byId('portfolio-risk-results').innerHTML, /241件/);
});
