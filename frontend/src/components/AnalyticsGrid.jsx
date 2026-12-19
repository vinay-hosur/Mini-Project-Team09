import { Activity, ChartColumn, CircleDot, Server, TrendingUp } from 'lucide-react'
import { getWorkerSeries } from './workerSeries'
import CpuUtilizationChart from './CpuUtilizationChart'
import WorkerComparisonChart from './WorkerComparisonChart'
import { WeeklyActivityChart, WorkloadBarChart, WorkerLoadChart, TaskLifecycleChart } from './AnalyticsCharts'
import styles from './AnalyticsGrid.module.css'

const CHART_CARDS = [
  { id: 'cpu', title: 'CPU utilization', sub: 'Live worker usage · %', icon: Activity, tag: 'Last minute' },
  { id: 'comparison', title: 'Worker comparison', sub: 'Usage, capacity and availability', icon: Server, tag: 'Fleet' },
  { id: 'activity', title: 'Workload activity', sub: 'Jobs started · last 7 days', icon: TrendingUp, tag: '7 days' },
  { id: 'workload', title: 'Workload mix', sub: 'Tasks by processing type', icon: ChartColumn, tag: 'Distribution' },
  { id: 'workerLoad', title: 'Live work by worker', sub: 'Queued and running workloads · active nodes', icon: Server, tag: 'Live' },
  { id: 'status', title: 'Task lifecycle', sub: 'Workload count at each stage', icon: CircleDot, tag: 'Counts' },
]

export default function AnalyticsGrid({ tasks, cpuHistory, nodes, theme, activityDay }) {
  const activeWorkers = getWorkerSeries(nodes)
  const activeIds = new Set(activeWorkers.map(worker => worker.id))
  const inFlight = tasks.filter(task => activeIds.has(task.assigned_node) && ['SUBMITTED', 'QUEUED', 'READY', 'RUNNING', 'PAUSED'].includes(task.status)).length
  const queueDepth = activeWorkers.reduce((total, worker) => total + Number(nodes[worker.id]?.queue_length || 0), 0)
  const runtimes = tasks.filter(task => task.status === 'COMPLETED' && Number(task.execution_time) > 0).map(task => Number(task.execution_time)).sort((left, right) => left - right)
  const medianRuntime = runtimes.length
    ? (runtimes.length % 2 ? runtimes[(runtimes.length - 1) / 2] : (runtimes[runtimes.length / 2 - 1] + runtimes[runtimes.length / 2]) / 2).toFixed(2)
    : '—'
  return (
    <section className={styles.section}>
      <div className={styles.sectionHeader}>
        <div className={styles.titleGroup}>
          <span className={styles.sectionIcon}><Activity size={17} /></span>
          <div>
            <h2 className={styles.sectionTitle}>Cluster analytics</h2>
            <p className={styles.sectionSub}>Real measurements, grouped by the attribute that matters</p>
          </div>
        </div>
      </div>
      <div className={styles.liveSummary}>
        <div className={styles.liveStats}>
          <article><span>Online workers</span><strong>{activeWorkers.length}<small> / {Object.keys(nodes).length}</small></strong></article>
          <article><span>Work in flight</span><strong>{inFlight}</strong></article>
          <article><span>Queue depth</span><strong>{queueDepth}</strong></article>
          <article><span>Median runtime</span><strong>{medianRuntime}{medianRuntime === '—' ? '' : <small>s</small>}</strong></article>
        </div>
      </div>
      <div className={styles.grid}>
        {CHART_CARDS.map(c => (
          <div key={c.id} className={styles.chartCard}>
            <div className={styles.chartHeader}>
              <div className={styles.chartTitleGroup}>
                <span className={styles.chartIcon}><c.icon size={16} strokeWidth={1.9} /></span>
                <div>
                  <div className={styles.chartTitle}>{c.title}</div>
                  <div className={styles.chartSub}>{c.sub}</div>
                </div>
              </div>
              <span className={styles.chartTag}>{c.tag}</span>
            </div>
            <div className={styles.chartBody}>
              {c.id === 'cpu' && <CpuUtilizationChart cpuHistory={cpuHistory} nodes={nodes} theme={theme} />}
              {c.id === 'comparison' && <WorkerComparisonChart nodes={nodes} />}
              {c.id === 'activity' && <WeeklyActivityChart tasks={tasks} theme={theme} activityDay={activityDay} />}
              {c.id === 'workload' && <WorkloadBarChart tasks={tasks} theme={theme} />}
              {c.id === 'workerLoad' && <WorkerLoadChart theme={theme} nodes={nodes} tasks={tasks} />}
              {c.id === 'status' && <TaskLifecycleChart tasks={tasks} theme={theme} />}
            </div>
          </div>
        ))}
      </div>
    </section>
  )
}
