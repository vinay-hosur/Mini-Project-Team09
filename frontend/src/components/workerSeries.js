const WORKER_COLORS = [
  { line: '#2563eb', fill: 'rgba(37,99,235,0.12)' },
  { line: '#dc2626', fill: 'rgba(220,38,38,0.12)' },
  { line: '#16a34a', fill: 'rgba(22,163,74,0.12)' },
  { line: '#d97706', fill: 'rgba(217,119,6,0.13)' },
  { line: '#9333ea', fill: 'rgba(147,51,234,0.12)' },
]

const WORKER_NAMES = { node1: 'Northstar', node2: 'Daybreak', node3: 'Juniper', node4: 'Solstice', node5: 'Bluebell' }

export function getWorkerNumber(nodeId) {
  const match = /^node(\d+)$/i.exec(nodeId)
  return match ? Number(match[1]) : null
}

export function getWorkerName(nodeId) {
  return WORKER_NAMES[nodeId] || nodeId
}

export function getWorkerColor(nodeId) {
  const number = getWorkerNumber(nodeId)
  return WORKER_COLORS[(number ? number - 1 : 0) % WORKER_COLORS.length]
}

export function getWorkerSeries(workers, { includeOffline = false } = {}) {
  return Object.keys(workers || {})
    .filter(nodeId => nodeId !== 'labels')
    .filter(nodeId => includeOffline || workers[nodeId]?.status === 'Online')
    .sort((left, right) => left.localeCompare(right, undefined, { numeric: true }))
    .map(nodeId => {
      const color = getWorkerColor(nodeId)
      return { id: nodeId, label: getWorkerName(nodeId).replace('Worker ', ''), color: color.line, fill: color.fill }
    })
}
