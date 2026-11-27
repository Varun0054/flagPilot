'use client'

import { useMemo, useState } from 'react'
import {
  Activity, AlertTriangle, ArrowDownRight, ArrowUpRight, Bell, Check, ChevronDown,
  CircleHelp, Clock3, Command, ExternalLink, Flag, Gauge, GitBranch, History,
  Layers3, LifeBuoy, MoreHorizontal, Pause, Play, Plus, Radio, RotateCcw,
  Search, Shield, ShieldAlert, ShieldCheck, SlidersHorizontal, Sparkles, Terminal,
  X,
} from 'lucide-react'

type Status = 'Running' | 'Paused' | 'Rolled back' | 'Completed'
type Rollout = { name: string; description: string; status: Status; stage: number; progress: number; requests: number; errors: number; p95: number; owner: string; time: string; color: string }

const initialRollouts: Rollout[] = [
  { name: 'new-checkout-auto', description: 'Checkout experience · Production', status: 'Running', stage: 25, progress: 42, requests: 1248, errors: 1.8, p95: 386, owner: 'Alex Morgan', time: '2m ago', color: 'violet' },
  { name: 'search-v2', description: 'Search ranking · Production', status: 'Running', stage: 50, progress: 68, requests: 3682, errors: 0.6, p95: 241, owner: 'Jamie Chen', time: '18m ago', color: 'blue' },
  { name: 'new-checkout-manual', description: 'Checkout experience · Staging', status: 'Paused', stage: 10, progress: 24, requests: 920, errors: 0.4, p95: 298, owner: 'Sam Rivera', time: '42m ago', color: 'orange' },
  { name: 'pricing-page', description: 'Pricing refresh · Production', status: 'Completed', stage: 100, progress: 100, requests: 9120, errors: 0.9, p95: 312, owner: 'Taylor Kim', time: '1h ago', color: 'green' },
]

const auditRows = [
  { icon: ShieldCheck, tone: 'good', actor: 'AUTO / ENGINE', action: 'STAGE_ADVANCE', flag: 'search-v2', detail: '25% → 50% · health PASS', time: '12:42:08' },
  { icon: Activity, tone: 'blue', actor: 'AUTO / ENGINE', action: 'HEALTH_PASS', flag: 'new-checkout-auto', detail: 'error 1.8% · p95 386ms', time: '12:41:52' },
  { icon: Radio, tone: 'blue', actor: 'SYSTEM / TRAFFIC', action: 'TRAFFIC_GENERATED', flag: 'new-checkout-auto', detail: '40 cohort · 40 baseline requests', time: '12:41:31' },
  { icon: Play, tone: 'purple', actor: 'HUMAN / DASHBOARD', action: 'ROLLOUT_STARTED', flag: 'new-checkout-auto', detail: 'stages 10 → 25 → 50 → 100', time: '12:39:04' },
]

function statusClass(status: Status) {
  return status.toLowerCase().replace(' ', '-')
}

export function FlagPilotDashboard() {
  const [rollouts, setRollouts] = useState(initialRollouts)
  const [selected, setSelected] = useState(initialRollouts[0].name)
  const [tab, setTab] = useState('All rollouts')
  const [dialog, setDialog] = useState<null | 'start' | 'panic' | 'kill'>(null)
  const [notice, setNotice] = useState('')
  const [query, setQuery] = useState('')
  const [killReason, setKillReason] = useState('')
  const active = rollouts.find((rollout) => rollout.name === selected) ?? rollouts[0]
  const visibleRollouts = useMemo(() => rollouts.filter((rollout) => {
    const matchesTab = tab === 'All rollouts' || (tab === 'Active' ? ['Running', 'Paused'].includes(rollout.status) : rollout.status === tab)
    return matchesTab && `${rollout.name} ${rollout.description}`.toLowerCase().includes(query.toLowerCase())
  }), [rollouts, tab, query])

  function act(action: 'pause' | 'resume' | 'panic' | 'kill' | 'start') {
    if (action === 'start') {
      const newFlag = `checkout-experiment-${rollouts.length + 1}`
      setRollouts((current) => [{ name: newFlag, description: 'New rollout · Staging', status: 'Running', stage: 10, progress: 12, requests: 0, errors: 0, p95: 0, owner: 'You', time: 'just now', color: 'violet' }, ...current])
      setSelected(newFlag)
      setDialog(null)
      setNotice('Demo rollout created at 10% exposure. Connect a controller to apply changes to Flagsmith.')
      return
    }
    const next: Status = action === 'pause' ? 'Paused' : action === 'resume' ? 'Running' : action === 'panic' ? 'Rolled back' : 'Rolled back'
    setRollouts((current) => current.map((rollout) => rollout.name === selected ? { ...rollout, status: next, stage: action === 'kill' ? 0 : action === 'panic' ? Math.max(0, rollout.stage / 2) : rollout.stage } : rollout))
    setNotice(action === 'kill' ? `Kill requested for ${selected}. Demo state only — no live flag changed.` : action === 'panic' ? `Panic requested for ${selected}. Demo state only — no live flag changed.` : `${action === 'pause' ? 'Paused' : 'Resumed'} ${selected} in this demo session.`)
    setDialog(null)
    setKillReason('')
  }

  return (
    <div className="app-shell">
      <aside className="sidebar">
        <a className="brand" href="#overview" aria-label="FlagPilot home"><span className="brand-mark"><Flag size={19} fill="currentColor" /></span><span>flagpilot<span className="brand-dot">.</span></span></a>
        <div className="workspace-switch"><span className="workspace-icon">A</span><span className="workspace-copy"><b>Acme workspace</b><small>Local demo environment</small></span><ChevronDown size={15} /></div>
        <div className="nav-section-label">WORKSPACE</div>
        <nav className="main-nav" aria-label="Main navigation">
          <a className="nav-item active" href="#overview"><Layers3 size={17} />Overview<span className="nav-count">4</span></a>
          <a className="nav-item" href="#flags"><Flag size={17} />Feature flags</a>
          <a className="nav-item" href="#rollouts"><GitBranch size={17} />Rollouts<span className="nav-pulse" /></a>
          <a className="nav-item" href="#audit"><History size={17} />Audit log</a>
        </nav>
        <div className="nav-section-label nav-label-spaced">OBSERVABILITY</div>
        <nav className="main-nav" aria-label="Observability navigation">
          <a className="nav-item" href="#metrics"><Gauge size={17} />Metrics</a>
          <a className="nav-item" href="#traffic"><Radio size={17} />Traffic lab<span className="new-pill">NEW</span></a>
        </nav>
        <div className="sidebar-bottom">
          <div className="safety-card"><div className="safety-top"><ShieldCheck size={16} /><span>Safety controls</span><span className="safety-dot" /></div><p>Rollback verification is on. Every decision is captured in your audit trail.</p><a href="#safety">View safeguards <ArrowUpRight size={13} /></a></div>
          <a className="nav-item help-link" href="#help"><CircleHelp size={17} />Help center<ExternalLink size={13} /></a>
          <div className="profile"><div className="avatar">AM</div><span className="profile-copy"><b>Alex Morgan</b><small>Demo operator</small></span><MoreHorizontal size={18} /></div>
        </div>
      </aside>

      <main className="main-content" id="overview">
        <header className="topbar"><div className="breadcrumbs"><span>Workspace</span><span className="crumb-slash">/</span><b>Overview</b></div><div className="topbar-actions"><div className="demo-indicator"><span />DEMO FIXTURE DATA</div><button className="icon-button" aria-label="Search"><Search size={17} /></button><button className="icon-button notification-button" aria-label="Notifications"><Bell size={17} /><i /></button><div className="top-divider" /><button className="version-button"><span className="version-led" />Controller <b>offline</b><ChevronDown size={14} /></button></div></header>
        <div className="demo-banner"><div className="banner-icon"><AlertTriangle size={16} /></div><div><b>Local demonstration only</b><span>Sample session data · No Flagsmith connection · No production access control</span></div><a href="#connect">Connect controller <ArrowUpRight size={14} /></a></div>
        <section className="page-heading"><div><div className="eyebrow"><span className="eyebrow-dot" />ROLLOUT CONTROL CENTER <span className="heading-date">· &nbsp;FRI, NOV 27, 2026</span></div><h1>Good afternoon, Alex <span className="wave">—</span></h1><p>Here&apos;s the health of your feature rollouts right now.</p></div><div className="heading-buttons"><button className="secondary-button" onClick={() => setNotice('Controller connection settings are unavailable in the dashboard fixture.')}><SlidersHorizontal size={15} /> Configure</button><button className="primary-button" onClick={() => setDialog('start')}><Plus size={16} /> New rollout</button></div></section>
        {notice && <div className="toast" role="status"><Check size={16} />{notice}<button onClick={() => setNotice('')} aria-label="Dismiss"><X size={15} /></button></div>}

        <section className="stat-grid" aria-label="Rollout summary">
          <StatCard label="Active rollouts" value="3" note="Across 2 environments" icon={<GitBranch size={16} />} accent="indigo" trend="2 healthy" trendIcon={<ArrowUpRight size={13} />} />
          <StatCard label="Requests observed" value="12,408" note="Across active stage windows" icon={<Activity size={16} />} accent="cyan" trend="+18.4%" trendIcon={<ArrowUpRight size={13} />} />
          <StatCard label="Cohort error rate" value="1.2%" note="Limit across active rollouts: 5%" icon={<ShieldCheck size={16} />} accent="green" trend="Within limits" trendIcon={<Check size={13} />} />
          <StatCard label="Median p95 latency" value="342 ms" note="Threshold across rollouts: 800 ms" icon={<Gauge size={16} />} accent="amber" trend="−6.2%" trendIcon={<ArrowDownRight size={13} />} />
        </section>

        <section className="content-grid">
          <div className="panel rollout-panel" id="rollouts"><div className="panel-heading"><div><div className="panel-kicker">LIVE OPERATIONS <span className="live-pulse" /></div><h2>Rollout activity</h2></div><button className="quiet-button" onClick={() => setNotice('Showing all available rollouts.')}>View all <ArrowUpRight size={14} /></button></div>
            <div className="rollout-toolbar"><div className="tabs" role="tablist" aria-label="Filter rollouts">{['All rollouts', 'Active', 'Completed'].map((item) => <button key={item} className={`tab ${tab === item ? 'selected' : ''}`} onClick={() => setTab(item)} role="tab" aria-selected={tab === item}>{item}{item === 'All rollouts' && <span>4</span>}</button>)}</div><label className="table-search"><Search size={14} /><input value={query} onChange={(event) => setQuery(event.target.value)} placeholder="Filter flags" aria-label="Filter flags" /></label></div>
            <div className="rollout-list">{visibleRollouts.map((rollout) => <button key={rollout.name} className={`rollout-row ${selected === rollout.name ? 'row-selected' : ''}`} onClick={() => setSelected(rollout.name)}><span className={`flag-icon ${rollout.color}`}><Flag size={15} /></span><span className="rollout-name"><b>{rollout.name}</b><small>{rollout.description}</small></span><span className={`status-pill ${statusClass(rollout.status)}`}><span />{rollout.status}</span><span className="stage-cell"><b>{rollout.stage}%</b><small>exposure</small></span><span className="progress-cell"><span className="progress-track"><i style={{ width: `${rollout.progress}%` }} /></span><small>Stage {rollout.stage === 100 ? '4' : rollout.stage === 50 ? '3' : rollout.stage === 25 ? '2' : '1'} of 4</small></span><span className="row-menu"><MoreHorizontal size={17} /></span></button>)}</div>
            {visibleRollouts.length === 0 && <div className="empty-filter">No rollouts match this filter.</div>}
            <div className="panel-footer"><span>Showing <b>{visibleRollouts.length}</b> of 4 rollouts</span><button onClick={() => setTab('All rollouts')}>Clear filters <X size={12} /></button></div>
          </div>

          <div className="panel selected-panel"><div className="panel-heading"><div><div className="panel-kicker">SELECTED ROLLOUT</div><h2 className="selected-title">{active.name}</h2></div><button className="icon-button panel-more" aria-label="More rollout options"><MoreHorizontal size={18} /></button></div><div className="selected-meta"><span className={`status-pill ${statusClass(active.status)}`}><span />{active.status}</span><span><span className="meta-dot" />{active.description.split('·')[1]?.trim()}</span><span><Clock3 size={13} />Updated {active.time}</span></div>
            <div className="stage-track"><div className="stage-rail"><i style={{ width: `${Math.max(active.progress - 9, 0)}%` }} /></div>{[10, 25, 50, 100].map((stage, index) => <div className={`stage-node ${active.stage >= stage && active.status !== 'Rolled back' ? 'done' : ''} ${active.stage === stage && active.status === 'Running' ? 'current' : ''}`} key={stage} style={{ left: `${index * 33.333}%` }}><span>{active.stage > stage && active.status !== 'Rolled back' ? <Check size={12} /> : null}</span><b>{stage}%</b></div>)}</div><div className="stage-captions"><span>10% · Canary</span><span>25% · Early</span><span>50% · Half</span><span>100% · Full</span></div>
            <div className="signal-heading"><span>STAGE {active.stage === 100 ? 4 : active.stage === 50 ? 3 : active.stage === 25 ? 2 : 1} HEALTH</span><span className="healthy-label"><i />Within guardrails</span></div><div className="signal-grid"><Signal label="Cohort errors" value={`${active.errors}%`} threshold="5.0% limit" pct={Math.min(active.errors * 10, 100)} color="green"/><Signal label="Cohort p95" value={`${active.p95} ms`} threshold="800 ms limit" pct={Math.min(active.p95 / 8, 100)} color="cyan"/></div>
            <div className="selected-stats"><div><span>Cohort requests</span><b>{active.requests.toLocaleString()}</b></div><div><span>Consecutive failures</span><b className="failure-count">0 <small>/ 2</small></b></div><div><span>Stage dwell</span><b>00:08 <small>/ 01:00</small></b></div></div>
            <div className="selected-actions">{active.status === 'Paused' ? <button className="secondary-button" onClick={() => act('resume')}><Play size={14} />Resume</button> : active.status === 'Running' ? <button className="secondary-button" onClick={() => act('pause')}><Pause size={14} />Pause</button> : <button className="secondary-button" disabled><RotateCcw size={14} />{active.status === 'Rolled back' ? 'Verified rollback' : 'Complete'}</button>}<span className="action-spacer"/><button className="panic-button" onClick={() => setDialog('panic')} disabled={!['Running', 'Paused'].includes(active.status)}><ShieldAlert size={14} />Panic</button><button className="kill-button" onClick={() => setDialog('kill')} disabled={!['Running', 'Paused'].includes(active.status)}>Kill</button></div>
          </div>
        </section>

        <section className="bottom-grid"><div className="panel cohort-panel" id="metrics"><div className="panel-heading"><div><div className="panel-kicker">MEASURED EXPOSURE</div><h2>Cohort breakdown</h2></div><button className="range-button">Last 15 min <ChevronDown size={13} /></button></div><div className="cohort-visual"><div className="donut-wrap"><div className="donut"><div><b>24.8%</b><span>real exposure</span></div></div></div><div className="cohort-legend"><div className="legend-row"><span className="legend-mark threshold"/><span>Segment threshold</span><b>{active.stage}%</b></div><div className="legend-row"><span className="legend-mark matched"/><span>Demo cohort</span><b>47 <small>/ 200 identities</small></b></div><div className="legend-row"><span className="legend-mark exposed"/><span>Real exposure</span><b>{active.requests ? '24.8%' : '0.0%'}</b></div><div className="cohort-footnote"><CircleHelp size={13} />Measured from current stage request window</div></div></div></div>
          <div className="panel audit-panel" id="audit"><div className="panel-heading"><div><div className="panel-kicker">IMMUTABLE DECISION TRAIL</div><h2>Recent audit events</h2></div><button className="quiet-button" onClick={() => setNotice('Full audit pagination requires a connected controller.')}>Full audit <ArrowUpRight size={14} /></button></div><div className="audit-list">{auditRows.map((row) => { const Icon = row.icon; return <div className="audit-row" key={row.time}><span className={`audit-icon ${row.tone}`}><Icon size={14} /></span><div className="audit-copy"><div><b>{row.action}</b><span>{row.time}</span></div><p><strong>{row.actor}</strong><span className="audit-divider">·</span><span className="audit-flag">{row.flag}</span></p><small>{row.detail}</small></div></div> })}</div></div></section>
        <footer className="page-footer"><span><Shield size={13} /> FlagPilot v2.2 <i /> Local demonstration deployment only</span><span>All timestamps UTC <i /> Poll interval 10s <i /> <a href="#srs">SRS v2.2 <ExternalLink size={11} /></a></span></footer>
      </main>

      {dialog && <div className="modal-backdrop" role="presentation" onClick={() => setDialog(null)}><section className="confirm-modal" role="dialog" aria-modal="true" aria-labelledby="dialog-title" onClick={(event) => event.stopPropagation()}><button className="modal-close" aria-label="Close" onClick={() => setDialog(null)}><X size={17} /></button><div className={`modal-symbol ${dialog}`}><ShieldAlert size={19} /></div><div className="panel-kicker">{dialog === 'start' ? 'NEW PROGRESSIVE ROLLOUT' : 'OPERATOR CONTROL'}</div><h2 id="dialog-title">{dialog === 'start' ? 'Start a rollout' : dialog === 'panic' ? 'Panic to last safe stage?' : 'Kill this feature flag?'}</h2><p>{dialog === 'start' ? 'Create a staged rollout with a measured cohort and health guardrails.' : dialog === 'panic' ? `FlagPilot will restore ${active.name} to the last verified safe stage.` : 'This sets the flag OFF, clears overrides, and requires a human to re-enable it.'}</p>{dialog === 'kill' && <label className="reason-label">Reason <input value={killReason} onChange={(event) => setKillReason(event.target.value)} placeholder="e.g. elevated checkout errors" autoFocus /></label>}{dialog === 'start' && <div className="modal-config"><span>Stages <b>10% → 25% → 50% → 100%</b></span><span>Health gate <b>Error rate OR p95 latency</b></span><span>Minimum cohort requests <b>30 per stage</b></span></div>}<div className="modal-demo-note"><AlertTriangle size={14} />Demo fixture only. No live controller or flag will be changed.</div><div className="modal-actions"><button className="secondary-button" onClick={() => setDialog(null)}>Cancel</button><button className={dialog === 'kill' ? 'kill-button' : dialog === 'panic' ? 'panic-button' : 'primary-button'} disabled={dialog === 'kill' && killReason.trim().length < 3} onClick={() => act(dialog)}>{dialog === 'start' ? <><Plus size={15} />Create demo rollout</> : dialog === 'panic' ? 'Confirm Panic' : 'Confirm Kill'}</button></div></section></div>}
    </div>
  )
}

function StatCard({ label, value, note, icon, accent, trend, trendIcon }: { label: string; value: string; note: string; icon: React.ReactNode; accent: string; trend: string; trendIcon: React.ReactNode }) {
  return <article className="stat-card"><div className={`stat-icon ${accent}`}>{icon}</div><span className="stat-label">{label}</span><div className="stat-value">{value}</div><div className="stat-bottom"><span>{note}</span><b className={`trend ${accent}`}>{trendIcon}{trend}</b></div></article>
}

function Signal({ label, value, threshold, pct, color }: { label: string; value: string; threshold: string; pct: number; color: string }) {
  return <div className="signal"><div className="signal-top"><span>{label}</span><b>{value}</b></div><div className="signal-track"><i className={color} style={{ width: `${pct}%` }} /><span style={{ left: '80%' }} /></div><div className="signal-bottom"><span>0</span><span>{threshold}</span></div></div>
}
