import { Activity, ArrowUpRight, Server } from 'lucide-react'
import styles from './OverviewCharts.module.css'
import CpuUtilizationChart from './CpuUtilizationChart'
import WorkerComparisonChart from './WorkerComparisonChart'

export default function OverviewCharts({ cpuHistory, nodes, theme, onOpenAnalytics }) {
  return (
    <section className={styles.section} aria-label="Live utilization">
      <div className={styles.sectionHeader}>
        <div>
          <span className={styles.eyebrow}><Activity size={15} /> LIVE UTILIZATION</span>
          <h2>See the work in motion</h2>
          <p>Live resource trends and current worker-by-worker comparison</p>
        </div>
        <button className={styles.analyticsLink} onClick={onOpenAnalytics}>Explore analytics <ArrowUpRight size={15} /></button>
      </div>
      <div className={styles.grid}>
        <article className={styles.chartCard}>
          <div className={styles.chartHeading}><Activity size={16} /><div><h3>CPU utilization</h3><p>Live worker usage · %</p></div><span>Last minute</span></div>
          <div className={styles.chartBody}>
            <CpuUtilizationChart cpuHistory={cpuHistory} nodes={nodes} theme={theme} />
          </div>
        </article>
        <article className={styles.chartCard}>
          <div className={styles.chartHeading}><Server size={16} /><div><h3>Worker comparison</h3><p>Usage, capacity and availability</p></div><span>Fleet</span></div>
          <div className={styles.chartBody}>
            <WorkerComparisonChart nodes={nodes} />
          </div>
        </article>
      </div>
    </section>
  )
}
