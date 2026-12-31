const TOKEN_KEY = 'sutra-access-token'
const API_BASE = (import.meta.env?.VITE_API_BASE_URL || '').replace(/\/+$/, '')

let unauthorizedHandler = null

export function setUnauthorizedHandler(fn) {
  unauthorizedHandler = fn
}

export function getStoredToken() {
  try {
    return sessionStorage.getItem(TOKEN_KEY) || ''
  } catch {
    return ''
  }
}

export function setStoredToken(token) {
  try {
    if (token) sessionStorage.setItem(TOKEN_KEY, token)
    else sessionStorage.removeItem(TOKEN_KEY)
  } catch {
    // ignore storage errors
  }
}

export class ApiError extends Error {
  constructor(status, detail, data = null) {
    super(detail || `Request failed (${status})`)
    this.name = 'ApiError'
    this.status = status
    this.detail = detail || `Request failed (${status})`
    this.data = data
  }
}

function extractDetail(data, fallback) {
  if (!data) return fallback
  if (typeof data === 'string') return data
  if (typeof data.detail === 'string') return data.detail
  if (Array.isArray(data.detail)) {
    return data.detail
      .map(err => (err && typeof err.msg === 'string' ? err.msg : JSON.stringify(err)))
      .join('; ')
  }
  if (typeof data.message === 'string') return data.message
  return fallback
}

function buildQuery(params = {}) {
  const qs = new URLSearchParams()
  for (const [k, v] of Object.entries(params)) {
    if (v !== undefined && v !== null && v !== '') qs.set(k, String(v))
  }
  const str = qs.toString()
  return str ? `?${str}` : ''
}

export async function apiFetch(path, options = {}) {
  const {
    method = 'GET',
    body,
    formData,
    headers = {},
    skipAuth = false,
    signal,
    rawResponse = false,
  } = options

  const reqHeaders = { ...headers }
  if (!skipAuth) {
    const token = getStoredToken()
    if (token) reqHeaders.Authorization = `Bearer ${token}`
  }

  let payload
  if (formData) {
    payload = formData
  } else if (body !== undefined) {
    reqHeaders['Content-Type'] = reqHeaders['Content-Type'] || 'application/json'
    payload = typeof body === 'string' ? body : JSON.stringify(body)
  }

  let res
  try {
    res = await fetch(`${API_BASE}${path}`, {
      method,
      headers: reqHeaders,
      body: payload,
      signal,
    })
  } catch (err) {
    if (err?.name === 'AbortError') throw err
    throw new ApiError(0, 'Unable to reach the Sutra AI server. Check your connection.')
  }

  if (rawResponse) {
    if (!res.ok) {
      let data = null
      try { data = await res.json() } catch { /* ignore */ }
      if (res.status === 401 && !skipAuth && unauthorizedHandler) {
        unauthorizedHandler()
      }
      throw new ApiError(res.status, extractDetail(data, res.statusText), data)
    }
    return res
  }

  let data = null
  const contentType = (res.headers.get('content-type') || '').toLowerCase()
  if (res.status !== 204) {
    try {
      data = contentType.includes('application/json') ? await res.json() : await res.text()
    } catch {
      data = null
    }
  }

  if (!res.ok) {
    if (res.status === 401 && !skipAuth && unauthorizedHandler) {
      unauthorizedHandler()
    }
    throw new ApiError(res.status, extractDetail(data, res.statusText || 'Request failed'), data)
  }
  return data
}

export const authApi = {
  register: payload => apiFetch('/api/auth/register', { method: 'POST', body: payload, skipAuth: true }),
  login: payload => apiFetch('/api/auth/login', { method: 'POST', body: payload, skipAuth: true }),
  logout: () => apiFetch('/api/auth/logout', { method: 'POST' }),
  me: () => apiFetch('/api/auth/me'),
  listUsers: () => apiFetch('/api/auth/users'),
  createOfficer: payload => apiFetch('/api/auth/officers', { method: 'POST', body: payload }),
  patchUser: (userId, payload) =>
    apiFetch(`/api/auth/users/${encodeURIComponent(userId)}`, { method: 'PATCH', body: payload }),
}

export const catalogApi = {
  listCategories: (includeInactive = false) =>
    apiFetch(`/api/categories${buildQuery({ include_inactive: includeInactive ? true : undefined })}`),
  createCategory: payload => apiFetch('/api/categories', { method: 'POST', body: payload }),
  updateCategory: (id, payload) =>
    apiFetch(`/api/categories/${encodeURIComponent(id)}`, { method: 'PATCH', body: payload }),
  listDepartments: (includeInactive = false) =>
    apiFetch(`/api/departments${buildQuery({ include_inactive: includeInactive ? true : undefined })}`),
  createDepartment: payload => apiFetch('/api/departments', { method: 'POST', body: payload }),
  updateDepartment: (id, payload) =>
    apiFetch(`/api/departments/${encodeURIComponent(id)}`, { method: 'PATCH', body: payload }),
  listCapabilities: (params = {}) =>
    apiFetch(`/api/department-capabilities${buildQuery(params)}`),
  createCapability: payload =>
    apiFetch('/api/department-capabilities', { method: 'POST', body: payload }),
  listHistory: (params = {}) =>
    apiFetch(`/api/grievances/history${buildQuery(params)}`),
}

export const intakeApi = {
  draft: payload => apiFetch('/api/intake/draft', { method: 'POST', body: payload }),
  voice: payload => apiFetch('/api/intake/voice', { method: 'POST', body: payload }),
  status: grievanceId => apiFetch(`/api/intake/status/${encodeURIComponent(grievanceId)}`),
  submit: payload => apiFetch('/api/grievances', { method: 'POST', body: payload }),
}

export const grievancesApi = {
  list: (params = {}) => apiFetch(`/api/grievances${buildQuery(params)}`),
  get: id => apiFetch(`/api/grievances/${encodeURIComponent(id)}`),
  assign: (id, payload) =>
    apiFetch(`/api/grievances/${encodeURIComponent(id)}/assign`, { method: 'PATCH', body: payload }),
  listAssignments: id =>
    apiFetch(`/api/grievances/${encodeURIComponent(id)}/assignments`),
  addSupportingDept: (id, payload) =>
    apiFetch(`/api/grievances/${encodeURIComponent(id)}/supporting-departments`, { method: 'POST', body: payload }),
  updateStatus: (id, payload) =>
    apiFetch(`/api/grievances/${encodeURIComponent(id)}/status`, { method: 'PATCH', body: payload }),
  duplicates: id => apiFetch(`/api/grievances/${encodeURIComponent(id)}/duplicates`),
  sla: id => apiFetch(`/api/grievances/${encodeURIComponent(id)}/sla`),
  audit: id => apiFetch(`/api/grievances/${encodeURIComponent(id)}/audit`),
  listAttachments: id => apiFetch(`/api/grievances/${encodeURIComponent(id)}/attachments`),
  uploadAttachment: (id, file, opts = {}) => {
    const fd = new FormData()
    fd.append('file', file)
    return apiFetch(
      `/api/grievances/${encodeURIComponent(id)}/attachments${buildQuery({
        evidence_role: opts.evidence_role || 'citizen',
        captured_at: opts.captured_at,
        gps_lat: opts.gps_lat,
        gps_lon: opts.gps_lon,
      })}`,
      { method: 'POST', formData: fd },
    )
  },
  fetchAttachmentBlob: async (grievanceId, attachmentId) => {
    const res = await apiFetch(
      `/api/grievances/${encodeURIComponent(grievanceId)}/attachments/${encodeURIComponent(attachmentId)}`,
      { rawResponse: true },
    )
    return res.blob()
  },
}

export const reviewApi = {
  list: (status = 'PENDING') => apiFetch(`/api/review-queue${buildQuery({ status })}`),
  get: itemId => apiFetch(`/api/review-queue/${encodeURIComponent(itemId)}`),
  act: (itemId, payload) =>
    apiFetch(`/api/review-queue/${encodeURIComponent(itemId)}/action`, { method: 'POST', body: payload }),
}

export const workOrdersApi = {
  list: (params = {}) => apiFetch(`/api/work-orders${buildQuery(params)}`),
  create: payload => apiFetch('/api/work-orders', { method: 'POST', body: payload }),
}

export const opsApi = {
  health: () => apiFetch('/api/health', { skipAuth: true }),
  incidents: () => apiFetch('/api/incidents'),
  notifications: (params = {}) => apiFetch(`/api/notifications${buildQuery(params)}`),
  hotspots: (limit = 25) => apiFetch(`/api/analytics/hotspots${buildQuery({ limit })}`),
  metrics: () => apiFetch('/api/operations/metrics'),
  auditLogs: (params = {}) => apiFetch(`/api/audit-logs${buildQuery(params)}`),
  traces: (limit = 25) => apiFetch(`/api/traces${buildQuery({ limit })}`),
  traceById: id => apiFetch(`/api/traces/${encodeURIComponent(id)}`),
}

export const aiApi = {
  chat: payload => apiFetch('/api/chat', { method: 'POST', body: payload }),
  translate: payload => apiFetch('/api/translate', { method: 'POST', body: payload }),
}

export const emailNotifApi = {
  list: (params = {}) => apiFetch(`/api/email-notifications${buildQuery(params)}`),
  getPreferences: () => apiFetch('/api/email-notifications/preferences'),
  updatePreferences: payload =>
    apiFetch('/api/email-notifications/preferences', { method: 'PUT', body: payload }),
  status: () => apiFetch('/api/email-notifications/status'),
  retry: id =>
    apiFetch(`/api/email-notifications/${encodeURIComponent(id)}/retry`, { method: 'POST' }),
}

export const extensionsApi = {
  // Ext 01: Policy Snapshots
  listPolicies: () => apiFetch('/api/extensions/policies'),
  activatePolicy: version =>
    apiFetch(`/api/extensions/policies/${encodeURIComponent(version)}/activate`, { method: 'POST' }),
  rollbackPolicy: version =>
    apiFetch(`/api/extensions/policies/${encodeURIComponent(version)}/rollback`, { method: 'POST' }),
  // Ext 02: Security Events
  listSecurityEvents: (limit = 50) =>
    apiFetch(`/api/extensions/security-events${buildQuery({ limit })}`),
  // Ext 03: Task DAG
  getTasks: grievanceId =>
    apiFetch(`/api/extensions/grievances/${encodeURIComponent(grievanceId)}/tasks`),
  createTask: (grievanceId, payload) =>
    apiFetch(`/api/extensions/grievances/${encodeURIComponent(grievanceId)}/tasks`, { method: 'POST', body: payload }),
  addDependency: (grievanceId, payload) =>
    apiFetch(`/api/extensions/grievances/${encodeURIComponent(grievanceId)}/task-dependencies`, { method: 'POST', body: payload }),
  completeTask: (taskId, notes = '') =>
    apiFetch(`/api/extensions/tasks/${encodeURIComponent(taskId)}/complete`, { method: 'POST', body: { notes } }),
  // Ext 04: Evidence Verification
  verifyEvidence: grievanceId =>
    apiFetch(`/api/extensions/grievances/${encodeURIComponent(grievanceId)}/verify-evidence`, { method: 'POST' }),
  listVerifications: grievanceId =>
    apiFetch(`/api/extensions/grievances/${encodeURIComponent(grievanceId)}/evidence-verifications`),
  // Ext 05: Offline Sync & Silent Citizen
  offlineSync: (clientRequestId, grievance) =>
    apiFetch('/api/extensions/offline-sync', {
      method: 'POST',
      body: { client_request_id: clientRequestId, grievance },
    }),
  listFollowups: () => apiFetch('/api/extensions/followups'),
  respondFollowup: (grievanceId, responseText) =>
    apiFetch(`/api/extensions/grievances/${encodeURIComponent(grievanceId)}/citizen-response`, {
      method: 'POST',
      body: { response_text: responseText },
    }),
  sweepSilentCitizens: () =>
    apiFetch('/api/extensions/silent-citizens/sweep', { method: 'POST' }),
  // Ext 06: Recurring Analytics
  recurringAnalytics: () => apiFetch('/api/extensions/analytics/recurring'),
  // Ext 07: Multi-Tier Escalation & Reopening
  listEscalations: grievanceId =>
    apiFetch(`/api/extensions/grievances/${encodeURIComponent(grievanceId)}/escalations`),
  escalate: (grievanceId, payload) =>
    apiFetch(`/api/extensions/grievances/${encodeURIComponent(grievanceId)}/escalate`, { method: 'POST', body: payload }),
  reopen: (grievanceId, reason) =>
    apiFetch(`/api/extensions/grievances/${encodeURIComponent(grievanceId)}/reopen`, {
      method: 'POST',
      body: { reason },
    }),
}
