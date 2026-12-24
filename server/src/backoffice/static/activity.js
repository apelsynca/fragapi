const canvas = document.querySelector('#daily-chart');
const days = JSON.parse(canvas.dataset.activity);
const dateLabel = new Intl.DateTimeFormat('en-GB', { day: 'numeric', month: 'short', timeZone: 'UTC' });
const amount = new Intl.NumberFormat('en-US', { minimumFractionDigits: 2, maximumFractionDigits: 2 });
const styles = getComputedStyle(canvas);
const ticks = { color: styles.getPropertyValue('--muted'), font: { family: 'monospace' } };
const series = [
  { label: 'Deposits', key: 'deposits', count: 'deposit_count', color: styles.getPropertyValue('--secondary').trim() },
  { label: 'Volume', key: 'volume', count: 'purchase_count', color: styles.getPropertyValue('--accent').trim() },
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
      borderWidth: key === 'volume' ? 2.5 : 2,
      borderDash: key === 'volume' ? [] : [5, 4],
      cubicInterpolationMode: 'monotone',
      pointRadius: days.length === 7 ? 3 : 0,
      pointHoverRadius: 4,
    })),
  },
  options: {
    maintainAspectRatio: false,
    animation: false,
    interaction: { mode: 'index', intersect: false },
    scales: {
      x: { grid: { display: false }, ticks: { ...ticks, maxRotation: 0, maxTicksLimit: 9 } },
      y: { beginAtZero: true, grid: { color: styles.getPropertyValue('--border') }, ticks: { ...ticks, maxTicksLimit: 6 } },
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
            return ` ${label}: ${amount.format(raw)} ${canvas.dataset.currency} (${n} ${noun}${n === 1 ? '' : 's'})`;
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
