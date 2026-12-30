import { useEffect, useRef } from 'react'
import { Link, NavLink, useNavigate } from 'react-router-dom'
import { useTranslation } from 'react-i18next'
import { Check, ChevronDown, X, LogOut, UserRound } from 'lucide-react'
import { useStore } from './store'
import { useAuth } from './auth'

export function Brand({ to = '/' }) {
  const { t } = useTranslation()
  return (
    <Link to={to} className="brand" aria-label={t('brand')}>
      <span className="brand-mark"><Check size={23} strokeWidth={2.6} /></span>
      <span><strong>{t('brand')}</strong><small>{t('service')}</small></span>
    </Link>
  )
}

export function LanguageSelect() {
  const { t, i18n } = useTranslation()
  return (
    <label className="language-select">
      <span className="sr-only">{t('language')}</span>
      <select value={i18n.language} onChange={e => i18n.changeLanguage(e.target.value)}>
        <option value="en">English</option>
        <option value="mr">मराठी</option>
        <option value="hi">हिन्दी</option>
      </select>
      <ChevronDown size={15} aria-hidden="true" />
    </label>
  )
}

export function Connection() {
  const { t } = useTranslation()
  const { online } = useStore()
  return (
    <span className={'connection ' + (online ? '' : 'is-offline')}>
      <i />{t(online ? 'online' : 'offline')}
    </span>
  )
}

export function CitizenHeader() {
  const { t } = useTranslation()
  const { user, logout, isOfficer } = useAuth()
  const navigate = useNavigate()

  async function handleLogout() {
    await logout()
    navigate('/login', { replace: true })
  }

  return (
    <header className="citizen-header">
      <div className="header-inner">
        <Brand to="/citizen" />
        <nav className="citizen-nav" aria-label={t('citizen')}>
          <NavLink to="/citizen" end>{t('home')}</NavLink>
          <NavLink to="/complaints">{t('my')}</NavLink>
          <NavLink to="/track">{t('track')}</NavLink>
          <NavLink to="/drafts">{t('drafts')}</NavLink>
        </nav>
        <div className="header-actions">
          <LanguageSelect />
          {isOfficer && <Link className="outline-btn" to="/officer">{t('officer')}</Link>}
          {user && (
            <span className="user-pill" title={user.email || user.user_id}>
              <UserRound size={15} />
              <span>{user.full_name || user.email || user.user_id}</span>
            </span>
          )}
          <button type="button" className="outline-btn" onClick={handleLogout}>
            <LogOut size={16} />{t('logout')}
          </button>
        </div>
      </div>
    </header>
  )
}

export function Badge({ value }) {
  const { t } = useTranslation()
  const raw = String(value || 'pending')
  const key = raw.toLowerCase()
  const cssMap = {
    pending: 'pending',
    draft: 'pending',
    awaiting_confirmation: 'pending',
    human_review_required: 'pending',
    clarification_requested: 'pending',
    info_requested: 'pending',
    blocked: 'blocked',
    requested: 'requested',
    progress: 'progress',
    in_progress: 'progress',
    confirmed: 'progress',
    officer_approved: 'progress',
    officer_overridden: 'progress',
    simulated_work_order_created: 'progress',
    routed_officer_review_recommended: 'progress',
    unblocked: 'unblocked',
    resolved: 'resolved',
    sent: 'resolved',
    closed: 'resolved',
    approved: 'approved',
    active: 'active',
    completed: 'completed',
    high: 'high',
    failed: 'high',
    critical: 'high',
    overdue: 'high',
    disputed: 'disputed',
    reopened_escalated: 'disputed',
    escalated_to_supervisor: 'disputed',
    escalated_to_senior_officer: 'disputed',
    human_intervention_required: 'high',
    escalated: 'disputed',
    rejected: 'rejected',
    inactive: 'normal',
    skipped: 'normal',
    normal: 'normal',
    medium: 'normal',
    low: 'normal',
    moderate: 'pending',
    on_track: 'resolved',
    at_risk: 'pending',
  }
  const cls = cssMap[key] || 'normal'
  const label = t(raw, { defaultValue: raw.replace(/_/g, ' ') })
  return <span className={'badge badge-' + cls}><i />{label}</span>
}

export function Button({ children, variant = 'primary', className = '', ...props }) {
  return <button className={'btn btn-' + variant + ' ' + className} {...props}>{children}</button>
}

export function ActionLink({ to, children, variant = 'primary', className = '' }) {
  return <Link className={'btn btn-' + variant + ' ' + className} to={to}>{children}</Link>
}

export function Field({ label, children, hint }) {
  return <label className="field"><span>{label}</span>{children}{hint && <small>{hint}</small>}</label>
}

export function Modal({ title, onClose, children }) {
  const { t } = useTranslation()
  const ref = useRef(null)
  useEffect(() => {
    const previous = document.activeElement
    ref.current?.showModal()
    return () => previous?.focus?.()
  }, [])
  return (
    <dialog ref={ref} className="modal" onCancel={onClose} onClick={e => { if (e.target === ref.current) onClose() }}>
      <div className="modal-head">
        <h2>{title}</h2>
        <button className="icon-btn" aria-label={t('close')} onClick={onClose}><X size={20} /></button>
      </div>
      {children}
    </dialog>
  )
}

export function Toast() {
  const { t } = useTranslation()
  const { notice, setNotice } = useStore()
  if (!notice) return null
  return (
    <div className="toast" role="status">
      <Check size={18} />
      <span>{t(notice, { defaultValue: notice })}</span>
      <button aria-label={t('close')} onClick={() => setNotice('')}><X size={16} /></button>
    </div>
  )
}

export function PageTitle({ eyebrow, title, children }) {
  return (
    <div className="page-title">
      {eyebrow && <div className="eyebrow">{eyebrow}</div>}
      <h1>{title}</h1>
      {children}
    </div>
  )
}

export function Empty({ text }) {
  const { t } = useTranslation()
  return <div className="empty">{text || t('empty')}</div>
}

export function formatDate(value, lang) {
  if (!value) return '—'
  const d = new Date(value)
  if (Number.isNaN(d.getTime())) return String(value)
  return new Intl.DateTimeFormat(
    { en: 'en-IN', mr: 'mr-IN', hi: 'hi-IN' }[lang] || 'en-IN',
    { day: 'numeric', month: 'short', year: 'numeric' },
  ).format(d)
}

export function description(c, t) {
  return c?.descriptionKey ? t(c.descriptionKey) : c?.description || c?.original_text || c?.subcategory || ''
}

export function location(c, t) {
  if (c?.locationKey) return t(c.locationKey)
  return c?.location || [c?.locality, c?.taluka].filter(Boolean).join(', ') || '—'
}

export function Timeline({ events = [] }) {
  const { t, i18n } = useTranslation()
  if (!events.length) return <Empty />
  return (
    <ol className="timeline">
      {events.map((event, i) => (
        <li key={event.event_id || i}>
          <span className="timeline-dot" />
          <div>
            <strong>{t(event.action || event.type, { defaultValue: String(event.action || event.type || '').replace(/_/g, ' ') })}</strong>
            <small>
              {event.actor_name || event.actor_type || event.actor || 'SYSTEM'} · {formatDate(event.timestamp || event.at, i18n.language)}
            </small>
            {(event.summary || event.output_summary || event.note) && (
              <p>{event.summary || event.output_summary || event.note}</p>
            )}
          </div>
        </li>
      ))}
    </ol>
  )
}
