import assert from 'node:assert/strict'
import test from 'node:test'
import { getOrbitTelemetry, readWorkerTelemetry } from './orbitTelemetry.js'

test('only shows placeholders while waiting for the first response', () => {
  const loading = getOrbitTelemetry({}, 'connecting', true)
  assert.equal(loading.label, 'Fleet connecting')
  assert.ok(loading.workers.every(worker => worker.placeholder && !Object.hasOwn(worker, 'cpu_usage')))
  assert.deepEqual(getOrbitTelemetry({}, 'unavailable', true), {
    workers: [], label: 'Telemetry unavailable',
  })
  assert.deepEqual(getOrbitTelemetry({}, 'online', false), {
    workers: [], label: 'No workers reported',
  })
})

test('keeps real readings visible and labels them when telemetry fails', () => {
  const nodes = { node1: { status: 'Online', cpu_usage: 35 } }
  const stale = getOrbitTelemetry(nodes, 'unavailable', false)
  assert.equal(stale.label, 'Telemetry unavailable · last known')
  assert.deepEqual(stale.workers, [{ id: 'node1', status: 'Online', cpu_usage: 35 }])
  assert.equal(getOrbitTelemetry(nodes, 'online', false).label, '1 / 1 online')
  assert.equal(getOrbitTelemetry(nodes, 'online', true).label, 'All systems nominal')
})

test('rejects unsuccessful and malformed telemetry responses', async () => {
  const unavailable = new Response(null, { status: 503 })
  await assert.rejects(readWorkerTelemetry(unavailable), /503/)
  for (const data of [null, [], { node1: null }]) {
    await assert.rejects(readWorkerTelemetry(Response.json(data)), /invalid telemetry/)
  }
  assert.deepEqual(await readWorkerTelemetry(Response.json({})), {})
})
