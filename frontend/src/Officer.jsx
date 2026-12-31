import { useCallback, useEffect, useRef, useState } from 'react'
import { Link, NavLink, Outlet, useLocation, useNavigate, useParams } from 'react-router-dom'
import { useTranslation } from 'react-i18next'
import {
  LayoutDashboard, Files, Clock, Flag, Lock, Network, Image, ArrowUpRight,
  Map, Timer, SlidersHorizontal, ScrollText, Users, PanelLeftClose, Menu, X,
  LogOut, UserRound, ChevronDown, ChevronRight, AlertTriangle, CheckCircle2,
  Loader2, Languages, Upload, Download, Plus,
} from 'lucide-react'
import {
  Brand, LanguageSelect, Connection, Button, Field, PageTitle, Badge,
  Empty, Modal, Timeline, formatDate, description, location,
} from './components'
import { useStore } from './store'
import { useAuth } from './auth'
import { ChatWidget } from './ChatWidget'
import { HotspotMap } from './HotspotMap'
import {
  aiApi, authApi, catalogApi, emailNotifApi, extensionsApi, grievancesApi, opsApi, reviewApi, workOrdersApi,
} from './services/api'

const baseGroups = [
  ['overview', [['dashboard', '', LayoutDashboard]]],
  ['grievances', [['allCases', 'all', Files], ['pending', 'pending', Clock], ['high', 'high', Flag], ['sensitive', 'sensitive', Lock]]],
  ['operations', [['dependencies', 'dependencies', Network], ['verification', 'evidence', Image], ['escalations', 'escalations', ArrowUpRight]]],
  ['intelligence', [['hotspots', 'hotspots', Map], ['predictions', 'predictions', Timer]]],
  ['administration', [['policy', 'policy', SlidersHorizontal], ['audit', 'audit', ScrollText]]],
]

export function OfficerLayout() {
  const { t } = useTranslation()
  const { user, isAdmin, logout } = useAuth()
  const [collapsed, setCollapsed] = useState(false)
  const [drawer, setDrawer] = useState(false)
  const [expanded, setExpanded] = useState({})
  const [pendingCount, setPendingCount] = useState(0)
  const [highCount, setHighCount] = useState(0)
  const sidebarRef = useRef(null)
  const menuRef = useRef(null)
  const loc = useLocation()
  const navigate = useNavigate()

  const groups = baseGroups.map(([g, items]) => (
    g === 'administration' && isAdmin
      ? [g, [...items, ['usersAdmin', 'users', Users]]]
      : [g, items]
  ))

  useEffect(() => {
    opsApi.metrics()
      .then(m => {
        setPendingCount(m?.human_review_pending || 0)
        setHighCount(m?.sla_breach_count || 0)
      })
      .catch(() => {})
  }, [loc.pathname])

  const current = groups.flatMap(g => g[1]).find(([, path]) => loc.pathname === '/officer' + (path ? '/' + path : ''))
  const counts = { pending: pendingCount, high: highCount }

  useEffect(() => {
    if (!drawer) return
    const sidebar = sidebarRef.current
    sidebar?.querySelector('.drawer-close')?.focus()
    function handleKey(e) {
      if (e.key === 'Escape') { setDrawer(false); return }
      if (e.key !== 'Tab') return
      const items = [...sidebar.querySelectorAll('a[href],button:not([disabled])')].filter(el => el.getClientRects().length)
      if (e.shiftKey && document.activeElement === items[0]) { e.preventDefault(); items.at(-1)?.focus() }
      else if (!e.shiftKey && document.activeElement === items.at(-1)) { e.preventDefault(); items[0]?.focus() }
    }
    document.addEventListener('keydown', handleKey)
    return () => { document.removeEventListener('keydown', handleKey); menuRef.current?.focus() }
  }, [drawer])

  async function handleLogout() {
    setDrawer(false)
    await logout()
    navigate('/login', { replace: true })
  }

  return (
    <div className={'officer-shell ' + (collapsed ? 'sidebar-collapsed' : '')}>
      {drawer && <button className="drawer-backdrop" aria-label={t('close')} onClick={() => setDrawer(false)} />}
      <aside ref={sidebarRef} className={'sidebar ' + (drawer ? 'drawer-open' : '')} role={drawer ? 'dialog' : undefined} aria-modal={drawer ? true : undefined} aria-label={t('officer')}>
        <div className="sidebar-brand">
          <Brand to="/officer" />
          <button className="icon-btn desktop-collapse" aria-label={t('collapse')} onClick={() => setCollapsed(!collapsed)}><PanelLeftClose size={19} /></button>
          <button className="icon-btn drawer-close" aria-label={t('close')} onClick={() => setDrawer(false)}><X size={19} /></button>
        </div>
        <div className="sidebar-scroll">
          {groups.map(([group, items]) => (
            <div className="nav-group" key={group}>
              <button className="group-label" aria-expanded={!expanded[group]} onClick={() => setExpanded(v => ({ ...v, [group]: !v[group] }))}>
                {t(group)}<ChevronDown size={14} className={expanded[group] ? 'rotated' : ''} />
              </button>
              {!expanded[group] && items.map(([key, path, Icon]) => (
                <NavLink key={key} end={!path} title={t(key)} onClick={() => setDrawer(false)} to={'/officer' + (path ? '/' + path : '')} className={({ isActive }) => 'side-link ' + (isActive ? 'active' : '')}>
                  <Icon size={19} /><span>{t(key)}</span>{counts[key] > 0 && <b className="nav-count">{counts[key]}</b>}
                </NavLink>
              ))}
            </div>
          ))}
        </div>
        <div className="sidebar-profile">
          <span className="avatar"><UserRound size={20} /></span>
          <div><strong>{user?.full_name || user?.email || t('officer')}</strong><small>{user?.role || ''}</small></div>
          <button className="icon-btn" aria-label={t('logout')} title={t('logout')} onClick={handleLogout}><LogOut size={18} /></button>
        </div>
      </aside>
      <div className="officer-body">
        <header className="officer-top">
          <button ref={menuRef} className="icon-btn mobile-menu" aria-label={t('menu')} aria-expanded={drawer} onClick={() => setDrawer(true)}><Menu size={22} /></button>
          <div className="breadcrumb"><span>{t('officer')}</span><ChevronRight size={15} /><strong>{t(current?.[0] || 'detailsTitle')}</strong></div>
          <div className="header-actions">
            <Connection />
            <LanguageSelect />
            <button type="button" className="outline-btn" onClick={handleLogout}><LogOut size={15} />{t('logout')}</button>
          </div>
        </header>
        <main className="officer-main"><Outlet /></main>
      </div>
      <ChatWidget />
    </div>
  )
}

function CaseLink({ c }) {
  const id = typeof c === 'string' ? c : c.grievance_id
  return <Link className="text-link" to={'/officer/case/' + id}>{id} <ArrowUpRight size={15} /></Link>
}

function CaseTable({ records }) {
  const { t, i18n } = useTranslation()
  if (!records.length) return <Empty />
  return (
    <div className="table-wrap">
      <table>
        <thead>
          <tr>
            <th>{t('reference')}</th>
            <th>{t('description')}</th>
            <th>{t('department')}</th>
            <th>{t('status')}</th>
            <th>{t('due')}</th>
            <th>{t('priority')}</th>
          </tr>
        </thead>
        <tbody>
          {records.map(c => (
            <tr key={c.grievance_id}>
              <td><CaseLink c={c} /></td>
              <td>{c.redacted_for_viewer ? t('sensitiveNote') : description(c, t)}</td>
              <td>{c.department_assigned || c.department_id || '—'}</td>
              <td><Badge value={c.status} /></td>
              <td>{formatDate(c.due_date, i18n.language)}</td>
              <td><Badge value={c.priority} /></td>
            </tr>
          ))}
        </tbody>
      </table>
    </div>
  )
}

export function Dashboard() {
  const { t } = useTranslation()
  const [metrics, setMetrics] = useState(null)
  const [cases, setCases] = useState([])
  const [audit, setAudit] = useState([])
  const [hotspots, setHotspots] = useState([])
  const [loading, setLoading] = useState(true)
  const [error, setError] = useState('')

  useEffect(() => {
    setLoading(true)
    Promise.all([
      opsApi.metrics().catch(() => null),
      grievancesApi.list({ limit: 100 }).catch(() => []),
      opsApi.auditLogs({ limit: 8 }).catch(() => []),
      opsApi.hotspots(5).catch(() => []),
    ])
      .then(([m, g, a, h]) => {
        setMetrics(m)
        setCases(g)
        setAudit(a)
        setHotspots(h)
      })
      .catch(err => setError(err?.detail || 'Failed to load dashboard.'))
      .finally(() => setLoading(false))
  }, [])

  if (loading) return <div className="empty"><Loader2 size={18} className="spin inline-icon" /> {t('loading')}</div>
  if (error) return <div className="warning">{error}</div>

  const open = cases.filter(c => !['RESOLVED', 'CLOSED'].includes(c.status))
  const stats = [
    ['openCount', metrics?.total_grievances ?? open.length, Files],
    ['pending', metrics?.human_review_pending ?? open.filter(c => c.human_review_required).length, Clock],
    ['workOrders', metrics?.work_orders_created ?? 0, CheckCircle2],
    ['risk', metrics?.sla_breach_count ?? open.filter(c => c.sla_risk === 'OVERDUE').length, AlertTriangle],
  ]

  const deptCounts = {}
  for (const c of open) {
    const key = c.department_assigned || c.department_id || 'Unassigned'
    deptCounts[key] = (deptCounts[key] || 0) + 1
  }
  const topDepts = Object.entries(deptCounts).sort((a, b) => b[1] - a[1]).slice(0, 6)

  return (
    <>
      <PageTitle eyebrow={t('overview')} title={t('dashboard')} />
      <div className="stat-grid">
        {stats.map(([k, v, Icon]) => (
          <div className="stat-card" key={k}>
            <span className="step-icon"><Icon size={20} /></span>
            <strong>{v}</strong>
            <small>{t(k)}</small>
          </div>
        ))}
      </div>

      <div className="two-col">
        <section className="panel stack">
          <h2>{t('workload')}</h2>
          {topDepts.length ? topDepts.map(([name, n]) => (
            <div className="bar-row" key={name}>
              <div><span>{name}</span><strong>{n}</strong></div>
              <div className="bar-track"><i style={{ width: (n / Math.max(open.length, 1) * 100) + '%' }} /></div>
            </div>
          )) : <Empty />}
        </section>

        <section className="panel stack">
          <h2>{t('activity')}</h2>
          {audit.length ? audit.slice(0, 5).map(a => (
            <div className="detail-line" key={a.event_id}>
              <span>{a.action.replace(/_/g, ' ')}</span>
              <CaseLink c={a.grievance_id} />
            </div>
          )) : <Empty />}
          <h2>{t('recurring')}</h2>
          {hotspots[0] ? (
            <p>{hotspots[0].locality}, {hotspots[0].taluka} — {hotspots[0].total_cases} cases ({hotspots[0].overdue_cases} overdue)</p>
          ) : <p>{t('empty')}</p>}
          <Link className="text-link" to="/officer/hotspots">{t('hotspots')} <ArrowUpRight size={16} /></Link>
        </section>
      </div>

      <section className="panel stack">
        <div className="section-heading">
          <h2>{t('attention')}</h2>
          <Link className="text-link" to="/officer/all">{t('allCases')} <ArrowUpRight size={16} /></Link>
        </div>
        <CaseTable records={open.filter(c => c.human_review_required || c.priority === 'HIGH' || c.priority === 'CRITICAL' || c.sla_risk === 'OVERDUE').slice(0, 8)} />
      </section>
    </>
  )
}

export function OfficerList({ kind = 'all' }) {
  const { t } = useTranslation()
  const [cases, setCases] = useState([])
  const [historyRows, setHistoryRows] = useState([])
  const [viewMode, setViewMode] = useState('live')
  const [loading, setLoading] = useState(true)
  const [historyLoading, setHistoryLoading] = useState(false)
  const [error, setError] = useState('')
  const [query, setQuery] = useState('')
  const [status, setStatus] = useState('all')
  const [cat, setCat] = useState('all')
  const [page, setPage] = useState(0)

  useEffect(() => {
    setLoading(true)
    grievancesApi.list({ limit: 200 })
      .then(setCases)
      .catch(err => setError(err?.detail || 'Failed to load cases.'))
      .finally(() => setLoading(false))
  }, [kind])

  useEffect(() => {
    if (kind !== 'all' || viewMode !== 'history' || historyRows.length > 0) return
    setHistoryLoading(true)
    catalogApi.listHistory({ limit: 1000 })
      .then(setHistoryRows)
      .catch(err => setError(err?.detail || 'Failed to load historical records.'))
      .finally(() => setHistoryLoading(false))
  }, [kind, viewMode, historyRows.length])

  const title = { all: 'allCases', pending: 'pending', high: 'high', sensitive: 'sensitive', predictions: 'predictions' }[kind]
  const uniqueStatuses = ['all', ...new Set(cases.map(c => c.status).filter(Boolean))]
  const uniqueCats = ['all', ...new Set((viewMode === 'history' && kind === 'all' ? historyRows : cases).map(c => c.category_id).filter(Boolean))]

  const records = cases.filter(c =>
    (kind === 'all'
      || (kind === 'pending' && (c.human_review_required || ['HUMAN_REVIEW_REQUIRED', 'CONFIRMED', 'DRAFT'].includes(c.status)))
      || (kind === 'high' && ['HIGH', 'CRITICAL'].includes(String(c.priority).toUpperCase()))
      || (kind === 'sensitive' && (c.sensitive || c.identity_hiding))
      || (kind === 'predictions' && ['AT_RISK', 'OVERDUE'].includes(String(c.sla_risk).toUpperCase())))
    && (status === 'all' || c.status === status)
    && (cat === 'all' || c.category_id === cat)
    && [c.grievance_id, description(c, t), location(c, t), c.department_assigned || '']
      .join(' ')
      .toLowerCase()
      .includes(query.toLowerCase()),
  )

  const filteredHistory = historyRows.filter(h =>
    (cat === 'all' || h.category_id === cat)
    && [h.grievance_id, h.complaint_text, h.subcategory, h.broad_location_taluka, h.broad_location_locality, h.department_id]
      .join(' ')
      .toLowerCase()
      .includes(query.toLowerCase()),
  )
  const pageSize = 50
  const pagedHistory = filteredHistory.slice(page * pageSize, (page + 1) * pageSize)

  return (
    <>
      <PageTitle eyebrow={t(kind === 'predictions' ? 'intelligence' : 'grievances')} title={t(title)} />
      {kind === 'all' && (
        <div className="tabs" style={{ marginBottom: 16 }}>
          <button className={viewMode === 'live' ? 'selected' : ''} onClick={() => { setViewMode('live'); setCat('all'); setPage(0) }}>
            Live grievances ({cases.length})
          </button>
          <button className={viewMode === 'history' ? 'selected' : ''} onClick={() => { setViewMode('history'); setCat('all'); setPage(0) }}>
            Historical dataset ({historyRows.length || 800} CSV)
          </button>
        </div>
      )}
      <div className="panel stack">
        <div className="toolbar">
          <Field label={t('search')}><input value={query} onChange={e => { setQuery(e.target.value); setPage(0) }} placeholder={t('searchHint')} /></Field>
          {viewMode === 'live' && (
            <Field label={t('status')}>
              <select value={status} onChange={e => setStatus(e.target.value)}>
                {uniqueStatuses.map(s => <option key={s} value={s}>{s === 'all' ? t('all') : s.replace(/_/g, ' ')}</option>)}
              </select>
            </Field>
          )}
          <Field label={t('category')}>
            <select value={cat} onChange={e => { setCat(e.target.value); setPage(0) }}>
              {uniqueCats.map(c => <option key={c} value={c}>{c === 'all' ? t('all') : c}</option>)}
            </select>
          </Field>
        </div>
        {kind === 'all' && viewMode === 'history' ? (
          historyLoading ? (
            <div className="empty"><Loader2 size={18} className="spin inline-icon" /> {t('loading')}</div>
          ) : (
            <>
              <div className="detail-line">
                <small>Showing {pagedHistory.length} of {filteredHistory.length} historical dataset rows (sensitive text redacted for safety).</small>
                <div className="button-row">
                  <Button variant="secondary" disabled={page === 0} onClick={() => setPage(p => Math.max(0, p - 1))}>Prev</Button>
                  <small>Page {page + 1} / {Math.max(1, Math.ceil(filteredHistory.length / pageSize))}</small>
                  <Button variant="secondary" disabled={(page + 1) * pageSize >= filteredHistory.length} onClick={() => setPage(p => p + 1)}>Next</Button>
                </div>
              </div>
              <div className="table-wrap">
                <table>
                  <thead><tr><th>ID</th><th>Description</th><th>Category</th><th>Dept</th><th>Taluka / Locality</th><th>Date</th><th>Status</th><th>Priority</th></tr></thead>
                  <tbody>
                    {pagedHistory.map(h => (
                      <tr key={h.grievance_id}>
                        <td><strong>{h.grievance_id}</strong></td>
                        <td>{h.complaint_text}</td>
                        <td>{h.category_id}</td>
                        <td>{h.department_id}</td>
                        <td>{h.broad_location_locality}, {h.broad_location_taluka}</td>
                        <td>{h.submission_date}</td>
                        <td><Badge value={h.status} /></td>
                        <td><Badge value={h.priority} /></td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>
            </>
          )
        ) : (
          loading ? <div className="empty"><Loader2 size={18} className="spin inline-icon" /> {t('loading')}</div> : error ? <p className="error">{error}</p> : <CaseTable records={records} />
        )}
      </div>
    </>
  )
}

export function CaseReview() {
  const { id } = useParams()
  const { t, i18n } = useTranslation()
  const { setNotice } = useStore()
  const { role } = useAuth()
  const canAct = role === 'officer' || role === 'admin'

  const [g, setG] = useState(null)
  const [audit, setAudit] = useState([])
  const [dups, setDups] = useState([])
  const [assignments, setAssignments] = useState([])
  const [depts, setDepts] = useState([])
  const [reviewItem, setReviewItem] = useState(null)
  const [loading, setLoading] = useState(true)
  const [error, setError] = useState('')
  const [translated, setTranslated] = useState(null)
  const [modal, setModal] = useState('')
  const [targetDept, setTargetDept] = useState('')
  const [note, setNote] = useState('')
  const [busy, setBusy] = useState(false)

  const load = useCallback(async () => {
    setLoading(true)
    setError('')
    try {
      const [detail, logs, dupList, asgList, deptList, queue] = await Promise.all([
        grievancesApi.get(id),
        grievancesApi.audit(id).catch(() => []),
        grievancesApi.duplicates(id).catch(() => []),
        grievancesApi.listAssignments(id).catch(() => []),
        catalogApi.listDepartments().catch(() => []),
        reviewApi.list('PENDING').catch(() => []),
      ])
      setG(detail)
      setAudit(logs)
      setDups(dupList)
      setAssignments(asgList)
      setDepts(deptList)
      setTargetDept(detail.department_id || '')
      setReviewItem(queue.find(q => q.grievance_id === id) || null)
    } catch (err) {
      setError(err?.detail || 'Unable to load grievance.')
    } finally {
      setLoading(false)
    }
  }, [id])

  useEffect(() => { load() }, [load])

  async function translateText() {
    if (!g?.original_text || g.redacted_for_viewer) return
    try {
      const res = await aiApi.translate({
        text: g.original_text,
        target_language: i18n.language || 'en',
        source_language: g.language || undefined,
        grievance_id: g.grievance_id,
      })
      setTranslated(res)
    } catch (err) {
      setNotice(err?.detail || t('translationUnavailable'))
    }
  }

  async function handleApprove() {
    setBusy(true)
    try {
      if (reviewItem) {
        await reviewApi.act(reviewItem.id, {
          action: 'APPROVE',
          decision_summary: 'Officer approved routing and created work order.',
          department_id: g.department_id || undefined,
        })
      } else {
        await workOrdersApi.create({ grievance_id: g.grievance_id, department_id: g.department_id || undefined })
      }
      setNotice(t('approvedEvent'))
      load()
    } catch (err) {
      setNotice(err?.detail || err?.message || 'Action failed.')
    } finally {
      setBusy(false)
    }
  }

  async function handleModalSubmit(e) {
    e.preventDefault()
    if (!note.trim()) return
    setBusy(true)
    try {
      if (modal === 'override') {
        if (reviewItem) {
          await reviewApi.act(reviewItem.id, {
            action: 'OVERRIDE',
            decision_summary: note.trim(),
            department_id: targetDept || undefined,
          })
        } else if (targetDept) {
          await grievancesApi.assign(g.grievance_id, { department_id: targetDept, note: note.trim() })
        }
        setNotice(t('overrideSaved'))
      } else if (modal === 'support') {
        await grievancesApi.addSupportingDept(g.grievance_id, { department_id: targetDept, note: note.trim() })
        setNotice('Supporting department added.')
      } else if (modal === 'resolve') {
        await grievancesApi.updateStatus(g.grievance_id, { status: 'RESOLVED', note: note.trim() })
        setNotice('Grievance resolved.')
      } else if (modal === 'request_info' && reviewItem) {
        await reviewApi.act(reviewItem.id, { action: 'REQUEST_INFO', decision_summary: note.trim() })
        setNotice('Clarification requested.')
      }
      setModal('')
      setNote('')
      load()
    } catch (err) {
      setNotice(err?.detail || err?.message || 'Action failed.')
    } finally {
      setBusy(false)
    }
  }

  if (loading) return <div className="empty"><Loader2 size={18} className="spin inline-icon" /> {t('loading')}</div>
  if (error || !g) return <div className="warning">{error || t('empty')}</div>

  return (
    <>
      <PageTitle eyebrow={g.grievance_id} title={t('review')}><Badge value={g.status} /></PageTitle>

      {g.sensitive && (
        <div className="warning" style={{ marginBottom: 16 }}>
          <Lock size={18} />
          <span>{t('sensitiveRoutingNotice')}</span>
        </div>
      )}

      <div className="two-col">
        <section className="panel stack">
          <h2>{t('original')}</h2>
          <p className="long-text">{g.redacted_for_viewer ? t('sensitiveNote') : g.original_text}</p>
          <div className="detail-line"><strong>{t('location')}</strong><span>{location(g, t)}</span></div>
          <h3>{t('translation')}</h3>
          {translated ? (
            <p>{translated.translated_text} <small>({translated.translation_mode})</small></p>
          ) : (
            !g.redacted_for_viewer && (
              <Button variant="secondary" onClick={translateText}>
                <Languages size={15} />{t('translateAction')} ({i18n.language.toUpperCase()})
              </Button>
            )
          )}
          <h3>{t('summary')}</h3>
          <p>{g.redacted_for_viewer ? t('sensitiveNote') : g.description}</p>
        </section>

        <section className="panel stack">
          <h2>{t('suggested')}</h2>
          <div className="detail-line"><strong>{t('category')}</strong><span>{g.category_id || '—'} {g.subcategory ? `· ${g.subcategory}` : ''}</span></div>
          <div className="detail-line"><strong>{t('department')}</strong><span>{g.department_assigned || g.department_id || '—'}</span></div>
          <div className="detail-line"><strong>{t('priority')}</strong><Badge value={g.priority} /></div>
          <div className="detail-line"><strong>{t('confidenceLabel')}</strong><span><Badge value={g.confidence_level} /> {typeof g.confidence === 'number' ? `${Math.round(g.confidence * 100)}%` : ''}</span></div>
          <div className="detail-line"><strong>{t('sla')}</strong><span>{formatDate(g.due_date, i18n.language)} · <Badge value={g.sla_risk || 'ON_TRACK'} /></span></div>
          <div className="detail-line"><strong>{t('policyDecision')}</strong><span>{g.policy_reason || g.policy_decision}</span></div>
          {canAct && (
            <div className="button-row">
              <Button disabled={busy} onClick={handleApprove}><CheckCircle2 size={17} />{reviewItem ? t('approve') : t('createWorkOrder')}</Button>
              <Button variant="secondary" onClick={() => { setTargetDept(g.department_id || ''); setNote(''); setModal('override') }}>{t('override')}</Button>
              <Button variant="secondary" onClick={() => { setTargetDept(''); setNote(''); setModal('support') }}>{t('addSupportingDept')}</Button>
              {reviewItem && <Button variant="ghost" onClick={() => { setNote(''); setModal('request_info') }}>{t('requestInfo')}</Button>}
              <Button variant="secondary" disabled={Boolean(reviewItem)} onClick={() => { setNote(''); setModal('resolve') }}>{t('markResolved')}</Button>
            </div>
          )}
        </section>
      </div>

      <div className="two-col">
        <section className="panel stack">
          <h2>{t('duplicates')}</h2>
          {dups.length ? dups.map(d => (
            <div className="detail-line" key={d.id || d.related_grievance_id}>
              <span>{d.related_grievance_id} ({d.related_source_type})</span>
              <Badge value={d.alert_level} />
            </div>
          )) : <Empty />}
          <h3>{t('assignmentHistory')}</h3>
          {assignments.length ? assignments.map(a => (
            <div className="detail-line" key={a.id}>
              <span><strong>{a.department_id}</strong> ({a.assignment_role}) — {a.reason}</span>
              <small>{formatDate(a.created_at, i18n.language)}</small>
            </div>
          )) : <Empty />}
        </section>
        <section className="panel stack">
          <h2>{t('history')}</h2>
          <Timeline events={audit} />
        </section>
      </div>

      {modal && (
        <Modal title={modal === 'override' ? t('override') : modal === 'support' ? t('addSupportingDept') : modal === 'resolve' ? t('markResolved') : t('requestInfo')} onClose={() => setModal('')}>
          <form className="stack" onSubmit={handleModalSubmit}>
            {(modal === 'override' || modal === 'support') && (
              <Field label={t('department')}>
                <select required value={targetDept} onChange={e => setTargetDept(e.target.value)}>
                  <option value="">{t('select')}</option>
                  {depts.map(d => <option key={d.department_id} value={d.department_id}>{d.department_id} · {d.department_name}</option>)}
                </select>
              </Field>
            )}
            <Field label={t('note')}>
              <textarea required rows="3" value={note} onChange={e => setNote(e.target.value)} />
            </Field>
            <Button type="submit" disabled={busy}>{t('save')}</Button>
          </form>
        </Modal>
      )}
    </>
  )
}

export function Dependencies() {
  const { t, i18n } = useTranslation()
  const { setNotice } = useStore()
  const { role } = useAuth()
  const [cases, setCases] = useState([])
  const [selectedId, setSelectedId] = useState('')
  const [assignments, setAssignments] = useState([])
  const [workOrders, setWorkOrders] = useState([])
  const [caps, setCaps] = useState([])
  const [depts, setDepts] = useState([])
  const [addDept, setAddDept] = useState('')
  const [reason, setReason] = useState('')
  const [dag, setDag] = useState(null)
  const [newTask, setNewTask] = useState({ title: '', department_id: '' })
  const [newEdge, setNewEdge] = useState({ task_id: '', depends_on_task_id: '' })

  useEffect(() => {
    Promise.all([
      grievancesApi.list({ limit: 100 }).catch(() => []),
      catalogApi.listDepartments().catch(() => []),
      catalogApi.listCapabilities().catch(() => []),
    ]).then(([g, d, c]) => {
      setCases(g)
      setDepts(d)
      setCaps(c)
      if (g[0]?.grievance_id) setSelectedId(g[0].grievance_id)
    })
  }, [])

  const loadCase = useCallback((gid) => {
    if (!gid) return
    Promise.all([
      grievancesApi.listAssignments(gid).catch(() => []),
      workOrdersApi.list({ grievance_id: gid }).catch(() => []),
      extensionsApi.getTasks(gid).catch(() => null),
    ]).then(([a, w, d]) => {
      setAssignments(a)
      setWorkOrders(w)
      setDag(d)
    })
  }, [])

  async function handleCreateTask(e) {
    e.preventDefault()
    if (!selectedId || !newTask.title.trim() || !newTask.department_id) return
    try {
      await extensionsApi.createTask(selectedId, newTask)
      setNewTask({ title: '', department_id: '' })
      setNotice('DAG task created.')
      loadCase(selectedId)
    } catch (err) {
      setNotice(err?.detail || 'Failed to create task.')
    }
  }

  async function handleAddEdge(e) {
    e.preventDefault()
    if (!selectedId || !newEdge.task_id || !newEdge.depends_on_task_id) return
    try {
      await extensionsApi.addDependency(selectedId, newEdge)
      setNewEdge({ task_id: '', depends_on_task_id: '' })
      setNotice('Dependency added.')
      loadCase(selectedId)
    } catch (err) {
      setNotice(err?.detail || 'Cycle or invalid dependency rejected.')
    }
  }

  async function handleCompleteTask(tid) {
    try {
      const updated = await extensionsApi.completeTask(tid, 'Completed in Officer Portal')
      setDag(updated)
      setNotice('Task marked completed.')
    } catch (err) {
      setNotice(err?.detail || 'Task blocked by upstream dependencies.')
    }
  }

  useEffect(() => { loadCase(selectedId) }, [selectedId, loadCase])

  async function addSupport(e) {
    e.preventDefault()
    if (!selectedId || !addDept) return
    try {
      await grievancesApi.addSupportingDept(selectedId, { department_id: addDept, note: reason.trim() || 'Multi-department coordination' })
      setNotice('Supporting department added.')
      setAddDept('')
      setReason('')
      loadCase(selectedId)
    } catch (err) {
      setNotice(err?.detail || 'Cannot add department.')
    }
  }

  return (
    <>
      <PageTitle eyebrow={t('operations')} title={t('dependencies')} />
      <section className="panel stack">
        <Field label={t('chooseCase')}>
          <select value={selectedId} onChange={e => setSelectedId(e.target.value)}>
            {cases.map(c => <option key={c.grievance_id} value={c.grievance_id}>{c.grievance_id} · {c.department_id || '—'}</option>)}
          </select>
        </Field>
        <h3>{t('assignmentHistory')}</h3>
        {assignments.length ? assignments.map(a => (
          <div className="detail-line" key={a.id}>
            <span><strong>{a.department_id}</strong> ({a.assignment_role}) · {a.reason}</span>
            <Badge value={a.is_active ? 'active' : 'inactive'} />
          </div>
        )) : <Empty />}

        <h3>{t('workOrders')}</h3>
        {workOrders.length ? workOrders.map(w => (
          <div className="detail-line" key={w.work_order_id}>
            <span><strong>{w.work_order_id}</strong> · {w.department_id} · {w.summary}</span>
            <small>{formatDate(w.created_at, i18n.language)}</small>
          </div>
        )) : <Empty />}

        {(role === 'officer' || role === 'admin') && selectedId && (
          <form className="toolbar" onSubmit={addSupport}>
            <Field label={t('addSupportingDept')}>
              <select required value={addDept} onChange={e => setAddDept(e.target.value)}>
                <option value="">{t('select')}</option>
                {depts.map(d => <option key={d.department_id} value={d.department_id}>{d.department_id} · {d.department_name}</option>)}
              </select>
            </Field>
            <Field label={t('note')}><input value={reason} onChange={e => setReason(e.target.value)} /></Field>
            <Button type="submit"><Plus size={16} />{t('save')}</Button>
          </form>
        )}
      </section>

      <section className="panel stack">
        <h2>Task DAG &amp; Loop Detection {dag ? `(${dag.progress_pct}% complete)` : ''}</h2>
        {dag?.handoff_loop?.loop_detected && (
          <div className="warning"><AlertTriangle size={18} /><span>Repeated department hand-off loop detected: {dag.handoff_loop.sequence.join(' → ')}</span></div>
        )}
        {dag?.tasks?.length ? dag.tasks.map(tk => (
          <div className="detail-line" key={tk.task_id}>
            <span><strong>{tk.title}</strong> ({tk.department_id}) · {tk.task_id}{tk.depends_on?.length ? ` · waits on ${tk.depends_on.join(', ')}` : ''}</span>
            <div className="button-row">
              <Badge value={tk.status} />
              {(role === 'officer' || role === 'admin') && tk.status !== 'COMPLETED' && (
                <Button variant="secondary" disabled={tk.status === 'BLOCKED'} onClick={() => handleCompleteTask(tk.task_id)}>{t('markComplete')}</Button>
              )}
            </div>
          </div>
        )) : <Empty />}
        {(role === 'officer' || role === 'admin') && selectedId && (
          <>
            <form className="toolbar" onSubmit={handleCreateTask}>
              <Field label="New task title"><input required value={newTask.title} onChange={e => setNewTask(s => ({ ...s, title: e.target.value }))} placeholder="Inspect valve" /></Field>
              <Field label={t('department')}>
                <select required value={newTask.department_id} onChange={e => setNewTask(s => ({ ...s, department_id: e.target.value }))}>
                  <option value="">{t('select')}</option>
                  {depts.map(d => <option key={d.department_id} value={d.department_id}>{d.department_id}</option>)}
                </select>
              </Field>
              <Button type="submit"><Plus size={16} />Add task</Button>
            </form>
            {dag?.tasks?.length >= 2 && (
              <form className="toolbar" onSubmit={handleAddEdge}>
                <Field label="Task">
                  <select required value={newEdge.task_id} onChange={e => setNewEdge(s => ({ ...s, task_id: e.target.value }))}>
                    <option value="">{t('select')}</option>
                    {dag.tasks.map(tk => <option key={tk.task_id} value={tk.task_id}>{tk.task_id} · {tk.title}</option>)}
                  </select>
                </Field>
                <Field label="Depends on">
                  <select required value={newEdge.depends_on_task_id} onChange={e => setNewEdge(s => ({ ...s, depends_on_task_id: e.target.value }))}>
                    <option value="">{t('select')}</option>
                    {dag.tasks.map(tk => <option key={tk.task_id} value={tk.task_id}>{tk.task_id} · {tk.title}</option>)}
                  </select>
                </Field>
                <Button type="submit" variant="secondary">Link dependency</Button>
              </form>
            )}
          </>
        )}
      </section>

      <section className="panel stack">
        <h2>{t('departmentCapabilities')}</h2>
        {caps.length ? (
          <div className="table-wrap">
            <table>
              <thead><tr><th>{t('department')}</th><th>{t('category')}</th><th>Role</th></tr></thead>
              <tbody>{caps.map(c => <tr key={c.id}><td>{c.department_id}</td><td>{c.category_id}</td><td><Badge value={c.role_type} /></td></tr>)}</tbody>
            </table>
          </div>
        ) : <Empty />}
      </section>
    </>
  )
}

export function Evidence() {
  const { t, i18n } = useTranslation()
  const { setNotice } = useStore()
  const [cases, setCases] = useState([])
  const [selectedId, setSelectedId] = useState('')
  const [files, setFiles] = useState([])
  const [urls, setUrls] = useState({})
  const [uploading, setUploading] = useState(false)
  const [verifications, setVerifications] = useState([])

  useEffect(() => {
    grievancesApi.list({ limit: 100 })
      .then(g => {
        setCases(g)
        if (g[0]?.grievance_id) setSelectedId(g[0].grievance_id)
      })
      .catch(() => {})
  }, [])

  const loadFiles = useCallback(async (gid) => {
    if (!gid) return
    const [list, vers] = await Promise.all([
      grievancesApi.listAttachments(gid).catch(() => []),
      extensionsApi.listVerifications(gid).catch(() => []),
    ])
    setFiles(list)
    setVerifications(vers)
    const created = {}
    for (const f of list) {
      if (!f.redacted_for_viewer && f.mime_type?.startsWith('image/')) {
        try {
          const blob = await grievancesApi.fetchAttachmentBlob(gid, f.id)
          created[f.id] = URL.createObjectURL(blob)
        } catch { /* ignore */ }
      }
    }
    setUrls(prev => {
      Object.values(prev).forEach(u => URL.revokeObjectURL(u))
      return created
    })
  }, [])

  useEffect(() => {
    loadFiles(selectedId)
    return () => {}
  }, [selectedId, loadFiles])

  async function uploadAfter(e) {
    const file = e.target.files?.[0]
    if (!file || !selectedId) return
    setUploading(true)
    try {
      await grievancesApi.uploadAttachment(selectedId, file, { evidence_role: 'after' })
      setNotice(t('evidenceUploaded'))
      loadFiles(selectedId)
    } catch (err) {
      setNotice(err?.detail || 'Upload failed.')
    } finally {
      setUploading(false)
      e.target.value = ''
    }
  }

  return (
    <>
      <PageTitle eyebrow={t('operations')} title={t('verification')} />
      <section className="panel stack">
        <Field label={t('chooseCase')}>
          <select value={selectedId} onChange={e => setSelectedId(e.target.value)}>
            {cases.map(c => <option key={c.grievance_id} value={c.grievance_id}>{c.grievance_id} · {c.category_id || '—'}</option>)}
          </select>
        </Field>
        <div className="evidence-grid">
          {files.length ? files.map(f => (
            <div className="evidence-frame" key={f.id}>
              <strong>{f.evidence_role} · {f.filename}</strong>
              {urls[f.id] ? <img src={urls[f.id]} alt={f.filename} /> : <div className="empty">{f.redacted_for_viewer ? t('sensitiveNote') : f.mime_type}</div>}
              <small>{formatDate(f.created_at, i18n.language)} · {f.size_bytes ? `${Math.ceil(f.size_bytes / 1024)} KB` : ''}</small>
              {!f.redacted_for_viewer && urls[f.id] && (
                <a className="btn btn-secondary" href={urls[f.id]} download={f.filename}><Download size={15} />{t('download')}</a>
              )}
            </div>
          )) : <Empty text={t('noImage')} />}
        </div>
        <Field label={t('uploadAfterEvidence')}>
          <input type="file" accept="image/*,.pdf" disabled={uploading} onChange={uploadAfter} />
        </Field>
        <div className="button-row">
          <Button variant="secondary" disabled={!selectedId || !files.length} onClick={async () => {
            try {
              const v = await extensionsApi.verifyEvidence(selectedId)
              setNotice(`Verification verdict: ${v.verdict}`)
              loadFiles(selectedId)
            } catch (err) {
              setNotice(err?.detail || 'Verification failed.')
            }
          }}>Run anti-spoofing check</Button>
        </div>
        {verifications.length > 0 && verifications.map(v => (
          <div className="detail-line" key={v.id}>
            <span><strong>{v.id}</strong> · flags: {v.flags?.join(', ') || 'none'}{v.gps_distance_km != null ? ` · GPS ${v.gps_distance_km} km` : ''}</span>
            <Badge value={v.verdict} />
          </div>
        ))}
      </section>
    </>
  )
}

export function Escalations() {
  const { t, i18n } = useTranslation()
  const { setNotice } = useStore()
  const { role } = useAuth()
  const [items, setItems] = useState([])
  const [selected, setSelected] = useState(null)
  const [note, setNote] = useState('')

  const load = useCallback(() => {
    reviewApi.list('ALL').then(setItems).catch(() => setItems([]))
  }, [])

  useEffect(() => { load() }, [load])

  async function escalate(e) {
    e.preventDefault()
    if (!selected || !note.trim()) return
    try {
      await extensionsApi.escalate(selected.grievance_id, { reason: note.trim() })
      setNotice(t('escalatedEvent'))
      setSelected(null)
      setNote('')
      load()
    } catch (err) {
      setNotice(err?.detail || 'Escalation failed.')
    }
  }

  return (
    <>
      <PageTitle eyebrow={t('operations')} title={t('escalations')} />
      <section className="panel stack">
        {items.length ? (
          <div className="table-wrap">
            <table>
              <thead><tr><th>ID</th><th>{t('reference')}</th><th>{t('priority')}</th><th>{t('status')}</th><th>{t('reason')}</th><th></th></tr></thead>
              <tbody>
                {items.map(it => (
                  <tr key={it.id}>
                    <td>{it.id}</td>
                    <td><CaseLink c={it.grievance_id} /></td>
                    <td><Badge value={it.priority} /></td>
                    <td><Badge value={it.review_status} /></td>
                    <td>{it.reason}</td>
                    <td>
                      {(role === 'officer' || role === 'admin') && it.review_status === 'PENDING' && (
                        <Button variant="secondary" onClick={() => { setSelected(it); setNote('') }}>{t('escalate')}</Button>
                      )}
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        ) : <Empty />}
      </section>
      {selected && (
        <Modal title={`${t('escalate')} · ${selected.grievance_id}`} onClose={() => setSelected(null)}>
          <form className="stack" onSubmit={escalate}>
            <Field label={t('explanation')}><textarea required value={note} onChange={e => setNote(e.target.value)} /></Field>
            <Button type="submit">{t('save')}</Button>
          </form>
        </Modal>
      )}
    </>
  )
}

export function Hotspots() {
  const { t } = useTranslation()
  const [hotspots, setHotspots] = useState([])
  const [incidents, setIncidents] = useState([])
  const [recurring, setRecurring] = useState(null)
  const [loading, setLoading] = useState(true)
  const [error, setError] = useState('')
  const [area, setArea] = useState(-1)

  useEffect(() => {
    setLoading(true)
    setError('')
    Promise.all([
      opsApi.hotspots(20),
      opsApi.incidents().catch(() => []),
      extensionsApi.recurringAnalytics().catch(() => null),
    ])
      .then(([h, inc, rec]) => {
        setHotspots(Array.isArray(h) ? h : [])
        setIncidents(Array.isArray(inc) ? inc : [])
        setRecurring(rec)
      })
      .catch(err => setError(err?.detail || 'Failed to load hotspot analytics.'))
      .finally(() => setLoading(false))
  }, [])

  return (
    <>
      <PageTitle eyebrow={t('intelligence')} title={t('hotspots')} />
      {error && <div className="form-message" role="alert">{error}</div>}
      <div className="two-col">
        <section className="panel stack">
          <h2>{t('map')} · Nanded District</h2>
          <HotspotMap
            hotspots={hotspots}
            recurringAreas={recurring?.by_area || []}
            selectedIndex={area}
            onSelect={setArea}
          />
          {loading ? (
            <p><Loader2 size={15} className="spin inline-icon" /> Loading hotspots…</p>
          ) : hotspots.length ? hotspots.slice(0, 10).map((h, i) => (
            <div
              className="detail-line"
              key={`${h.taluka}-${h.locality}-${h.category_id}-${i}`}
              style={{ cursor: 'pointer', background: area === i ? '#f2eaf5' : undefined, borderRadius: 6, padding: '6px 8px' }}
              onClick={() => setArea(i)}
            >
              <span><strong>{h.locality}, {h.taluka}</strong> · {h.category_id}</span>
              <span>{h.total_cases} total / {h.overdue_cases} overdue <Badge value={h.hotspot_risk} /></span>
            </div>
          )) : <Empty />}
        </section>
        <section className="panel stack">
          <h2>{t('incident')}</h2>
          {incidents.length ? incidents.map(inc => (
            <div className="incident-group" key={inc.incident_cluster_id}>
              <strong>{inc.incident_cluster_id} · {inc.highest_alert_level}</strong>
              <small>{inc.category_id || '—'} · {inc.locality || ''}, {inc.taluka || ''}</small>
              <div className="button-row">{inc.linked_grievance_ids.map(gid => <CaseLink key={gid} c={gid} />)}</div>
            </div>
          )) : <Empty text="No duplicate incident clusters linked yet. Submit a repeated complaint to create an INC cluster." />}
        </section>
      </div>
      {recurring && (
        <section className="panel stack" style={{ marginTop: 16 }}>
          <h2>Recurring Root-Cause Analytics ({recurring.total_analyzed_public_records} public records · {recurring.duplicate_link_count} duplicate links)</h2>
          <div className="three-col" style={{ display: 'grid', gridTemplateColumns: 'repeat(auto-fit, minmax(220px, 1fr))', gap: 16 }}>
            <div className="stack-sm">
              <h3>Top areas</h3>
              {recurring.by_area?.slice(0, 6).map(a => (
                <div className="detail-line" key={a.area}><span>{a.area}</span><strong>{a.count}</strong></div>
              ))}
            </div>
            <div className="stack-sm">
              <h3>By department</h3>
              {recurring.by_department?.slice(0, 6).map(d => (
                <div className="detail-line" key={d.department_id}><span>{d.department_id}</span><strong>{d.count}</strong></div>
              ))}
            </div>
            <div className="stack-sm">
              <h3>By category</h3>
              {recurring.by_category?.slice(0, 6).map(c => (
                <div className="detail-line" key={c.category_id}><span>{c.category_id}</span><strong>{c.count}</strong></div>
              ))}
            </div>
          </div>
          {recurring.recurring_infrastructure_issues?.length > 0 && (
            <div className="stack-sm">
              <h3>Recurring infrastructure issues</h3>
              {recurring.recurring_infrastructure_issues.slice(0, 6).map((iss, idx) => (
                <div className="detail-line" key={idx}><span>{iss.taluka} · {iss.category_id}</span><strong>{iss.count}</strong></div>
              ))}
            </div>
          )}
        </section>
      )}
    </>
  )
}

export function Policy() {
  const { t } = useTranslation()
  const { isAdmin } = useAuth()
  const { setNotice } = useStore()
  const [tab, setTab] = useState('departments')
  const [depts, setDepts] = useState([])
  const [cats, setCats] = useState([])
  const [caps, setCaps] = useState([])
  const [snapshots, setSnapshots] = useState([])
  const [newDept, setNewDept] = useState({ department_id: '', department_name: '', service_scope: '' })
  const [newCat, setNewCat] = useState({ category_id: '', category: '', subcategory: '', responsible_department_id: '', sla_days: 5, sensitive: false })
  const [newCap, setNewCap] = useState({ department_id: '', category_id: '', role_type: 'SUPPORTING' })

  const load = useCallback(() => {
    Promise.all([
      catalogApi.listDepartments(true).catch(() => []),
      catalogApi.listCategories(true).catch(() => []),
      catalogApi.listCapabilities().catch(() => []),
      extensionsApi.listPolicies().catch(() => []),
    ]).then(([d, c, cap, snaps]) => {
      setDepts(d)
      setCats(c)
      setCaps(cap)
      setSnapshots(snaps)
    })
  }, [])

  useEffect(() => { load() }, [load])

  async function addDept(e) {
    e.preventDefault()
    try {
      await catalogApi.createDepartment(newDept)
      setNewDept({ department_id: '', department_name: '', service_scope: '' })
      setNotice('Department registered.')
      load()
    } catch (err) {
      setNotice(err?.detail || 'Failed to create department.')
    }
  }

  async function addCat(e) {
    e.preventDefault()
    try {
      await catalogApi.createCategory({ ...newCat, sla_days: Number(newCat.sla_days) })
      setNewCat({ category_id: '', category: '', subcategory: '', responsible_department_id: '', sla_days: 5, sensitive: false })
      setNotice('Category registered and AI cache refreshed.')
      load()
    } catch (err) {
      setNotice(err?.detail || 'Failed to create category.')
    }
  }

  async function addCap(e) {
    e.preventDefault()
    try {
      await catalogApi.createCapability(newCap)
      setNewCap({ department_id: '', category_id: '', role_type: 'SUPPORTING' })
      setNotice('Capability saved.')
      load()
    } catch (err) {
      setNotice(err?.detail || 'Failed to save capability.')
    }
  }

  return (
    <>
      <PageTitle eyebrow={t('administration')} title={t('policy')} />
      <div className="tabs" style={{ marginBottom: 16 }}>
        {[['departments', t('departmentsAdmin')], ['categories', t('categoriesAdmin')], ['capabilities', t('departmentCapabilities')], ['snapshots', 'Policy snapshots (V1–V4)']].map(([k, label]) => (
          <button key={k} className={tab === k ? 'selected' : ''} onClick={() => setTab(k)}>{label}</button>
        ))}
      </div>

      {tab === 'departments' && (
        <section className="panel stack">
          {isAdmin && (
            <form className="toolbar" onSubmit={addDept}>
              <Field label="ID"><input required placeholder="D099" value={newDept.department_id} onChange={e => setNewDept(s => ({ ...s, department_id: e.target.value }))} /></Field>
              <Field label={t('department')}><input required placeholder="EV Charging Dept" value={newDept.department_name} onChange={e => setNewDept(s => ({ ...s, department_name: e.target.value }))} /></Field>
              <Field label="Service scope"><input required placeholder="EV charging stations & power" value={newDept.service_scope} onChange={e => setNewDept(s => ({ ...s, service_scope: e.target.value }))} /></Field>
              <Button type="submit"><Plus size={16} />{t('save')}</Button>
            </form>
          )}
          <div className="table-wrap">
            <table>
              <thead><tr><th>ID</th><th>{t('department')}</th><th>Scope</th><th>Channel</th></tr></thead>
              <tbody>{depts.map(d => <tr key={d.department_id}><td>{d.department_id}</td><td>{d.department_name}</td><td>{d.service_scope}</td><td>{d.contact_channel}</td></tr>)}</tbody>
            </table>
          </div>
        </section>
      )}

      {tab === 'categories' && (
        <section className="panel stack">
          {isAdmin && (
            <form className="stack" onSubmit={addCat}>
              <div className="toolbar">
                <Field label="ID"><input required placeholder="C950" value={newCat.category_id} onChange={e => setNewCat(s => ({ ...s, category_id: e.target.value }))} /></Field>
                <Field label={t('category')}><input required placeholder="Energy" value={newCat.category} onChange={e => setNewCat(s => ({ ...s, category: e.target.value }))} /></Field>
                <Field label="Subcategory"><input required placeholder="EV Charging Fault" value={newCat.subcategory} onChange={e => setNewCat(s => ({ ...s, subcategory: e.target.value }))} /></Field>
                <Field label={t('department')}>
                  <select required value={newCat.responsible_department_id} onChange={e => setNewCat(s => ({ ...s, responsible_department_id: e.target.value }))}>
                    <option value="">{t('select')}</option>
                    {depts.map(d => <option key={d.department_id} value={d.department_id}>{d.department_id} · {d.department_name}</option>)}
                  </select>
                </Field>
                <Field label="SLA days"><input type="number" min={1} max={180} value={newCat.sla_days} onChange={e => setNewCat(s => ({ ...s, sla_days: e.target.value }))} /></Field>
              </div>
              <div className="button-row">
                <label className="check-inline"><input type="checkbox" checked={newCat.sensitive} onChange={e => setNewCat(s => ({ ...s, sensitive: e.target.checked }))} /> Sensitive / human-review mandatory</label>
                <Button type="submit"><Plus size={16} />{t('save')}</Button>
              </div>
            </form>
          )}
          <div className="table-wrap">
            <table>
              <thead><tr><th>ID</th><th>{t('category')}</th><th>Subcategory</th><th>{t('department')}</th><th>SLA</th><th>{t('sensitive')}</th></tr></thead>
              <tbody>
                {cats.map(c => (
                  <tr key={c.category_id}>
                    <td>{c.category_id}</td><td>{c.category}</td><td>{c.subcategory}</td>
                    <td>{c.responsible_department_id}</td><td>{c.sla_days}d</td>
                    <td>{c.sensitive ? <Badge value="high" /> : '—'}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        </section>
      )}

      {tab === 'capabilities' && (
        <section className="panel stack">
          {isAdmin && (
            <form className="toolbar" onSubmit={addCap}>
              <Field label={t('department')}>
                <select required value={newCap.department_id} onChange={e => setNewCap(s => ({ ...s, department_id: e.target.value }))}>
                  <option value="">{t('select')}</option>
                  {depts.map(d => <option key={d.department_id} value={d.department_id}>{d.department_id} · {d.department_name}</option>)}
                </select>
              </Field>
              <Field label={t('category')}>
                <select required value={newCap.category_id} onChange={e => setNewCap(s => ({ ...s, category_id: e.target.value }))}>
                  <option value="">{t('select')}</option>
                  {cats.map(c => <option key={c.category_id} value={c.category_id}>{c.category_id} · {c.subcategory}</option>)}
                </select>
              </Field>
              <Field label="Role">
                <select value={newCap.role_type} onChange={e => setNewCap(s => ({ ...s, role_type: e.target.value }))}>
                  <option value="SUPPORTING">SUPPORTING</option>
                  <option value="PRIMARY">PRIMARY</option>
                </select>
              </Field>
              <Button type="submit"><Plus size={16} />{t('save')}</Button>
            </form>
          )}
          {caps.length ? (
            <div className="table-wrap">
              <table>
                <thead><tr><th>{t('department')}</th><th>{t('category')}</th><th>Role</th></tr></thead>
                <tbody>{caps.map(c => <tr key={c.id}><td>{c.department_id}</td><td>{c.category_id}</td><td><Badge value={c.role_type} /></td></tr>)}</tbody>
              </table>
            </div>
          ) : <Empty />}
        </section>
      )}

      {tab === 'snapshots' && (
        <section className="panel stack">
          {snapshots.length ? snapshots.map(sn => (
            <div className="detail-line" key={sn.version}>
              <span><strong>{sn.version} · {sn.label}</strong><small>{sn.description} · SLA ×{sn.rules_json?.sla_multiplier ?? 1} · min conf {sn.rules_json?.auto_route_confidence_min ?? 0.85}</small></span>
              <div className="button-row">
                <Badge value={sn.is_active ? 'active' : 'inactive'} />
                {isAdmin && !sn.is_active && (
                  <Button variant="secondary" onClick={async () => {
                    try {
                      const updated = await extensionsApi.activatePolicy(sn.version)
                      setSnapshots(prev => prev.map(item => ({
                        ...item,
                        is_active: item.version === updated.version,
                        activated_by: item.version === updated.version ? updated.activated_by : item.activated_by,
                        activated_at: item.version === updated.version ? updated.activated_at : item.activated_at,
                      })))
                      setNotice(`Policy ${sn.version} activated live.`)
                    } catch (err) {
                      setNotice(err?.detail || 'Activation failed.')
                    }
                  }}>Activate</Button>
                )}
              </div>
            </div>
          )) : <Empty />}
        </section>
      )}
    </>
  )
}

export function UsersAdmin() {
  const { t, i18n } = useTranslation()
  const { setNotice } = useStore()
  const [users, setUsers] = useState([])
  const [depts, setDepts] = useState([])
  const [form, setForm] = useState({ full_name: '', email: '', password: '', role: 'officer', department_id: '' })

  const load = useCallback(() => {
    authApi.listUsers().then(setUsers).catch(() => {})
    catalogApi.listDepartments().then(setDepts).catch(() => {})
  }, [])

  useEffect(() => { load() }, [load])

  async function createUser(e) {
    e.preventDefault()
    try {
      await authApi.createOfficer({ ...form, department_id: form.department_id || null })
      setForm({ full_name: '', email: '', password: '', role: 'officer', department_id: '' })
      setNotice('Officer account created.')
      load()
    } catch (err) {
      setNotice(err?.detail || 'Failed to create account.')
    }
  }

  async function toggleActive(u) {
    try {
      await authApi.patchUser(u.user_id, { is_active: !u.is_active })
      load()
    } catch (err) {
      setNotice(err?.detail || 'Update failed.')
    }
  }

  return (
    <>
      <PageTitle eyebrow={t('administration')} title={t('usersAdmin')} />
      <section className="panel stack">
        <form className="toolbar" onSubmit={createUser}>
          <Field label={t('fullName')}><input required value={form.full_name} onChange={e => setForm(s => ({ ...s, full_name: e.target.value }))} /></Field>
          <Field label={t('emailLabel')}><input required type="email" value={form.email} onChange={e => setForm(s => ({ ...s, email: e.target.value }))} /></Field>
          <Field label={t('passwordLabel')}><input required type="password" minLength={8} value={form.password} onChange={e => setForm(s => ({ ...s, password: e.target.value }))} /></Field>
          <Field label="Role">
            <select value={form.role} onChange={e => setForm(s => ({ ...s, role: e.target.value }))}>
              <option value="officer">officer</option>
              <option value="officer_basic">officer_basic</option>
              <option value="admin">admin</option>
            </select>
          </Field>
          <Field label={t('department')}>
            <select value={form.department_id} onChange={e => setForm(s => ({ ...s, department_id: e.target.value }))}>
              <option value="">All</option>
              {depts.map(d => <option key={d.department_id} value={d.department_id}>{d.department_id}</option>)}
            </select>
          </Field>
          <Button type="submit"><Plus size={16} />{t('save')}</Button>
        </form>
        <div className="table-wrap">
          <table>
            <thead><tr><th>Name</th><th>Email</th><th>Role</th><th>{t('department')}</th><th>Status</th><th>Last login</th><th></th></tr></thead>
            <tbody>
              {users.map(u => (
                <tr key={u.user_id}>
                  <td>{u.full_name}</td><td>{u.email}</td><td>{u.role}</td><td>{u.department_id || '—'}</td>
                  <td><Badge value={u.is_active ? 'active' : 'inactive'} /></td>
                  <td>{formatDate(u.last_login_at, i18n.language)}</td>
                  <td><Button variant="secondary" onClick={() => toggleActive(u)}>{u.is_active ? 'Disable' : 'Enable'}</Button></td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      </section>
    </>
  )
}

export function Audit() {
  const { t, i18n } = useTranslation()
  const { isAdmin } = useAuth()
  const { setNotice } = useStore()
  const [tab, setTab] = useState('audit')
  const [logs, setLogs] = useState([])
  const [traces, setTraces] = useState([])
  const [notifs, setNotifs] = useState([])
  const [emails, setEmails] = useState([])
  const [emailStatus, setEmailStatus] = useState(null)
  const [secEvents, setSecEvents] = useState([])

  const loadEmails = useCallback(() => {
    emailNotifApi.list({ limit: 50 }).then(setEmails).catch(() => {})
    if (isAdmin) emailNotifApi.status().then(setEmailStatus).catch(() => {})
  }, [isAdmin])

  useEffect(() => {
    opsApi.auditLogs({ limit: 100 }).then(setLogs).catch(() => {})
    opsApi.traces(25).then(setTraces).catch(() => {})
    opsApi.notifications({ limit: 50 }).then(setNotifs).catch(() => {})
    extensionsApi.listSecurityEvents(50).then(setSecEvents).catch(() => {})
    loadEmails()
  }, [loadEmails])

  async function retryEmail(id) {
    try {
      const res = await emailNotifApi.retry(id)
      setNotice(`Retry result: ${res.delivery_status}`)
      loadEmails()
    } catch (err) {
      setNotice(err?.detail || 'Retry failed.')
    }
  }

  return (
    <>
      <PageTitle eyebrow={t('administration')} title={t('audit')} />
      <div className="tabs" style={{ marginBottom: 16 }}>
        <button className={tab === 'audit' ? 'selected' : ''} onClick={() => setTab('audit')}>{t('audit')}</button>
        <button className={tab === 'traces' ? 'selected' : ''} onClick={() => setTab('traces')}>Traces</button>
        <button className={tab === 'notifs' ? 'selected' : ''} onClick={() => setTab('notifs')}>Notifications</button>
        <button className={tab === 'emails' ? 'selected' : ''} onClick={() => setTab('emails')}>{t('emailNotifications')}</button>
        <button className={tab === 'security' ? 'selected' : ''} onClick={() => setTab('security')}>Security events</button>
      </div>
      <section className="panel stack">
        {tab === 'audit' && (logs.length ? logs.map(a => (
          <div className="detail-line" key={a.event_id}>
            <span><strong>{a.action}</strong> · {a.grievance_id} · {a.output_summary}</span>
            <small>{a.actor_name} · {formatDate(a.timestamp, i18n.language)}</small>
          </div>
        )) : <p>{t('noAudit')}</p>)}
        {tab === 'traces' && (traces.length ? traces.map(tr => (
          <div className="detail-line" key={tr.trace_id}>
            <span><strong>{tr.trace_id}</strong> · {tr.grievance_id || '—'} · {tr.spans?.length || 0} spans</span>
            <div className="button-row">
              <small>{formatDate(tr.timestamp, i18n.language)}</small>
              {tr.langfuse_url && (
                <a className="text-link" href={tr.langfuse_url} target="_blank" rel="noopener noreferrer">
                  Open in Langfuse <ArrowUpRight size={14} />
                </a>
              )}
            </div>
          </div>
        )) : <Empty />)}
        {tab === 'notifs' && (notifs.length ? notifs.map(n => (
          <div className="detail-line" key={n.id}>
            <span><strong>{n.department_id || '—'}</strong> · {n.channel} · {n.message_summary}</span>
            <small>{formatDate(n.created_at, i18n.language)}</small>
          </div>
        )) : <Empty />)}
        {tab === 'emails' && (
          <>
            {emailStatus && (
              <div className="demo-note">
                <strong>Provider:</strong> {emailStatus.provider} · {emailStatus.configured ? 'Configured' : 'Disabled'} · Max retries: {emailStatus.max_retries}
              </div>
            )}
            {emails.length ? (
              <div className="table-wrap">
                <table>
                  <thead><tr><th>Event</th><th>Recipient</th><th>Grievance</th><th>Status</th><th>Attempts</th><th>Note</th><th></th></tr></thead>
                  <tbody>
                    {emails.map(em => (
                      <tr key={em.id}>
                        <td>{em.event_type}</td>
                        <td>{em.recipient_email}</td>
                        <td>{em.grievance_id || '—'}</td>
                        <td><Badge value={em.delivery_status} /></td>
                        <td>{em.attempt_count}</td>
                        <td>{em.last_error || em.subject}</td>
                        <td>
                          {isAdmin && em.delivery_status === 'FAILED' && (
                            <Button variant="secondary" onClick={() => retryEmail(em.id)}>{t('retry')}</Button>
                          )}
                        </td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>
            ) : <Empty text={t('noEmailRecords')} />}
          </>
        )}
        {tab === 'security' && (secEvents.length ? secEvents.map(se => (
          <div className="detail-line" key={se.id}>
            <span><strong>{se.event_type}</strong> · {se.action_taken} · {se.summary}</span>
            <Badge value={se.severity} />
          </div>
        )) : <Empty />)}
      </section>
    </>
  )
}
