const canvas = document.querySelector('#daily-chart');
const days = JSON.parse(canvas.dataset.activity);
const dateLabel = new Intl.DateTimeFormat('en-GB', { day: 'numeric', month: 'short', timeZone: 'UTC' });
const amount = new Intl.NumberFormat('en-US', { minimumFractionDigits: 2, maximumFractionDigits: 2 });
const series = [
  { label: 'Deposits', key: 'deposits', count: 'deposit_count', color: '#4adea0' },
  { label: 'Volume', key: 'volume', count: 'purchase_count', color: '#60a5fa' },
];

canvas.parentElement.hidden = false;
const chart = new Chart(canvas, {
  type: 'line',
  data: {
    labels: days.map(day => dateLabel.format(new Date(day.date))),
    datasets: series.map(({ label, key, color }) => ({
      label,
      data: days.map(day => day[key]),
      borderColor: color,
      backgroundColor: color,
      borderWidth: 2,
      pointRadius: days.length === 7 ? 3 : 0,
      pointHoverRadius: 4,
    })),
  },
  options: {
    maintainAspectRatio: false,
    animation: false,
    interaction: { mode: 'index', intersect: false },
    scales: {
      x: { grid: { display: false }, ticks: { color: '#a1a1aa', maxRotation: 0, maxTicksLimit: 9 } },
      y: { beginAtZero: true, grid: { color: '#2a2a30' }, ticks: { color: '#a1a1aa', maxTicksLimit: 6 } },
    },
    plugins: {
      legend: { display: false },
      tooltip: {
        padding: 12,
        callbacks: {
          title: ([item]) => item.label + (item.dataIndex === days.length - 1 ? ' · Today (partial)' : ''),
          label({ datasetIndex, dataIndex, raw }) {
            const { label, count } = series[datasetIndex];
            const n = days[dataIndex][count];
            const noun = count === 'deposit_count' ? 'deposit' : 'purchase';
            return ` ${label}: ${amount.format(raw)} TON (${n} ${noun}${n === 1 ? '' : 's'})`;
          },
        },
      },
    },
  },
});

document.querySelectorAll('#activity .series button').forEach((button, index) => {
  button.disabled = false;
  button.addEventListener('click', () => {
    const visible = !chart.isDatasetVisible(index);
    chart.setDatasetVisibility(index, visible);
    button.setAttribute('aria-pressed', String(visible));
    chart.update();
  });
});
