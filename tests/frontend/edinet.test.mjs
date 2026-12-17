import assert from 'node:assert/strict';
import { beforeEach, test } from 'node:test';
import { elements, fromRepo } from './helpers/dom-shim.mjs';

const { filterDisclosureItems, renderDisclosures, resetDisclosures } = await fromRepo('frontend/js/edinet.js');
const { state } = await fromRepo('frontend/js/state.js');
const panel = () => document.getElementById('edinet-body');

beforeEach(() => { elements.clear(); resetDisclosures(); state.currentUser = { access_token: 'test-token' }; });

test('EDINET rows escape external text and show PDF buttons', () => {
    renderDisclosures({ items: [{ submitted_at: '2026-12-17T01:00:00Z', category: '大量保有',
        filer_name: '<img src=x onerror=alert(1)>', type_name: '<script>悪意</script>', description: '内容',
        pdf_available: true, pdf_url: '/edinet/documents/S100ABCD/pdf' }] });
    assert.match(panel().innerHTML, /&lt;img src=x onerror=alert\(1\)&gt;/);
    assert.match(panel().innerHTML, /&lt;script&gt;悪意&lt;\/script&gt;/);
    assert.match(panel().innerHTML, /class="edinet-pdf"/);
    assert.match(panel().innerHTML, /出典: EDINET（金融庁）/);
});

test('EDINET empty and disabled notes render as text', () => {
    renderDisclosures({ items: [], note: '<script>無効</script>' });
    assert.match(panel().innerHTML, /&lt;script&gt;無効&lt;\/script&gt;/);
    assert.doesNotMatch(panel().innerHTML, /<script>/);
});

test('EDINET category filters retain only the selected class', () => {
    const rows = [{ category: 'TOB' }, { category: '大量保有' }, { category: '自社株買い' }];
    assert.deepEqual(filterDisclosureItems(rows, 'TOB'), [rows[0]]);
    assert.deepEqual(filterDisclosureItems(rows, 'すべて'), rows);
});
