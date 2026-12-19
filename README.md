
# Resource-Aware Cloud Task Management & Optimization Platform

A distributed, containerized mini cloud platform integrating **Operating Systems (OS)**, **Design & Analysis of Algorithms (DAA)**, **Database Management Systems (DBMS)**, and **Computer Networks (CN)** engines.

---

## 🏗️ Architecture Overview

| Component | Engine | Description |
|-----------|--------|-------------|
| **Worker Nodes** | **E1 · OS / Scheduling** | Five workers with a local ready queue, FCFS/SJF/RR policies, task execution, and CPU/RAM telemetry. Nodes 4 and 5 remain standby until a primary fails. |
| **Allocation** | **E2 · DAA** | First Fit, Min-Min, and Max-Min choose an eligible worker from health, capacity, queue, and task requirements. |
| **Communication** | **E3 · CN** | TCP health checks, policy setup, task dispatch, ACK, bounded pre-ACK retries, execution feedback, and result routing. |
| **Web and SQLite** | **E4 · DBMS / Web** | Validates requests, manages lifecycle and persistence, exposes history/reports/artifacts, and serves the React workspace. |
| **Interactive UI** | **Web Engine** | Responsive workspace with a draggable 3D cluster map, live telemetry, analytics, and artifact viewer. |
| **JWT Authentication** | **Security Engine** | Signed HS256 access tokens, server-side logout revocation, and PBKDF2 password hashes. |

---

## 📁 Repository Structure

```
Mini-Project/
├── controller/                      # Central FastAPI Orchestrator
│   ├── main.py                      # REST endpoints & Web dashboard serving
│   ├── database.py                  # DBMS connection & session engine
│   ├── resource_manager.py          # Queries live CPU/RAM from worker nodes
│   ├── task_manager.py              # Strict lifecycle state machine
│   ├── scheduler_service.py         # Interfaces controller with DAA algorithms
│   ├── execution_service.py         # E3 TCP dispatch, ACK, retry & feedback routing
│   ├── telemetry.py                 # E4 worker resource persistence
│   └── Dockerfile                   # Container definition for controller
│
├── models/                          # Object Relational Mapping (ORM)
│   ├── __init__.py
│   └── task.py                      # TaskModel schema & serialization
│
├── schedulers/                      # DAA Engine
│   ├── __init__.py
│   ├── first_fit.py                 # First Fit capable node selector
│   ├── min_min.py                   # Min-Min makespan optimizer
│   ├── max_min.py                   # Max-Min priority scheduler
│   └── execution_estimator.py       # Complexity & load-aware runtime estimator
│
├── nodes/                           # Cloud Worker Nodes
│   ├── local_scheduler.py           # Per-worker FCFS, SJF and checkpointed RR queue
│   ├── tcp_server.py                # E1 worker TCP protocol and event stream
│   ├── task_runner.py               # Processor/checkpoint interface
│   ├── node1/ (worker.py, Dockerfile) # Primary: 2 Cores, 4GB RAM
│   ├── node2/ (worker.py, Dockerfile) # Primary: 4 Cores, 8GB RAM
│   ├── node3/ (worker.py, Dockerfile) # Primary: 8 Cores, 16GB RAM
│   └── node4 + node5                  # Backup workers: 2 Cores, 4GB RAM each
│
├── tasks/                           # Workload Processors
│   ├── data_preprocessing/          # Standardized and deduplicated CSV output
│   ├── csv_json_converter/          # CSV ↔ JSON table conversion
│   ├── image_optimizer/              # Resized and compressed WebP output
│   ├── pdf_brief/                    # PDF text and metadata summary
│   ├── file_integrity/               # SHA-256 checksum and file metadata report
│   └── qr_generator/                 # Link-to-QR PNG generation
│
├── storage/                         # File Persistence
│   ├── uploads/                     # User uploaded files
│   ├── processing/                  # Staging area
│   └── results/                     # Generated image, text, and JSON artifacts
│
├── frontend/                        # Modern React + Vite Dashboard UI
│   ├── src/                         # React components & glassmorphism theme
│   ├── package.json                 # Node dependencies (React 19, Chart.js, Lucide)
│   └── vite.config.js               # Dev server & reverse proxy
│
├── docker-compose.yml               # Multi-container cluster orchestration
├── requirements.txt                 # Global Python dependencies
└── README.md                        # Documentation
```

### End-to-end execution order

The application follows the documented sequence: **E4 → E2 → E3 → E1**. E4 validates and records a workload; E2 checks worker eligibility and allocates it; E3 sends the task over TCP and waits for an ACK; E1 orders and runs it in that worker's local queue. Status, timing, output, and errors return **E1 → E3 → E4**. CPU/RAM, health, and queue feedback return **E1 → E3 → E2**. E4 owns SQLite persistence. See [the engine walkthrough](docs/ENGINE_WALKTHROUGH.md) for the mentor presentation order and module map.

### Everyday workloads

The Workloads page presents six jobs, grouped by expected complexity. Automatic allocation selects First Fit for small/quick workloads, Min-Min for medium workloads, and Max-Min for larger/document workloads. You can select any E2 algorithm directly. E1 independently supports FCFS, non-preemptive SJF, and Round Robin with safe checkpoints.

| Level | Workload | Input and output |
|---|---|---|
| Quick | Link QR maker | Enter an HTTP(S) link; preview and download a PNG QR code. |
| Quick | Data preprocessing | Upload CSV; normalize headers and cells, remove blank rows and duplicate records; download CSV. |
| Standard | CSV ↔ JSON | Convert CSV records to JSON or JSON records to CSV. |
| Standard | Image optimizer | Resize and compress PNG, JPEG, or WebP images to WebP. |
| Advanced | PDF brief | Summarize pages, words, metadata, frequent terms, and selectable text. |
| Advanced | File integrity check | Create a SHA-256 checksum and metadata report to verify downloads and backups. |

Each file is capped at 20 MB. A mixed batch can include up to 50 work items and 100 MB total. The controller accounts for worker queue and active-job telemetry, reserves CPU/RAM, and records per-worker queue positions. E1 holds accepted work in its ready queue while its single execution slot is occupied. A task whose resource requirements exceed every eligible worker is rejected. PDF processing is limited to 500 pages.

Round Robin is accepted only for CSV preprocessing, CSV-to-JSON conversion, PDF page extraction, and file-integrity chunk hashing, where the processor can yield at a safe checkpoint. QR generation, image optimization, and JSON-to-CSV are atomic operations and are rejected when RR is selected. A worker's policy can change only when its local queue is idle.

### User task privacy

- Task history is scoped to the authenticated account. The controller applies ownership checks when listing, viewing, or deleting tasks; tasks created before authentication or belonging to another account are not exposed.
- Login returns a signed HS256 JWT that expires after 30 days. Logout revokes its server-side session record, and protected routes verify the signature, expiration, issuer, and token record.
- New passwords use salted PBKDF2-SHA256. New workspaces require a name, email address, and passphrase of at least 12 characters. Sign-in uses the registered email address. Existing SHA-256 password hashes are upgraded when an account next signs in.
- Set `CLOUDCLUSTER_JWT_SECRET` to a private value of at least 32 bytes in deployment. Local runs create and reuse an ignored `.jwt-secret` file; Docker uses a controller-only named volume so worker containers cannot read the signing key.
- Input and output artifacts are served through authenticated, task-owner-checked API routes. They are not exposed through a public static storage URL.
- Existing task records without an owner are intentionally hidden from all accounts. They cannot be safely assigned because their original owners are unknown.

---

## 🚀 How to Run

### Method 1: Using Docker Compose

On Windows, install Docker Desktop and complete its first-time setup. Then double-click `Start-App.cmd` in the project folder. It starts Docker Desktop if needed, builds the web interface, starts the controller and five workers, and opens the app at `http://localhost:8000`. The containers keep running after the launcher closes. Run `docker compose down` from the project folder to stop them.

To start the stack manually, run:

```bash
docker compose up --build
```

- **Controller API Docs**: `http://localhost:8000/docs`
- **Node 1 Diagnostics**: `http://localhost:8001/health` (E3 polls TCP port 9001)
- **Node 2 Diagnostics**: `http://localhost:8002/health` (E3 polls TCP port 9002)
- **Node 3 Diagnostics**: `http://localhost:8003/health` (E3 polls TCP port 9003)
- **Backup Node 4 Diagnostics**: `http://localhost:8004/health` (TCP port 9004)
- **Backup Node 5 Diagnostics**: `http://localhost:8005/health` (TCP port 9005)

---

### Method 2: Running Locally Without Docker

Install Python 3.12 and Node.js 22 before starting the services below.

1. **Install Backend Dependencies**:
   ```bash
   pip install -r requirements.txt
   ```

2. **Start the workers first**. Open one PowerShell terminal per worker and run the matching command from the repository root:

   | Worker | PowerShell commands |
   |---|---|
   | Node 1 | `$env:WORKER_TCP_PORT="9001"`<br>`$env:WORKER_CPU_CORES="2"`<br>`$env:WORKER_RAM_MB="4096"`<br>`uvicorn nodes.node1.worker:app --host 0.0.0.0 --port 8001` |
   | Node 2 | `$env:WORKER_TCP_PORT="9002"`<br>`$env:WORKER_CPU_CORES="4"`<br>`$env:WORKER_RAM_MB="8192"`<br>`uvicorn nodes.node2.worker:app --host 0.0.0.0 --port 8002` |
   | Node 3 | `$env:WORKER_TCP_PORT="9003"`<br>`$env:WORKER_CPU_CORES="8"`<br>`$env:WORKER_RAM_MB="16384"`<br>`uvicorn nodes.node3.worker:app --host 0.0.0.0 --port 8003` |
   | Node 4 | `$env:WORKER_TCP_PORT="9004"`<br>`$env:WORKER_CPU_CORES="2"`<br>`$env:WORKER_RAM_MB="4096"`<br>`uvicorn nodes.node3.worker:app --host 0.0.0.0 --port 8004` |
   | Node 5 | `$env:WORKER_TCP_PORT="9005"`<br>`$env:WORKER_CPU_CORES="2"`<br>`$env:WORKER_RAM_MB="4096"`<br>`uvicorn nodes.node3.worker:app --host 0.0.0.0 --port 8005` |

   The controller's default TCP URLs target `localhost:9001` through `localhost:9005`. Running only Node 1 is enough for a single-worker demo; start all five to show primary/backup allocation and the full cluster visualization.

3. **Start the Controller**:
   ```bash
   uvicorn controller.main:app --host 0.0.0.0 --port 8000 --reload
   ```

4. **Start the React Frontend**:
   ```bash
   cd frontend
   npm install
   npm run dev
   ```

5. **Access the Web Dashboard**:
   👉 **`http://localhost:5173`** (React Vite UI with automatic API proxy to port 8000)
