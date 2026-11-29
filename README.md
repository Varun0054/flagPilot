# ✈️ FlagPilot

> **Autonomous, Guardrailed Progressive Feature Flag Rollouts Built on [Flagsmith](https://www.flagsmith.com)**  
> *A closed-loop rollout controller that advances feature flags only while the exposed cohort remains healthy — with instant, automated, verifiable rollback when health fails.*

---

[![Flagsmith Powered](https://img.shields.io/badge/Powered%20By-Flagsmith-0A85EA?logo=flagsmith&logoColor=white&style=flat-square)](https://www.flagsmith.com)
[![FastAPI](https://img.shields.io/badge/FastAPI-0.100+-009688?logo=fastapi&logoColor=white&style=flat-square)](https://fastapi.tiangolo.com)
[![Next.js](https://img.shields.io/badge/Next.js-14+-black?logo=next.js&logoColor=white&style=flat-square)](https://nextjs.org)
[![SQLite](https://img.shields.io/badge/SQLite-WAL%20Mode-003B57?logo=sqlite&logoColor=white&style=flat-square)](https://www.sqlite.org)
[![Python 3.10+](https://img.shields.io/badge/Python-3.10+-3776AB?logo=python&logoColor=white&style=flat-square)](https://www.python.org)
[![TypeScript](https://img.shields.io/badge/TypeScript-5.0+-3178C6?logo=typescript&logoColor=white&style=flat-square)](https://www.typescriptlang.org)
[![License: MIT](https://img.shields.io/badge/License-MIT-yellow.svg?style=flat-square)](LICENSE)

---

## 📑 Table of Contents
1. [Executive Summary](#-executive-summary)
2. [Why Built on Top of Flagsmith?](#-why-built-on-top-of-flagsmith)
3. [Core Capabilities](#-core-capabilities)
4. [Architecture & Topology](#-architecture--topology)
5. [Rollout State Machine & Safeguards](#-rollout-state-machine--safeguards)
6. [Interactive Simulation Lab](#-interactive-simulation-lab)
7. [Quick Start Guide](#-quick-start-guide)
8. [Configuration & Environment (.env)](#-configuration--environment-env)
9. [API Contract & Endpoints](#-api-contract--endpoints)
10. [Verification & Testing](#-verification--testing)
11. [Audit Trail & Compliance](#-audit-trail--compliance)
12. [License](#-license)

---

## 🎯 Executive Summary

In traditional feature flag workflows, an engineer toggles a flag from 0% to 100% (or steps through percentage milestones manually) and stares at external observability dashboards, hoping nothing breaks. If an unhandled exception or latency spike occurs, human intervention is required to identify the issue, log into the feature flag dashboard, and flip the flag back.

**FlagPilot replaces hope with automated engineering guarantees.** 

Operating as an intelligent autonomous controller on top of **Flagsmith**, FlagPilot drives phased canary releases (`10% → 25% → 50% → 100%`). It evaluates live traffic telemetry against strict health gates (error rates, p95 latency) during isolated evaluation windows. If metrics breach thresholds, FlagPilot triggers an immediate, verifiable **Auto-Panic** or **Kill** rollback in Flagsmith within seconds, recording every step in an immutable audit ledger.

---

## 🏛️ Why Built on Top of Flagsmith?

[Flagsmith](https://www.flagsmith.com) is a premier open-source feature flag and remote configuration engine trusted by high-velocity engineering organizations. FlagPilot deliberately leverages Flagsmith as its foundational flag evaluation engine rather than reinventing feature flagging from scratch.

### The Division of Responsibility

| Capability | Flagsmith (`flagsmith.com`) | FlagPilot Controller |
| :--- | :--- | :--- |
| **Flag State & Storage** | System of record for flags, environments, segment rules, and API keys. | Local fast cache, state synchronization, and active rollout tracking. |
| **Targeting & Evaluation** | Evaluates traits, segments, and identity overrides at high scale. | Computes deterministic SHA-256 identity buckets (`trait bucket < threshold`). |
| **Rollout Automation** | Static percentage thresholds or scheduled changes. | **Dynamic closed-loop feedback controller**: autonomously promotes or demotes exposure based on real-time health telemetry. |
| **Degradation Response** | Manual engineer toggling or static alerts. | **Autonomous Auto-Panic & Kill**: restores last known good state in under 10 seconds. |
| **Audit & Forensic Trail** | General audit log of configuration changes. | **Immutable SQLite trigger-enforced audit log** binding every transition to exact metric snapshots and actor signatures. |
| **Crash Recovery** | Resilient distributed cloud/container backend. | **Reconciliation engine**: upon restart, verifies Flagsmith state via GET and re-restores if a crash occurred mid-rollback. |

### Key Architectural Justifications

1. **Separation of Policy and Control**: Flagsmith handles the high-throughput, low-latency evaluation of feature flags for distributed applications. FlagPilot handles the control plane: determining *when* and *by how much* that policy should safely change.
2. **No Proprietary Vendor Lock-in**: Because Flagsmith is open-source (self-hostable or SaaS), teams maintain complete sovereign control over their flag definitions and targeting rules.
3. **Reproducible Bucket Trait Strategy**: Flagsmith's segment rule system (`trait bucket < threshold`) allows FlagPilot to control exposure via a single, deterministic SHA-256 hashing algorithm. This eliminates discrepancies between previewed cohorts and actual runtime evaluations.
4. **Verifiable API Mutations**: Every mutation to Flagsmith (updating segment thresholds, resetting default values, clearing overrides) is paired with an immediate read-back GET verification check. FlagPilot never assumes a remote state change succeeded without proof.

---

## ✨ Core Capabilities

### 1. Progressive Stage Advancements
- Configurable milestone progressions (e.g., `10% → 25% → 50% → 100%`).
- Configurable **dwell time** per stage (ensures statistical confidence before advancing).
- Required minimum request count per stage to prevent premature promotion on idle services.

### 2. Multi-Signal Health OR-Gate
- **Error Rate Threshold**: Triggers failure if cohort error rate exceeds limit (e.g. `> 5.0%`).
- **Latency p95 Threshold**: Triggers failure if 95th percentile latency exceeds threshold (e.g. `> 800ms`).
- **Isolated Stage Windows**: Metrics are calculated strictly within the current stage window (`timestamp >= stage_started_at`), preventing past healthy stages from diluting current failures.
- **Consecutive Failure Hysteresis**: Configurable consecutive failure count (default: 2) to filter transient blips while ensuring rapid reaction.

### 3. Comprehensive Rollback Strategies
- **Auto-Panic**: Autonomous downgrade to the previous safe stage (e.g. 25% → 10%) upon repeated health gate failures.
- **Operator Panic**: Immediate manual one-click rollback to the last verified healthy stage.
- **Kill Switch**: Immediate emergency shutdown (sets segment threshold to `0%`, default value to `OFF`, and purges all identity overrides).

### 4. Crash-Safe Restart Reconciliation
- If the FlagPilot controller is restarted mid-rollout, it scans for unfinished or interrupted rollouts during startup.
- It queries the Flagsmith API to verify remote status and idempotently re-executes rollback procedures if an interrupted rollback is detected (`ROLLBACK_IN_PROGRESS`).

---

## 📐 Architecture & Topology

```
+-------------------------------------------------------------+
|                 Next.js Operator Dashboard                  |
|                 (http://127.0.0.1:3000)                     |
|  - 2-Second Live Polling          - Real-Time Cohort Charts |
|  - One-Click Stage Controls       - Traffic & Anomaly Lab   |
+------------------------------+------------------------------+
                               |
                               | HTTP / JSON (Localhost Only)
                               v
+-------------------------------------------------------------+
|                  FlagPilot FastAPI Controller               |
|                 (http://127.0.0.1:8000)                     |
|  - Lifespan Engine (10s Loop)     - Isolated Metrics Window |
|  - Deterministic Bucketing Engine - 5-Step Rollback Handler |
|  - Webhook SHA-256 Dedup Engine   - Traffic Simulator       |
+---------------+-----------------------------+---------------+
                |                             |
                | SQLite Driver               | HTTPS Management API
                v                             v
+-------------------------------+   +------------------------------------+
|     flagpilot.db (SQLite)     |   |      Flagsmith SaaS / Engine       |
|  - flags     - rollouts       |   |      (https://api.flagsmith.com)   |
|  - requests  - audit          |   |  - Environment State & Segments    |
|  (Enforced Immutable Triggers)|   |  - Identity Overrides              |
+-------------------------------+   +------------------------------------+
```

### Boundary Rule:
*The dashboard communicates solely with the FlagPilot controller. Only the FlagPilot controller communicates with Flagsmith. Direct mutation of Flagsmith from external clients is forbidden to ensure absolute auditability.*

---

## 🔄 Rollout State Machine & Safeguards

```
              [Create Rollout]
                     │
                     ▼
                 ┌───────┐
                 │PENDING│ ◄── Validates Flagsmith API & Baseline Snapshot
                 └───┬───┘
                     │ (Verification PASS)
                     ▼
                 ┌───────┐
    ┌──────────► │RUNNING│ ◄──────────┐
    │            └───┬───┘            │
(Healthy & Dwell)    │                │ (Resume)
    │                ├──────────────┐ │
    │                ▼              ▼ │
┌───┴────┐     ┌───────────┐   ┌──────┴─┐
│ADVANCED│     │NEEDS_TRAFF│   │ PAUSED │
└────────┘     └───────────┘   └────────┘
                     │
         (Health Failures >= Limit)
                     │
                     ▼
          ┌──────────────────────┐
          │ ROLLBACK_IN_PROGRESS │
          └──────────┬───────────┘
                     │
       ┌─────────────┴─────────────┐
       ▼                           ▼
┌─────────────┐             ┌────────────┐
│ ROLLED_BACK │ (Panic)     │   KILLED   │ (Kill Switch)
└─────────────┘             └────────────┘
```

---

## 🧪 Interactive Simulation Lab

The FlagPilot dashboard includes a built-in **Traffic & Anomaly Simulation Lab** allowing developers and reviewers to simulate real-world conditions with zero external dependencies:

1. **Traffic Generator Toggle**: Emits steady streams of synthetic requests cycling through canonical identity seeds (`user_1`, `user_2`, etc.) with realistic latency distributions.
2. **Error Simulator (+500 Spikes)**: Injects simulated HTTP 500 server errors into the cohort requests to breach the 5% error threshold.
3. **Latency Simulator (+Latency Spikes)**: Injects 1,200ms+ latency penalties into cohort requests to breach the 800ms p95 threshold.
4. **Live Verification**: Watch the health indicator transition to `FAILING`, track consecutive failures increment, and observe FlagPilot trigger an automated rollback in real time.

---

## 🚀 Quick Start Guide

### Prerequisites
- **Python 3.10+** (with virtualenv)
- **Node.js 18+** & **npm**
- A **Flagsmith account** (Free SaaS account at [flagsmith.com](https://www.flagsmith.com) or self-hosted)

### 1. Clone & Configure
```bash
git clone https://github.com/Varun0054/flagPilot.git
cd flagPilot
```

Create your `.env` configuration file in the project root:
```env
FLAGS_MITH_API_KEY=your_flagsmith_environment_api_key
CONTROLLER_PORT=8000
DASHBOARD_PORT=3000
POLL_INTERVAL_SEC=10
DWELL_TIME_SEC=15
```

### 2. Launch Services (Windows One-Click)
Run the provided batch script:
```bat
start.bat
```
This automatically launches:
- **FastAPI Controller** at `http://127.0.0.1:8000`
- **Next.js Dashboard** at `http://127.0.0.1:3000`

### 3. Manual Launch (Linux / macOS / Bash)
**Terminal 1 — Controller Backend:**
```bash
python -m venv venv
source venv/bin/activate  # or venv\Scripts\activate on Windows
pip install -r requirements.txt
python -m uvicorn controller.main:app --host 127.0.0.1 --port 8000 --reload
```

**Terminal 2 — Dashboard Frontend:**
```bash
cd dashboard
npm install
npm run dev
```

Open your browser at `http://localhost:3000`.

---

## ⚙️ Configuration & Environment (.env)

| Variable | Type | Default | Description |
| :--- | :--- | :--- | :--- |
| `FLAGS_MITH_API_KEY` | `string` | **Required** | Flagsmith Environment Client Key. |
| `FLAGSMITH_API_URL` | `string` | `https://api.flagsmith.com/api/v1/` | Base URL for Flagsmith API. |
| `CONTROLLER_PORT` | `integer` | `8000` | Host port for FastAPI controller. |
| `DASHBOARD_PORT` | `integer` | `3000` | Host port for Next.js dashboard. |
| `POLL_INTERVAL_SEC`| `integer` | `10` | Evaluation engine polling tick frequency. |
| `DWELL_TIME_SEC` | `integer` | `15` | Minimum dwell time per rollout stage. |
| `ERROR_LIMIT` | `float` | `0.05` | Maximum allowable error rate (5%). |
| `P95_THRESHOLD_MS` | `integer` | `800` | Maximum allowable p95 response time. |

> 🔒 **Security Notice**: Never commit `.env` to version control. The repository includes `.env` in `.gitignore` by default.

---

## 🔌 API Contract & Endpoints

All core operations are exposed via FastAPI REST endpoints:

### System & Health
- `GET /health` — Controller health, Flagsmith connectivity, and active rollout count.
- `GET /flags` — List flags synchronized from Flagsmith.

### Rollout Control
- `POST /rollouts` — Initialize a new staged rollout for a flag.
- `POST /rollouts/{id}/pause` — Pause stage progression.
- `POST /rollouts/{id}/resume` — Resume stage progression.
- `POST /rollouts/{id}/panic` — Operator-initiated rollback to previous safe stage.
- `POST /rollouts/{id}/kill` — Emergency shutdown to 0% with default OFF.

### Telemetry & Simulation
- `POST /requests` — Ingest request telemetry (latency, status, identity).
- `POST /simulation/traffic` — Enable/disable synthetic traffic cycling.
- `POST /simulation/error` — Toggle error rate spike injection.
- `POST /simulation/latency` — Toggle latency penalty injection.

### Audit
- `GET /audit` — Query the immutable audit ledger with state transitions and snapshots.

---

## 🧪 Verification & Testing

FlagPilot is backed by an extensive automated test suite covering unit behavior, Flagsmith integration contracts, and end-to-end flows.

### 1. Flagsmith Integration Verification Suite
Verifies compatibility against Flagsmith's API before any deployment:
```bash
python tests/verify_flagsmith.py
```
Validates:
- `V1`: Flag creation & default retrieval.
- `V2`: Segment rule threshold mutability.
- `V3`: Identity override persistence & clearance.
- `V4`: Baseline restoration fidelity.
- `V5`: Deterministic bucket trait evaluation.

### 2. Frontend-Backend Contract Tests
Ensures Next.js dashboard expectations match FastAPI schemas:
```bash
pytest tests/test_frontend_api_contract.py -v
```

### 3. Controller Unit & State Machine Tests
```bash
pytest tests/test_controller.py -v
```

---

## 📜 Audit Trail & Compliance

Every critical action in FlagPilot generates an append-only audit record in `flagpilot.db`. 

To guarantee audit integrity, SQLite triggers block any `UPDATE` or `DELETE` statements on the `audit` table:
```sql
CREATE TRIGGER IF NOT EXISTS audit_prevent_update
BEFORE UPDATE ON audit
BEGIN
    SELECT RAISE(FAIL, 'Audit records are immutable and cannot be updated');
END;

CREATE TRIGGER IF NOT EXISTS audit_prevent_delete
BEFORE DELETE ON audit
BEGIN
    SELECT RAISE(FAIL, 'Audit records are immutable and cannot be deleted');
END;
```

Each audit entry documents:
- **Timestamp** (ISO-8601 UTC)
- **Actor** (`HUMAN`, `AUTO`, `SYSTEM`, `WEBHOOK`)
- **Action** (`STAGE_ADVANCE`, `AUTO_PANIC`, `MANUAL_PANIC`, `KILL_SWITCH`, `PAUSE`, `RESUME`)
- **Previous & New State**
- **Complete Metrics Snapshot** (cohort error rate, baseline error rate, p95 latency, sample counts)

---

## 📄 License

This project is licensed under the **MIT License** — see the [LICENSE](LICENSE) file for details.

---

<p align="center">
  <b>FlagPilot</b> — Built with precision on top of <a href="https://www.flagsmith.com">Flagsmith</a>.
</p>
