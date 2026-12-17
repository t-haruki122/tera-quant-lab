import { API_BASE, state } from './state.js';
import { authHeaders } from './api.js';
import { escapeHtml } from './utils.js';

let selected = 'すべて';
let latest = null;

export function filterDisclosureItems(items, category) {
    return (items ?? []).filter(item => category === 'すべて' || item.category === category);
}

export function renderDisclosures(data) {
    latest = data;
    const body = document.getElementById('edinet-body');
    if (!body) return;
    const items = filterDisclosureItems(data.items, selected);
    const chips = ['すべて', '大量保有', '自社株買い', 'TOB'].map(category =>
        `<button type="button" class="edinet-filter${selected === category ? ' active' : ''}" data-category="${category}" aria-pressed="${selected === category}">${category}</button>`).join('');
    const rows = items.map(item => `<tr><td>${escapeHtml(item.submitted_at?.slice(0, 10) ?? '—')}</td>
        <td><span class="edinet-badge">${escapeHtml(item.category)}</span></td><td>${escapeHtml(item.filer_name ?? '—')}</td>
        <td>${escapeHtml(item.type_name ?? '')}${item.description ? `<br><span class="text-muted">${escapeHtml(item.description)}</span>` : ''}</td>
        <td>${item.pdf_available && item.pdf_url ? (state.currentUser ? `<button type="button" class="edinet-pdf" data-url="${escapeHtml(API_BASE + item.pdf_url)}">PDF</button>` : 'PDF を開くにはログインしてください') : '—'}</td></tr>`).join('');
    body.innerHTML = `${chips}${items.length ? `<div class="valuation-table-wrap"><table class="valuation-table"><thead><tr><th>提出日</th><th>区分</th><th>提出者</th><th>書類名 / 概要</th><th>PDF</th></tr></thead><tbody>${rows}</tbody></table></div>` : `<p class="text-muted">${escapeHtml(data.note ?? '該当する開示はありません。')}</p>`}<p class="text-muted">出典: EDINET（金融庁）</p>`;
    body.querySelectorAll('.edinet-pdf').forEach(button => button.addEventListener('click', () => openPdf(button, body)));
    body.querySelectorAll('.edinet-filter').forEach(button => button.addEventListener('click', () => {
        selected = button.dataset.category;
        renderDisclosures(latest);
    }));
}

async function openPdf(button, body) {
    const popup = window.open('', '_blank');
    if (!popup) { showPdfError(body); return; }
    try {
        const response = await fetch(button.dataset.url, { headers: authHeaders() });
        if (!response.ok) throw new Error();
        const blobUrl = URL.createObjectURL(await response.blob());
        popup.location = blobUrl;
        setTimeout(() => URL.revokeObjectURL(blobUrl), 60_000);
    } catch {
        popup.close();
        showPdfError(body);
    }
}

function showPdfError(body) {
    let error = body.querySelector('.edinet-pdf-error');
    if (!error) { error = document.createElement('p'); error.className = 'text-error edinet-pdf-error'; body.prepend(error); }
    error.textContent = 'PDFを開けませんでした。時間をおいて再度お試しください。';
}

export function resetDisclosures() { selected = 'すべて'; latest = null; }
