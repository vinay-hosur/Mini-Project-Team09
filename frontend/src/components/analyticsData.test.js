import assert from 'node:assert/strict'
import test from 'node:test'
import { countTaskLifecycle, countWorkerLoad, countWorkloadCategories, getWeeklyActivity } from './analyticsData.js'

test('buckets legacy UTC timestamps and explicit offsets by local day', () => {
  const noon = new Date(2026, 11, 19, 12)
  const utcWithoutSuffix = noon.toISOString().slice(0, -1)
  const utcWithOffset = utcWithoutSuffix + '+00:00'
  const activity = getWeeklyActivity([
    { submission_time: utcWithoutSuffix },
    { submission_time: utcWithOffset },
    { submission_time: 'invalid' },
    { submission_time: '2026-11-01T12:00:00Z' },
  ], noon.toDateString())
  assert.equal(activity.labels.length, 7)
  assert.deepEqual(activity.counts, [0, 0, 0, 0, 0, 0, 2])
  assert.equal(activity.total, 2)
  assert.deepEqual(getWeeklyActivity([], undefined), { labels: [], counts: [], total: 0 })
})

test('keeps workload category order and ignores unknown types', () => {
  const counts = countWorkloadCategories([
    { task_type: 'qr_generator' },
    { task_type: 'pdf_brief' },
    { task_type: 'qr_generator' },
    { task_type: 'unknown' },
  ])
  assert.deepEqual(Object.entries(counts), [['Link QR maker', 2], ['PDF brief', 1]])
})

test('counts only assigned work in flight and groups dispatch failures with failures', () => {
  const tasks = [
    { assigned_node: 'node1', status: 'PAUSED' },
    { assigned_node: 'node1', status: 'QUEUED' },
    { assigned_node: 'node1', status: 'COMPLETED' },
    { assigned_node: 'node2', status: 'DISPATCH_FAILED' },
    { assigned_node: 'node2', status: 'FAILED' },
    { status: 'SUBMITTED' },
  ]
  assert.deepEqual([...countWorkerLoad(tasks)], [['node1', 2]])
  const counts = countTaskLifecycle(tasks)
  assert.equal(counts.FAILED, 2)
  assert.equal(counts.COMPLETED, 1)
  assert.equal(counts.SUBMITTED, 1)
})
