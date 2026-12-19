// Keep track of the chart so it can be cleared on each new question
let currentChart = null;

const input = document.getElementById('query-input');
const dbSelect = document.getElementById('db-select');
const submitBtn = document.getElementById('submit-btn');

function showExamples() {
    const db = (window.DATABASES || []).find(d => d.key === dbSelect.value);
    const box = document.getElementById('examples');
    box.innerHTML = '';
    (db ? db.examples : []).forEach(text => {
        const chip = document.createElement('button');
        chip.className = 'chip';
        chip.textContent = text;
        chip.addEventListener('click', () => { input.value = text; ask(); });
        box.appendChild(chip);
    });
}

dbSelect.addEventListener('change', showExamples);
submitBtn.addEventListener('click', ask);
input.addEventListener('keydown', e => { if (e.key === 'Enter') ask(); });
showExamples();

async function ask() {
    const question = input.value.trim();
    if (!question || submitBtn.disabled) return;

    // Reset the page
    submitBtn.disabled = true;
    document.getElementById('loading').classList.remove('hidden');
    document.getElementById('results-section').classList.add('hidden');
    document.getElementById('error-container').classList.add('hidden');
    document.getElementById('chart-wrapper').classList.add('hidden');

    try {
        const response = await fetch('/generate-and-run', {
            method: 'POST',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify({ question, database: dbSelect.value })
        });
        const result = await response.json();
        if (result.error) {
            throw new Error(result.error + (result.sql ? `\n\nSQL: ${result.sql}` : ''));
        }

        document.getElementById('sql-output').textContent = result.sql;
        const steps = result.steps || [];
        document.getElementById('steps-note').textContent = steps.length
            ? `Agent steps (${steps.length}): ${steps.join(' → ')}`
            : '';
        const shown = result.data.length;
        document.getElementById('row-note').textContent = result.total_rows > shown
            ? `Showing the first ${shown} of ${result.total_rows} rows.`
            : `${result.total_rows} row${result.total_rows === 1 ? '' : 's'}.`;

        renderTable(result.columns, result.data);
        document.getElementById('results-section').classList.remove('hidden');
        renderChart(result.columns, result.data);
    } catch (err) {
        const errDiv = document.getElementById('error-container');
        errDiv.textContent = err.message;
        errDiv.classList.remove('hidden');
    } finally {
        document.getElementById('loading').classList.add('hidden');
        submitBtn.disabled = false;
    }
}

function escapeHtml(value) {
    return String(value)
        .replace(/&/g, '&amp;')
        .replace(/</g, '&lt;')
        .replace(/>/g, '&gt;')
        .replace(/"/g, '&quot;')
        .replace(/'/g, '&#39;');
}

function formatCell(value) {
    if (value === null || value === undefined) return '<span class="muted">(blank)</span>';
    if (typeof value === 'number' && !Number.isInteger(value)) return value.toFixed(2);
    return escapeHtml(value);
}

function renderTable(columns, data) {
    const head = document.getElementById('table-head');
    const body = document.getElementById('table-body');
    head.innerHTML = `<tr>${columns.map(c => `<th>${escapeHtml(c)}</th>`).join('')}</tr>`;
    if (data.length === 0) {
        body.innerHTML = `<tr><td colspan="${columns.length || 1}" style="text-align:center;">No results found.</td></tr>`;
    } else {
        body.innerHTML = data.map(row =>
            `<tr>${columns.map(c => `<td>${formatCell(row[c])}</td>`).join('')}</tr>`
        ).join('');
    }
}

function renderChart(columns, data) {
    // A bar chart only makes sense for a label column plus a number column, 2 to 50 rows.
    // If the chart library didn't load, just show the table.
    if (typeof Chart === 'undefined') return;
    if (columns.length < 2 || data.length < 2 || data.length > 50) return;
    const labelColumn = columns.find(c => typeof data[0][c] === 'string') || columns[0];
    const valueColumn = columns.find(c => c !== labelColumn && typeof data[0][c] === 'number');
    if (!valueColumn) return;

    if (currentChart) currentChart.destroy();
    document.getElementById('chart-wrapper').classList.remove('hidden');
    const ctx = document.getElementById('myChart').getContext('2d');
    currentChart = new Chart(ctx, {
        type: 'bar',
        data: {
            labels: data.map(row => row[labelColumn] ?? '(blank)'),
            datasets: [{
                label: valueColumn.replace(/_/g, ' '),
                data: data.map(row => row[valueColumn]),
                backgroundColor: 'rgba(57, 255, 20, 0.2)',
                borderColor: '#39FF14',
                borderWidth: 2,
                borderRadius: 5
            }]
        },
        options: {
            responsive: true,
            maintainAspectRatio: false,
            plugins: { legend: { labels: { color: '#ffffff' } } },
            scales: {
                x: { ticks: { color: '#daffde' }, grid: { color: '#222222' } },
                y: { ticks: { color: '#daffde' }, grid: { color: '#222222' } }
            }
        }
    });
}
