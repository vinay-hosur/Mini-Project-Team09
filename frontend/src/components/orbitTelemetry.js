export const TELEMETRY_TIMEOUT_MS = 5000

export async function readWorkerTelemetry(response) {
  if (!response.ok) throw new Error(`Node status returned ${response.status}`)
  const nodes = await response.json()
  const isRecord = value => value !== null && typeof value === 'object' && !Array.isArray(value)
  if (!isRecord(nodes) || !Object.values(nodes).every(isRecord)) {
    throw new Error('Node status returned invalid telemetry')
  }
  return nodes
}

export function getOrbitTelemetry(nodes, telemetryState, authMode) {
  const workers = Object.entries(nodes).map(([id, metrics]) => ({ id, ...metrics }))
  if (telemetryState === 'unavailable') {
    return { workers, label: workers.length ? 'Telemetry unavailable · last known' : 'Telemetry unavailable' }
  }
  if (telemetryState === 'connecting' && !workers.length) {
    // Keep the loading animation without inventing workers or resource readings.
    const placeholders = Array.from({ length: 5 }, (_, index) => ({
      id: `loading-${index}`, placeholder: true,
    }))
    return { workers: placeholders, label: 'Fleet connecting' }
  }
  if (!workers.length) return { workers, label: 'No workers reported' }

  const onlineCount = workers.filter(worker => worker.status === 'Online').length
  if (!authMode) return { workers, label: `${onlineCount} / ${workers.length} online` }
  const primary = workers.filter(worker => worker.role !== 'Backup')
  const label = primary.length && primary.every(worker => worker.status === 'Online')
    ? 'All systems nominal'
    : onlineCount > 0 ? 'Fleet checking in' : 'Fleet connecting'
  return { workers, label }
}
