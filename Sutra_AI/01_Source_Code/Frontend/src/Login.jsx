import { useState } from 'react'
import { Link, useLocation, useNavigate, useSearchParams } from 'react-router-dom'
import { useTranslation } from 'react-i18next'
import { ArrowRight, Loader2, LogIn, ShieldCheck, UserPlus } from 'lucide-react'
import { Brand, Button, Field, LanguageSelect } from './components'
import { CityIllustration } from './Illustrations'
import { homeForRole, useAuth } from './auth'

export function Login() {
  const { t } = useTranslation()
  const { login, register, sessionExpired, setSessionExpired } = useAuth()
  const navigate = useNavigate()
  const loc = useLocation()
  const [params] = useSearchParams()
  const initialMode = params.get('mode') === 'register' ? 'register' : 'login'
  const portalHint = params.get('portal') || ''

  const [mode, setMode] = useState(initialMode)
  const [fullName, setFullName] = useState('')
  const [email, setEmail] = useState('')
  const [password, setPassword] = useState('')
  const [error, setError] = useState('')
  const [busy, setBusy] = useState(false)

  const expired = params.get('expired') === '1' || sessionExpired
  const fromPath = loc.state?.from || ''

  async function onSubmit(e) {
    e.preventDefault()
    setError('')
    setSessionExpired(false)
    setBusy(true)
    try {
      if (mode === 'register') {
        const res = await register(fullName.trim(), email.trim(), password)
        if (res?.access_token) {
          navigate('/citizen', { replace: true })
        } else {
          setMode('login')
          setError(t('registerSuccessLogin'))
        }
      } else {
        const user = await login(email.trim(), password)
        const target = homeForRole(user.role)
        if (fromPath && ((target === '/officer' && fromPath.startsWith('/officer')) || (target === '/citizen' && !fromPath.startsWith('/officer')))) {
          navigate(fromPath, { replace: true })
        } else {
          navigate(target, { replace: true })
        }
      }
    } catch (err) {
      setError(err?.detail || err?.message || t('authFailed'))
    } finally {
      setBusy(false)
    }
  }

  return (
    <>
      <header className="citizen-header">
        <div className="header-inner">
          <Brand />
          <div className="header-actions">
            <LanguageSelect />
            <Link className="outline-btn" to="/">{t('portalEntry')}</Link>
          </div>
        </div>
      </header>
      <main className="entry-main">
        <div className="entry-panel">
          <div className="entry-intro">
            <div className="eyebrow"><span className="eyebrow-line" />{t('service')}</div>
            <h1>{mode === 'register' ? t('createAccount') : t('signInTitle')}</h1>
            <p>
              {portalHint === 'officer'
                ? t('officerAuthPrompt')
                : mode === 'register'
                  ? t('registerPrompt')
                  : t('signInPrompt')}
            </p>
            <CityIllustration />
          </div>
          <section className="entry-choices" aria-label={mode === 'register' ? t('registerTab') : t('signInTab')}>
            <div className="tabs" role="tablist">
              <button
                type="button"
                role="tab"
                aria-selected={mode === 'login'}
                className={mode === 'login' ? 'selected' : ''}
                onClick={() => { setMode('login'); setError('') }}
              >
                <LogIn size={16} />{t('signInTab')}
              </button>
              <button
                type="button"
                role="tab"
                aria-selected={mode === 'register'}
                className={mode === 'register' ? 'selected' : ''}
                onClick={() => { setMode('register'); setError('') }}
              >
                <UserPlus size={16} />{t('registerTab')}
              </button>
            </div>

            {expired && (
              <div className="warning" role="status">
                <ShieldCheck size={18} />
                <span>{t('sessionExpiredNotice')}</span>
              </div>
            )}

            <form className="stack" onSubmit={onSubmit}>
              {mode === 'register' && (
                <Field label={t('fullName')}>
                  <input
                    required
                    minLength={2}
                    maxLength={200}
                    autoComplete="name"
                    value={fullName}
                    onChange={e => setFullName(e.target.value)}
                    placeholder={t('fullNameHint')}
                  />
                </Field>
              )}
              <Field label={t('emailLabel')}>
                <input
                  required
                  type="email"
                  autoComplete="email"
                  value={email}
                  onChange={e => setEmail(e.target.value)}
                  placeholder="name@example.com"
                />
              </Field>
              <Field label={t('passwordLabel')} hint={mode === 'register' ? t('passwordHint') : undefined}>
                <input
                  required
                  type="password"
                  minLength={mode === 'register' ? 8 : 1}
                  autoComplete={mode === 'register' ? 'new-password' : 'current-password'}
                  value={password}
                  onChange={e => setPassword(e.target.value)}
                  placeholder="••••••••"
                />
              </Field>

              {error && <p className="error" role="alert">{error}</p>}

              <Button type="submit" disabled={busy}>
                {busy ? <Loader2 size={17} className="spin" /> : null}
                <span>{mode === 'register' ? t('registerSubmit') : t('signInSubmit')}</span>
                <ArrowRight size={17} />
              </Button>
            </form>

            <p className="entry-note">
              <ShieldCheck size={14} className="inline-icon" /> {t('authSecurityNote')}
            </p>
          </section>
        </div>
      </main>
    </>
  )
}
