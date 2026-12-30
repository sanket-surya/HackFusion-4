import { createContext, useCallback, useContext, useEffect, useState } from 'react'
import { Navigate, useLocation, Link } from 'react-router-dom'
import { useTranslation } from 'react-i18next'
import { ShieldAlert, Loader2 } from 'lucide-react'
import {
  authApi,
  getStoredToken,
  setStoredToken,
  setUnauthorizedHandler,
} from './services/api'

const AuthContext = createContext(null)

export function homeForRole(role) {
  if (role === 'admin' || role === 'officer' || role === 'officer_basic') return '/officer'
  return '/citizen'
}

export function AuthProvider({ children }) {
  const [token, setToken] = useState(() => getStoredToken())
  const [user, setUser] = useState(null)
  const [loading, setLoading] = useState(() => Boolean(getStoredToken()))
  const [sessionExpired, setSessionExpired] = useState(false)

  const clearSession = useCallback((expired = false) => {
    setStoredToken('')
    setToken('')
    setUser(null)
    if (expired) setSessionExpired(true)
  }, [])

  useEffect(() => {
    setUnauthorizedHandler(() => {
      clearSession(true)
    })
    return () => setUnauthorizedHandler(null)
  }, [clearSession])

  useEffect(() => {
    let active = true
    const stored = getStoredToken()
    if (!stored) {
      setLoading(false)
      return () => { active = false }
    }
    setLoading(true)
    authApi.me()
      .then(res => {
        if (!active) return
        setUser(res?.user || null)
        setToken(stored)
        setSessionExpired(false)
      })
      .catch(() => {
        if (!active) return
        clearSession(true)
      })
      .finally(() => {
        if (active) setLoading(false)
      })
    return () => { active = false }
  }, [clearSession])

  const login = useCallback(async (email, password) => {
    const res = await authApi.login({ email, password })
    if (!res?.access_token || !res?.user) {
      throw new Error('Server did not return a valid session token.')
    }
    setStoredToken(res.access_token)
    setToken(res.access_token)
    setUser(res.user)
    setSessionExpired(false)
    return res.user
  }, [])

  const register = useCallback(async (fullName, email, password) => {
    const res = await authApi.register({ full_name: fullName, email, password })
    if (!res?.user) throw new Error('Registration did not return a user account.')
    if (res.access_token) {
      setStoredToken(res.access_token)
      setToken(res.access_token)
      setUser(res.user)
      setSessionExpired(false)
    }
    return res
  }, [])

  const logout = useCallback(async () => {
    try {
      if (getStoredToken()) await authApi.logout()
    } catch {
      // always clear local session even if server unreachable or token already expired
    } finally {
      clearSession(false)
    }
  }, [clearSession])

  const role = user?.role || ''
  const isOfficer = role === 'officer' || role === 'officer_basic' || role === 'admin'
  const isAdmin = role === 'admin'
  const isCitizen = role === 'citizen'

  return (
    <AuthContext.Provider
      value={{
        token,
        user,
        role,
        loading,
        sessionExpired,
        setSessionExpired,
        isAuthenticated: Boolean(token && user),
        isOfficer,
        isAdmin,
        isCitizen,
        login,
        register,
        logout,
      }}
    >
      {children}
    </AuthContext.Provider>
  )
}

export const useAuth = () => useContext(AuthContext)

export function ProtectedRoute({ allowedRoles, children }) {
  const { loading, isAuthenticated, role, sessionExpired } = useAuth()
  const { t } = useTranslation()
  const loc = useLocation()

  if (loading) {
    return (
      <div className="entry-main">
        <div className="panel auth-loading">
          <Loader2 size={24} className="spin" />
          <span>{t('loadingSession')}</span>
        </div>
      </div>
    )
  }

  if (!isAuthenticated) {
    const qs = sessionExpired ? '?expired=1' : ''
    return <Navigate to={`/login${qs}`} state={{ from: loc.pathname + loc.search }} replace />
  }

  if (allowedRoles && !allowedRoles.includes(role)) {
    return (
      <div className="entry-main">
        <div className="panel stack auth-denied">
          <div className="step-icon"><ShieldAlert size={23} /></div>
          <h1>{t('accessDenied')}</h1>
          <p>{t('accessDeniedText')}</p>
          <div className="button-row">
            <Link className="btn btn-primary" to={homeForRole(role)}>{t('goToMyPortal')}</Link>
            <Link className="btn btn-secondary" to="/login">{t('switchAccount')}</Link>
          </div>
        </div>
      </div>
    )
  }

  return children
}
