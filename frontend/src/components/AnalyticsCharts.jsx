import { useMemo } from 'react'
import {
  Chart as ChartJS, CategoryScale, LinearScale, PointElement,
  BarController, BarElement, PieController, ArcElement,
  LineController, LineElement, Filler, Tooltip, Legend
} from 'chart.js'
import { Bar, Line, Pie } from 'react-chartjs-2'
import { getWorkerSeries } from './workerSeries'
import { countTaskLifecycle, countWorkerLoad, countWorkloadCategories, getWeeklyActivity } from './analyticsData'
import styles from './AnalyticsGrid.module.css'

ChartJS.register(
  CategoryScale, LinearScale, PointElement,
  BarController, BarElement, PieController, ArcElement,
  LineController, LineElement, Filler, Tooltip, Legend
)

function getChartColors(theme) {
  return {
    grid: theme === 'dark' ? 'rgba(255,255,255,0.05)' : 'rgba(0,0,0,0.06)',
    text: theme === 'dark' ? '#64748b' : '#94a3b8',
    surface: theme === 'dark' ? '#101827' : '#ffffff',
  }
}

export function WeeklyActivityChart({ tasks, theme, activityDay }) {
  const { grid, text } = getChartColors(theme)
  const { labels, counts, total } = useMemo(() => getWeeklyActivity(tasks, activityDay), [tasks, activityDay])
  const data = {
    labels,
    datasets: [{
      label: 'Workloads started',
      data: counts,
      borderColor: '#7864f2',
      backgroundColor: 'rgba(120, 100, 242, 0.1)',
      fill: true,
      tension: 0.32,
      borderWidth: 2,
      pointRadius: 2.5,
      pointHoverRadius: 5,
      pointBackgroundColor: '#7864f2',
      pointBorderColor: theme === 'dark' ? '#151e2c' : '#fff',
      pointBorderWidth: 2,
    }],
  }
  const options = {
    responsive: true,
    maintainAspectRatio: false,
    animation: { duration: 550 },
    interaction: { intersect: false, mode: 'index' },
    scales: {
      y: { beginAtZero: true, suggestedMax: Math.max(3, ...counts), ticks: { color: text, stepSize: 1, precision: 0 }, grid: { color: grid, borderDash: [3, 5] } },
      x: { grid: { display: false }, ticks: { color: text } },
    },
    plugins: {
      legend: { display: false },
      tooltip: { callbacks: { label: context => ` ${context.parsed.y} ${context.parsed.y === 1 ? 'workload' : 'workloads'}` } },
    },
  }
  return <div className={styles.activityChartBody}><div className={styles.activitySummary}><strong>{total}</strong><span>workloads started</span><small><i /> LIVE</small></div>{labels.length ? <Line data={data} options={options} /> : <div className={styles.chartEmpty}>Waiting for the first cluster heartbeat.</div>}</div>
}

export function WorkloadBarChart({ tasks, theme }) {
  const { grid, text } = getChartColors(theme)
  const categoryColors = [
    ['rgba(56,189,248,0.7)', '#38bdf8'],
    ['rgba(129,140,248,0.7)', '#818cf8'],
    ['rgba(168,85,247,0.7)', '#a855f7'],
    ['rgba(16,185,129,0.7)', '#10b981'],
    ['rgba(245,158,11,0.7)', '#f59e0b'],
    ['rgba(236,72,153,0.7)', '#ec4899'],
    ['rgba(15,118,110,0.7)', '#0f766e'],
    ['rgba(99,102,241,0.7)', '#6366f1'],
  ]
  const counts = useMemo(() => countWorkloadCategories(tasks), [tasks])
  if (!tasks.length) return <div className={styles.chartEmpty}>Workload categories will appear after your first submission.</div>

  const data = {
    labels: Object.keys(counts),
    datasets: [{
      label: 'Workloads',
      data: Object.values(counts),
      backgroundColor: Object.keys(counts).map((_, index) => categoryColors[index % categoryColors.length][0]),
      borderColor: Object.keys(counts).map((_, index) => categoryColors[index % categoryColors.length][1]),
      borderWidth: 1.5,
      borderRadius: 8,
    }]
  }
  const opts = {
    responsive: true, maintainAspectRatio: false,
    animation: { duration: 600 },
    scales: {
      y: { grid: { color: grid }, ticks: { color: text, font: { size: 10 } }, beginAtZero: true },
      x: { grid: { display: false }, ticks: { color: text, font: { size: 10 } } }
    },
    plugins: { legend: { display: false }, tooltip: { callbacks: { label: c => ` ${c.parsed.y} tasks` } } }
  }
  return <Bar data={data} options={opts} />
}

export function WorkerLoadChart({ theme, nodes, tasks }) {
  const { grid, text } = getChartColors(theme)
  const workers = getWorkerSeries(nodes)
  const inFlight = useMemo(() => countWorkerLoad(tasks), [tasks])
  if (!workers.length) return <div className={styles.chartEmpty}>Live worker details appear when a node is online.</div>

  const data = {
    labels: workers.map(worker => worker.label),
    datasets: [{
      label: 'Work in flight',
      data: workers.map(worker => inFlight.get(worker.id) ?? 0),
      backgroundColor: workers.map(worker => worker.color),
      borderRadius: 6,
      barThickness: 17,
    }],
  }
  const opts = {
    indexAxis: 'y', responsive: true, maintainAspectRatio: false, animation: { duration: 450 },
    scales: {
      x: { beginAtZero: true, grid: { color: grid }, ticks: { color: text, precision: 0, stepSize: 1 }, border: { display: false } },
      y: { grid: { display: false }, ticks: { color: text, font: { size: 10 } }, border: { display: false } },
    },
    plugins: {
      legend: { display: false },
      tooltip: { callbacks: { label: context => ` ${context.parsed.x} queued or running` } },
    },
  }
  return <Bar data={data} options={opts} role="img" aria-label="Current queued and running workloads for each active worker" />
}

// A pie chart shows the share of workloads at each lifecycle stage.
export function TaskLifecycleChart({ tasks, theme }) {
  const { surface, text } = getChartColors(theme)
  const counts = useMemo(() => countTaskLifecycle(tasks), [tasks])
  if (!tasks.length) return <div className={styles.chartEmpty}>Task status distribution appears when workloads are submitted.</div>

  const statusColors = {
    COMPLETED: '#2563eb',
    RUNNING: '#7c3aed',
    QUEUED: '#c58a22',
    READY: '#0891b2',
    PAUSED: '#8b5cf6',
    SUBMITTED: '#64748b',
    FAILED: '#c2410c',
  }
  const stages = [
    ['COMPLETED', 'Completed'],
    ['RUNNING', 'Running'],
    ['PAUSED', 'RR paused'],
    ['READY', 'Worker ready'],
    ['QUEUED', 'Queued'],
    ['SUBMITTED', 'Submitted'],
    ['FAILED', 'Failed'],
  ].filter(([status]) => counts[status] > 0)
  const data = {
    labels: stages.map(([, label]) => label),
    datasets: [{
      data: stages.map(([status]) => counts[status]),
      backgroundColor: stages.map(([status]) => statusColors[status]),
      borderColor: surface,
      borderWidth: 3,
      hoverOffset: 4,
    }],
  }
  const opts = {
    responsive: true, maintainAspectRatio: false, animation: { duration: 450 },
    plugins: {
      legend: { position: 'bottom', labels: { color: text, boxWidth: 10, boxHeight: 10, padding: 12, font: { size: 10 } } },
      tooltip: { callbacks: { label: context => ` ${context.label}: ${context.parsed} workloads` } },
    },
  }
  return <Pie data={data} options={opts} role="img" aria-label="Workload share by lifecycle stage" />
}
