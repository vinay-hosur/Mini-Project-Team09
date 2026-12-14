import { Activity, BadgeCheck, CircleAlert, Clock3, FileInput, Fingerprint, GitBranch, Lightbulb, Palette, Server, Sparkles, Zap } from 'lucide-react'
import styles from './WorkflowStudio.module.css'
import { getWorkerName } from './workerSeries'

const STEPS = [
  { id: 'validate', label: 'Validate request', icon: FileInput },
  { id: 'allocate', label: 'Choose worker', icon: GitBranch },
  { id: 'dispatch', label: 'Send task', icon: Activity },
  { id: 'worker', label: 'Worker queue', icon: Server },
  { id: 'report', label: 'Save result', icon: BadgeCheck },
]

const QUEUE_LABELS = { FCFS: 'First come, first served', SJF: 'Shortest job first', RR: 'Round Robin' }

function getStepState(stage, stepIndex) {
  if (stage === 'COMPLETED') return 'done'
  if (stage === 'DISPATCH_FAILED') return stepIndex === 2 ? 'error' : stepIndex < 2 ? 'done' : 'idle'
  if (stage === 'FAILED') return stepIndex === 3 ? 'error' : stepIndex < 3 ? 'done' : 'idle'
  const activeStep = { SUBMITTED: 0, QUEUED: 2, READY: 3, RUNNING: 3, PAUSED: 3 }[stage] ?? 0
  if (stepIndex < activeStep) return 'done'
  if (stepIndex === activeStep) return 'active'
  return 'idle'
}

function WorkflowStep({ step, index, stage, assignedNode, localPolicy, queuePosition }) {
  const state = getStepState(stage, index)
  return (
    <div className={`${styles.step} ${styles[state]}`}>
      <div className={styles.stepCircle}>
        {state === 'done' ? '✓' : state === 'error' ? '✗' : state === 'active' ? <span className={styles.activeDot} /> : index + 1}
      </div>
      <div className={styles.stepText}>
        <span className={styles.stepLabel}>{step.label}</span>
        <span className={styles.stepStatus}>
          {state === 'done' && index === 1 && assignedNode ? `→ ${getWorkerName(assignedNode)}` :
           state === 'active' && index === 3 && stage === 'PAUSED' ? 'Yielded at a safe checkpoint' :
           state === 'active' && index === 3 && stage === 'READY' ? `Queue #${queuePosition || '—'}` :
           state === 'active' && index === 3 ? `${QUEUE_LABELS[localPolicy] || 'Worker queue'} running` :
           state === 'active' && index === 2 ? 'Waiting for worker confirmation' :
           state === 'done' ? 'Completed' :
           state === 'active' ? 'In progress…' :
           state === 'error' ? 'Failed' : 'Waiting'}
        </span>
      </div>
    </div>
  )
}

export default function WorkflowStudio({ activeTask, onOpenHistory }) {
  const task = activeTask
  const stage = task?.status || ''
  const workflowStage = ['COMPLETED', 'DISPATCH_FAILED', 'FAILED'].includes(stage)
    ? stage
    : ['RUNNING', 'PAUSED', 'READY', 'QUEUED', 'SUBMITTED'].includes(stage) ? stage : 'SUBMITTED'

  return (
    <section className={styles.card} id="workflow-studio" aria-labelledby="execution-flow-title">
      <div className={styles.header}>
        <div className={styles.titleGroup}>
          <span><Palette size={18} /></span>
          <div>
            <h2 className={styles.title} id="execution-flow-title">Live execution flow</h2>
            <p className={styles.sub}>Follow a task from validation through worker selection, execution, and results.</p>
          </div>
        </div>
        {task && <span className={`${styles.statusBadge} ${styles['badge_' + stage]}`}>{stage}</span>}
      </div>

      {task && (
        <div className={styles.metaChips}>
          <span className={styles.metaChip}><Fingerprint size={13} />{task.task_id}</span>
          <span className={styles.metaChip}><Server size={13} />{task.assigned_node ? getWorkerName(task.assigned_node) : 'Awaiting allocation'}</span>
          <span className={styles.metaChip}><Zap size={13} />{task.algorithm || 'Auto'}</span>
          <span className={styles.metaChip}><Activity size={13} />{task.local_policy || 'Auto'}{task.local_policy === 'RR' ? ` · q=${task.time_quantum}s` : ''}</span>
          {task.execution_time > 0 && <span className={styles.metaChip}><Clock3 size={13} />{task.execution_time.toFixed(3)}s</span>}
        </div>
      )}

      <div className={styles.studioContent}>
        {!task && (
          <div className={styles.placeholder}>
            <div className={styles.placeholderOrb} />
            <div className={styles.placeholderIcon}><Sparkles size={22} /></div>
            <h3>Execution flow is idle</h3>
            <p>Submit a workload to watch its progress. Completed artifacts are available from History.</p>
            <div className={styles.placeholderSteps}>
              {STEPS.map(step => (
                <div key={step.id} className={styles.placeholderStep}>
                  <step.icon size={13} />
                  <span>{step.label}</span>
                </div>
              ))}
            </div>
          </div>
        )}

        {task && ['SUBMITTED', 'QUEUED', 'READY', 'PAUSED', 'RUNNING'].includes(stage) && (
          <div className={styles.loaderBox}>
            <div className={styles.loaderRing}>
              <div className={styles.spinnerOuter} />
              <div className={styles.spinnerInner} />
              <span className={styles.loaderIcon}>{stage === 'READY' || stage === 'QUEUED' ? <Clock3 size={22} /> : <Activity size={22} />}</span>
            </div>
            <h3>{
              stage === 'SUBMITTED' ? 'Preparing workload' :
              stage === 'QUEUED' ? `Connecting to ${task.assigned_node ? getWorkerName(task.assigned_node) : 'a worker'}` :
              stage === 'READY' ? `Worker queue position ${task.queue_position || '—'}` :
              stage === 'PAUSED' ? 'Round Robin yielded at a safe checkpoint' :
              `Executing on ${task.assigned_node ? getWorkerName(task.assigned_node) : 'a cluster worker'}`
            }</h3>
            <p>{
              stage === 'SUBMITTED' ? <>Task <strong>{task.task_id}</strong> is being validated and routed by the scheduler.</> :
              stage === 'QUEUED' ? <>The worker queue becomes active after the worker confirms receipt.</> :
              stage === 'READY' ? <>The task is ready on <strong>{task.assigned_node ? getWorkerName(task.assigned_node) : 'the selected worker'}</strong> and will use <strong>{QUEUE_LABELS[task.local_policy] || 'the automatic queue strategy'}</strong>.</> :
              stage === 'PAUSED' ? <>Task <strong>{task.task_id}</strong> will resume after the next ready job receives its time slice.</> :
              <>Task <strong>{task.task_id}</strong> is running with the <strong>{task.algorithm}</strong> strategy.</>
            }</p>
            {stage === 'RUNNING' && <div className={styles.loaderDots}><span /><span /><span /></div>}
          </div>
        )}

        {task && stage === 'COMPLETED' && (
          <div className={styles.resultNotice}>
            <BadgeCheck size={24} />
            <div><h3>Workload complete</h3><p>Its output is saved in History with the task record and execution metrics.</p></div>
            <button className={styles.historyBtn} type="button" onClick={onOpenHistory}>Open History</button>
          </div>
        )}

        {task && ['FAILED', 'DISPATCH_FAILED'].includes(stage) && (
          <div className={styles.failedBox}>
            <div className={styles.failedIcon}><CircleAlert size={38} /></div>
            <h3>{stage === 'DISPATCH_FAILED' ? 'Worker dispatch failed' : 'Execution failed'}</h3>
            <div className={styles.errorDetail}>
              <label>Diagnostic message</label>
              <pre>{task.error_message || 'An unexpected error occurred during execution.'}</pre>
            </div>
            <div className={styles.remediation}>
              <strong><Lightbulb size={14} /> Recommended action</strong>
              <p>Verify the input file format matches the workload requirements, then resubmit.</p>
            </div>
          </div>
        )}

        <div className={styles.stepper}>
          {STEPS.map((step, index) => (
            <div key={step.id} className={styles.stepWrap}>
              <WorkflowStep step={step} index={index} stage={workflowStage} assignedNode={task?.assigned_node} localPolicy={task?.local_policy} queuePosition={task?.queue_position} />
              {index < STEPS.length - 1 && <div className={`${styles.connector} ${getStepState(workflowStage, index) === 'done' ? styles.connectorDone : ''}`} />}
            </div>
          ))}
        </div>
      </div>
    </section>
  )
}
