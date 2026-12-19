# CloudCluster Engine Walkthrough

Use this order to present the code. It follows the system's E4 → E2 → E3 → E1 control path and its two feedback paths. E2 chooses a worker; E1 chooses a task from that worker's ready queue.

## 1. E4 validates and records the request

**Start at:** [`controller/main.py`](../controller/main.py)

The single-task and batch routes validate workload type, input extension and size, and CPU/RAM requirements. They save each upload, derive the E2 algorithm and E1 queue policy from the workload, ask E2 for an allocation, and write the task, allocation, schedule, and initial task-log rows. The browser cannot choose First Fit, Min-Min, Max-Min, FCFS, SJF, or RR.

The React entry point is [`frontend/src/components/TaskDispatcher.jsx`](../frontend/src/components/TaskDispatcher.jsx). It checks selected files and batch limits before sending a multipart manifest and uploads. E4 validates the request again, applies the default request of 0.5 CPU cores and 256 MB RAM, and passes the accepted work to E2. The Scheduling view explains the automatic rules.

## 2. E2 selects an eligible worker

**Start at:** [`controller/scheduler_service.py`](../controller/scheduler_service.py)

`SchedulerService.schedule_batch` selects an allocation algorithm for each workload from its type and input size, then applies worker capabilities, CPU/RAM eligibility, active queue policies, queue estimates, and capacity reservations. It returns the algorithm, worker ID, estimated runtime, E1 policy, and queue position for every task.

The algorithm implementations live in [`schedulers/first_fit.py`](../schedulers/first_fit.py), [`schedulers/min_min.py`](../schedulers/min_min.py), [`schedulers/max_min.py`](../schedulers/max_min.py), and [`schedulers/execution_estimator.py`](../schedulers/execution_estimator.py):

- **First Fit** picks the first eligible online primary worker, using a backup only when primaries are unavailable.
- **Min-Min** repeatedly assigns the task with the shortest estimated completion time, updating that worker's ready time and reserved capacity.
- **Max-Min** finds each task's best completion time, then assigns the task with the largest of those minima first.
- E2 selects First Fit for QR/data-preprocessing workloads and other non-PDF inputs below 0.2 MB, Max-Min for PDFs or inputs over 2 MB, and Min-Min for the remaining workloads.
- The Min-Min/Max-Min estimator uses task type, input size, worker capacity, utilization, queue pressure, and current ready time to compare completion times. E2 also excludes a worker whose active queue uses a different E1 policy.

For example, if Min-Min assigns a 0.5-core, 256 MB task to a worker with 1 free core and 512 MB available, later allocations in the same batch see 0.5 free cores and 256 MB on that worker. The reservation prevents the plan from allocating the same capacity twice. Min-Min favors shorter estimated completion times and provides no starvation guarantee across batches.

## 3. E3 dispatches over TCP

**Start at:** [`controller/execution_service.py`](../controller/execution_service.py) and [`nodes/tcp_server.py`](../nodes/tcp_server.py)

E3 opens a TCP connection to the selected worker. It configures the worker policy, sends an `EXECUTE` message, and waits for a matching `ACK`. The connection timeout is one second and the configuration and ACK reads each use a five-second timeout. Before ACK, a transport failure allows up to three total attempts with delays of 0.2 and 0.4 seconds between them. Once acknowledged, the controller uses a 30-second idle-read timeout and routes status, resource samples, timing, and the output path to E4. A failure after ACK is reported without resubmitting the task.

Each batch groups tasks by worker and waits for each assigned queue position to be acknowledged before dispatching the next item to that same worker. Different workers continue in parallel.

## 4. E1 queues and runs each task

**Start at:** [`nodes/local_scheduler.py`](../nodes/local_scheduler.py), [`nodes/task_runner.py`](../nodes/task_runner.py), and [`nodes/worker_runtime.py`](../nodes/worker_runtime.py)

Each worker has one active execution slot and its own ready queue. E1's local policy is selected for each workload from input size and processor checkpoint support:

- Inputs smaller than 256 KiB use **FCFS**, which runs tasks in accepted queue order.
- Larger checkpointable inputs use **Round Robin** with a fixed 2 second quantum; a task requeues only after its processor yields at a safe checkpoint.
- Larger inputs without safe checkpoints use **SJF**, which chooses the shortest estimated burst first and is non-preemptive.

Checkpointed processors are CSV preprocessing (per record), supported CSV-to-JSON inputs (per record), PDF brief (per page), and file integrity (per chunk). QR generation, image optimization, and JSON-to-CSV inputs remain atomic. E1 captures actual run intervals for the Gantt view and samples CPU/RAM during execution.

The **Scheduling** view has a separate card for every worker, with per-worker queue statistics, policy, scheduling matrix, and Gantt chart. The matrix shows actual E1 start order, input size, resource needs, E2/E1 selections, and the input factors behind those selections. The Gantt chart uses E1's actual execution intervals, so RR appears as separate run slices. **Fleet** is reserved for worker health, CPU/RAM utilization, capacity, and CPU trends.

## 5. E4 persists results and reports

**Start at:** [`models/task.py`](../models/task.py), [`controller/task_manager.py`](../controller/task_manager.py), [`controller/telemetry.py`](../controller/telemetry.py), and the task/history/report routes in [`controller/main.py`](../controller/main.py).

The main lifecycle is `SUBMITTED → QUEUED → READY → RUNNING ↔ PAUSED → COMPLETED / FAILED`. E4 also records `DISPATCH_FAILED` when E3 cannot obtain an ACK. SQLite contains the documented `USERS`, `TASKS`, `VIRTUAL_NODES`, `ALLOCATIONS`, `TASK_EXECUTIONS`, `SCHEDULE_LOGS`, `TASK_LOGS`, and `RESOURCE_METRICS` tables, plus the authentication-session table used for logout revocation.

Task execution rows store actual start/end, active duration, output/error, CPU/RAM samples, and Gantt intervals. E1 sends resource feedback through E3; E2 consumes current health/capacity/queue information on its next allocation. E4 stores the same resource snapshots and serves owner-scoped history, reports, and artifacts.

[`TaskResultModal`](../frontend/src/components/TaskLedger.jsx) requests the authenticated output endpoint for the selected task. It previews supported images and text, enables download once the artifact is ready, and handles expired and unavailable results.

The cluster visualization in [`ClusterOrbit.jsx`](../frontend/src/components/ClusterOrbit.jsx) places each worker at a different height on a unit sphere. At height `y`, its horizontal radius is `sqrt(1 - y²)`. Consecutive workers advance by the golden angle around the vertical axis, spreading the points before the canvas rotates and projects them.

The integration tests in [`tests/test_workload_api_dispatch.py`](../tests/test_workload_api_dispatch.py) exercise workload submission and worker dispatch. [`tests/test_tcp_dispatch.py`](../tests/test_tcp_dispatch.py) covers transport behavior, and [`tests/test_user_account_isolation.py`](../tests/test_user_account_isolation.py) checks that accounts cannot retrieve each other's artifacts.

## 6. Demonstrate the live workflow

1. Open Workloads and add tasks with different input types and sizes. E4 applies its default resource request to each job.
2. Submit and follow the E4 → E2 → E3 → E1 stepper in [`frontend/src/components/WorkflowStudio.jsx`](../frontend/src/components/WorkflowStudio.jsx).
3. Open Scheduling to show the chosen E2 algorithm, E1 queue policy, input basis, queue statistics, matrix, and actual Gantt chart per worker. Explain how workload type, input size, capacity, estimated burst, and safe checkpoints determine the choices.
4. Open History and select **View result** to preview or download the completed artifact alongside task metrics.
5. Open Fleet to show resource health and utilization separately from job scheduling data.
6. For a batch, show that each worker receives a compatible ordered queue while different workers execute concurrently.

## Interface boundaries

| Handoff | What crosses the boundary | Owner |
|---|---|---|
| UI → E4 | Upload/manifest, authentication | REST API |
| E4 → E2 | Validated task, requirements, current worker telemetry | In-process scheduler service |
| E2 → E4 → E3 | Worker, allocation algorithm, estimate, queue position | Persisted allocation then TCP dispatch |
| E3 → E1 | TCP `CONFIGURE` and `EXECUTE`; worker ACK | Worker TCP protocol |
| E1 → E3 → E4 | State, timestamps, Gantt intervals, output, errors | TCP event/result stream |
| E1 → E3 → E2 | Health, CPU/RAM, available RAM, queue/activity | TCP health and resource frames |
| E4 → SQLite | Tasks, allocations, execution evidence, logs, metrics | SQLAlchemy models |
