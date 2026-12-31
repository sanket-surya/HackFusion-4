import { createRoot } from 'react-dom/client'
import { BrowserRouter, Routes, Route, Navigate } from 'react-router-dom'
import './i18n'
import '@fontsource-variable/inter'
import '@fontsource-variable/noto-sans-devanagari'
import './styles.css'
import { Store } from './store'
import { AuthProvider, ProtectedRoute } from './auth'
import { Toast } from './components'
import { PortalEntry } from './PortalEntry'
import { Login } from './Login'
import {
  CitizenLayout,
  Landing,
  ComplaintList,
  ComplaintForm,
  ComplaintDetail,
  Track,
  Drafts,
} from './Citizen'
import {
  OfficerLayout,
  Dashboard,
  OfficerList,
  CaseReview,
  Dependencies,
  Evidence,
  Escalations,
  Hotspots,
  Policy,
  UsersAdmin,
  Audit,
} from './Officer'

function CitizenRoutes() {
  return (
    <ProtectedRoute allowedRoles={['citizen', 'officer', 'officer_basic', 'admin']}>
      <CitizenLayout>
        <Routes>
          <Route path="/citizen" element={<Landing />} />
          <Route path="/complaints" element={<ComplaintList />} />
          <Route path="/complaints/new" element={<ComplaintForm />} />
          <Route path="/complaints/:id" element={<ComplaintDetail />} />
          <Route path="/track" element={<Track />} />
          <Route path="/drafts" element={<Drafts />} />
          <Route path="*" element={<Navigate to="/" replace />} />
        </Routes>
      </CitizenLayout>
    </ProtectedRoute>
  )
}

function Root() {
  return (
    <BrowserRouter>
      <AuthProvider>
        <Store>
          <Routes>
            <Route path="/" element={<PortalEntry />} />
            <Route path="/login" element={<Login />} />
            <Route
              path="/officer"
              element={
                <ProtectedRoute allowedRoles={['officer', 'officer_basic', 'admin']}>
                  <OfficerLayout />
                </ProtectedRoute>
              }
            >
              <Route index element={<Dashboard />} />
              {['all', 'pending', 'high', 'sensitive', 'predictions'].map(kind => (
                <Route key={kind} path={kind} element={<OfficerList key={kind} kind={kind} />} />
              ))}
              <Route path="case/:id" element={<CaseReview />} />
              <Route path="dependencies" element={<Dependencies />} />
              <Route path="evidence" element={<Evidence />} />
              <Route path="escalations" element={<Escalations />} />
              <Route path="hotspots" element={<Hotspots />} />
              <Route path="policy" element={<Policy />} />
              <Route
                path="users"
                element={
                  <ProtectedRoute allowedRoles={['admin']}>
                    <UsersAdmin />
                  </ProtectedRoute>
                }
              />
              <Route path="audit" element={<Audit />} />
            </Route>
            <Route path="*" element={<CitizenRoutes />} />
          </Routes>
          <Toast />
        </Store>
      </AuthProvider>
    </BrowserRouter>
  )
}

createRoot(document.getElementById('root')).render(<Root />)

if (import.meta.env.PROD && 'serviceWorker' in navigator) {
  window.addEventListener('load', () => navigator.serviceWorker.register('/sw.js').catch(() => {}))
}
