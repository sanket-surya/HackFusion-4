import { useEffect, useRef, useState } from 'react'
import { Link, useMatch } from 'react-router-dom'
import { useTranslation } from 'react-i18next'
import { MessageSquare, Send, X, ShieldAlert, Loader2, Sparkles } from 'lucide-react'
import { aiApi } from './services/api'

export function ChatWidget() {
  const { t, i18n } = useTranslation()
  const detailMatch = useMatch('/complaints/:id')
  const grievanceId = detailMatch?.params?.id && detailMatch.params.id !== 'new'
    ? detailMatch.params.id
    : null

  const [open, setOpen] = useState(false)
  const [input, setInput] = useState('')
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState('')
  const [messages, setMessages] = useState([])
  const [suggestions, setSuggestions] = useState([])
  const endRef = useRef(null)

  useEffect(() => {
    if (open) endRef.current?.scrollIntoView({ behavior: 'smooth' })
  }, [messages, open, busy])

  async function send(text) {
    const clean = (text ?? input).trim()
    if (!clean || busy) return
    setError('')
    setInput('')
    const history = messages.slice(-10).map(m => ({ role: m.role, content: m.content }))
    const userMsg = { role: 'user', content: clean, at: new Date().toISOString() }
    setMessages(prev => [...prev, userMsg])
    setBusy(true)
    try {
      const res = await aiApi.chat({
        message: clean,
        language: i18n.language || 'en',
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
          redacted: Boolean(res.redacted),
          promptInjection: Boolean(res.prompt_injection_detected),
          disclaimer: res.disclaimer,
          at: new Date().toISOString(),
        },
      ])
      setSuggestions(Array.isArray(res.suggestions) ? res.suggestions : [])
    } catch (err) {
      setError(err?.detail || err?.message || t('chatError'))
    } finally {
      setBusy(false)
    }
  }

  return (
    <div className="chat-widget">
      {open && (
        <section className="chat-panel" aria-label={t('chatbotTitle')}>
          <div className="chat-head">
            <div>
              <strong><Sparkles size={15} className="inline-icon" /> {t('chatbotTitle')}</strong>
              <small>{grievanceId ? `${t('trackingContext')}: ${grievanceId}` : t('chatbotSubtitle')}</small>
            </div>
            <button type="button" className="icon-btn" aria-label={t('close')} onClick={() => setOpen(false)}>
              <X size={18} />
            </button>
          </div>

          <div className="chat-body">
            {messages.length === 0 && (
              <div className="chat-welcome">
                <p>{t('chatbotWelcome')}</p>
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

            {!busy && suggestions.length > 0 && (
              <div className="chat-chips">
                {suggestions.slice(0, 3).map(s => (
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
            <input
              value={input}
              onChange={e => setInput(e.target.value)}
              placeholder={t('chatPlaceholder')}
              maxLength={2000}
              disabled={busy}
            />
            <button type="submit" className="btn btn-primary" aria-label={t('chatSend')} disabled={busy || !input.trim()}>
              <Send size={16} />
            </button>
          </form>
        </section>
      )}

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
  )
}
