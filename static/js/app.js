// Keep track of our chart instance so we can destroy/clear it on new runs
let currentChart = null;

document.getElementById('submit-btn').addEventListener('click', async () => {
    const input = document.getElementById('query-input');
    const question = input.value.trim();
    
    if (!question) return;

    // UI Reset
    document.getElementById('loading').classList.remove('hidden');
    document.getElementById('results-section').classList.add('hidden');
    document.getElementById('error-container').classList.add('hidden');
    document.getElementById('chart-wrapper').classList.add('hidden');

    try {
        const response = await fetch('/generate-and-run', {
            method: 'POST',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify({ question })
        });

        const result = await response.json();

        if (result.error) {
            throw new Error(result.error);
        }

        // 1. Display SQL text
        document.getElementById('sql-output').textContent = result.sql;

        // 2. Build out raw HTML Data Table
        renderTable(result.columns, result.data);

        // 3. Attempt to generate a Chart automatically from data
        renderChart(result.columns, result.data);

        document.getElementById('results-section').classList.remove('hidden');
    } catch (err) {
        const errDiv = document.getElementById('error-container');
        errDiv.textContent = err.message;
        errDiv.classList.remove('hidden');
    } finally {
        document.getElementById('loading').classList.add('hidden');
    }
});

function escapeHtml(value) {
    return String(value)
        .replace(/&/g, '&amp;')
        .replace(/</g, '&lt;')
        .replace(/>/g, '&gt;')
        .replace(/"/g, '&quot;')
        .replace(/'/g, '&#39;');
}

function renderTable(columns, data) {
    const head = document.getElementById('table-head');
    const body = document.getElementById('table-body');
    
    head.innerHTML = `<tr>${columns.map(c => `<th>${escapeHtml(c)}</th>`).join('')}</tr>`;
    
    if (data.length === 0) {
        body.innerHTML = `<tr><td colspan="${columns.length || 1}" style="text-align:center;">No results found.</td></tr>`;
    } else {
        body.innerHTML = data.map(row => 
            `<tr>${columns.map(c => `<td>${row[c] !== null ? escapeHtml(row[c]) : ''}</td>`).join('')}</tr>`
        ).join('');
    }
}

function renderChart(columns, data) {
    // If there aren't at least 2 columns or any rows, skip making a chart
    if (columns.length < 2 || data.length === 0) return;

    // Find the first text column for labels, and the first numeric column for values
    const labelColumn = columns.find(c => typeof data[0][c] === 'string') || columns[0];
    const valueColumn = columns.find(c => typeof data[0][c] === 'number') || columns[1];

    // If we didn't find a numeric field to graph, don't display a blank chart
    if (labelColumn === valueColumn || typeof data[0][valueColumn] !== 'number') return;

    // Extract values array from data rows
    const labels = data.map(row => row[labelColumn]);
    const values = data.map(row => row[valueColumn]);

    // Wipe out the old canvas chart context loop if it exists
    if (currentChart) {
        currentChart.destroy();
    }

    document.getElementById('chart-wrapper').classList.remove('hidden');
    const ctx = document.getElementById('myChart').getContext('2d');

    // Draw the neon-themed Chart.js bar graph
    currentChart = new Chart(ctx, {
        type: 'bar',
        data: {
            labels: labels,
            datasets: [{
                label: valueColumn.replace('_', ' ').toUpperCase(),
                data: values,
                backgroundColor: 'rgba(57, 255, 20, 0.2)',
                borderColor: '#39FF14',
                borderWidth: 2,
                borderRadius: 5
            }]
        },
        options: {
            responsive: true,
            maintainAspectRatio: false,
            plugins: {
                legend: { labels: { color: '#ffffff', font: { family: 'Urbanist' } } }
            },
            scales: {
                x: { ticks: { color: '#daffde' }, grid: { color: '#222222' } },
                y: { ticks: { color: '#daffde' }, grid: { color: '#222222' } }
            }
        }
    });
}