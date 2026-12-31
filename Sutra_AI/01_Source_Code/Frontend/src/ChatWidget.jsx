import { useEffect, useRef, useState } from 'react'
import { Link, useMatch, useNavigate } from 'react-router-dom'
import { useTranslation } from 'react-i18next'
import {
  MessageSquare,
  Mic,
  MicOff,
  Send,
  ShieldAlert,
  Sparkles,
  Volume2,
  VolumeX,
  X,
  Loader2,
} from 'lucide-react'
import { aiApi } from './services/api'
import { useAuth } from './auth'

function matchVoiceCommand(text, isOfficer) {
  const s = text.toLowerCase().trim()
  const wordCount = s.split(/\s+/).filter(Boolean).length

  if (/\b(marathi|मराठी)\b/.test(s) && wordCount <= 5) return { type: 'lang', lang: 'mr', reply: 'Language switched to Marathi (मराठी).' }
  if (/\b(hindi|हिंदी|हिन्दी)\b/.test(s) && wordCount <= 5) return { type: 'lang', lang: 'hi', reply: 'Language switched to Hindi (हिन्दी).' }
  if (/\b(english|इंग्रजी|अंग्रेज़ी)\b/.test(s) && wordCount <= 5) return { type: 'lang', lang: 'en', reply: 'Language switched to English.' }

  // Only treat short explicit phrases as navigation commands so actual complaint
  // descriptions go to the AI assistant for triage and prefill.
  if (wordCount <= 6 && /^(open\s+|go\s+to\s+|please\s+)?(file|new|start|submit|register|add)\s+(a\s+)?(complaint|grievance|issue)$|^(report\s+an?\s+issue|तक्रार\s*नोंदवा|शिकायत\s*दर्ज\s*करें)$/.test(s)) {
    return { type: 'nav', to: '/complaints/new', reply: 'Opening complaint form…' }
  }
  if (/(track|status|check)\s+(my\s+)?(complaint|grievance|case)|मागोवा|स्थिति\s*देख/.test(s)) {
    return { type: 'nav', to: '/track', reply: 'Opening complaint tracker…' }
  }
  if (/(my\s+complaints?|show\s+complaints?|माझ्या\s+तक्रारी|मेरी\s+शिकायत)/.test(s)) {
    return { type: 'nav', to: '/complaints', reply: 'Opening your complaints…' }
  }
  if (/(drafts?|offline|queue|मसुद|मसौद)/.test(s)) {
    return { type: 'nav', to: '/drafts', reply: 'Opening drafts and offline queue…' }
  }
  if (/(go\s+home|open\s+home|home\s+page|मुख्यपृष्ठ|मुखपृष्ठ)/.test(s)) {
    return { type: 'nav', to: '/citizen', reply: 'Going to home page…' }
  }

  if (isOfficer) {
    if (/(hotspot|analytics|root\s*cause|प्रभावित)/.test(s)) {
      return { type: 'nav', to: '/officer/hotspots', reply: 'Opening hotspots & root-cause analytics…' }
    }
    if (/(policy|department|category|snapshot|धोरण|नीति)/.test(s)) {
      return { type: 'nav', to: '/officer/policy', reply: 'Opening policy & catalog console…' }
    }
    if (/(escalation|dispute|वरिष्ठ)/.test(s)) {
      return { type: 'nav', to: '/officer/escalations', reply: 'Opening escalations…' }
    }
    if (/(evidence|photo|proof|पुराव|प्रमाण)/.test(s)) {
      return { type: 'nav', to: '/officer/evidence', reply: 'Opening evidence verification…' }
    }
    if (/(dependenc|task|dag|अवलंबित्व)/.test(s)) {
      return { type: 'nav', to: '/officer/dependencies', reply: 'Opening task DAG & dependencies…' }
    }
    if (/(audit|security|email|log|नोंदवही)/.test(s)) {
      return { type: 'nav', to: '/officer/audit', reply: 'Opening audit & security logs…' }
    }
    if (/(officer|dashboard|admin|अधिकारी|डैशबोर्ड)/.test(s)) {
      return { type: 'nav', to: '/officer', reply: 'Opening officer dashboard…' }
    }
  }

  return null
}

function speakText(text, lang) {
  try {
    if (!('speechSynthesis' in window) || !text) return
    window.speechSynthesis.cancel()
    const utter = new SpeechSynthesisUtterance(text.slice(0, 320))
    utter.lang = { en: 'en-IN', mr: 'mr-IN', hi: 'hi-IN' }[lang] || 'en-IN'
    window.speechSynthesis.speak(utter)
  } catch {
    // ignore speech synthesis errors
  }
}

export function ChatWidget() {
  const { t, i18n } = useTranslation()
  const langCode = (i18n.language || 'en').slice(0, 2)
  const { isOfficer } = useAuth()
  const navigate = useNavigate()
  const detailMatch = useMatch('/complaints/:id')
  const grievanceId = detailMatch?.params?.id && detailMatch.params.id !== 'new'
    ? detailMatch.params.id
    : null

  const [open, setOpen] = useState(false)
  const [input, setInput] = useState('')
  const [busy, setBusy] = useState(false)
  const [listening, setListening] = useState(false)
  const [speakEnabled, setSpeakEnabled] = useState(false)
  const [error, setError] = useState('')
  const [messages, setMessages] = useState([])
  const [suggestions, setSuggestions] = useState([])
  const endRef = useRef(null)
  const recRef = useRef(null)

  useEffect(() => {
    setSuggestions([])
  }, [langCode])

  useEffect(() => {
    if (open) endRef.current?.scrollIntoView({ behavior: 'smooth' })
  }, [messages, open, busy])

  useEffect(() => () => {
    try { recRef.current?.stop() } catch { /* ignore */ }
    try { window.speechSynthesis?.cancel() } catch { /* ignore */ }
  }, [])

  async function send(text) {
    const clean = (text ?? input).trim()
    if (!clean || busy) return
    setError('')
    setInput('')

    const userMsg = { role: 'user', content: clean, at: new Date().toISOString() }
    setMessages(prev => [...prev, userMsg])

    const cmd = matchVoiceCommand(clean, isOfficer)
    if (cmd) {
      if (cmd.type === 'lang') {
        i18n.changeLanguage(cmd.lang)
      } else if (cmd.type === 'nav') {
        navigate(cmd.to)
      }
      setMessages(prev => [
        ...prev,
        {
          role: 'assistant',
          content: cmd.reply,
          mode: 'voice_command',
          citations: [],
          at: new Date().toISOString(),
        },
      ])
      if (speakEnabled) speakText(cmd.reply, cmd.lang || langCode)
      return
    }

    const history = messages.slice(-10).map(m => ({ role: m.role, content: m.content }))
    setBusy(true)
    try {
      const res = await aiApi.chat({
        message: clean,
        language: langCode,
        grievance_id: grievanceId,
        history,
      })
      setMessages(prev => [
        ...prev,
        {
          role: 'assistant',
          content: res.reply,
          mode: res.mode,
          citations: res.citations || [],
          suggestedAction: res.suggested_action || null,
          redacted: Boolean(res.redacted),
          promptInjection: Boolean(res.prompt_injection_detected),
          disclaimer: res.disclaimer,
          at: new Date().toISOString(),
        },
      ])
      setSuggestions(Array.isArray(res.suggestions) ? res.suggestions : [])
      if (speakEnabled) speakText(res.reply, i18n.language || 'en')
    } catch (err) {
      setError(err?.detail || err?.message || t('chatError'))
    } finally {
      setBusy(false)
    }
  }

  function toggleVoiceCommand() {
    if (listening) {
      try { recRef.current?.stop() } catch { /* ignore */ }
      setListening(false)
      return
    }
    const Recognition = window.SpeechRecognition || window.webkitSpeechRecognition
    if (!Recognition) {
      setError(t('voiceUnavailable'))
      return
    }
    setOpen(true)
    setError('')
    const rec = new Recognition()
    rec.lang = { en: 'en-IN', mr: 'mr-IN', hi: 'hi-IN' }[i18n.language] || 'en-IN'
    rec.interimResults = false
    rec.maxAlternatives = 1
    rec.onstart = () => setListening(true)
    rec.onresult = ev => {
      const transcript = ev.results?.[0]?.[0]?.transcript?.trim() || ''
      setListening(false)
      if (transcript) send(transcript)
    }
    rec.onerror = () => {
      setListening(false)
      setError(t('voiceFailed'))
    }
    rec.onend = () => setListening(false)
    recRef.current = rec
    try {
      rec.start()
    } catch {
      setListening(false)
      setError(t('voiceFailed'))
    }
  }

  return (
    <div className="chat-widget">
      {open && (
        <section className="chat-panel" aria-label={t('chatbotTitle')}>
          <div className="chat-head">
            <div>
              <strong><Sparkles size={15} className="inline-icon" /> {t('chatbotTitle')}</strong>
              <small>{listening ? t('voiceListening') : grievanceId ? `${t('trackingContext')}: ${grievanceId}` : t('chatbotSubtitle')}</small>
            </div>
            <div style={{ display: 'flex', gap: 4 }}>
              <button
                type="button"
                className="icon-btn"
                title={speakEnabled ? 'Mute voice reply' : 'Read replies aloud'}
                aria-label={speakEnabled ? 'Mute voice reply' : 'Read replies aloud'}
                onClick={() => {
                  if (speakEnabled) try { window.speechSynthesis?.cancel() } catch { /* ignore */ }
                  setSpeakEnabled(v => !v)
                }}
              >
                {speakEnabled ? <Volume2 size={17} /> : <VolumeX size={17} />}
              </button>
              <button type="button" className="icon-btn" aria-label={t('close')} onClick={() => setOpen(false)}>
                <X size={18} />
              </button>
            </div>
          </div>

          <div className="chat-body">
            {messages.length === 0 && (
              <div className="chat-welcome">
                <p>{t('chatbotWelcome')}</p>
                <p><small>Tip: tap the mic icon and say &ldquo;File a complaint&rdquo;, &ldquo;Track my complaint&rdquo;, &ldquo;Switch to Marathi&rdquo;, or ask any question.</small></p>
                <div className="chat-chips">
                  {[t('chatPrompt1'), t('chatPrompt2'), t('chatPrompt3')].map(prompt => (
                    <button key={prompt} type="button" onClick={() => send(prompt)}>
                      {prompt}
                    </button>
                  ))}
                </div>
              </div>
            )}

            {messages.map((m, i) => (
              <div key={i} className={`chat-msg chat-${m.role}`}>
                {(m.redacted || m.promptInjection) && (
                  <div className="chat-flag">
                    <ShieldAlert size={13} />
                    <span>{m.promptInjection ? t('chatSafetyFlag') : t('chatRedactedFlag')}</span>
                  </div>
                )}
                <p>{m.content}</p>
                {m.suggestedAction?.type === 'prefill_complaint' && (
                  <div className="chat-citations">
                    <button
                      type="button"
                      className="btn btn-primary"
                      style={{ marginTop: 6, padding: '6px 12px', fontSize: 13 }}
                      onClick={() => {
                        setOpen(false)
                        navigate(m.suggestedAction.to || '/complaints/new', {
                          state: { prefill: m.suggestedAction.prefill || {} },
                        })
                      }}
                    >
                      {m.suggestedAction.label || 'File this complaint'} →
                    </button>
                  </div>
                )}
                {m.citations?.length > 0 && (
                  <div className="chat-citations">
                    {m.citations.map((c, j) => (
                      <Link key={j} to={c.to || '#'} onClick={() => setOpen(false)}>
                        {c.label || c.id}
                      </Link>
                    ))}
                  </div>
                )}
                {m.role === 'assistant' && m.disclaimer && (
                  <small className="chat-meta">{m.mode} · {m.disclaimer}</small>
                )}
              </div>
            ))}

            {busy && (
              <div className="chat-msg chat-assistant chat-loading">
                <Loader2 size={15} className="spin" /> <span>{t('chatThinking')}</span>
              </div>
            )}

            {error && <p className="error chat-error" role="alert">{error}</p>}

            {!busy && messages.length > 0 && (
              <div className="chat-chips">
                {(suggestions.length > 0
                  ? suggestions
                  : [t('chatPrompt1'), t('chatPrompt2'), t('chatPrompt3')]
                ).slice(0, 3).map(s => (
                  <button key={s} type="button" onClick={() => send(s)}>{s}</button>
                ))}
              </div>
            )}
            <div ref={endRef} />
          </div>

          <form
            className="chat-input"
            onSubmit={e => { e.preventDefault(); send() }}
          >
            <button
              type="button"
              className={`btn ${listening ? 'btn-primary' : 'btn-secondary'}`}
              title={listening ? 'Stop listening' : 'Voice command (EN / HI / MR)'}
              aria-label={listening ? 'Stop listening' : 'Voice command'}
              disabled={busy}
              onClick={toggleVoiceCommand}
            >
              {listening ? <MicOff size={16} /> : <Mic size={16} />}
            </button>
            <input
              value={input}
              onChange={e => setInput(e.target.value)}
              placeholder={listening ? t('voiceListening') : t('chatPlaceholder')}
              maxLength={2000}
              disabled={busy}
            />
            <button type="submit" className="btn btn-primary" aria-label={t('chatSend')} disabled={busy || !input.trim()}>
              <Send size={16} />
            </button>
          </form>
        </section>
      )}

      <div style={{ display: 'flex', gap: 8, alignItems: 'center' }}>
        <button
          type="button"
          className="chat-fab"
          aria-label="Quick voice command"
          title="Voice command (English / हिन्दी / मराठी)"
          onClick={toggleVoiceCommand}
        >
          {listening ? <MicOff size={20} /> : <Mic size={20} />}
        </button>
        <button
          type="button"
          className="chat-fab"
          aria-label={t('chatbotTitle')}
          aria-expanded={open}
          onClick={() => setOpen(v => !v)}
        >
          {open ? <X size={21} /> : <MessageSquare size={21} />}
          <span>{t('chatbotButton')}</span>
        </button>
      </div>
    </div>
  )
}
