import { Activity, Clock3, Cpu, HardDrive, MemoryStick, Server } from 'lucide-react'
import { getWorkerColor, getWorkerName, getWorkerSeries } from './workerSeries'
import styles from './WorkerSchedulingPanel.module.css'

const QUEUE_RULES = {
  FCFS: 'First come, first served',
  SJF: 'Shortest estimated job first',
  RR: 'Round Robin · 2 second slices',
}

const ALGORITHM_NAMES = { first_fit: 'First Fit', min_min: 'Min-Min', max_min: 'Max-Min' }
const SMALL_INPUT_LIMIT_BYTES = 256 * 1024

function formatClock(timestamp) {
  return new Date(timestamp).toLocaleTimeString(undefined, { hour: 'numeric', minute: '2-digit', second: '2-digit' })
}

function parseTimestamp(value) {
  if (typeof value !== 'string') return Number.NaN
  return Date.parse(/[zZ]|[+-]\d{2}:?\d{2}$/.test(value) ? value : `${value}Z`)
}

function getWorkerTimeline(tasks, limit = 6) {
  const rows = tasks.map(task => {
    const intervals = (Array.isArray(task.gantt_intervals) ? task.gantt_intervals : [])
      .map(interval => ({ start: parseTimestamp(interval.start), end: parseTimestamp(interval.end) }))
      .filter(interval => Number.isFinite(interval.start) && Number.isFinite(interval.end) && interval.end >= interval.start)

    if (!intervals.length && task.start_time) {
      const endValue = task.completion_time || (['RUNNING', 'PAUSED'].includes(task.status) ? new Date().toISOString() : null)
      const start = parseTimestamp(task.start_time)
      const end = parseTimestamp(endValue)
      if (Number.isFinite(start) && Number.isFinite(end) && end >= start) intervals.push({ start, end })
    }
    return { task, intervals }
  }).filter(row => row.intervals.length)
    .sort((left, right) => Math.min(...left.intervals.map(item => item.start)) - Math.min(...right.intervals.map(item => item.start)))
    .slice(-limit)

  if (!rows.length) return { rows: [], start: null, end: null }
  const start = Math.min(...rows.flatMap(row => row.intervals.map(item => item.start)))
  const end = Math.max(...rows.flatMap(row => row.intervals.map(item => item.end)))
  const span = Math.max(1, end - start)
  return {
    start,
    end,
    rows: rows.map(({ task, intervals }) => ({
      task,
      bars: intervals.map((interval, index) => ({
        index,
        left: (interval.start - start) / span * 100,
        width: Math.max(1.2, (interval.end - interval.start) / span * 100),
        title: `Slice ${index + 1}: ${formatClock(interval.start)} – ${formatClock(interval.end)}`,
      })),
    })),
  }
}

function localStartOrder(tasks) {
  return new Map(tasks
    .filter(task => task.start_time && Number.isFinite(parseTimestamp(task.start_time)))
    .sort((left, right) => parseTimestamp(left.start_time) - parseTimestamp(right.start_time))
    .map((task, index) => [task.task_id, index + 1]))
}

function getPlacementReason(task) {
  if (task.algorithm === 'first_fit') return ['qr_generator', 'data_preprocessing'].includes(task.task_type) ? 'Quick workload' : 'Small input size'
  if (task.algorithm === 'max_min') return task.task_type === 'pdf_brief' ? 'Document workload' : 'Large input size'
  return 'Balanced runtime and input size'
}

function getQueueReason(task) {
  if (task.local_policy === 'FCFS') return `Input under ${SMALL_INPUT_LIMIT_BYTES / 1024} KiB`
  if (task.local_policy === 'RR') return 'Safe checkpoints available'
  return 'Longer input without checkpoints'
}

function inputMbLabel(bytes) {
  const inputBytes = Number(bytes || 0)
  return inputBytes < 1024 * 1024 ? `${Math.round(inputBytes / 1024)} KiB` : `${(inputBytes / (1024 * 1024)).toFixed(2)} MB`
}

function statusLabel(status = '') {
  return status.replaceAll('_', ' ').toLowerCase().replace(/\b\w/g, letter => letter.toUpperCase())
}

function WorkerSchedulingView({ nodeId, nodeData, tasks, color }) {
  const recentTasks = [...tasks]
    .sort((left, right) => parseTimestamp(right.submission_time) - parseTimestamp(left.submission_time))
    .slice(0, 3)
  const timeline = getWorkerTimeline(tasks)
  const startOrder = localStartOrder(tasks)
  const waiting = Number(nodeData?.queue_length || 0)
  const active = tasks.filter(task => ['RUNNING', 'PAUSED'].includes(task.status)).length
  const completed = tasks.filter(task => task.status === 'COMPLETED').length
  const failed = tasks.filter(task => ['FAILED', 'DISPATCH_FAILED'].includes(task.status)).length
  const completedTasks = tasks.filter(task => task.status === 'COMPLETED')
  const averageRuntime = completedTasks.length
    ? completedTasks.reduce((total, task) => total + Number(task.execution_time || 0), 0) / completedTasks.length
    : null
  const policy = nodeData?.scheduling_policy || recentTasks[0]?.local_policy || 'FCFS'

  return (
    <article className={styles.workerCard} style={{ '--node-color': color }}>
      <header className={styles.workerHead}>
        <span className={styles.workerIcon}><Server size={18} /></span>
        <div className={styles.workerName}><strong>{getWorkerName(nodeId)}</strong><small>{nodeData?.role || 'Worker'}</small></div>
        <span className={`${styles.onlineState} ${nodeData?.status === 'Offline' ? styles.offline : ''}`}><i />{nodeData?.status || 'Connecting'}</span>
      </header>

      <section className={styles.flowSummary} aria-label={`${nodeId} workload flow statistics`}>
        <div className={styles.totalMetric}><strong>{tasks.length}</strong><span>assigned</span><small>workloads</small></div>
        <div className={styles.flowStages}>
          <div className={styles.flowStage}><span className={styles.stageDot} /><strong>{waiting}</strong><small>Waiting</small></div>
          <span className={styles.flowConnector} />
          <div className={styles.flowStage}><span className={`${styles.stageDot} ${styles.activeDot}`} /><strong>{active}</strong><small>Running</small></div>
          <span className={styles.flowConnector} />
          <div className={styles.flowStage}><span className={`${styles.stageDot} ${styles.doneDot}`} /><strong>{completed}</strong><small>Finished</small></div>
        </div>
        <div className={styles.auxMetrics}><span><i className={styles.failedDot} />{failed} failed</span><span><Clock3 size={13} />{averageRuntime === null ? '—' : `${averageRuntime.toFixed(2)}s`} avg. runtime</span></div>
      </section>

      <section className={styles.queueSection} aria-label={`${nodeId} work queue`}>
        <div className={styles.sectionHeading}>
          <div><span className={styles.sectionKicker}>LIVE QUEUE</span><h3>Work routed here</h3></div>
        </div>
        {recentTasks.length ? (
          <div className={styles.jobStack}>
            {recentTasks.map(task => {
              const arrivalTime = parseTimestamp(task.submission_time)
              const arrival = Number.isFinite(arrivalTime) ? formatClock(arrivalTime) : '—'
              const startPosition = startOrder.get(task.task_id)
              return (
                <article className={styles.jobCard} key={task.task_id}>
                  <div className={styles.jobHead}>
                    <span className={styles.jobOrder}>{startPosition ? `Run ${startPosition}` : `Queue ${task.queue_position || '—'}`}</span>
                    <span className={`${styles.jobStatus} ${styles[`status${task.status}`] || ''}`}>{statusLabel(task.status)}</span>
                  </div>
                  <div className={styles.jobIdentity}><strong title={task.task_id}>{task.task_id}</strong><span>{task.task_type?.replaceAll('_', ' ') || 'Workload'} · {arrival}</span></div>
                  <div className={styles.jobResources}>
                    <span><HardDrive size={13} />{inputMbLabel(task.input_size_bytes)}</span>
                    <span><Cpu size={13} />{Number(task.required_cpu_cores || 0)} cores</span>
                    <span><MemoryStick size={13} />{Number(task.required_ram_mb || 0)} MB</span>
                    <span><Clock3 size={13} />{Number(task.execution_time || 0) > 0 ? `${Number(task.execution_time).toFixed(2)}s` : `${Number(task.estimated_execution_time || 0).toFixed(2)}s est.`}</span>
                  </div>
                  <div className={styles.decisionPair}>
                    <div><small>Placement choice</small><strong>{ALGORITHM_NAMES[task.algorithm] || 'Automatic'}</strong><span>{getPlacementReason(task)}</span></div>
                    <div><small>Queue strategy</small><strong>{QUEUE_RULES[task.local_policy] || QUEUE_RULES.FCFS}</strong><span>{getQueueReason(task)}</span></div>
                  </div>
                </article>
              )
            })}
            {tasks.length > recentTasks.length && <p className={styles.moreTasks}>Showing the latest {recentTasks.length} of {tasks.length} workloads.</p>}
          </div>
        ) : (
          <div className={styles.emptyQueue}><Clock3 size={14} /><p>No workloads assigned yet</p></div>
        )}
      </section>

      {timeline.rows.length > 0 && <section className={styles.timelinePanel} aria-label={`${nodeId} actual execution timeline`}>
        <div className={styles.sectionHeading}>
          <div><span className={styles.sectionKicker}>ACTUAL RUN TIME</span><h3>Execution timeline</h3></div>
          <span>{timeline.rows.length} timed {timeline.rows.length === 1 ? 'workload' : 'workloads'}</span>
        </div>
        <div className={styles.timelineRows}>
          {timeline.rows.map(({ task, bars }) => (
            <div className={styles.timelineRow} key={task.task_id}>
              <strong title={task.task_id}>{task.task_id}</strong>
              <div className={styles.timelineTrack}>{bars.map(bar => <span className={styles.timelineBar} key={`${task.task_id}-${bar.index}`} style={{ left: `${bar.left}%`, width: `${bar.width}%`, '--bar-delay': `${bar.index * 80}ms` }} title={`${task.task_id} · ${bar.title}`} />)}</div>
            </div>
          ))}
        </div>
        <div className={styles.timelineAxis}><span>{formatClock(timeline.start)}</span><span>{formatClock(timeline.end)}</span></div>
        <p className={styles.timelineNote}><Activity size={13} /> Each segment marks an actual run interval; separate segments show resumed work.</p>
      </section>}

      <details className={styles.policyDetails}>
        <summary>Why work is routed this way</summary>
        <div className={styles.ruleGrid}>
          <p><strong>Worker placement</strong>Quick workloads and small inputs use First Fit. Min-Min handles medium workloads; PDFs and larger inputs use Max-Min. Capacity, capability, queue pressure and estimated completion time are checked too.</p>
          <p><strong>Queue order</strong>Inputs under 256 KiB use First Come, First Served. Larger checkpointable jobs use Round Robin with a 2 second quantum. Larger jobs without safe checkpoints use Shortest Job First.</p>
          <p><strong>Worker compatibility</strong>A worker keeps one queue strategy while work is active or waiting. Incompatible jobs go to another eligible worker.</p>
        </div>
      </details>
    </article>
  )
}

export default function WorkerSchedulingPanel({ nodes, tasks }) {
  const workers = getWorkerSeries(nodes)
  return (
    <section className={styles.section}>
      <header className={styles.sectionHeader}>
        <div><span className={styles.sectionEyebrow}>AUTOMATIC PLACEMENT · WORKER QUEUES</span><h2 className={styles.sectionTitle}>Scheduling studio</h2><p className={styles.sectionSub}>See how each worker receives, orders and runs incoming workloads.</p></div>
        <span className={styles.autoBadge}>INPUT-DRIVEN</span>
      </header>
      <div className={styles.grid}>
        {workers.map(({ id }) => <WorkerSchedulingView key={id} nodeId={id} nodeData={nodes[id]} tasks={tasks.filter(task => task.assigned_node === id)} color={getWorkerColor(id).line} />)}
        {!workers.length && <div className={styles.noWorkers}><Server size={20} /><strong>No active workers</strong><span>Scheduling details will return when a worker reconnects.</span></div>}
      </div>
    </section>
  )
}
