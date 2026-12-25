import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import test from 'node:test';
import { assertAccessibleControls } from './helpers/a11y.mjs';
import { elements, fromRepo, storage } from './helpers/dom-shim.mjs';

const { state } = await fromRepo('frontend/js/state.js');
const { bindRiskSection, historyMarkup, riskMarkup, updateRiskSection } = await fromRepo('frontend/js/portfolio-risk.js');
const byId = id => document.getElementById(id);
const tick = () => new Promise(resolve => setImmediate(resolve));
const response = data => ({ ok: true, status: 200, json: async () => data });
const user = { id: 7, access_token: 'test' };
const positions = [{ symbol: '7203.T', shares: 1 }];
const storageKey = 'stockAnalyzerPortfolioRiskOpen';
const attack = '<img src=x onerror=alert(1)>';
const range = { requested_from_date: '2025-12-01', from_date: '2025-12-01', to_date: '2026-11-30' };
const payload = (observationCount = 241) => ({
    ...range,
    observation_count: observationCount,
    coverage_notes: [],
    metrics: {
        volatility_pct: 14, max_drawdown: { pct: -8, peak_date: range.from_date, trough_date: range.to_date },
        var_95_1d: { loss_jpy: 2000, loss_pct: 4 },
        benchmarks: [{ symbol: '^N225', beta: 0.5, correlation: 0.7 }, { symbol: 'ACWI', beta: 1.5, correlation: -0.7 }],
        hhi: 0.5, effective_holdings: 2,
    },
    holdings: [{ name: attack, symbol: attack, data_source: attack, risk_contribution_pct: -12, volatility_pct: 18 }],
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

test('risk tiles, contributions, stress and correlation use text and escaped data', () => {
    const markup = riskMarkup(payload());
    assert.match(markup, /計算期間 2025-12-01 ～ 2026-11-30（共通観測数 241件）/);
    assert.match(markup, /年率ボラティリティ[\s\S]*14\.00%/);
    assert.match(markup, /最大ドローダウン[\s\S]*-8\.00%[\s\S]*2025-12-01 ～ 2026-11-30/);
    assert.match(markup, /95% VaR\(1日\)[\s\S]*2,000 円[\s\S]*4\.00% · 過去分布/);
    assert.match(markup, /ベータ（日経平均 \/ 全世界株）[\s\S]*0\.50 \/ 1\.50[\s\S]*相関 0\.70 \/ -0\.70/);
    assert.match(markup, /実質銘柄数[\s\S]*2\.00/);
    assert.match(markup, /リスク寄与度[\s\S]*-12\.00%[\s\S]*年率変動率 18\.00%[\s\S]*meter class="risk-negative"[^>]*\svalue="12" aria-hidden="true"/);
    assert.match(markup, /<caption[^>]*>シナリオ別の評価額への影響[\s\S]*影響額[\s\S]*影響率[\s\S]*-100 円/);
    assert.match(markup, /tabindex="0" role="region" aria-labelledby="risk-correlation-heading"/);
    assert.match(markup, /aria-describedby="risk-correlation-legend"[\s\S]*scope="col"[\s\S]*scope="row"[\s\S]*>\-0\.75</);
    assert.match(markup, /共通観測数 241件/);
    assert.equal((markup.match(/&lt;img src=x onerror=alert\(1\)&gt;/g) ?? []).length, 9);
    assert.doesNotMatch(markup, /<img|<script|\sstyle=/);
    const noted = payload();
    noted.coverage_notes = [attack];
    noted.excluded_holdings = [{ symbol: 'SHORT' }];
    assert.doesNotMatch(markup, /除外銘柄を除いた保有分/);
    assert.match(riskMarkup(noted), /除外銘柄を除いた保有分/);
    const notedMarkup = riskMarkup(noted);
    assert.ok(notedMarkup.indexOf('portfolio-risk-coverage') < notedMarkup.indexOf('portfolio-risk-metrics'));
    assert.match(notedMarkup, /<li>&lt;img src=x onerror=alert\(1\)&gt;<\/li>/);
    assert.match(riskMarkup({ ...payload(), from_date: null, to_date: null }), /計算期間 算出できません/);
    const section = readFileSync('frontend/index.html', 'utf8').split('<details class="portfolio-risk')[1].split('</details>')[0];
    assertAccessibleControls(section + markup);
    assert.match(section, /過去の値動きに基づく参考値です。将来の結果を示すものではありません。/);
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
