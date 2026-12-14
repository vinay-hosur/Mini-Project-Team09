import { getWorkerSeries } from './workerSeries'
import WorkerLegend from './WorkerLegend'
import styles from './WorkerComparisonChart.module.css'

const AXES = ['CPU use', 'Memory use', 'vCPU capacity', 'RAM capacity', 'Availability']

export default function WorkerComparisonChart({ nodes }) {
  const workers = getWorkerSeries(nodes)
  if (!workers.length) return <div className={styles.empty}>Worker metrics will appear when the fleet connects.</div>

  const maxCpuCores = Math.max(...workers.map(({ id }) => Number(nodes[id]?.cpu_cores || 0)), 1)
  const maxRamGb = Math.max(...workers.map(({ id }) => Number(nodes[id]?.total_ram_gb || 0)), 1)
  const center = { x: 310, y: 109 }
  const radius = 74
  const point = (axisIndex, scale) => {
    const angle = -Math.PI / 2 + axisIndex * Math.PI * 2 / AXES.length
    return `${center.x + Math.cos(angle) * radius * scale},${center.y + Math.sin(angle) * radius * scale}`
  }
  const values = workers.map(({ id }) => {
    const node = nodes[id]
    return [
      Number(node?.cpu_usage || 0),
      Number(node?.ram_usage || 0),
      Number(node?.cpu_cores || 0) / maxCpuCores * 100,
      Number(node?.total_ram_gb || 0) / maxRamGb * 100,
      100,
    ]
  })

  return (
    <div className={styles.visual}>
      <svg className={styles.chart} viewBox="0 0 600 220" preserveAspectRatio="none" role="img" aria-label="Worker comparison across CPU use, memory use, vCPU capacity, RAM capacity, and availability">
        {[0.25, 0.5, 0.75, 1].map(scale => (
          <polygon key={scale} points={AXES.map((_, index) => point(index, scale)).join(' ')} className={styles.radarGrid} />
        ))}
        {AXES.map((axis, index) => {
          const position = point(index, 1).split(',')
          return (
            <g key={axis}>
              <line x1={center.x} y1={center.y} x2={position[0]} y2={position[1]} className={styles.radarAxis} />
              <text x={position[0]} y={Number(position[1]) + (index === 0 ? -3 : index === 2 || index === 3 ? 9 : 3)} textAnchor={Number(position[0]) < center.x - 12 ? 'end' : Number(position[0]) > center.x + 12 ? 'start' : 'middle'} className={styles.radarLabel}>{axis}</text>
            </g>
          )
        })}
        {values.map((workerValues, index) => (
          <polygon
            key={workers[index].id}
            points={workerValues.map((value, axisIndex) => point(axisIndex, Math.max(0.025, Math.min(100, value) / 100))).join(' ')}
            fill={workers[index].fill}
            stroke={workers[index].color}
            strokeWidth="2"
            strokeLinejoin="round"
          />
        ))}
      </svg>
      <WorkerLegend workers={workers} />
    </div>
  )
}
