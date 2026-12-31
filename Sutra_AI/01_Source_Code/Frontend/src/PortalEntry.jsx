import { Link } from 'react-router-dom'
import { useTranslation } from 'react-i18next'
import { UserRound, ClipboardList, ArrowRight, LogIn } from 'lucide-react'
import { Brand, LanguageSelect } from './components'
import { CityIllustration } from './Illustrations'
import { useAuth } from './auth'

export function PortalEntry() {
  const { t } = useTranslation()
  const { isAuthenticated, role, isOfficer } = useAuth()

  const choices = [
    {
      role: 'citizen',
      desc: 'citizenEntryDesc',
      to: isAuthenticated && role === 'citizen' ? '/citizen' : '/login?portal=citizen',
      Icon: UserRound,
    },
    {
      role: 'officer',
      desc: 'officerEntryDesc',
      to: isAuthenticated && isOfficer ? '/officer' : '/login?portal=officer',
      Icon: ClipboardList,
    },
  ]

  return (
    <>
      <header className="citizen-header">
        <div className="header-inner">
          <Brand />
          <div className="header-actions">
            <LanguageSelect />
            <Link className="outline-btn" to={isAuthenticated ? (isOfficer ? '/officer' : '/citizen') : '/login'}>
              <LogIn size={16} />{isAuthenticated ? t('openPortal') : t('signInTab')}
            </Link>
          </div>
        </div>
      </header>
      <main className="entry-main">
        <div className="entry-panel">
          <div className="entry-intro">
            <div className="eyebrow"><span className="eyebrow-line" />{t('service')}</div>
            <h1>{t('portalEntry')}</h1>
            <p>{t('entryPrompt')}</p>
            <CityIllustration />
          </div>
          <section className="entry-choices" aria-label={t('choosePortal')}>
            <h2>{t('choosePortal')}</h2>
            {choices.map(({ role: r, desc, to, Icon }) => (
              <Link className="entry-choice" key={r} to={to}>
                <span className="step-icon"><Icon size={23} /></span>
                <span className="entry-choice-text">
                  <strong>{t(r)}</strong>
                  <small>{t(desc)}</small>
                </span>
                <ArrowRight size={19} />
              </Link>
            ))}
            <p className="entry-note">{t('entryAuthNote')}</p>
          </section>
        </div>
      </main>
    </>
  )
}
