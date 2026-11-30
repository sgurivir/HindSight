/* Shared JavaScript of the template-based Hindsight reports: escaping and formatting
   helpers, copy to clipboard, the directory sidebar and the paginated tile grid.
   Inlined into each report by shared_assets.apply_shared_assets().

   A report calls initReportGrid({items, fileOf, matches, renderTile, onDirectoryChange})
   once. `renderTile(item, index)` returns the HTML of one tile; `matches(item)` applies
   the report's own filter pills; the sidebar directory filter and pagination are handled
   here. Filter pills call showFirstPage() after changing their state. */

// Every item field is untrusted text (code, LLM output): escape before inserting as HTML.
function escapeHtml(value) {
    return String(value === undefined || value === null ? '' : value)
        .replace(/&/g, '&amp;')
        .replace(/</g, '&lt;')
        .replace(/>/g, '&gt;')
        .replace(/"/g, '&quot;')
        .replace(/'/g, '&#39;');
}

function formatLabel(text) {
    if (!text) return 'Unknown';
    return String(text).replace(/_/g, ' ').replace(/\b\w/g, l => l.toUpperCase());
}

function fileName(filePath) {
    if (!filePath) return 'Unknown File';
    return filePath.split('/').pop();
}

function formatLocation(filePath, line) {
    if (!filePath) return '';
    return line ? `${filePath}:${line}` : filePath;
}

function directoryOf(filePath) {
    if (!filePath) return 'uncategorized';
    if (filePath.includes('/')) {
        return filePath.split('/').slice(0, -1).join('/') || 'root';
    }
    // A file without a directory is a root-level file
    return 'root';
}

// "path/File.m:40-52", "path/File.m:40" or "path/File.m"; '' without a file.
function formatLineRange(filePath, startLine, endLine) {
    if (!filePath) return '';
    if (!startLine) return filePath;
    return endLine && endLine !== startLine ? `${filePath}:${startLine}-${endLine}` : `${filePath}:${startLine}`;
}

// Reproduction steps of a data flow issue: [{step, file, start_line, end_line, function}].
function renderReproductionSteps(steps) {
    if (!steps || steps.length === 0) return '';
    const items = steps.map(s => {
        const location = formatLineRange(s.file, s.start_line, s.end_line);
        return `<li>${escapeHtml(s.step)}` +
            (location || s.function ? `<span class="repro-location">` +
                (location ? `<code>${escapeHtml(location)}</code>` : '') +
                (s.function ? `${location ? ' ' : ''}<code>${escapeHtml(s.function)}</code>` : '') +
                `</span>` : '') +
            `</li>`;
    }).join('');
    return `<details class="callout callout--repro" open>` +
        `<summary>Steps to Reproduce (${steps.length})</summary><ul class="repro-steps">${items}</ul></details>`;
}

function reproductionStepsAsText(steps) {
    if (!steps || steps.length === 0) return [];
    return ['', 'Steps to reproduce:'].concat(steps.map(s => {
        const location = formatLineRange(s.file, s.start_line, s.end_line);
        return `- ${s.step}${location ? ` (${location})` : ''}`;
    }));
}

function copyText(text, button) {
    navigator.clipboard.writeText(text).then(() => {
        if (!button) return;
        const original = button.textContent;
        button.textContent = 'Copied!';
        button.classList.add('copied');
        setTimeout(() => {
            button.textContent = original;
            button.classList.remove('copied');
        }, 2000);
    }).catch(err => console.error('Failed to copy:', err));
}

const reportGrid = {
    items: [],
    filtered: [],  // All items that pass the directory and report filters
    shown: [],     // The items on the current page, in tile order
    page: 1,
    totalPages: 1,
    itemsPerPage: 20,
    directory: 'all',
    fileOf: item => item.file_path,
    matches: () => true,
    renderTile: () => '',
    onDirectoryChange: () => {},
};

function initReportGrid(options) {
    Object.assign(reportGrid, options);
    wireSidebar();
    refreshGrid();
}

function inSelectedDirectory(item) {
    if (reportGrid.directory === 'all') return true;
    const dir = directoryOf(reportGrid.fileOf(item));
    return dir === reportGrid.directory || dir.startsWith(reportGrid.directory + '/');
}

function refreshGrid() {
    reportGrid.filtered = reportGrid.items.filter(item => inSelectedDirectory(item) && reportGrid.matches(item));
    reportGrid.totalPages = Math.max(1, Math.ceil(reportGrid.filtered.length / reportGrid.itemsPerPage));
    if (reportGrid.page > reportGrid.totalPages) reportGrid.page = 1;

    const start = (reportGrid.page - 1) * reportGrid.itemsPerPage;
    reportGrid.shown = reportGrid.filtered.slice(start, start + reportGrid.itemsPerPage);

    const container = document.getElementById('issuesContainer');
    container.innerHTML = reportGrid.shown.length
        ? reportGrid.shown.map((item, index) => reportGrid.renderTile(item, index)).join('')
        : '<div class="empty-state">No findings match the current filters.</div>';
    renderPaginationControls();
}

function showFirstPage() {
    reportGrid.page = 1;
    refreshGrid();
}

function renderPaginationControls() {
    const container = document.getElementById('paginationContainer');
    if (reportGrid.filtered.length <= reportGrid.itemsPerPage) {
        container.style.display = 'none';
        return;
    }
    container.style.display = 'flex';
    document.getElementById('currentPageDisplay').textContent = `${reportGrid.page} / ${reportGrid.totalPages}`;
    document.getElementById('prevPageBtn').disabled = reportGrid.page === 1;
    document.getElementById('nextPageBtn').disabled = reportGrid.page === reportGrid.totalPages;
    document.getElementById('firstPagesBtn').disabled = reportGrid.page <= 5;
    document.getElementById('lastPagesBtn').disabled = reportGrid.page > reportGrid.totalPages - 5;
}

function goToPage(page) {
    if (page >= 1 && page <= reportGrid.totalPages) {
        reportGrid.page = page;
        refreshGrid();
    }
}
function nextPage() { goToPage(reportGrid.page + 1); }
function prevPage() { goToPage(reportGrid.page - 1); }
function jumpBackward() { goToPage(Math.max(1, reportGrid.page - 5)); }
function jumpForward() { goToPage(Math.min(reportGrid.totalPages, reportGrid.page + 5)); }

function filterByDirectory(item) {
    document.querySelectorAll('.sidebar-item').forEach(i => i.classList.remove('active'));
    item.classList.add('active');
    reportGrid.directory = item.getAttribute('data-directory');
    showFirstPage();
    reportGrid.onDirectoryChange();
}

// Sidebar: plain items filter on click; directory tree nodes expand on click and filter on double-click
function wireSidebar() {
    document.querySelectorAll('.sidebar-item').forEach(item => {
        if (item.classList.contains('expandable')) {
            const toggle = item.querySelector('.directory-toggle');
            item.addEventListener('click', e => {
                e.stopPropagation();
                const children = item.nextElementSibling;
                if (children && children.classList.contains('directory-children')) {
                    const isExpanded = children.style.display !== 'none';
                    children.style.display = isExpanded ? 'none' : 'block';
                    if (toggle) toggle.textContent = isExpanded ? '+' : '-';
                }
            });
            item.addEventListener('dblclick', e => {
                e.stopPropagation();
                filterByDirectory(item);
            });
            item.style.cursor = 'pointer';
        } else {
            item.addEventListener('click', () => filterByDirectory(item));
        }
    });
}
