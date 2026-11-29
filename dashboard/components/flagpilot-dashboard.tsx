'use client'

import React, { useEffect, useMemo, useState, useCallback } from 'react'
import {
  Activity, AlertTriangle, ArrowUpRight, Check,
  Clock3, ExternalLink, Flag, Gauge, GitBranch, History,
  Layers3, Pause, Play, Plus, Radio, RotateCcw,
  Search, Shield, ShieldAlert, ShieldCheck,
  X, RefreshCw, AlertCircle, Zap
} from 'lucide-react'

const CONTROLLER_URL = (process.env.NEXT_PUBLIC_CONTROLLER_URL || 'http://127.0.0.1:8000').replace(/\/$/, '')

type Status = 'Running' | 'Paused' | 'Rolled back' | 'Completed' | 'Pending' | 'Failed' | 'Killed' | 'Needs Traffic' | 'Rolling Back'

interface HealthData {
  status: string
  version: string
  db: string
}

interface FlagData {
  id: number
  name: string
  default_value: string
  environment_id: string
  created_at: string
}

interface RolloutStatus {
  id: number
  flag: string
  status: string
  stage: number
  current_stage_idx: number
  stages: number[]
  rollback_status: string
  rollback_target: string | null
  rollback_reason: string | null
  consecutive_failures: number
  min_requests_per_stage?: number
  failed_signals: string[]
  verdict: string
  cohort_requests: number
  cohort_error_rate: number
  cohort_p95_ms: number
  paused_total_sec: number
  stage_started_at: string
  updated_at: string
}

interface RolloutMetrics {
  stage: number
  window_start: string
  cohort_requests: number
  cohort_error_rate: number
  cohort_p95_ms: number
  baseline_requests: number
  baseline_error_rate: number
  baseline_p95_ms: number
  verdict: string
  failed_signals: string[]
  error_limit: number
  p95_threshold_ms: number
}

interface CohortData {
  flag: string
  threshold: number
  matching_identities: number
  total_identities: number
  sample_identities: string[]
}

interface AuditRow {
  id: number
  flag_id: number | null
  rollout_id: number | null
  actor: string
  source: string
  action: string
  prev_state: string | null
  new_state: string | null
  reason: string | null
  metrics_snapshot_json: string | null
  idempotency_key: string | null
  created_at: string
}

function normalizeStatus(rawStatus?: string): Status {
  if (!rawStatus) return 'Pending'
  switch (rawStatus.toUpperCase()) {
    case 'RUNNING': return 'Running'
    case 'PAUSED': return 'Paused'
    case 'PAUSED_NEEDS_TRAFFIC': return 'Needs Traffic'
    case 'ROLLBACK_IN_PROGRESS': return 'Rolling Back'
    case 'ROLLED_BACK': return 'Rolled back'
    case 'COMPLETED': return 'Completed'
    case 'FAILED': return 'Failed'
    case 'KILLED': return 'Killed'
    case 'PENDING': return 'Pending'
    default: return 'Pending'
  }
}

function statusClass(status: Status) {
  return status.toLowerCase().replace(/\s+/g, '-')
}

function formatTime(isoString?: string): string {
  if (!isoString) return '--:--:--'
  try {
    const d = new Date(isoString)
    return d.toISOString().substring(11, 19)
  } catch {
    return '--:--:--'
  }
}

export function FlagPilotDashboard() {
  const [controllerOnline, setControllerOnline] = useState<boolean | null>(null)
  const [controllerVersion, setControllerVersion] = useState<string>('2.2')
  const [flags, setFlags] = useState<FlagData[]>([])
  const [selected, setSelected] = useState<string>('new-checkout-auto')
  const [tab, setTab] = useState<'All rollouts' | 'Active' | 'Completed'>('All rollouts')
  const [query, setQuery] = useState('')
  const [notice, setNotice] = useState('')
  const [dialog, setDialog] = useState<null | 'start' | 'panic' | 'kill' | 'traffic'>(null)
  const [killReason, setKillReason] = useState('')
  const [isSubmitting, setIsSubmitting] = useState(false)
  const [isRefreshing, setIsRefreshing] = useState(false)

  // Live Rollout data for selected flag
  const [currentStatus, setCurrentStatus] = useState<RolloutStatus | null>(null)
  const [currentMetrics, setCurrentMetrics] = useState<RolloutMetrics | null>(null)
  const [cohortData, setCohortData] = useState<CohortData | null>(null)
  const [auditRows, setAuditRows] = useState<AuditRow[]>([])
  const [activeSimulator, setActiveSimulator] = useState<{ type: string; param: number } | null>(null)

  // All rollouts summary map (flag_name -> RolloutStatus)
  const [allStatusMap, setAllStatusMap] = useState<Record<string, RolloutStatus>>({})

  // Form states for New Rollout Modal
  const [newFlagName, setNewFlagName] = useState('new-checkout-auto')
  const [newStages, setNewStages] = useState('10, 25, 50, 100')
  const [newDwell, setNewDwell] = useState(15)
  const [newMinRequests, setNewMinRequests] = useState(30)

  // Traffic lab form states
  const [trafficCohortReqs, setTrafficCohortReqs] = useState(40)
  const [trafficBaselineReqs, setTrafficBaselineReqs] = useState(40)
  const [simErrorRate, setSimErrorRate] = useState(0.25)
  const [simLatencyP95, setSimLatencyP95] = useState(5200)

  // --------------------------------------------------------------------------
  // Live 2-second Polling (NFR-P1)
  // --------------------------------------------------------------------------
  const pollLiveData = useCallback(async () => {
    try {
      // 1. GET /health
      const healthRes = await fetch(`${CONTROLLER_URL}/health`, { cache: 'no-store' })
      if (!healthRes.ok) {
        setControllerOnline(false)
        return
      }
      const healthData: HealthData = await healthRes.json()
      setControllerOnline(true)
      if (healthData.version) setControllerVersion(healthData.version)

      // 2. GET /flags
      const flagsRes = await fetch(`${CONTROLLER_URL}/flags`, { cache: 'no-store' })
      if (flagsRes.ok) {
        const fData = await flagsRes.json()
        const fetchedFlags: FlagData[] = fData.flags || []
        setFlags(fetchedFlags)

        // Poll status for each flag
        const statusObj: Record<string, RolloutStatus> = {}
        for (const fl of fetchedFlags) {
          try {
            const stRes = await fetch(`${CONTROLLER_URL}/rollout/${fl.name}/status`, { cache: 'no-store' })
            if (stRes.ok) {
              statusObj[fl.name] = await stRes.json()
            }
          } catch {
            // flag might not have rollout yet
          }
        }
        setAllStatusMap(statusObj)
      }

      // 3. GET /rollout/{flag}/status for selected flag
      if (selected) {
        const stRes = await fetch(`${CONTROLLER_URL}/rollout/${selected}/status`, { cache: 'no-store' })
        if (stRes.ok) {
          const stData: RolloutStatus = await stRes.json()
          setCurrentStatus(stData)

          // 4. GET /cohort/{flag}?stage=N
          const cRes = await fetch(`${CONTROLLER_URL}/cohort/${selected}?stage=${stData.stage}`, { cache: 'no-store' })
          if (cRes.ok) {
            setCohortData(await cRes.json())
          }
        } else {
          setCurrentStatus(null)
          // Preview cohort at default stage 10
          const cRes = await fetch(`${CONTROLLER_URL}/cohort/${selected}?stage=10`, { cache: 'no-store' })
          if (cRes.ok) {
            setCohortData(await cRes.json())
          }
        }

        // 5. GET /rollout/{flag}/metrics for selected flag
        const mRes = await fetch(`${CONTROLLER_URL}/rollout/${selected}/metrics`, { cache: 'no-store' })
        if (mRes.ok) {
          setCurrentMetrics(await mRes.json())
        } else {
          setCurrentMetrics(null)
        }

        // 6. GET /audit/{flag}
        const aRes = await fetch(`${CONTROLLER_URL}/audit/${selected}?limit=50`, { cache: 'no-store' })
        if (aRes.ok) {
          const aData = await aRes.json()
          setAuditRows(aData.audit || [])
        }
      }
    } catch {
      // Graceful offline state — prevents Next.js dev overlay popups
      setControllerOnline(false)
    }
  }, [selected])

  useEffect(() => {
    pollLiveData()
    const interval = setInterval(pollLiveData, 2000) // 2-second polling (NFR-P1)
    return () => clearInterval(interval)
  }, [pollLiveData])

  async function handleManualRefresh() {
    setIsRefreshing(true)
    await pollLiveData()
    setTimeout(() => setIsRefreshing(false), 500)
  }

  // --------------------------------------------------------------------------
  // Core Working Actions
  // --------------------------------------------------------------------------
  async function handleStartRollout() {
    setIsSubmitting(true)
    try {
      const stagesArray = newStages
        .split(',')
        .map((s) => parseInt(s.trim(), 10))
        .filter((n) => !isNaN(n))

      // 1. Ensure flag exists in Flagsmith/Controller
      await fetch(`${CONTROLLER_URL}/flags`, {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ name: newFlagName, default_enabled: false }),
      })

      // 2. Start rollout
      const res = await fetch(`${CONTROLLER_URL}/rollout/start`, {
        method: 'POST',
        headers: {
          'Content-Type': 'application/json',
          'X-Actor-Source': 'DASHBOARD',
        },
        body: JSON.stringify({
          flag: newFlagName,
          stages: stagesArray.length ? stagesArray : [10, 25, 50, 100],
          dwell_sec: Number(newDwell),
          error_limit: 0.05,
          p95_threshold_ms: 800,
          min_requests_per_stage: Number(newMinRequests),
          required_consecutive_failures: 2,
        }),
      })

      const data = await res.json()
      if (!res.ok) {
        setNotice(`Start failed: ${data.detail || JSON.stringify(data)}`)
      } else {
        setNotice(`Rollout started for ${newFlagName} at ${stagesArray[0]}% exposure.`)
        setSelected(newFlagName)
        setDialog(null)
        await pollLiveData()
      }
    } catch (e: any) {
      setNotice(`Network error: ${e.message}`)
    } finally {
      setIsSubmitting(false)
    }
  }

  async function handleAction(action: 'pause' | 'resume' | 'panic' | 'kill') {
    setIsSubmitting(true)
    try {
      let endpoint = ''
      let body: any = { flag: selected }

      if (action === 'pause') endpoint = '/rollout/pause'
      else if (action === 'resume') endpoint = '/rollout/resume'
      else if (action === 'panic') endpoint = '/rollback/panic'
      else if (action === 'kill') {
        endpoint = '/rollback/kill'
        body.reason = killReason.trim()
      }

      const res = await fetch(`${CONTROLLER_URL}${endpoint}`, {
        method: 'POST',
        headers: {
          'Content-Type': 'application/json',
          'X-Actor-Source': 'DASHBOARD',
        },
        body: JSON.stringify(body),
      })

      const data = await res.json()
      if (!res.ok) {
        setNotice(`${action.toUpperCase()} failed: ${data.detail || JSON.stringify(data)}`)
      } else {
        setNotice(`${action.toUpperCase()} executed for ${selected}. Status: ${data.status || 'OK'}`)
        setDialog(null)
        setKillReason('')
        await pollLiveData()
      }
    } catch (e: any) {
      setNotice(`Error: ${e.message}`)
    } finally {
      setIsSubmitting(false)
    }
  }

  // 1-Click Traffic Generation
  async function handleQuickTraffic(cohort = 40, baseline = 40) {
    setIsSubmitting(true)
    try {
      const res = await fetch(
        `${CONTROLLER_URL}/generate-traffic?cohort_requests=${cohort}&baseline_requests=${baseline}&flag=${selected}`,
        { cache: 'no-store' }
      )
      const data = await res.json()
      if (!res.ok) {
        setNotice(`Traffic failed: ${data.detail || JSON.stringify(data)}`)
      } else {
        setNotice(`Generated ${data.cohort_requests_generated} cohort & ${data.baseline_requests_generated} baseline requests.`)
        await pollLiveData()
      }
    } catch (e: any) {
      setNotice(`Traffic error: ${e.message}`)
    } finally {
      setIsSubmitting(false)
    }
  }

  // 1-Click Error Simulator
  async function handleQuickErrorSim() {
    setIsSubmitting(true)
    try {
      const res = await fetch(`${CONTROLLER_URL}/simulate/errors`, {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({
          flag: selected,
          error_rate: 0.25,
          duration_sec: 45,
        }),
      })
      const data = await res.json()
      if (!res.ok) {
        setNotice(`Simulator failed: ${data.detail || JSON.stringify(data)}`)
      } else {
        setActiveSimulator({ type: 'error', param: 0.25 })
        setNotice(`Error simulator enabled (25% errors for 45s). Send traffic to trigger OR-Gate!`)
        await pollLiveData()
      }
    } catch (e: any) {
      setNotice(`Simulator error: ${e.message}`)
    } finally {
      setIsSubmitting(false)
    }
  }

  // 1-Click Latency Simulator
  async function handleQuickLatencySim() {
    setIsSubmitting(true)
    try {
      const res = await fetch(`${CONTROLLER_URL}/simulate/latency`, {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({
          flag: selected,
          p95_ms: 5200,
          duration_sec: 45,
        }),
      })
      const data = await res.json()
      if (!res.ok) {
        setNotice(`Simulator failed: ${data.detail || JSON.stringify(data)}`)
      } else {
        setActiveSimulator({ type: 'latency', param: 5200 })
        setNotice(`Latency simulator enabled (5200ms latency for 45s). Send traffic to trigger OR-Gate!`)
        await pollLiveData()
      }
    } catch (e: any) {
      setNotice(`Latency error: ${e.message}`)
    } finally {
      setIsSubmitting(false)
    }
  }

  // --------------------------------------------------------------------------
  // Derived Computed Values
  // --------------------------------------------------------------------------
  const activeNormalizedStatus = normalizeStatus(currentStatus?.status)
  
  const totalRequestsInWindow = (currentMetrics?.cohort_requests || 0) + (currentMetrics?.baseline_requests || 0)
  const realExposurePct = totalRequestsInWindow > 0
    ? ((currentMetrics?.cohort_requests || 0) / totalRequestsInWindow) * 100
    : 0

  const stageNumber = currentStatus ? currentStatus.current_stage_idx + 1 : 1
  const stagePct = currentStatus ? currentStatus.stage : 10
  const stagesList = currentStatus?.stages || [10, 25, 50, 100]

  // Canonical flags roster
  const canonicalRoster = useMemo(() => {
    const list = [
      {
        name: 'new-checkout-auto',
        label: 'Flag A: Auto-Panic Demo',
        purpose: 'OR-Gate consecutive error detection & automatic rollback (§13 Step 1–2)',
      },
      {
        name: 'new-checkout-manual',
        label: 'Flag B: Manual Demo',
        purpose: 'Manual operator Panic to last safe stage & Kill to OFF (§13 Step 3–4)',
      },
    ]

    // Include any other user-created flags
    flags.forEach((f) => {
      if (!list.find((x) => x.name === f.name)) {
        list.push({
          name: f.name,
          label: f.name,
          purpose: 'Custom progressive feature flag',
        })
      }
    })

    return list
  }, [flags])

  const visibleFlags = useMemo(() => {
    return canonicalRoster.filter((item) => {
      const st = allStatusMap[item.name]
      const norm = normalizeStatus(st?.status)
      if (tab === 'Active') return ['Running', 'Paused', 'Needs Traffic', 'Rolling Back'].includes(norm)
      if (tab === 'Completed') return norm === 'Completed'
      return true
    }).filter((item) => item.name.toLowerCase().includes(query.toLowerCase()))
  }, [canonicalRoster, allStatusMap, tab, query])

  return (
    <div className="app-shell">
      {/* ------------------------------------------------------------------ */}
      {/* Sidebar: Functional Flag Navigation                                */}
      {/* ------------------------------------------------------------------ */}
      <aside className="sidebar">
        <div className="brand">
          <span className="brand-mark"><Flag size={18} fill="currentColor" /></span>
          <span>flagpilot<span className="brand-dot">.</span></span>
        </div>

        <div className="workspace-switch" style={{ cursor: 'default' }}>
          <span className="workspace-icon">FP</span>
          <span className="workspace-copy">
            <b>FlagPilot v2.2</b>
            <small>{CONTROLLER_URL}</small>
          </span>
          <span className="nav-pulse" style={{ background: controllerOnline ? '#2bc68a' : '#d64537' }} />
        </div>

        <div className="nav-section-label">CANONICAL DEMO FLAGS (§13)</div>
        <nav className="main-nav" aria-label="Demo flags navigation">
          {canonicalRoster.slice(0, 2).map((item) => {
            const st = allStatusMap[item.name]
            const norm = normalizeStatus(st?.status)
            const isSelected = selected === item.name
            return (
              <button
                key={item.name}
                onClick={() => setSelected(item.name)}
                className={`nav-item text-left w-full border-0 ${isSelected ? 'active' : ''}`}
                style={{ cursor: 'pointer', display: 'flex', alignItems: 'center', textAlign: 'left' }}
              >
                <Flag size={16} color={isSelected ? '#a99cff' : '#8893a7'} />
                <span style={{ flex: 1, overflow: 'hidden', textOverflow: 'ellipsis', whiteSpace: 'nowrap' }}>
                  {item.name}
                </span>
                <span className={`status-pill ${statusClass(norm)}`} style={{ fontSize: 8, padding: '2px 5px' }}>
                  {st ? `${st.stage}%` : 'OFF'}
                </span>
              </button>
            )
          })}
        </nav>

        <div className="nav-section-label nav-label-spaced">OPERATIONS & TOOLS</div>
        <nav className="main-nav" aria-label="Operations">
          <button
            className="nav-item text-left w-full border-0 bg-transparent"
            onClick={() => { setNewFlagName(selected); setDialog('start') }}
            style={{ cursor: 'pointer', textAlign: 'left' }}
          >
            <Plus size={16} /> New rollout
          </button>
          <button
            className="nav-item text-left w-full border-0 bg-transparent"
            onClick={() => setDialog('traffic')}
            style={{ cursor: 'pointer', textAlign: 'left' }}
          >
            <Radio size={16} /> Traffic lab & simulators <span className="new-pill">LIVE</span>
          </button>
          <a className="nav-item" href="#audit">
            <History size={16} /> Audit feed (§12.1)
          </a>
        </nav>

        <div className="sidebar-bottom">
          <div className="safety-card">
            <div className="safety-top">
              <ShieldCheck size={16} />
              <span>Verified Rollback (§9.3)</span>
              <span className="safety-dot" style={{ background: currentStatus?.rollback_status === 'VERIFIED' ? '#42c993' : '#a8b3c4' }} />
            </div>
            <p>
              Auto-Panic = last safe stage. Kill = OFF.<br />
              5-step verified restore with crash recovery.
            </p>
          </div>

          <div className="profile" style={{ cursor: 'default' }}>
            <div className="avatar">OP</div>
            <span className="profile-copy">
              <b>Operator Console</b>
              <small>HUMAN / DASHBOARD</small>
            </span>
          </div>
        </div>
      </aside>

      {/* ------------------------------------------------------------------ */}
      {/* Main Content Area                                                  */}
      {/* ------------------------------------------------------------------ */}
      <main className="main-content" id="overview">
        {/* Topbar */}
        <header className="topbar">
          <div className="breadcrumbs">
            <span>Rollout Controller</span>
            <span className="crumb-slash">/</span>
            <b>{selected}</b>
          </div>

          <div className="topbar-actions">
            {controllerOnline ? (
              <div className="demo-indicator" style={{ background: '#eaf7f1', borderColor: '#bde7d5', color: '#1a7d57' }}>
                <span style={{ background: '#22a876' }} />
                CONTROLLER ONLINE (v{controllerVersion})
              </div>
            ) : (
              <div className="demo-indicator" style={{ background: '#fff0ee', borderColor: '#f7c8c3', color: '#b93a2f' }}>
                <span style={{ background: '#d64537' }} />
                CONTROLLER RECONNECTING...
              </div>
            )}

            <button
              className="icon-button"
              aria-label="Refresh"
              onClick={handleManualRefresh}
              title="Refresh now"
            >
              <RefreshCw size={15} className={isRefreshing ? 'animate-spin' : ''} />
            </button>
          </div>
        </header>

        {/* Status Toast */}
        {notice && (
          <div className="toast" role="status" style={{ marginTop: 14 }}>
            <Check size={16} />
            <span>{notice}</span>
            <button onClick={() => setNotice('')} aria-label="Dismiss"><X size={15} /></button>
          </div>
        )}

        {/* ------------------------------------------------------------------ */}
        {/* Selected Flag Hero Control Panel                                    */}
        {/* ------------------------------------------------------------------ */}
        <section className="page-heading" style={{ marginTop: 20 }}>
          <div>
            <div className="eyebrow">
              <span className="eyebrow-dot" />
              <span>ACTIVE PROGRESSIVE ROLLOUT · NFR-P1 2S POLLING</span>
            </div>
            <h1 style={{ display: 'flex', alignItems: 'center', gap: 12 }}>
              {selected}
              <span className={`status-pill ${statusClass(activeNormalizedStatus)}`} style={{ fontSize: 11, padding: '4px 10px' }}>
                <span />{activeNormalizedStatus}
              </span>
              {currentStatus?.rollback_status && currentStatus.rollback_status !== 'NOT_STARTED' && (
                <span className="status-pill rolled-back" style={{ fontSize: 10 }}>
                  Rollback: {currentStatus.rollback_status}
                </span>
              )}
            </h1>
            <p>
              {canonicalRoster.find((c) => c.name === selected)?.purpose || 'Safe progressive flag rollout'}
            </p>
          </div>

          <div className="heading-buttons">
            <button
              className="secondary-button"
              onClick={() => handleQuickTraffic(40, 40)}
              disabled={isSubmitting}
              title="Generate 40 cohort and 40 baseline requests"
            >
              <Zap size={15} color="#6c59e9" /> +40 Traffic
            </button>
            <button
              className="primary-button"
              onClick={() => { setNewFlagName(selected); setDialog('start') }}
              title="Configure stages, dwell, and start rollout"
            >
              <Plus size={16} /> New rollout
            </button>
          </div>
        </section>

        {/* ------------------------------------------------------------------ */}
        {/* Stat KPI Grid                                                      */}
        {/* ------------------------------------------------------------------ */}
        <section className="stat-grid" aria-label="Summary KPIs">
          <StatCard
            label="Current stage exposure"
            value={`${stagePct}%`}
            note={`Stage ${stageNumber} of ${stagesList.length}`}
            icon={<GitBranch size={16} />}
            accent="indigo"
            trend={activeNormalizedStatus}
            trendIcon={<ArrowUpRight size={13} />}
          />
          <StatCard
            label="Observed cohort requests"
            value={(currentMetrics?.cohort_requests || 0).toString()}
            note={`Minimum required: ${currentStatus?.min_requests_per_stage || 30}`}
            icon={<Activity size={16} />}
            accent="cyan"
            trend={currentStatus?.status === 'PAUSED_NEEDS_TRAFFIC' ? 'Needs Traffic' : 'Healthy Traffic'}
            trendIcon={<ArrowUpRight size={13} />}
          />
          <StatCard
            label="Cohort error rate"
            value={`${((currentMetrics?.cohort_error_rate || 0) * 100).toFixed(1)}%`}
            note={`Limit: ${((currentMetrics?.error_limit || 0.05) * 100).toFixed(0)}% (OR-Gate)`}
            icon={<ShieldCheck size={16} />}
            accent={((currentMetrics?.cohort_error_rate || 0) > (currentMetrics?.error_limit || 0.05)) ? 'amber' : 'green'}
            trend={((currentMetrics?.cohort_error_rate || 0) > (currentMetrics?.error_limit || 0.05)) ? 'Limit Exceeded' : 'Pass'}
            trendIcon={<Check size={13} />}
          />
          <StatCard
            label="Cohort p95 latency"
            value={`${currentMetrics?.cohort_p95_ms || 0} ms`}
            note={`Threshold: ${currentMetrics?.p95_threshold_ms || 800} ms`}
            icon={<Gauge size={16} />}
            accent={((currentMetrics?.cohort_p95_ms || 0) > (currentMetrics?.p95_threshold_ms || 800)) ? 'amber' : 'cyan'}
            trend={((currentMetrics?.cohort_p95_ms || 0) > (currentMetrics?.p95_threshold_ms || 800)) ? 'Exceeded' : 'Pass'}
            trendIcon={<Check size={13} />}
          />
        </section>

        {/* ------------------------------------------------------------------ */}
        {/* Main Content Grid: Rollouts List & Selected Controls               */}
        {/* ------------------------------------------------------------------ */}
        <section className="content-grid">
          {/* Rollouts Roster Panel */}
          <div className="panel rollout-panel">
            <div className="panel-heading">
              <div>
                <div className="panel-kicker">FEATURE FLAGS LIST</div>
                <h2>Registered rollouts</h2>
              </div>
              <span style={{ fontSize: 10, color: '#8893a7' }}>{visibleFlags.length} flags</span>
            </div>

            <div className="rollout-toolbar">
              <div className="tabs" role="tablist">
                {(['All rollouts', 'Active', 'Completed'] as const).map((item) => (
                  <button
                    key={item}
                    className={`tab ${tab === item ? 'selected' : ''}`}
                    onClick={() => setTab(item)}
                    role="tab"
                  >
                    {item}
                  </button>
                ))}
              </div>
              <label className="table-search">
                <Search size={14} />
                <input
                  value={query}
                  onChange={(e) => setQuery(e.target.value)}
                  placeholder="Filter flags..."
                />
              </label>
            </div>

            <div className="rollout-list">
              {visibleFlags.map((item) => {
                const st = allStatusMap[item.name]
                const norm = normalizeStatus(st?.status)
                const isSel = selected === item.name
                return (
                  <button
                    key={item.name}
                    className={`rollout-row ${isSel ? 'row-selected' : ''}`}
                    onClick={() => setSelected(item.name)}
                    style={{ cursor: 'pointer' }}
                  >
                    <span className="flag-icon violet"><Flag size={15} /></span>
                    <span className="rollout-name">
                      <b>{item.name}</b>
                      <small>{item.label}</small>
                    </span>
                    <span className={`status-pill ${statusClass(norm)}`}>
                      <span />{norm}
                    </span>
                    <span className="stage-cell">
                      <b>{st ? st.stage : 0}%</b>
                      <small>exposure</small>
                    </span>
                    <span className="progress-cell">
                      <span className="progress-track">
                        <i style={{ width: `${st ? Math.round(((st.current_stage_idx + 1) / (st.stages.length || 4)) * 100) : 0}%` }} />
                      </span>
                    </span>
                  </button>
                )
              })}
            </div>
          </div>

          {/* Selected Rollout Detail & Controls Panel */}
          <div className="panel selected-panel">
            <div className="panel-heading">
              <div>
                <div className="panel-kicker">CONTROLS & STAGES</div>
                <h2 className="selected-title">{selected}</h2>
              </div>
              <div style={{ display: 'flex', gap: 6 }}>
                <button
                  className="quiet-button"
                  onClick={() => setDialog('traffic')}
                  title="Open custom traffic & simulator dialog"
                >
                  <Radio size={13} /> Traffic Lab
                </button>
              </div>
            </div>

            {/* Stage Progress Track */}
            <div className="stage-track" style={{ marginTop: 15 }}>
              <div className="stage-rail">
                <i
                  style={{
                    width: `${currentStatus ? Math.min(100, Math.max(0, (currentStatus.current_stage_idx / (stagesList.length - 1)) * 100)) : 0}%`,
                  }}
                />
              </div>
              {stagesList.map((stg, index) => {
                const isPassed = currentStatus && currentStatus.stage >= stg && activeNormalizedStatus !== 'Rolled back'
                const isCurrent = currentStatus && currentStatus.stage === stg && activeNormalizedStatus === 'Running'
                const leftPos = (index / (stagesList.length - 1 || 1)) * 100
                return (
                  <div
                    className={`stage-node ${isPassed ? 'done' : ''} ${isCurrent ? 'current' : ''}`}
                    key={stg}
                    style={{ left: `${leftPos}%` }}
                  >
                    <span>{isPassed ? <Check size={12} /> : null}</span>
                    <b>{stg}%</b>
                  </div>
                )
              })}
            </div>
            <div className="stage-captions">
              {stagesList.map((stg, idx) => (
                <span key={stg}>{stg}% · Stage {idx + 1}</span>
              ))}
            </div>

            {/* Health Guardrails Verdict */}
            <div className="signal-heading" style={{ marginTop: 10 }}>
              <span>STAGE {stageNumber} HEALTH (OR-GATE)</span>
              {currentMetrics?.failed_signals && currentMetrics.failed_signals.length > 0 ? (
                <span style={{ color: '#d34335', fontWeight: 700, display: 'flex', alignItems: 'center', gap: 4 }}>
                  <AlertCircle size={13} />
                  FAILED: {currentMetrics.failed_signals.join(' · ')}
                </span>
              ) : currentMetrics?.verdict === 'PASS' ? (
                <span className="healthy-label"><i />Within guardrails (PASS)</span>
              ) : (
                <span style={{ color: '#b57b21' }}>
                  {currentStatus?.status === 'PAUSED_NEEDS_TRAFFIC' ? 'Needs cohort traffic' : 'Evaluating...'}
                </span>
              )}
            </div>

            {/* Signal Meters */}
            <div className="signal-grid">
              <Signal
                label="Cohort Error Rate"
                value={`${((currentMetrics?.cohort_error_rate || 0) * 100).toFixed(1)}%`}
                threshold={`Limit: ${((currentMetrics?.error_limit || 0.05) * 100).toFixed(0)}%`}
                pct={Math.min(100, (currentMetrics?.cohort_error_rate || 0) * 1000)}
                color={((currentMetrics?.cohort_error_rate || 0) > (currentMetrics?.error_limit || 0.05)) ? 'amber' : 'green'}
              />
              <Signal
                label="Cohort p95 Latency"
                value={`${currentMetrics?.cohort_p95_ms || 0} ms`}
                threshold={`Limit: ${currentMetrics?.p95_threshold_ms || 800} ms`}
                pct={Math.min(100, ((currentMetrics?.cohort_p95_ms || 0) / (currentMetrics?.p95_threshold_ms || 800)) * 100)}
                color={((currentMetrics?.cohort_p95_ms || 0) > (currentMetrics?.p95_threshold_ms || 800)) ? 'amber' : 'cyan'}
              />
            </div>

            {/* Status Statistics */}
            <div className="selected-stats">
              <div>
                <span>Cohort Traffic</span>
                <b>{currentMetrics?.cohort_requests || 0} <small>/ {currentStatus?.min_requests_per_stage || 30} min</small></b>
              </div>
              <div>
                <span>Consecutive Failures</span>
                <b style={{ color: (currentStatus?.consecutive_failures || 0) > 0 ? '#d34335' : '#268b66' }}>
                  {currentStatus?.consecutive_failures || 0} <small>/ 2 to Panic</small>
                </b>
              </div>
              <div>
                <span>Dwell Timer</span>
                <b>{currentStatus?.paused_total_sec ? `${currentStatus.paused_total_sec}s paused` : 'Running (15s)'}</b>
              </div>
            </div>

            {/* Quick 1-Click Action Toolbar */}
            <div style={{ marginTop: 14, display: 'flex', gap: 6, flexWrap: 'wrap' }}>
              <button
                className="secondary-button"
                onClick={() => handleQuickTraffic(40, 40)}
                disabled={isSubmitting}
                title="Send 40 cohort requests + 40 baseline requests"
              >
                <Zap size={14} color="#6c59e9" /> +40 Traffic
              </button>
              <button
                className="panic-button"
                onClick={handleQuickErrorSim}
                disabled={isSubmitting}
                title="Inject 25% error rate for 45 seconds"
              >
                <AlertTriangle size={14} /> 25% Errors
              </button>
              <button
                className="secondary-button"
                onClick={handleQuickLatencySim}
                disabled={isSubmitting}
                title="Inject 5200ms latency for 45 seconds"
              >
                <Clock3 size={14} /> 5.2s Latency
              </button>
            </div>

            {/* Lifecycle Operations (Pause, Resume, Panic, Kill) */}
            <div className="selected-actions" style={{ marginTop: 12, borderTop: '1px solid #f0f2f5', paddingTop: 12 }}>
              {activeNormalizedStatus === 'Paused' || activeNormalizedStatus === 'Needs Traffic' ? (
                <button className="secondary-button" onClick={() => handleAction('resume')} disabled={isSubmitting}>
                  <Play size={14} /> Resume
                </button>
              ) : activeNormalizedStatus === 'Running' ? (
                <button className="secondary-button" onClick={() => handleAction('pause')} disabled={isSubmitting}>
                  <Pause size={14} /> Pause
                </button>
              ) : (
                <button className="secondary-button" onClick={() => { setNewFlagName(selected); setDialog('start') }}>
                  <RotateCcw size={14} /> Start Fresh Rollout
                </button>
              )}

              <span className="action-spacer" />

              <button
                className="panic-button"
                onClick={() => setDialog('panic')}
                disabled={isSubmitting || !['Running', 'Paused', 'Needs Traffic'].includes(activeNormalizedStatus)}
                title="Panic: restores flag to last verified safe stage (§9.3)"
              >
                <ShieldAlert size={14} /> Panic
              </button>

              <button
                className="kill-button"
                onClick={() => setDialog('kill')}
                disabled={isSubmitting || !['Running', 'Paused', 'Needs Traffic'].includes(activeNormalizedStatus)}
                title="Kill: turns flag OFF, clears overrides (§9.3)"
              >
                Kill
              </button>
            </div>
          </div>
        </section>

        {/* ------------------------------------------------------------------ */}
        {/* Bottom Grid: 3 Cohort Figures & Immutable Audit Trail              */}
        {/* ------------------------------------------------------------------ */}
        <section className="bottom-grid">
          {/* Cohort Breakdown (FR-5.6: 3 Distinct Numbers) */}
          <div className="panel cohort-panel" id="metrics">
            <div className="panel-heading">
              <div>
                <div className="panel-kicker">EXPOSURE BREAKDOWN (FR-5.6)</div>
                <h2>3 Separate Cohort Numbers</h2>
              </div>
            </div>

            <div className="cohort-visual">
              <div className="donut-wrap">
                <div
                  className="donut"
                  style={{
                    background: `conic-gradient(#7768e8 0 ${realExposurePct}%, #e6e8f1 ${realExposurePct}% 100%)`,
                  }}
                >
                  <div>
                    <b>{realExposurePct.toFixed(1)}%</b>
                    <span>real exposure</span>
                  </div>
                </div>
              </div>

              {/* 3 Separate Numbers Explicitly Displayed */}
              <div className="cohort-legend">
                <div className="legend-row">
                  <span className="legend-mark threshold" />
                  <span>(a) Segment threshold</span>
                  <b>bucket &lt; {stagePct} <small>({stagePct}%)</small></b>
                </div>
                <div className="legend-row">
                  <span className="legend-mark matched" />
                  <span>(b) Demo cohort matching</span>
                  <b>{cohortData?.matching_identities ?? '--'} <small>/ 200 demo identities</small></b>
                </div>
                <div className="legend-row">
                  <span className="legend-mark exposed" />
                  <span>(c) Real traffic exposure</span>
                  <b>{realExposurePct.toFixed(1)}% <small>({currentMetrics?.cohort_requests || 0}/{totalRequestsInWindow} reqs)</small></b>
                </div>
                <div className="cohort-footnote">
                  <Check size={13} color="#21976a" /> Measured from current stage request window (FR-7.6)
                </div>
              </div>
            </div>
          </div>

          {/* Immutable Audit Trail with Actor/Source Badges */}
          <div className="panel audit-panel" id="audit">
            <div className="panel-heading">
              <div>
                <div className="panel-kicker">IMMUTABLE AUDIT TRAIL (§12.1)</div>
                <h2>Recent audit events</h2>
              </div>
              <button className="quiet-button" onClick={handleManualRefresh}>
                <RefreshCw size={13} /> Refresh
              </button>
            </div>

            <div className="audit-list">
              {auditRows.slice(0, 6).map((row) => (
                <div className="audit-row" key={row.id}>
                  <span className="audit-icon blue">
                    {row.action.includes('PANIC') || row.action.includes('KILL') ? (
                      <ShieldAlert size={14} color="#d34335" />
                    ) : row.action.includes('ADVANCE') ? (
                      <ShieldCheck size={14} color="#21976a" />
                    ) : (
                      <Activity size={14} color="#6c59e9" />
                    )}
                  </span>
                  <div className="audit-copy">
                    <div>
                      <b>{row.action}</b>
                      <span>{formatTime(row.created_at)}</span>
                    </div>
                    <p>
                      <strong
                        style={{
                          padding: '1px 5px',
                          borderRadius: 3,
                          background: row.actor === 'HUMAN' ? '#efeefa' : row.actor === 'AUTO' ? '#e9f7f1' : '#f0f2f5',
                          color: row.actor === 'HUMAN' ? '#5a46cf' : row.actor === 'AUTO' ? '#187b54' : '#576275',
                          fontWeight: 700,
                          fontSize: 9,
                        }}
                      >
                        {row.actor} / {row.source}
                      </strong>
                      <span className="audit-divider">·</span>
                      <span className="audit-flag">{row.reason || 'Audit event logged'}</span>
                    </p>
                  </div>
                </div>
              ))}
              {auditRows.length === 0 && (
                <div style={{ textAlign: 'center', padding: 20, color: '#8893a7', fontSize: 11 }}>
                  No audit entries recorded yet.
                </div>
              )}
            </div>
          </div>
        </section>

        {/* Footer */}
        <footer className="page-footer">
          <span>
            <Shield size={12} /> FlagPilot v2.2 Final · Safe Progressive Rollouts
          </span>
          <span>
            Target: Flagsmith SaaS · All operations strictly audited
          </span>
        </footer>
      </main>

      {/* ------------------------------------------------------------------ */}
      {/* Modals: New Rollout, Panic, Kill, Traffic Lab                      */}
      {/* ------------------------------------------------------------------ */}
      {dialog && (
        <div className="modal-backdrop" role="presentation" onClick={() => setDialog(null)}>
          <section
            className="confirm-modal"
            role="dialog"
            aria-modal="true"
            aria-labelledby="dialog-title"
            onClick={(e) => e.stopPropagation()}
            style={{ width: dialog === 'traffic' ? 'min(100%, 540px)' : 'min(100%, 430px)' }}
          >
            <button className="modal-close" aria-label="Close" onClick={() => setDialog(null)}>
              <X size={17} />
            </button>

            <div className={`modal-symbol ${dialog}`}>
              {dialog === 'start' ? <Plus size={19} /> : dialog === 'panic' ? <ShieldAlert size={19} /> : dialog === 'kill' ? <AlertCircle size={19} /> : <Radio size={19} />}
            </div>

            <div className="panel-kicker">
              {dialog === 'start' ? 'NEW PROGRESSIVE ROLLOUT' : dialog === 'panic' ? 'OPERATOR SAFEGUARD' : dialog === 'kill' ? 'EMERGENCY SHUTOFF' : 'TRAFFIC & SIMULATION LAB'}
            </div>

            <h2 id="dialog-title">
              {dialog === 'start' && 'Start a rollout'}
              {dialog === 'panic' && `Panic ${selected}?`}
              {dialog === 'kill' && `Kill ${selected}?`}
              {dialog === 'traffic' && 'Traffic Lab & Simulators'}
            </h2>

            {/* Start Rollout Modal */}
            {dialog === 'start' && (
              <>
                <p>Configures a progressive rollout with health guardrails and baseline snapshotting.</p>
                <div style={{ display: 'grid', gap: 10, margin: '14px 0' }}>
                  <label className="reason-label">
                    Feature Flag Name
                    <input
                      value={newFlagName}
                      onChange={(e) => setNewFlagName(e.target.value)}
                      placeholder="e.g. new-checkout-auto"
                      list="flag-presets"
                    />
                    <datalist id="flag-presets">
                      <option value="new-checkout-auto">Flag A: new-checkout-auto (Auto-Panic)</option>
                      <option value="new-checkout-manual">Flag B: new-checkout-manual (Manual Demo)</option>
                    </datalist>
                  </label>
                  <label className="reason-label">
                    Stages (comma separated %)
                    <input
                      value={newStages}
                      onChange={(e) => setNewStages(e.target.value)}
                      placeholder="10, 25, 50, 100"
                    />
                  </label>
                  <div style={{ display: 'grid', gridTemplateColumns: '1fr 1fr', gap: 8 }}>
                    <label className="reason-label">
                      Dwell (seconds)
                      <input
                        type="number"
                        value={newDwell}
                        onChange={(e) => setNewDwell(Number(e.target.value))}
                      />
                    </label>
                    <label className="reason-label">
                      Min Reqs / Stage
                      <input
                        type="number"
                        value={newMinRequests}
                        onChange={(e) => setNewMinRequests(Number(e.target.value))}
                      />
                    </label>
                  </div>
                </div>
              </>
            )}

            {/* Panic Modal */}
            {dialog === 'panic' && (
              <>
                <p>
                  Restores <b>{selected}</b> to the last verified safe stage (or stage 0).
                  Clears identity overrides and updates Flagsmith within 1 second (§9.3).
                </p>
                <div className="modal-demo-note" style={{ background: '#fff9eb', color: '#855919', padding: 10, borderRadius: 6, margin: '12px 0' }}>
                  <AlertTriangle size={15} />
                  <span>Audit will record: <b>HUMAN / DASHBOARD — HUMAN_PANIC</b></span>
                </div>
              </>
            )}

            {/* Kill Modal */}
            {dialog === 'kill' && (
              <>
                <p>
                  Immediately forces <b>{selected}</b> to OFF (0% exposure). Reason is required (min 3 characters) per §9.2.
                </p>
                <label className="reason-label">
                  Kill Reason (required, ≥ 3 characters)
                  <input
                    value={killReason}
                    onChange={(e) => setKillReason(e.target.value)}
                    placeholder="e.g. Critical bug in payment validation"
                    autoFocus
                  />
                  <small style={{ color: killReason.trim().length >= 3 ? '#21976a' : '#d34335' }}>
                    {killReason.trim().length} / 3 min characters
                  </small>
                </label>
              </>
            )}

            {/* Traffic Lab Modal */}
            {dialog === 'traffic' && (
              <div style={{ display: 'grid', gap: 14 }}>
                <div style={{ background: '#f5f7fa', padding: 12, borderRadius: 8, border: '1px solid #e1e6ed' }}>
                  <b style={{ fontSize: 12, color: '#2b3648' }}>1. Synthetic Traffic Generator</b>
                  <p style={{ margin: '4px 0 8px', fontSize: 10, color: '#687588' }}>
                    Cycles demo identities (user-000..user-199) in round-robin order.
                  </p>
                  <div style={{ display: 'grid', gridTemplateColumns: '1fr 1fr', gap: 8, marginBottom: 8 }}>
                    <label className="reason-label" style={{ margin: 0 }}>
                      Cohort Requests
                      <input
                        type="number"
                        value={trafficCohortReqs}
                        onChange={(e) => setTrafficCohortReqs(Number(e.target.value))}
                      />
                    </label>
                    <label className="reason-label" style={{ margin: 0 }}>
                      Baseline Requests
                      <input
                        type="number"
                        value={trafficBaselineReqs}
                        onChange={(e) => setTrafficBaselineReqs(Number(e.target.value))}
                      />
                    </label>
                  </div>
                  <button
                    className="primary-button"
                    onClick={() => handleQuickTraffic(trafficCohortReqs, trafficBaselineReqs)}
                    disabled={isSubmitting}
                    style={{ width: '100%', justifyContent: 'center' }}
                  >
                    <Zap size={14} /> Send Traffic Now
                  </button>
                </div>

                <div style={{ background: '#fff9eb', padding: 12, borderRadius: 8, border: '1px solid #fae1b2' }}>
                  <b style={{ fontSize: 12, color: '#855919' }}>2. 25% Error Simulator</b>
                  <p style={{ margin: '4px 0 8px', fontSize: 10, color: '#957134' }}>
                    Injects 25% HTTP 500 errors into cohort traffic to trigger OR-gate failure.
                  </p>
                  <button
                    className="panic-button"
                    onClick={handleQuickErrorSim}
                    disabled={isSubmitting}
                    style={{ width: '100%', justifyContent: 'center' }}
                  >
                    <AlertTriangle size={14} /> Trigger 25% Errors (45s Expiry)
                  </button>
                </div>
              </div>
            )}

            {/* Modal Actions */}
            <div className="modal-actions" style={{ marginTop: 16 }}>
              <button className="secondary-button" onClick={() => setDialog(null)}>
                {dialog === 'traffic' ? 'Close' : 'Cancel'}
              </button>

              {dialog === 'start' && (
                <button
                  className="primary-button"
                  onClick={handleStartRollout}
                  disabled={isSubmitting || !newFlagName.trim()}
                >
                  <Plus size={15} /> Start Rollout
                </button>
              )}

              {dialog === 'panic' && (
                <button
                  className="panic-button"
                  onClick={() => handleAction('panic')}
                  disabled={isSubmitting}
                >
                  Confirm Panic
                </button>
              )}

              {dialog === 'kill' && (
                <button
                  className="kill-button"
                  onClick={() => handleAction('kill')}
                  disabled={isSubmitting || killReason.trim().length < 3}
                >
                  Confirm Kill
                </button>
              )}
            </div>
          </section>
        </div>
      )}
    </div>
  )
}

function StatCard({
  label,
  value,
  note,
  icon,
  accent,
  trend,
  trendIcon,
}: {
  label: string
  value: string
  note: string
  icon: React.ReactNode
  accent: string
  trend: string
  trendIcon: React.ReactNode
}) {
  return (
    <article className="stat-card">
      <div className={`stat-icon ${accent}`}>{icon}</div>
      <span className="stat-label">{label}</span>
      <div className="stat-value">{value}</div>
      <div className="stat-bottom">
        <span>{note}</span>
        <b className={`trend ${accent}`}>
          {trendIcon}
          {trend}
        </b>
      </div>
    </article>
  )
}

function Signal({
  label,
  value,
  threshold,
  pct,
  color,
}: {
  label: string
  value: string
  threshold: string
  pct: number
  color: string
}) {
  return (
    <div className="signal">
      <div className="signal-top">
        <span>{label}</span>
        <b>{value}</b>
      </div>
      <div className="signal-track">
        <i className={color} style={{ width: `${pct}%` }} />
        <span style={{ left: '80%' }} />
      </div>
      <div className="signal-bottom">
        <span>0</span>
        <span>{threshold}</span>
      </div>
    </div>
  )
}
