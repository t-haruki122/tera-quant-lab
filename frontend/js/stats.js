/**
 * Stock Analyzer — System stats and dashboard charts
 */

import { API_BASE, HISTORY_MAX_LEN, state, statsHistory } from './state.js';

let fetching = false;

export async function fetchStats() {
    if (fetching) return;
    fetching = true;
    try {
        const res = await fetch(`${API_BASE}/stats`);
        if (!res.ok) return;
        const data = await res.json();

        // 既存のステータスバーを更新
        document.getElementById('stat-api-calls').textContent = data.api_calls;
        document.getElementById('stat-cache-hits').textContent = data.cache_hits;
        document.getElementById('stat-hit-rate').textContent = data.hit_rate_percent.toFixed(1) + '%';

        const bar = document.getElementById('stats-bar');
        if (data.total_requests > 0) {
            bar.classList.remove('hidden');
        }

        // Stats HistoryとDashboardの更新
        const now = new Date();
        data.timestamp = now.toLocaleTimeString('ja-JP', { hour: '2-digit', minute: '2-digit', second: '2-digit' });

        statsHistory.push(data);
        if (statsHistory.length > HISTORY_MAX_LEN) {
            statsHistory.shift();
        }

        // Dashboard Viewが開かれている場合、ダッシュボードを更新
        if (document.getElementById('stats-view').classList.contains('active')) {
            updateStatsDashboard(data);
        }

    } catch {
        // ignore errors for stats fetching
    } finally {
        fetching = false;
    }
}

export function updateStatsDashboard(data) {
    // Uptimes
    const minutes = Math.floor(data.uptime_seconds / 60);
    const seconds = data.uptime_seconds % 60;
    document.getElementById('dash-uptime').textContent = `${minutes}m ${seconds}s`;

    // Metrics
    document.getElementById('dash-server-requests').textContent = data.server_requests || 0;
    document.getElementById('dash-cache-hits').textContent = data.cache_hits || 0;
    document.getElementById('dash-avg-time').textContent = (data.avg_response_time_ms || 0).toFixed(1);

    document.getElementById('dash-errors').textContent = data.server_errors || 0;
    document.getElementById('dash-error-rate').textContent = ` (${(data.error_rate_percent || 0).toFixed(1)}%)`;
    document.getElementById('dash-cache-hit-rate').textContent = Number.isFinite(data.cache_hit_rate)
        ? `${(data.cache_hit_rate * 100).toFixed(1)}%` : '—';

    const jq = data.jquants;
    let status = '未設定';
    if (jq?.configured) {
        if (!jq.enabled) status = '無効';
        else if (jq.last_error) status = 'エラー';
        else if (jq.backfill_complete && jq.last_synced_date) status = `同期済み (最終: ${jq.last_synced_date})`;
        else status = `同期中 (${jq.progress.synced_days}/${jq.progress.total_days}日)`;
    }
    const jqStatus = document.getElementById('dash-jquants-status');
    if (jqStatus.textContent !== status) jqStatus.textContent = status;

    const edinet = data.edinet;
    const edinetStatus = document.getElementById('dash-edinet-status');
    if (edinetStatus) {
        let label = '未設定';
        if (edinet?.configured) {
            if (!edinet.active) label = '無効';
            else if (edinet.last_error) label = 'エラー';
            else label = `同期済み ${edinet.completed_dates}/${edinet.planned_dates}日`;
        }
        if (edinetStatus.textContent !== label) edinetStatus.textContent = label;
    }

    const daily = document.getElementById('dash-daily-totals');
    daily.textContent = '';
    for (const day of data.last_7_days ?? []) {
        const row = document.createElement('tr');
        const avg = day.hits ? `${(day.total_ms / day.hits).toFixed(1)} ms` : '—';
        for (const value of [day.date, day.hits, day.errors, avg]) {
            const cell = document.createElement('td');
            cell.textContent = value;
            row.appendChild(cell);
        }
        daily.appendChild(row);
    }

    // Charts
    updateCharts(data);
}

export function updateCharts(data) {
    const textColor = '#94a3b8';
    const gridColor = 'rgba(255,255,255,0.05)';

    // Hit Rate (Pie Chart)
    const hitCtx = document.getElementById('hitRateChart');
    if (hitCtx) {
        document.getElementById('stats-cache-summary').textContent =
            `キャッシュヒット ${data.cache_hits ?? 0} 回、外部API呼び出し ${data.api_calls ?? 0} 回`;
        if (!state.hitRateChartInstance) {
            state.hitRateChartInstance = new Chart(hitCtx, {
                type: 'doughnut',
                data: {
                    labels: ['Cache Hits', 'API Calls'],
                    datasets: [{
                        data: [data.cache_hits, data.api_calls],
                        backgroundColor: ['#10b981', '#3b82f6'],
                        borderWidth: 0,
                    }]
                },
                options: {
                    responsive: true, maintainAspectRatio: false, animation: false,
                    plugins: { legend: { position: 'bottom', labels: { color: textColor } } }
                }
            });
        } else {
            state.hitRateChartInstance.data.datasets[0].data = [data.cache_hits, data.api_calls];
            state.hitRateChartInstance.update();
        }
    }

    // Endpoints (Bar Chart)
    const epCtx = document.getElementById('endpointChart');
    if (epCtx && data.top_endpoints) {
        const top = data.top_endpoints[0];
        document.getElementById('stats-endpoint-summary').textContent =
            top ? `最多 ${top.endpoint}、${top.count} 回` : 'アクセスデータがありません';
        const labels = data.top_endpoints.map(e => e.endpoint.substring(0, 15) + (e.endpoint.length > 15 ? '...' : ''));
        const counts = data.top_endpoints.map(e => e.count);

        if (!state.endpointChartInstance) {
            state.endpointChartInstance = new Chart(epCtx, {
                type: 'bar',
                data: {
                    labels: labels,
                    datasets: [{
                        label: 'Hits',
                        data: counts,
                        backgroundColor: '#6366f1',
                        borderRadius: 4,
                    }]
                },
                options: {
                    responsive: true, maintainAspectRatio: false, animation: false,
                    plugins: { legend: { display: false } },
                    scales: {
                        x: { ticks: { color: textColor, font: { size: 10 }, maxRotation: 45, minRotation: 45 }, grid: { display: false } },
                        y: { ticks: { color: textColor, precision: 0 }, grid: { color: gridColor, drawBorder: false }, beginAtZero: true }
                    }
                }
            });
        } else {
            state.endpointChartInstance.data.labels = labels;
            state.endpointChartInstance.data.datasets[0].data = counts;
            state.endpointChartInstance.update();
        }
    }

    // Response Time (Line Chart) over Time
    const rtCtx = document.getElementById('responseTimeChart');
    if (rtCtx) {
        const labels = statsHistory.map(h => h.timestamp);
        const avgTimes = statsHistory.map(h => h.avg_response_time_ms || 0);
        document.getElementById('stats-response-summary').textContent = labels.length
            ? `${labels.at(-1)} 平均 ${avgTimes.at(-1).toFixed(1)} ms` : '応答時間データがありません';

        if (!state.responseTimeChartInstance) {
            state.responseTimeChartInstance = new Chart(rtCtx, {
                type: 'line',
                data: {
                    labels: labels,
                    datasets: [{
                        label: 'Avg Response Time (ms)',
                        data: avgTimes,
                        borderColor: '#f59e0b',
                        backgroundColor: 'rgba(245, 158, 11, 0.1)',
                        fill: true,
                        tension: 0.4,
                        borderWidth: 2,
                        pointRadius: 2,
                    }]
                },
                options: {
                    responsive: true, maintainAspectRatio: false,
                    animation: { duration: 0 },
                    plugins: { legend: { display: false } },
                    scales: {
                        x: { ticks: { color: textColor, maxTicksLimit: 6 }, grid: { display: false } },
                        y: { ticks: { color: textColor }, grid: { color: gridColor, drawBorder: false }, beginAtZero: true }
                    }
                }
            });
        } else {
            state.responseTimeChartInstance.data.labels = labels;
            state.responseTimeChartInstance.data.datasets[0].data = avgTimes;
            state.responseTimeChartInstance.update();
        }
    }
}

Object.assign(window, {
    fetchStats,
});
