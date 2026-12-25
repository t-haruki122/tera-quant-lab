import { fetchAPI } from './api.js';
import { escapeHtml } from './utils.js';

const byId = id => document.getElementById(id);
const storageKey = 'stockAnalyzerPortfolioRiskOpen';
const decimals = new Intl.NumberFormat('ja-JP', { minimumFractionDigits: 2, maximumFractionDigits: 2 });
const integers = new Intl.NumberFormat('ja-JP', { maximumFractionDigits: 0 });
const number = value => Number.isFinite(value) ? decimals.format(value) : '—';
const percent = value => Number.isFinite(value) ? `${number(value)}%` : '—';
const yen = value => Number.isFinite(value) ? `${integers.format(value)} 円` : '—';
const roughPercent = value => Number.isFinite(value) ? `${Math.abs(value).toFixed(1)}%` : '—';
const share = value => value > 0 && value < 1 ? '1%未満' : `約${Math.round(value)}%`;
const day = value => {
    const parts = /^(\d{4})-(\d{2})-(\d{2})$/.exec(value ?? '');
    return parts ? `${parts[1]}年${Number(parts[2])}月${Number(parts[3])}日` : escapeHtml(value ?? '');
};
const dayRange = (start, end) => start && end ? `${day(start)} ～ ${day(end)}` : '';
const dateRange = (start, end) => start && end ? `${escapeHtml(start)} ～ ${escapeHtml(end)}` : '';
const STRESS_LABELS = {
    yen_up: '円高が10%進んだら',
    us_equities: 'アメリカ株が20%下がったら',
    jp_equities: '日本株が20%下がったら',
    global_equities: '世界中の株が20%下がったら',
    us_equities_yen_up: 'アメリカ株が20%下がり、円高も10%進んだら',
};
const bound = new WeakSet();
let selection = null;
let period = '1y';
let riskRequest;
let historyRequest;
let historyReady = false;
let detailsOpen = false;

export function roughYen(value) {
    if (!Number.isFinite(value)) return '—';
    const amount = Math.round(Math.abs(value));
    if (amount < 10000) return `約${integers.format(amount)}円`;
    const tenths = Math.round(amount / 1000) / 10;
    return `約${tenths < 100 ? tenths.toFixed(1) : integers.format(amount / 10000)}万円`;
}

export function hasPortfolioHolding(item) {
    return item.shares > 0 && !/^(?:\^|BTC-USD$)|=(?:F|X)$/.test(item.symbol);
}

function renderHeadline(data, base) {
    const { max_drawdown: drawdown } = data.metrics;
    if (!drawdown) return '過去の値動きが足りないため、減り方の目安はまだ計算できません。';
    const shortened = !data.excluded_holdings?.length && data.coverage_notes?.length;
    const lead = shortened
        ? `いまの持ち方で ${dayRange(data.from_date, data.to_date)} をすごしていたら、`
        : `いまの持ち方で過去${data.period === '3y' ? '3年' : '1年'}をすごしていたら、`;
    return lead + (drawdown.pct < 0
        ? `一番大きく減ったときで<strong>${roughYen(drawdown.pct / 100 * base)}のマイナス</strong>（${roughPercent(drawdown.pct)}）でした。`
        : '資産が減った場面はありませんでした。');
}

function renderCash({ holdings, total_value_jpy: total }) {
    if (!holdings.every(item => Number.isFinite(item.value_jpy))) return '';
    const cash = (total - holdings.reduce((sum, item) => sum + item.value_jpy, 0)) / total * 100;
    return cash >= 10 ? `<p>資産の${share(cash)}は現金です。現金は値動きしないので、その分だけ全体の動きは小さくなります。</p>` : '';
}

function renderLosses({ var_95_1d: usual, worst_day: worstDay, worst_month: worstMonth, max_drawdown: drawdown }, base) {
    const rows = [
        usual && { label: '月に1回くらいある、下げの大きい日', pct: -usual.loss_pct, suffix: '以上', none: 'ほとんど減りません' },
        worstDay && { label: '一番悪かった1日', pct: worstDay.pct, when: day(worstDay.date), none: '減った日はありません' },
        worstMonth && { label: '一番悪かった1か月', pct: worstMonth.pct,
            when: dayRange(worstMonth.start_date, worstMonth.end_date), none: '減った月はありません' },
        drawdown && { label: '一番大きな下落（高いところから底まで）', pct: drawdown.pct,
            when: dayRange(drawdown.peak_date, drawdown.trough_date), none: '下落はありません' },
    ].filter(Boolean);
    const largest = Math.max(...rows.map(row => -row.pct));
    return `<section aria-labelledby="risk-loss-heading">
        <h3 id="risk-loss-heading">どのくらい減ることがある？</h3>
        ${rows.length ? `<ul class="portfolio-risk-losses">${rows.map(({ label, pct, when, suffix = '', none }) => pct < 0
            ? `<li><span>${label}</span><strong>${roughYen(pct / 100 * base)}${suffix} 減る</strong>
                <small>資産の${roughPercent(pct)}${when ? ` · ${when}` : ''}</small>
                <meter min="0" max="${largest}" value="${-pct}" aria-hidden="true"></meter></li>`
            : `<li><span>${label}</span><strong>${none}</strong></li>`).join('')}</ul>
        <p class="portfolio-risk-note">過去の値動きを、いまの資産額に当てはめた金額です。実際に起きた損ではありません。</p>`
        : '<p class="portfolio-risk-note">過去の値動きが足りないため、まだ計算できません。</p>'}
    </section>`;
}

function renderCauses(holdings, excluded) {
    const included = holdings.filter(item => !excluded.has(item.symbol));
    // Cash never moves, so compare each holding with the invested amount only.
    const invested = included.reduce((sum, item) => sum + (item.value_jpy ?? 0), 0);
    const top = included.filter(item => item.risk_contribution_pct > 0)
        .sort((a, b) => b.risk_contribution_pct - a.risk_contribution_pct).slice(0, 3);
    return `<section aria-labelledby="risk-cause-heading">
        <h3 id="risk-cause-heading">値動きの主な原因</h3>
        ${top.length ? `<p class="portfolio-risk-note">資産全体の上下を100%としたとき、どの銘柄の影響が大きいかです。${excluded.size ? '上で除いた銘柄は含みません。' : ''}</p>
        <ul class="portfolio-risk-contributions">${top.map(item => {
            const weight = item.value_jpy / invested * 100;
            const contribution = item.risk_contribution_pct;
            return `<li><span>${escapeHtml(item.name)} <small>${escapeHtml(item.symbol)}</small></span>
                <strong>${share(contribution)}</strong>
                <meter min="0" max="100" value="${Math.min(100, contribution)}" aria-hidden="true"></meter>
                <small>現金を除いた資産に占める割合は${share(weight)}${contribution >= 1.5 * weight ? '。金額のわりに影響が大きい銘柄です' : ''}</small></li>`;
        }).join('')}</ul>` : '<p class="portfolio-risk-note">過去の値動きが足りないため、まだ計算できません。</p>'}
    </section>`;
}

function stressChange(value) {
    if (Math.round(value) === 0) return 'ほぼ変わらない';
    return `${roughYen(value)} ${value > 0 ? '増える' : '減る'}`;
}

function renderStress(stress) {
    return `<section aria-labelledby="risk-stress-heading">
        <h3 id="risk-stress-heading">もし相場が急に動いたら？</h3>
        <table class="portfolio-risk-table risk-stress-table"><caption class="visually-hidden">相場が動いたときの資産額の変化</caption>
            <thead><tr><th scope="col">もしも</th><th scope="col">資産額の変化</th></tr></thead>
            <tbody>${stress.map(row => `<tr><th scope="row">${STRESS_LABELS[row.key] ?? escapeHtml(row.label)}</th>
                <td><strong>${stressChange(row.change_jpy)}</strong> <small>${roughPercent(row.change_pct)}</small></td></tr>`).join('')}</tbody>
        </table>
    </section>`;
}

function tile(label, value, meaning, note = '') {
    return `<div class="portfolio-risk-card"><dt>${label}</dt><dd>${value}</dd>
        ${note ? `<dd class="portfolio-risk-note">${note}</dd>` : ''}<dd class="portfolio-risk-note">${meaning}</dd></div>`;
}

function renderMetrics(metrics) {
    const { max_drawdown: drawdown, var_95_1d: valueAtRisk, worst_day: worstDay, worst_month: worstMonth } = metrics;
    const [japan, world] = ['^N225', 'ACWI'].map(symbol => metrics.benchmarks.find(item => item.symbol === symbol));
    return `<dl class="portfolio-risk-metrics">
        ${tile('年率ボラティリティ', percent(metrics.volatility_pct), '1年間の値動きの大きさです。数字が大きいほど、上下に大きく動きます。')}
        ${tile('最大ドローダウン', percent(drawdown?.pct), '高いところから底まで、一番大きく下がった幅です。',
            dateRange(drawdown?.peak_date, drawdown?.trough_date))}
        ${tile('95% VaR(1日)', yen(valueAtRisk?.loss_jpy), '20営業日のうち19日は、減ってもこの金額以内という目安です。',
            valueAtRisk ? `${percent(valueAtRisk.loss_pct)} · 過去分布` : '')}
        ${tile('ベータ（日経平均 / 全世界株）', `${number(japan?.beta)} / ${number(world?.beta)}`,
            '市場が1%動いたとき、資産が何%くらい動くかの目安です。',
            `相関 ${number(japan?.correlation)} / ${number(world?.correlation)}`)}
        ${tile('実質銘柄数', number(metrics.effective_holdings), '金額のかたよりを考えると、何銘柄に均等に分けたのと同じかを表します。',
            `HHI ${number(metrics.hhi)} · 現金を除く`)}
        ${tile('最悪の1日', percent(worstDay?.pct), '期間の中で、一番大きく下がった日です。', escapeHtml(worstDay?.date ?? ''))}
        ${tile('最悪の1か月（21取引日）', percent(worstMonth?.pct), '期間の中で、一番大きく下がった1か月です。',
            dateRange(worstMonth?.start_date, worstMonth?.end_date))}
    </dl>`;
}

function renderContributions(holdings) {
    const available = holdings.filter(item => Number.isFinite(item.risk_contribution_pct));
    return `<section aria-labelledby="risk-contribution-heading">
        <h4 id="risk-contribution-heading">銘柄別のリスク寄与度</h4>
        ${available.length ? `<p class="portfolio-risk-note">全体の値動きのうち、各銘柄が占める割合です。マイナスの銘柄は、全体の動きをやわらげています。</p>
        <ul class="portfolio-risk-contributions">${available.map(item => {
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

function correlationClass(value) {
    if (!Number.isFinite(value) || Math.abs(value) < 0.25) return '';
    return `risk-corr-${value < 0 ? 'neg' : 'pos'}-${Math.abs(value) >= 0.65 ? 'strong' : 'weak'}`;
}

function renderCorrelation({ symbols, values }) {
    return `<section aria-labelledby="risk-correlation-heading">
        <h4 id="risk-correlation-heading">保有銘柄の相関行列</h4>
        <p class="portfolio-risk-note">1に近い組み合わせほど、同じ方向に一緒に動きます。</p>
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

export function riskMarkup(data, open = false) {
    const { holdings, metrics, stress, stress_method: method, correlation, notes } = data;
    const range = dateRange(data.from_date, data.to_date);
    const coverage = (data.coverage_notes ?? []).map(note => `<li>${escapeHtml(note)}</li>`).join('');
    const excluded = new Set((data.excluded_holdings ?? []).map(item => item.symbol));
    const base = holdings.reduce((total, item) => total - (excluded.has(item.symbol) ? item.value_jpy ?? 0 : 0), data.total_value_jpy);
    return `<div class="portfolio-risk-headline"><p>${renderHeadline(data, base)}</p>${renderCash(data)}</div>
        ${coverage ? `<ul class="portfolio-risk-coverage">${coverage}</ul>` : ''}
        ${renderLosses(metrics, base)}${renderCauses(holdings, excluded)}${renderStress(stress)}
        <details class="portfolio-risk-details"${open ? ' open' : ''}>
            <summary>くわしい数字を見る（専門用語あり）</summary>
            <p>計算期間 ${range || '算出できません'}（共通観測数 ${escapeHtml(data.observation_count)}件）</p>
            ${renderMetrics(metrics)}${renderContributions(holdings)}${renderCorrelation(correlation)}
            <section aria-labelledby="risk-sources-heading">
                <h4 id="risk-sources-heading">計算方法とデータの出典</h4>
                <p class="portfolio-risk-note">「もし相場が急に動いたら？」: ${escapeHtml(method)}</p>
                <ul class="portfolio-risk-sources">${holdings.map(item => `<li>${escapeHtml(item.symbol)} · ${escapeHtml(item.data_source)}
                    ${item.data_notes?.length ? `<ul>${item.data_notes.map(note => `<li>${escapeHtml(note)}</li>`).join('')}</ul>` : ''}
                </li>`).join('')}</ul>
                ${notes.length ? `<ul class="portfolio-risk-sources">${notes.map(note => `<li>${escapeHtml(note)}</li>`).join('')}</ul>` : ''}
            </section>
        </details>`;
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
        results.innerHTML = riskMarkup(data, detailsOpen);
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
    byId('portfolio-risk-results').addEventListener('toggle', event => {
        if (event.target?.matches?.('.portfolio-risk-details')) detailsOpen = event.target.open;
    }, true);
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
