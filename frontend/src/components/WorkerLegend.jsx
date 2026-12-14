import styles from './WorkerLegend.module.css'

export default function WorkerLegend({ workers }) {
  return (
    <div className={styles.legend} aria-label="Worker color key">
      {workers.map(worker => <span key={worker.id}><i style={{ background: worker.color }} />{worker.label}</span>)}
    </div>
  )
}
