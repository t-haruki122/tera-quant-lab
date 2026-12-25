import { fetchAPI } from './api.js';
import { escapeHtml } from './utils.js';

const byId = id => document.getElementById(id);
const storageKey = 'stockAnalyzerPortfolioRiskOpen';
const decimals = new Intl.NumberFormat('ja-JP', { minimumFractionDigits: 2, maximumFractionDigits: 2 });
const integers = new Intl.NumberFormat('ja-JP', { maximumFractionDigits: 0 });
const number = value => Number.isFinite(value) ? decimals.format(value) : '—';
const percent = value => Number.isFinite(value) ? `${number(value)}%` : '—';
const yen = value => Number.isFinite(value) ? `${integers.format(value)} 円` : '—';
const dateRange = (start, end) => start && end ? `${escapeHtml(start)} ～ ${escapeHtml(end)}` : '';
const bound = new WeakSet();
let selection = null;
let period = '1y';
let riskRequest;
let historyRequest;
let historyReady = false;

export function hasPortfolioHolding(item) {
    return item.shares > 0 && !/^(?:\^|BTC-USD$)|=(?:F|X)$/.test(item.symbol);
}

function tile(label, value, note = '') {
    return `<div class="portfolio-risk-card"><dt>${label}</dt><dd>${value}</dd>${note ? `<dd class="portfolio-risk-note">${note}</dd>` : ''}</div>`;
}

function renderMetrics(metrics) {
    const { max_drawdown: drawdown, var_95_1d: valueAtRisk, worst_day: day, worst_month: month } = metrics;
    const [japan, world] = ['^N225', 'ACWI'].map(symbol => metrics.benchmarks.find(item => item.symbol === symbol));
    return `<dl class="portfolio-risk-metrics">
        ${tile('年率ボラティリティ', percent(metrics.volatility_pct))}
        ${tile('最大ドローダウン', percent(drawdown?.pct), dateRange(drawdown?.peak_date, drawdown?.trough_date))}
        ${tile('95% VaR(1日)', yen(valueAtRisk?.loss_jpy), valueAtRisk ? `${percent(valueAtRisk.loss_pct)} · 過去分布` : '')}
        ${tile('ベータ（日経平均 / 全世界株）', `${number(japan?.beta)} / ${number(world?.beta)}`,
            `相関 ${number(japan?.correlation)} / ${number(world?.correlation)}`)}
        ${tile('実質銘柄数', number(metrics.effective_holdings), `HHI ${number(metrics.hhi)} · 現金を除く`)}
        ${tile('最悪の1日', percent(day?.pct), escapeHtml(day?.date ?? ''))}
        ${tile('最悪の1か月（21取引日）', percent(month?.pct), dateRange(month?.start_date, month?.end_date))}
    </dl>`;
}

function renderContributions(holdings, hasExcluded) {
    const available = holdings.filter(item => Number.isFinite(item.risk_contribution_pct));
    return `<section aria-labelledby="risk-contribution-heading">
        <h3 id="risk-contribution-heading">銘柄別のリスク寄与度</h3>
        ${hasExcluded ? '<p class="portfolio-risk-note">上記の除外銘柄を除いた保有分の寄与度です。</p>' : ''}
        ${available.length ? `<ul class="portfolio-risk-contributions">${available.map(item => {
            const contribution = item.risk_contribution_pct;
            const magnitude = Math.min(100, Math.abs(contribution));
            return `<li><span>${escapeHtml(item.name)} <small>${escapeHtml(item.symbol)}</small></span>
                <span>${percent(contribution)} <small>年率変動率 ${percent(item.volatility_pct)}</small></span>
                <meter class="${contribution < 0 ? 'risk-negative' : 'risk-positive'}" min="0" max="100"
                    value="${magnitude}" aria-hidden="true"></meter></li>`;
        }).join('')}</ul><p class="portfolio-risk-note">棒の長さは寄与度の絶対値です。100%を上限に表示します。</p>`
        : '<p class="portfolio-risk-note">算出できる寄与度はありません。</p>'}
    </section>`;
}

function renderStress(stress, method) {
    return `<section aria-labelledby="risk-stress-heading">
        <h3 id="risk-stress-heading">ストレスシナリオ</h3>
        <p class="portfolio-risk-note">${escapeHtml(method)}</p>
        <table class="portfolio-risk-table"><caption class="visually-hidden">シナリオ別の評価額への影響</caption>
            <thead><tr><th scope="col">シナリオ</th><th scope="col">影響額</th><th scope="col">影響率</th></tr></thead>
            <tbody>${stress.map(row => `<tr><th scope="row">${escapeHtml(row.label)}</th>
                <td>${yen(row.change_jpy)}</td><td>${percent(row.change_pct)}</td></tr>`).join('')}</tbody>
        </table>
    </section>`;
}

function correlationClass(value) {
    if (!Number.isFinite(value) || Math.abs(value) < 0.25) return '';
    return `risk-corr-${value < 0 ? 'neg' : 'pos'}-${Math.abs(value) >= 0.65 ? 'strong' : 'weak'}`;
}

function renderCorrelation({ symbols, values }) {
    return `<section aria-labelledby="risk-correlation-heading">
        <h3 id="risk-correlation-heading">保有銘柄の相関行列</h3>
        ${values.length ? `<p class="portfolio-risk-note" id="risk-correlation-legend">
            青は正の相関、紫は負の相関です。色が濃いほど相関が強く、— は算出できない値です。
        </p>
        <div class="portfolio-risk-scroll" tabindex="0" role="region" aria-labelledby="risk-correlation-heading">
            <table class="portfolio-risk-table risk-correlation-table" aria-describedby="risk-correlation-legend">
                <caption class="visually-hidden">円建て日次リターンの相関係数</caption>
                <thead><tr><th scope="col">銘柄</th>${symbols.map(symbol => `<th scope="col">${escapeHtml(symbol)}</th>`).join('')}</tr></thead>
                <tbody>${values.map((row, index) => `<tr><th scope="row">${escapeHtml(symbols[index])}</th>
                    ${row.map(value => `<td class="${correlationClass(value)}">${number(value)}</td>`).join('')}</tr>`).join('')}</tbody>
            </table>
        </div>` : '<p class="portfolio-risk-note">算出できる相関はありません。</p>'}
    </section>`;
}

export function riskMarkup(data) {
    const { holdings, metrics, stress, stress_method: method, correlation, notes } = data;
    const range = dateRange(data.from_date, data.to_date);
    const coveredPeriod = data.from_date && data.to_date
        ? `計算期間 ${escapeHtml(data.from_date)} ～ ${escapeHtml(data.to_date)}（共通観測数 ${escapeHtml(data.observation_count)}件）`
        : `計算期間 算出できません（共通観測数 ${escapeHtml(data.observation_count)}件）`;
    const coverage = (data.coverage_notes ?? []).map(note => `<li>${escapeHtml(note)}</li>`).join('');
    return `<div class="portfolio-risk-coverage"><p>${coveredPeriod}</p>${coverage ? `<ul>${coverage}</ul>` : ''}</div>
        ${renderMetrics(metrics)}${renderContributions(holdings, data.excluded_holdings?.length > 0)}${renderStress(stress, method)}
        ${renderCorrelation(correlation)}
        <section aria-labelledby="risk-sources-heading">
            <h3 id="risk-sources-heading">データの出典と観測数</h3>
            <p class="portfolio-risk-note">${range ? `実際の観測範囲 ${range}` : '実際の観測範囲はありません'}</p>
            <ul class="portfolio-risk-sources">${holdings.map(item => `<li>${escapeHtml(item.symbol)} · ${escapeHtml(item.data_source)}
                ${item.data_notes?.length ? `<ul>${item.data_notes.map(note => `<li>${escapeHtml(note)}</li>`).join('')}</ul>` : ''}
            </li>`).join('')}</ul>
            ${notes.length ? `<ul class="portfolio-risk-sources">${notes.map(note => `<li>${escapeHtml(note)}</li>`).join('')}</ul>` : ''}
        </section>`;
}

export function historyMarkup(points) {
    if (points.length < 2) return '<p class="portfolio-risk-note">評価額の記録は今日から始まります</p>';
    const latest = points.at(-1);
    return `<canvas class="portfolio-history-chart" width="800" height="200" role="img"
        aria-label="日次の評価額の折れ線グラフ" aria-describedby="portfolio-history-description"></canvas>
        <p class="portfolio-risk-note" id="portfolio-history-description">${dateRange(points[0].date, latest.date)}
        · 直近の評価額 ${yen(latest.total_value_jpy)}（現金 ${yen(latest.cash_jpy)}）${latest.provisional ? ' · 暫定値' : ''}</p>`;
}

function drawHistory(canvas, points) {
    const ctx = canvas?.getContext?.('2d');
    if (!ctx) return;
    const top = 12;
    const bottom = canvas.height - 14;
    const left = 12;
    const right = canvas.width - 12;
    const values = points.map(point => point.total_value_jpy);
    const dates = points.map(point => Date.parse(point.date));
    const min = Math.min(...values);
    const span = Math.max(...values) - min;
    const dateSpan = dates.at(-1) - dates[0] || 1;
    ctx.strokeStyle = getComputedStyle(canvas).color;
    ctx.globalAlpha = 0.2;
    ctx.beginPath();
    for (const y of [top, (top + bottom) / 2, bottom]) {
        ctx.moveTo(left, y);
        ctx.lineTo(right, y);
    }
    ctx.stroke();
    ctx.globalAlpha = 1;
    ctx.lineWidth = 3;
    ctx.beginPath();
    values.forEach((value, index) => {
        const x = left + (right - left) * (dates[index] - dates[0]) / dateSpan;
        const y = bottom - (bottom - top) * (span ? (value - min) / span : 0.5);
        if (index) ctx.lineTo(x, y);
        else ctx.moveTo(x, y);
    });
    ctx.stroke();
}

function stopRequests() {
    riskRequest?.abort();
    historyRequest?.abort();
}

function panelIsOpen() {
    return selection && byId('portfolio-risk').open;
}

function loadHistory({ preserve = false } = {}) {
    if (!panelIsOpen()) return;
    historyRequest?.abort();
    const { signal } = historyRequest = new AbortController();
    const content = byId('portfolio-history-content');
    if (!preserve) {
        historyReady = false;
        content.innerHTML = '<p class="portfolio-risk-note" role="status">評価額の履歴を読み込み中…</p>';
    }
    const days = period === '3y' ? 1096 : 365;
    void fetchAPI(`${selection.path}/history?days=${days}`, { signal, cache: 'no-store' }).then(data => {
        if (signal.aborted) return;
        content.innerHTML = historyMarkup(data.history);
        if (data.history.length >= 2) drawHistory(content.querySelector('canvas'), data.history);
        historyReady = true;
    }).catch(() => {
        if (!signal.aborted && !historyReady) content.textContent = '評価額の履歴を取得できませんでした。';
    });
}

function loadRisk() {
    if (!panelIsOpen()) return;
    riskRequest?.abort();
    const { signal } = riskRequest = new AbortController();
    const status = byId('portfolio-risk-status');
    const results = byId('portfolio-risk-results');
    status.textContent = 'リスク指標を読み込み中…';
    results.innerHTML = '';
    results.setAttribute('aria-busy', 'true');
    void fetchAPI(`${selection.path}/risk?period=${period}`, { signal, cache: 'no-store' }).then(data => {
        if (signal.aborted) return;
        results.innerHTML = riskMarkup(data);
        status.textContent = '';
    }).catch(() => {
        if (!signal.aborted) status.textContent = 'リスク指標を取得できませんでした。';
    }).finally(() => {
        if (!signal.aborted) results.setAttribute('aria-busy', 'false');
    });
    loadHistory();
}

export function refreshPortfolioHistory(user, listId) {
    if (selection?.user === user && selection?.listId === listId) loadHistory({ preserve: true });
}

export function updateRiskSection(user, listId, items, cash) {
    const panel = byId('portfolio-risk');
    const holdings = items.filter(hasPortfolioHolding).map(item => [item.symbol, item.shares]).sort();
    const visible = Boolean(user && listId && holdings.length);
    panel.classList.toggle('hidden', !visible);
    const key = JSON.stringify([listId, cash, holdings]);
    if (visible && selection?.user === user && selection.key === key) return;
    stopRequests();
    selection = visible ? { user, listId, key, path: `/user/${encodeURIComponent(user.id)}/lists/${encodeURIComponent(listId)}` } : null;
    byId('portfolio-risk-results').innerHTML = '';
    byId('portfolio-risk-status').textContent = '';
    byId('portfolio-history-content').innerHTML = '';
    loadRisk();
}

export function bindRiskSection() {
    const panel = byId('portfolio-risk');
    if (bound.has(panel)) return;
    bound.add(panel);
    period = '1y';
    try { panel.open = localStorage.getItem(storageKey) === 'true'; } catch { panel.open = false; }
    panel.addEventListener('toggle', () => {
        try { localStorage.setItem(storageKey, String(panel.open)); } catch { /* storage unavailable */ }
        if (panel.open) loadRisk();
        else stopRequests();
    });
    for (const value of ['1y', '3y']) {
        const button = byId(`portfolio-risk-${value}`);
        button.addEventListener('click', () => {
            if (period === value) return;
            byId(`portfolio-risk-${period}`).setAttribute('aria-pressed', 'false');
            period = value;
            button.setAttribute('aria-pressed', 'true');
            loadRisk();
        });
    }
}
