const WORKLOAD_CATEGORIES = {
  data_preprocessing: 'Data preprocessing',
  qr_generator: 'Link QR maker',
  csv_json_converter: 'CSV ↔ JSON',
  image_optimizer: 'Image optimizer',
  pdf_brief: 'PDF brief',
  file_integrity: 'File integrity check',
}

function parseTaskDate(value) {
  if (!value) return null
  const normalized = /(?:Z|[+-]\d{2}:?\d{2})$/i.test(value) ? value : `${value}Z`
  const date = new Date(normalized)
  return Number.isNaN(date.getTime()) ? null : date
}

const IN_FLIGHT = new Set(['SUBMITTED', 'QUEUED', 'READY', 'RUNNING', 'PAUSED'])

export function getWeeklyActivity(tasks, activityDay) {
  if (!activityDay) return { labels: [], counts: [], total: 0 }
  const today = new Date(activityDay)
  if (Number.isNaN(today.getTime())) return { labels: [], counts: [], total: 0 }
  today.setHours(0, 0, 0, 0)
  const days = Array.from({ length: 7 }, (_, index) => {
    const date = new Date(today)
    date.setDate(today.getDate() - 6 + index)
    return date
  })
  const counts = days.map(() => 0)
  const indices = new Map(days.map((date, index) => [date.toDateString(), index]))
  for (const task of tasks) {
    const submitted = parseTaskDate(task.submission_time)
    if (!submitted) continue
    const index = indices.get(submitted.toDateString())
    if (index !== undefined) counts[index] += 1
  }
  const formatter = new Intl.DateTimeFormat(undefined, { weekday: 'short' })
  return {
    labels: days.map(date => formatter.format(date)),
    counts,
    total: counts.reduce((sum, count) => sum + count, 0),
  }
}

export function countWorkloadCategories(tasks) {
  const counts = {}
  for (const task of tasks) {
    if (!Object.hasOwn(WORKLOAD_CATEGORIES, task.task_type)) continue
    const category = WORKLOAD_CATEGORIES[task.task_type]
    counts[category] = (counts[category] || 0) + 1
  }
  return counts
}

export function countWorkerLoad(tasks) {
  const counts = new Map()
  for (const task of tasks) {
    if (task.assigned_node && IN_FLIGHT.has(task.status)) {
      counts.set(task.assigned_node, (counts.get(task.assigned_node) ?? 0) + 1)
    }
  }
  return counts
}

export function countTaskLifecycle(tasks) {
  const counts = { COMPLETED: 0, RUNNING: 0, READY: 0, PAUSED: 0, QUEUED: 0, SUBMITTED: 0, FAILED: 0 }
  for (const task of tasks) {
    const status = task.status === 'DISPATCH_FAILED' ? 'FAILED' : task.status
    if (Object.hasOwn(counts, status)) counts[status] += 1
  }
  return counts
}
