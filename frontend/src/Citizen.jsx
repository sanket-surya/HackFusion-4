import { useCallback, useEffect, useRef, useState } from 'react'
import { Link, useLocation, useNavigate, useParams, useSearchParams } from 'react-router-dom'
import { useTranslation } from 'react-i18next'
import {
  ArrowRight, ArrowLeft, FileText, Mic, Square, MapPin, ClipboardCheck,
  Route, ShieldCheck, Upload, Search, Clock, WifiOff, CheckCircle2,
  Loader2, Languages, AlertTriangle, Download,
} from 'lucide-react'
import {
  CitizenHeader, Connection, ActionLink, Button, Field, PageTitle,
  Badge, Empty, Modal, Timeline, formatDate, description, location,
} from './components'
import { CityIllustration } from './Illustrations'
import { ChatWidget } from './ChatWidget'
import { useStore } from './store'
import { useAuth } from './auth'
import { aiApi, catalogApi, emailNotifApi, extensionsApi, grievancesApi, intakeApi } from './services/api'

export function CitizenLayout({ children }) {
  const { t } = useTranslation()
  const { online } = useStore()
  return (
    <>
      <CitizenHeader />
      {!online && <div className="offline-banner"><WifiOff size={18} />{t('offlineNote')}</div>}
      <main className="citizen-main">{children}</main>
      <ChatWidget />
      <footer className="footer">
        <div><strong>{t('brand')}</strong> · {t('service')}</div>
        <div><Connection /> · {t('liveBackend')}</div>
      </footer>
    </>
  )
}

function RecordRow({ record: c }) {
  const { t, i18n } = useTranslation()
  return (
    <Link to={'/complaints/' + c.grievance_id} className="record-row">
      <span className="record-icon"><FileText size={20} /></span>
      <span className="record-body">
        <small>{c.grievance_id} · {formatDate(c.submission_date, i18n.language)}</small>
        <strong>{c.redacted_for_viewer ? t('sensitiveNote') : description(c, t)}</strong>
      </span>
      <Badge value={c.status} />
      <ArrowRight size={18} className="muted" />
    </Link>
  )
}

function useMyGrievances() {
  const { user, role } = useAuth()
  const [items, setItems] = useState([])
  const [loading, setLoading] = useState(true)
  const [error, setError] = useState('')

  const reload = useCallback(async () => {
    setLoading(true)
    setError('')
    try {
      const rows = await grievancesApi.list({ limit: 100 })
      const mine = role === 'citizen'
        ? rows.filter(r => r.citizen_id === user?.user_id)
        : rows
      setItems(mine)
    } catch (err) {
      setError(err?.detail || err?.message || 'Unable to load complaints.')
    } finally {
      setLoading(false)
    }
  }, [role, user?.user_id])

  useEffect(() => { reload() }, [reload])
  return { items, loading, error, reload }
}

export function Landing() {
  const { t } = useTranslation()
  const { items, loading, error } = useMyGrievances()
  const steps = [['step1', 'step1d', FileText], ['step2', 'step2d', ClipboardCheck], ['step3', 'step3d', Route]]

  return (
    <div className="content-wrap">
      <section className="hero">
        <div className="hero-copy">
          <div className="eyebrow"><span className="eyebrow-line" />{t('citizenService')}</div>
          <h1>{t('welcome')}</h1>
          <p>{t('intro')}</p>
          <div className="hero-actions">
            <ActionLink to="/complaints/new"><FileText size={18} />{t('start')}<ArrowRight size={18} /></ActionLink>
            <ActionLink to="/complaints/new?voice=1" variant="secondary"><Mic size={18} />{t('voiceOption')}</ActionLink>
          </div>
        </div>
        <div className="hero-art"><CityIllustration /></div>
      </section>

      <section className="section-block">
        <div className="section-heading">
          <div><div className="eyebrow">{t('service')}</div><h2>{t('how')}</h2></div>
        </div>
        <div className="steps-grid">
          {steps.map(([title, desc, Icon], i) => (
            <article className="step-card" key={title}>
              <div className="step-top"><span className="step-icon"><Icon size={23} /></span><span className="step-num">0{i + 1}</span></div>
              <h3>{t(title)}</h3><p>{t(desc)}</p>
            </article>
          ))}
        </div>
      </section>

      <section className="section-block">
        <div className="section-heading">
          <h2>{t('my')}</h2>
          <Link className="text-link" to="/complaints">{t('allCases')} <ArrowRight size={16} /></Link>
        </div>
        {loading ? (
          <div className="empty"><Loader2 size={18} className="spin inline-icon" /> {t('loading')}</div>
        ) : error ? (
          <div className="warning">{error}</div>
        ) : items.length ? (
          <div className="record-list">{items.slice(0, 3).map(c => <RecordRow key={c.grievance_id} record={c} />)}</div>
        ) : (
          <Empty />
        )}
      </section>

      <div className="demo-note"><ShieldCheck size={18} />{t('aiDisclaimerNote')}</div>
    </div>
  )
}

export function ComplaintList() {
  const { t } = useTranslation()
  const { items, loading, error, reload } = useMyGrievances()
  const [query, setQuery] = useState('')
  const [status, setStatus] = useState('all')

  const uniqueStatuses = ['all', ...new Set(items.map(c => c.status).filter(Boolean))]
  const list = items.filter(c =>
    (status === 'all' || c.status === status) &&
    [c.grievance_id, description(c, t), location(c, t), c.department_assigned || '']
      .join(' ')
      .toLowerCase()
      .includes(query.toLowerCase()),
  )

  return (
    <div className="content-wrap narrow">
      <PageTitle eyebrow={t('citizen')} title={t('my')} />
      <div className="toolbar">
        <Field label={t('search')}>
          <input value={query} onChange={e => setQuery(e.target.value)} placeholder={t('searchHint')} />
        </Field>
        <Field label={t('status')}>
          <select value={status} onChange={e => setStatus(e.target.value)}>
            {uniqueStatuses.map(s => (
              <option key={s} value={s}>{s === 'all' ? t('all') : t(s, { defaultValue: s.replace(/_/g, ' ') })}</option>
            ))}
          </select>
        </Field>
        <ActionLink to="/complaints/new"><FileText size={17} />{t('file')}</ActionLink>
      </div>

      {loading ? (
        <div className="empty"><Loader2 size={18} className="spin inline-icon" /> {t('loading')}</div>
      ) : error ? (
        <div className="panel stack"><p className="error">{error}</p><Button variant="secondary" onClick={reload}>{t('retry')}</Button></div>
      ) : list.length ? (
        <div className="record-list">{list.map(c => <RecordRow key={c.grievance_id} record={c} />)}</div>
      ) : (
        <Empty />
      )}
      <div className="section-block">
        <ActionLink to="/drafts" variant="secondary"><Clock size={17} />{t('drafts')}</ActionLink>
      </div>
    </div>
  )
}

export function Track() {
  const { t, i18n } = useTranslation()
  const navigate = useNavigate()
  const [id, setId] = useState('')
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState('')
  const [result, setResult] = useState(null)

  async function find(e) {
    e.preventDefault()
    const clean = id.trim()
    if (!clean) return
    setBusy(true)
    setError('')
    setResult(null)
    try {
      const data = await intakeApi.status(clean)
      setResult(data)
    } catch (err) {
      setError(err?.detail || t('noMatch'))
    } finally {
      setBusy(false)
    }
  }

  return (
    <div className="content-wrap narrow">
      <PageTitle eyebrow={t('citizen')} title={t('track')} />
      <form className="panel stack" onSubmit={find}>
        <Field label={t('reference')}>
          <input required value={id} onChange={e => { setId(e.target.value); setError('') }} placeholder="GRV-..." />
        </Field>
        {error && <p className="error" role="alert">{error}</p>}
        <Button type="submit" disabled={busy}>
          {busy ? <Loader2 size={17} className="spin" /> : <Search size={17} />}
          {t('track')}
        </Button>
      </form>

      {result && (
        <section className="panel stack">
          <div className="detail-line">
            <strong>{result.grievance_id}</strong>
            <Badge value={result.status} />
          </div>
          {result.redacted_for_viewer && (
            <div className="warning"><ShieldCheck size={18} /><span>{t('sensitiveNote')}</span></div>
          )}
          <div className="detail-grid">
            <div className="detail-item"><FileText size={18} /><div><small>{t('department')}</small><strong>{result.department_assigned || result.department_id || '—'}</strong></div></div>
            <div className="detail-item"><Clock size={18} /><div><small>{t('due')}</small><strong>{formatDate(result.due_date, i18n.language)}</strong></div></div>
          </div>
          <h3>{t('timeline')}</h3>
          <Timeline events={result.timeline || []} />
          <div className="button-row">
            <Button onClick={() => navigate('/complaints/' + result.grievance_id)}>
              {t('inspect')}<ArrowRight size={17} />
            </Button>
          </div>
        </section>
      )}
    </div>
  )
}

function blobToBase64(blob) {
  return new Promise((resolve, reject) => {
    const reader = new FileReader()
    reader.onloadend = () => {
      const str = String(reader.result || '')
      const comma = str.indexOf(',')
      resolve(comma >= 0 ? str.slice(comma + 1) : str)
    }
    reader.onerror = () => reject(reader.error)
    reader.readAsDataURL(blob)
  })
}

const blankForm = () => ({
  description: '',
  location: '',
  taluka: '',
  locality: '',
  landmark: '',
  details: '',
  category_id: '',
  department_id: '',
  summary: '',
  urgency: 'MEDIUM',
})

export function ComplaintForm() {
  const { t, i18n } = useTranslation()
  const { drafts, setDrafts, setQueue, online, setNotice } = useStore()
  const navigate = useNavigate()
  const routerLocation = useLocation()
  const [params] = useSearchParams()
  const draftId = params.get('draft')

  const [form, setForm] = useState(() => {
    const saved = drafts.find(d => d.id === draftId)?.form
    if (saved) return saved
    const prefill = routerLocation.state?.prefill
    if (prefill && typeof prefill === 'object') {
      return {
        ...blankForm(),
        description: prefill.description || '',
        location: prefill.location || '',
        taluka: prefill.taluka || '',
        locality: prefill.locality || '',
        category_id: prefill.category_id || '',
      }
    }
    return blankForm()
  })
  const [stage, setStage] = useState('edit')
  const [voice, setVoice] = useState(params.get('voice') === '1')
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState('')
  const [aiDraft, setAiDraft] = useState(null)
  const [categories, setCategories] = useState([])
  const [departments, setDepartments] = useState([])
  const [pendingFiles, setPendingFiles] = useState([])
  const [recording, setRecording] = useState(false)
  const recorderRef = useRef(null)
  const chunksRef = useRef([])

  useEffect(() => {
    catalogApi.listCategories().then(setCategories).catch(() => {})
    catalogApi.listDepartments().then(setDepartments).catch(() => {})
  }, [])

  const update = (key, value) => setForm(f => ({ ...f, [key]: value }))

  async function requestAiDraft(e) {
    e.preventDefault()
    if (!form.description.trim()) {
      setError(t('required'))
      return
    }
    if (!online) {
      setError(t('offlineDraftHint'))
      return
    }
    setBusy(true)
    setError('')
    try {
      const combinedText = [form.description.trim(), form.details.trim()].filter(Boolean).join('\n')
      const locHint = [form.location.trim(), form.landmark.trim()].filter(Boolean).join(', ') || undefined
      const res = await intakeApi.draft({
        complaint_text: combinedText,
        language: i18n.language || 'en',
        location_hint: locHint,
        taluka_hint: form.taluka.trim() || undefined,
        locality_hint: form.locality.trim() || undefined,
      })
      setAiDraft(res)
      setForm(f => ({
        ...f,
        summary: res.description || f.description,
        category_id: res.category_id || '',
        department_id: res.department_id || '',
        taluka: res.taluka || f.taluka,
        locality: res.locality || f.locality,
        location: res.location || f.location,
        urgency: res.urgency || 'MEDIUM',
      }))
      setStage('review')
      window.scrollTo(0, 0)
    } catch (err) {
      setError(err?.detail || err?.message || t('aiDraftFailed'))
    } finally {
      setBusy(false)
    }
  }

  async function toggleRecording() {
    if (recording) {
      recorderRef.current?.stop()
      setRecording(false)
      return
    }
    if (!navigator.mediaDevices?.getUserMedia || typeof MediaRecorder === 'undefined') {
      dictateBrowserFallback()
      return
    }
    try {
      const stream = await navigator.mediaDevices.getUserMedia({ audio: true })
      chunksRef.current = []
      const mimeType = MediaRecorder.isTypeSupported('audio/webm') ? 'audio/webm' : 'audio/wav'
      const recorder = new MediaRecorder(stream, { mimeType })
      const startedAt = Date.now()
      recorder.ondataavailable = ev => { if (ev.data.size > 0) chunksRef.current.push(ev.data) }
      recorder.onstop = async () => {
        stream.getTracks().forEach(tr => tr.stop())
        const durationMs = Date.now() - startedAt
        const blob = new Blob(chunksRef.current, { type: mimeType })
        if (durationMs < 800 || blob.size < 2000) {
          setError('Recording too short — please hold/speak for at least 1 second and try again.')
          return
        }
        setBusy(true)
        setError('')
        try {
          const b64 = await blobToBase64(blob)
          const res = await intakeApi.voice({
            audio_base64: b64,
            audio_filename: mimeType.includes('webm') ? 'voice_note.webm' : 'voice_note.wav',
            mime_type: mimeType,
            language: i18n.language || 'en',
            location_hint: form.location.trim() || undefined,
            taluka_hint: form.taluka.trim() || undefined,
            locality_hint: form.locality.trim() || undefined,
          })
          const transcript = String(res.transcribed_text || '').trim()
          if (!transcript || transcript.length < 3) {
            setError('No clear speech detected — please speak clearly and try again.')
            return
          }
          setAiDraft(res)
          setForm(f => ({
            ...f,
            description: transcript,
            summary: res.description || f.summary,
            category_id: res.category_id || '',
            department_id: res.department_id || '',
            taluka: res.taluka || f.taluka,
            locality: res.locality || f.locality,
            location: res.location || f.location,
            urgency: res.urgency || 'MEDIUM',
          }))
          setNotice(`${t('voiceTranscribed')} (${res.transcription_mode})`)
          setStage('review')
        } catch (err) {
          setError(err?.detail || err?.message || t('voiceFailed'))
        } finally {
          setBusy(false)
        }
      }
      recorderRef.current = recorder
      recorder.start()
      setRecording(true)
      setError(t('voiceListening'))
    } catch {
      dictateBrowserFallback()
    }
  }

  function dictateBrowserFallback() {
    const Recognition = window.SpeechRecognition || window.webkitSpeechRecognition
    if (!Recognition) { setError(t('voiceUnavailable')); return }
    const recognition = new Recognition()
    recognition.lang = { en: 'en-IN', mr: 'mr-IN', hi: 'hi-IN' }[i18n.language] || 'en-IN'
    recognition.onstart = () => setError(t('voiceListening'))
    recognition.onresult = e => {
      const words = e.results[0][0].transcript
      setForm(f => ({ ...f, description: (f.description + ' ' + words).trim() }))
      setError('')
    }
    recognition.onerror = () => setError(t('voiceFailed'))
    recognition.onend = () => setError(x => (x === t('voiceListening') ? '' : x))
    try { recognition.start() } catch { setError(t('voiceFailed')) }
  }

  function filesChanged(e) {
    const files = Array.from(e.target.files || [])
    if (files.length > 3 || files.some(f => f.size > 5 * 1024 * 1024)) {
      setError(t('fileLimit'))
      e.target.value = ''
      return
    }
    setPendingFiles(files)
    setError('')
  }

  function saveDraft() {
    const id = draftId || crypto.randomUUID()
    setDrafts(list => [{ id, form, at: new Date().toISOString() }, ...list.filter(x => x.id !== id)])
    setNotice('saved')
    navigate('/drafts')
  }

  async function confirm(e) {
    e.preventDefault()
    if (!form.summary.trim()) { setError(t('required')); return }

    const combinedSummary =
      form.details.trim() && !form.summary.includes(form.details.trim())
        ? `${form.summary.trim()}\n${form.details.trim()}`
        : form.summary.trim()

    const payload = {
      thread_id: aiDraft?.thread_id || undefined,
      original_text: (aiDraft?.original_text || form.description).trim(),
      language: i18n.language || 'en',
      description: combinedSummary,
      category_id: form.category_id || undefined,
      subcategory: categories.find(c => c.category_id === form.category_id)?.subcategory || undefined,
      location: [form.location.trim(), form.landmark.trim()].filter(Boolean).join(', ') || undefined,
      taluka: form.taluka.trim() || undefined,
      locality: form.locality.trim() || undefined,
      urgency: form.urgency || 'MEDIUM',
      citizen_confirmed: true,
    }

    if (!online) {
      setQueue(q => [...q, { id: 'OFF-' + crypto.randomUUID().slice(0, 8).toUpperCase(), payload, at: new Date().toISOString() }])
      setDrafts(list => list.filter(x => x.id !== draftId))
      setNotice('queued')
      navigate('/drafts')
      return
    }

    setBusy(true)
    setError('')
    try {
      const created = await intakeApi.submit(payload)
      if (pendingFiles.length > 0 && created?.grievance_id) {
        for (const f of pendingFiles) {
          try {
            await grievancesApi.uploadAttachment(created.grievance_id, f, { evidence_role: 'citizen' })
          } catch {
            // keep submitted grievance even if one optional attachment fails
          }
        }
      }
      setDrafts(list => list.filter(x => x.id !== draftId))
      setNotice(t('submittedSuccess'))
      navigate('/complaints/' + created.grievance_id)
    } catch (err) {
      setError(err?.detail || err?.message || t('submitFailed'))
    } finally {
      setBusy(false)
    }
  }

  const selectedCat = categories.find(c => c.category_id === form.category_id)
  const selectedDept = departments.find(d => d.department_id === (form.department_id || selectedCat?.responsible_department_id))

  return (
    <div className="content-wrap narrow">
      <PageTitle eyebrow={t('citizen')} title={t(stage === 'edit' ? 'file' : 'review')} />
      <div className="progress-steps">
        <span className={stage === 'edit' ? 'current' : 'done'}>01 · {t('step1')}</span>
        <span className={stage === 'review' ? 'current' : ''}>02 · {t('step2')}</span>
      </div>
      {error && <div className="form-message" role="status">{error}</div>}

      {stage === 'edit' ? (
        <form className="panel stack" onSubmit={requestAiDraft}>
          <div className="tabs">
            <button type="button" className={!voice ? 'selected' : ''} onClick={() => setVoice(false)}>
              <FileText size={16} />{t('textOption')}
            </button>
            <button type="button" className={voice ? 'selected' : ''} onClick={() => setVoice(true)}>
              <Mic size={16} />{t('voiceOption')}
            </button>
          </div>

          {voice && (
            <div className="voice-panel">
              <p>{t('voiceServerHelp')}</p>
              <div className="button-row">
                <Button type="button" variant={recording ? 'primary' : 'secondary'} disabled={busy} onClick={toggleRecording}>
                  {busy ? <Loader2 size={17} className="spin" /> : recording ? <Square size={16} /> : <Mic size={17} />}
                  {recording ? t('stopRecording') : t('startRecording')}
                </Button>
                <Button type="button" variant="ghost" onClick={dictateBrowserFallback}>
                  {t('browserDictate')}
                </Button>
              </div>
            </div>
          )}

          <Field label={t('description')}>
            <textarea
              required
              rows="5"
              value={form.description}
              onChange={e => update('description', e.target.value)}
              placeholder={t('descHint')}
            />
          </Field>

          <div className="two-col">
            <Field label={t('location')}>
              <input value={form.location} onChange={e => update('location', e.target.value)} placeholder={t('locHint')} />
            </Field>
            <Field label={t('landmarkField')}>
              <input value={form.landmark} onChange={e => update('landmark', e.target.value)} placeholder={t('landmarkHint')} />
            </Field>
          </div>

          <div className="two-col">
            <Field label={t('taluka')}>
              <input value={form.taluka} onChange={e => update('taluka', e.target.value)} />
            </Field>
            <Field label={t('locality')}>
              <input value={form.locality} onChange={e => update('locality', e.target.value)} />
            </Field>
          </div>

          <Field label={t('details')}>
            <textarea rows="3" value={form.details} onChange={e => update('details', e.target.value)} placeholder={t('detailsHint')} />
          </Field>

          <Field label={t('upload')} hint={t('fileLimit')}>
            <input type="file" accept="image/*,.pdf" multiple onChange={filesChanged} />
          </Field>
          {pendingFiles.map(f => (
            <small key={f.name}><Upload size={14} className="inline-icon" /> {f.name} ({Math.ceil(f.size / 1024)} KB)</small>
          ))}

          <div className="button-row">
            <Button type="submit" disabled={busy}>
              {busy ? <Loader2 size={17} className="spin" /> : null}
              {t('analyzeWithAI')}<ArrowRight size={17} />
            </Button>
            <Button type="button" variant="secondary" onClick={saveDraft}>{t('saveDraft')}</Button>
          </div>
        </form>
      ) : (
        <form className="panel stack" onSubmit={confirm}>
          <div className="demo-note">
            <ShieldCheck size={18} />
            <span>
              {aiDraft?.ai_disclaimer || t('aiDisclaimerNote')}
              {aiDraft?.llm_mode ? ` (${aiDraft.llm_mode})` : ''}
            </span>
          </div>

          {aiDraft?.sensitive && (
            <div className="warning">
              <AlertTriangle size={18} />
              <span>{t('sensitiveRoutingNotice')}</span>
            </div>
          )}

          <div className="detail-line">
            <strong>{t('confidenceLabel')}</strong>
            <span>
              <Badge value={aiDraft?.confidence_level || 'MEDIUM'} />{' '}
              {typeof aiDraft?.confidence === 'number' ? `${Math.round(aiDraft.confidence * 100)}%` : ''}
            </span>
          </div>

          {aiDraft?.confidence_notice && (
            <div className="detail-line"><strong>{t('recommendationExplanation')}</strong><span>{aiDraft.confidence_notice}</span></div>
          )}

          <Field label={t('summary')}>
            <textarea required rows="4" value={form.summary} onChange={e => update('summary', e.target.value)} />
          </Field>

          <div className="two-col">
            <Field label={t('category')}>
              <select
                value={form.category_id}
                onChange={e => {
                  const cid = e.target.value
                  const match = categories.find(c => c.category_id === cid)
                  setForm(f => ({
                    ...f,
                    category_id: cid,
                    department_id: match?.responsible_department_id || f.department_id,
                  }))
                }}
              >
                <option value="">{t('select')}</option>
                {categories.map(c => (
                  <option key={c.category_id} value={c.category_id}>
                    {c.category_id} · {c.category} — {c.subcategory}
                  </option>
                ))}
              </select>
            </Field>
            <Field label={t('department')}>
              <input readOnly value={selectedDept ? `${selectedDept.department_id} · ${selectedDept.department_name}` : (aiDraft?.department_name || '—')} />
            </Field>
          </div>

          {aiDraft?.alternative_departments?.length > 0 && (
            <div className="detail-line">
              <strong>{t('alternativeDepartments')}</strong>
              <span>{aiDraft.alternative_departments.map(d => `${d.department_id} (${d.department_name || d.role_type})`).join(', ')}</span>
            </div>
          )}

          {(aiDraft?.missing_information?.length > 0 || aiDraft?.clarification_questions?.length > 0) && (
            <div className="warning stack-sm">
              <strong>{t('missing')}</strong>
              {aiDraft.clarification_questions?.length > 0 ? (
                <ul>{aiDraft.clarification_questions.map((q, idx) => <li key={idx}>{q}</li>)}</ul>
              ) : (
                <span>{aiDraft.missing_information.join(', ')}</span>
              )}
            </div>
          )}

          <div className="two-col">
            <Field label={t('location')}>
              <input value={form.location} onChange={e => update('location', e.target.value)} placeholder={t('locHint')} />
            </Field>
            <Field label={t('landmarkField')}>
              <input value={form.landmark} onChange={e => update('landmark', e.target.value)} placeholder={t('landmarkHint')} />
            </Field>
          </div>

          <div className="two-col">
            <Field label={t('taluka')}>
              <input value={form.taluka} onChange={e => update('taluka', e.target.value)} />
            </Field>
            <Field label={t('locality')}>
              <input value={form.locality} onChange={e => update('locality', e.target.value)} />
            </Field>
          </div>

          <Field label={t('details')}>
            <textarea rows="3" value={form.details} onChange={e => update('details', e.target.value)} placeholder={t('detailsHint')} />
          </Field>

          <div className="button-row">
            <Button type="submit" disabled={busy}>
              {busy ? <Loader2 size={17} className="spin" /> : <CheckCircle2 size={17} />}
              {t('confirmSubmit')}<ArrowRight size={17} />
            </Button>
            <Button type="button" variant="secondary" onClick={() => setStage('edit')}>
              <ArrowLeft size={17} />{t('back')}
            </Button>
          </div>
        </form>
      )}
    </div>
  )
}

export function Drafts() {
  const { t, i18n } = useTranslation()
  const { drafts, setDrafts, queue, setQueue, online, setNotice } = useStore()
  const [syncing, setSyncing] = useState(false)
  const [syncError, setSyncError] = useState('')
  const [prefs, setPrefs] = useState(null)
  const [emailLog, setEmailLog] = useState([])
  const navigate = useNavigate()

  useEffect(() => {
    emailNotifApi.getPreferences().then(setPrefs).catch(() => {})
    emailNotifApi.list({ limit: 15 }).then(setEmailLog).catch(() => {})
  }, [])

  async function savePrefs(patch) {
    try {
      const updated = await emailNotifApi.updatePreferences(patch)
      setPrefs(updated)
      setNotice('Notification preferences updated.')
    } catch (err) {
      setNotice(err?.detail || 'Could not update preferences.')
    }
  }

  async function sync() {
    if (!online || !queue.length) return
    setSyncing(true)
    setSyncError('')
    const remaining = []
    let lastCreated = null
    for (const item of queue) {
      try {
        const res = await extensionsApi.offlineSync(item.id, item.payload)
        lastCreated = { grievance_id: res.grievance_id }
      } catch (err) {
        remaining.push(item)
        setSyncError(err?.detail || err?.message || t('submitFailed'))
      }
    }
    setQueue(remaining)
    setSyncing(false)
    if (!remaining.length) {
      setNotice('synced')
      if (lastCreated?.grievance_id) navigate('/complaints/' + lastCreated.grievance_id)
    }
  }

  return (
    <div className="content-wrap narrow">
      <PageTitle eyebrow={t('citizen')} title={t('drafts')} />
      <section className="panel stack">
        <h2>{t('draft')}</h2>
        {drafts.length ? drafts.map(d => (
          <div className="detail-line" key={d.id}>
            <span>{d.form.description || t('draft')}<small>{formatDate(d.at, i18n.language)}</small></span>
            <div className="button-row">
              <ActionLink to={'/complaints/new?draft=' + d.id} variant="secondary">{t('resume')}</ActionLink>
              <Button variant="ghost" onClick={() => setDrafts(s => s.filter(x => x.id !== d.id))}>{t('remove')}</Button>
            </div>
          </div>
        )) : <Empty />}
      </section>

      <section className="panel stack">
        <h2>{t('queue')}</h2>
        {queue.length ? queue.map(c => (
          <div className="detail-line" key={c.id}>
            <span>{c.id}<small>{c.payload?.description}</small></span>
            <Badge value="pending" />
          </div>
        )) : <p>{t('queueEmpty')}</p>}
        {syncError && <p className="error" role="alert">{syncError}</p>}
        {!online && <p>{t('retryPending')}</p>}
        <Button disabled={!online || !queue.length || syncing} onClick={sync}>
          {syncing ? <Loader2 size={17} className="spin" /> : <CheckCircle2 size={17} />}
          {t('sync')}
        </Button>
      </section>

      <section className="panel stack">
        <h2>{t('emailNotifications')}</h2>
        {prefs && (
          <div className="stack-sm">
            <label className="check-inline">
              <input type="checkbox" checked={prefs.email_enabled} onChange={e => savePrefs({ email_enabled: e.target.checked })} />
              {t('emailEnabledLabel')}
            </label>
            <label className="check-inline">
              <input type="checkbox" checked={prefs.status_updates} disabled={!prefs.email_enabled} onChange={e => savePrefs({ status_updates: e.target.checked })} />
              {t('emailStatusUpdatesLabel')}
            </label>
            <label className="check-inline">
              <input type="checkbox" checked={prefs.sla_and_escalations} disabled={!prefs.email_enabled} onChange={e => savePrefs({ sla_and_escalations: e.target.checked })} />
              {t('emailEscalationsLabel')}
            </label>
          </div>
        )}
        {emailLog.length ? emailLog.map(n => (
          <div className="detail-line" key={n.id}>
            <span><strong>{n.event_type.replace(/_/g, ' ')}</strong>{n.grievance_id ? ` · ${n.grievance_id}` : ''}<small>{n.subject}</small></span>
            <Badge value={n.delivery_status} />
          </div>
        )) : <p>{t('noEmailRecords')}</p>}
      </section>
    </div>
  )
}

export function ComplaintDetail() {
  const { id } = useParams()
  const { t, i18n } = useTranslation()
  const { setNotice } = useStore()
  const [g, setG] = useState(null)
  const [audit, setAudit] = useState([])
  const [attachments, setAttachments] = useState([])
  const [loading, setLoading] = useState(true)
  const [error, setError] = useState('')
  const [translated, setTranslated] = useState(null)
  const [translating, setTranslating] = useState(false)
  const [dialog, setDialog] = useState(false)
  const [reason, setReason] = useState('')
  const [disputeErr, setDisputeErr] = useState('')
  const [uploading, setUploading] = useState(false)
  const [escalations, setEscalations] = useState([])
  const [followupText, setFollowupText] = useState('')

  const load = useCallback(async () => {
    setLoading(true)
    setError('')
    try {
      const [detail, logs, files, esc] = await Promise.all([
        grievancesApi.get(id),
        grievancesApi.audit(id).catch(() => []),
        grievancesApi.listAttachments(id).catch(() => []),
        extensionsApi.listEscalations(id).catch(() => []),
      ])
      setG(detail)
      setAudit(logs)
      setAttachments(files)
      setEscalations(esc)
    } catch (err) {
      setError(err?.detail || err?.message || t('noMatch'))
    } finally {
      setLoading(false)
    }
  }, [id, t])

  useEffect(() => { load() }, [load])

  async function translateBody() {
    if (!g?.description || g.redacted_for_viewer) return
    setTranslating(true)
    try {
      const res = await aiApi.translate({
        text: g.description,
        target_language: i18n.language || 'en',
        source_language: g.language || undefined,
        grievance_id: g.grievance_id,
      })
      setTranslated(res)
    } catch (err) {
      setNotice(err?.detail || t('translationUnavailable'))
    } finally {
      setTranslating(false)
    }
  }

  async function submitDispute(e) {
    e.preventDefault()
    if (!reason.trim()) { setDisputeErr(t('enterReason')); return }
    try {
      await extensionsApi.reopen(id, reason.trim())
      setDialog(false)
      setReason('')
      setDisputeErr('')
      setNotice(t('reopenSaved'))
      load()
    } catch (err) {
      setDisputeErr(err?.detail || err?.message || 'Dispute failed.')
    }
  }

  async function submitFollowup(e) {
    e.preventDefault()
    if (!followupText.trim()) return
    try {
      await extensionsApi.respondFollowup(id, followupText.trim())
      setFollowupText('')
      setNotice('Follow-up response submitted.')
      load()
    } catch (err) {
      setNotice(err?.detail || 'Could not submit response.')
    }
  }

  async function uploadEvidence(e) {
    const file = e.target.files?.[0]
    if (!file) return
    setUploading(true)
    try {
      await grievancesApi.uploadAttachment(id, file, { evidence_role: 'citizen' })
      setNotice(t('evidenceUploaded'))
      load()
    } catch (err) {
      setNotice(err?.detail || err?.message || 'Upload failed.')
    } finally {
      setUploading(false)
      e.target.value = ''
    }
  }

  async function downloadFile(att) {
    try {
      const blob = await grievancesApi.fetchAttachmentBlob(id, att.id)
      const url = URL.createObjectURL(blob)
      const a = document.createElement('a')
      a.href = url
      a.download = att.filename
      a.click()
      URL.revokeObjectURL(url)
    } catch (err) {
      setNotice(err?.detail || 'Download restricted.')
    }
  }

  if (loading) return <div className="content-wrap narrow"><div className="empty"><Loader2 size={18} className="spin inline-icon" /> {t('loading')}</div></div>
  if (error || !g) return <div className="content-wrap narrow"><div className="panel stack"><p className="error">{error || t('noMatch')}</p><ActionLink to="/complaints">{t('my')}</ActionLink></div></div>

  return (
    <div className="content-wrap narrow">
      <PageTitle eyebrow={g.grievance_id} title={t('detailsTitle')}>
        <Badge value={g.status} />
      </PageTitle>

      <div className="panel stack">
        <h2>{g.redacted_for_viewer ? t('sensitiveNote') : description(g, t)}</h2>
        {!g.redacted_for_viewer && (
          <div className="button-row">
            <Button variant="secondary" disabled={translating} onClick={translateBody}>
              {translating ? <Loader2 size={16} className="spin" /> : <Languages size={16} />}
              {t('translateAction')} ({i18n.language.toUpperCase()})
            </Button>
          </div>
        )}
        {translated && (
          <div className="demo-note">
            <span><strong>{t('translation')}:</strong> {translated.translated_text} <small>({translated.translation_mode})</small></span>
          </div>
        )}
        <div className="detail-grid">
          <div className="detail-item"><MapPin size={18} /><div><small>{t('location')}</small><strong>{location(g, t)}</strong></div></div>
          <div className="detail-item"><FileText size={18} /><div><small>{t('department')}</small><strong>{g.department_assigned || g.department_id || '—'}</strong></div></div>
          <div className="detail-item"><Clock size={18} /><div><small>{t('due')}</small><strong>{formatDate(g.due_date, i18n.language)}</strong></div></div>
          <div className="detail-item"><ClipboardCheck size={18} /><div><small>{t('priority')}</small><Badge value={g.priority} /></div></div>
        </div>
        <div className="detail-line"><strong>{t('sla')}</strong><span>{g.sla_days ? `${g.sla_days}d · ` : ''}<Badge value={g.sla_risk || 'ON_TRACK'} /></span></div>
        <div className="detail-line"><strong>{t('policyDecision')}</strong><span>{g.policy_reason || g.policy_decision}</span></div>
        {g.work_orders?.length > 0 && (
          <div className="detail-line"><strong>{t('workOrders')}</strong><span>{g.work_orders.map(w => `${w.work_order_id} (${w.status})`).join(', ')}</span></div>
        )}
      </div>

      <div className="panel stack">
        <h2>{t('evidence')}</h2>
        {attachments.length ? attachments.map(att => (
          <div className="detail-line" key={att.id}>
            <span><strong>{att.filename}</strong><small>{att.evidence_role} · {att.size_bytes ? `${Math.ceil(att.size_bytes / 1024)} KB` : ''}</small></span>
            {!att.redacted_for_viewer && (
              <Button variant="secondary" onClick={() => downloadFile(att)}>
                <Download size={15} />{t('download')}
              </Button>
            )}
          </div>
        )) : <p>{t('noImage')}</p>}
        <Field label={t('addEvidence')}>
          <input type="file" accept="image/*,.pdf" disabled={uploading} onChange={uploadEvidence} />
        </Field>
      </div>

      <div className="panel stack">
        <h2>{t('timeline')}</h2>
        <Timeline events={audit} />
      </div>

      <div className="panel stack">
        <h2>{t('resolution')}</h2>
        <p>{g.disputed ? t('disputeEscalatedNote') : t('disputeHelp')}</p>
        {escalations.length > 0 && escalations.map(esc => (
          <div className="detail-line" key={esc.id}>
            <span><strong>{esc.tier_label}</strong> · {esc.reason}</span>
            <small>{formatDate(esc.created_at, i18n.language)}</small>
          </div>
        ))}
        <form className="toolbar" onSubmit={submitFollowup}>
          <Field label="Additional citizen information">
            <input value={followupText} onChange={e => setFollowupText(e.target.value)} placeholder="Add details requested by officer…" />
          </Field>
          <Button type="submit" variant="secondary" disabled={!followupText.trim()}>Submit response</Button>
        </form>
        <div className="button-row">
          <Button variant="secondary" onClick={() => setDialog(true)}>
            {t(g.disputed ? 'reopen' : 'dispute')}
          </Button>
        </div>
      </div>

      {dialog && (
        <Modal title={t('dispute')} onClose={() => setDialog(false)}>
          <form className="stack" onSubmit={submitDispute}>
            <Field label={t('reason')}>
              <textarea required rows="4" value={reason} onChange={e => setReason(e.target.value)} />
            </Field>
            {disputeErr && <p className="error">{disputeErr}</p>}
            <Button type="submit">{t('reopen')}</Button>
          </form>
        </Modal>
      )}

      <Link className="text-link" to="/complaints"><ArrowLeft size={16} />{t('my')}</Link>
    </div>
  )
}
