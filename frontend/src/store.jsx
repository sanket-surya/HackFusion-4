import { createContext, useContext, useEffect, useState } from 'react'

const DRAFTS_KEY = 'sutra-offline-drafts-v1'
const QUEUE_KEY = 'sutra-offline-queue-v1'

function readJson(key, fallback) {
  try {
    const raw = localStorage.getItem(key)
    return raw ? JSON.parse(raw) : fallback
  } catch {
    return fallback
  }
}

function writeJson(key, value) {
  try {
    localStorage.setItem(key, JSON.stringify(value))
  } catch {
    // ignore quota errors
  }
}

const Context = createContext(null)

export function Store({ children }) {
  const [drafts, setDrafts] = useState(() => readJson(DRAFTS_KEY, []))
  const [queue, setQueue] = useState(() => readJson(QUEUE_KEY, []))
  const [notice, setNotice] = useState('')
  const [online, setOnline] = useState(navigator.onLine)

  useEffect(() => { writeJson(DRAFTS_KEY, drafts) }, [drafts])
  useEffect(() => { writeJson(QUEUE_KEY, queue) }, [queue])

  useEffect(() => {
    const update = () => setOnline(navigator.onLine)
    window.addEventListener('online', update)
    window.addEventListener('offline', update)
    return () => {
      window.removeEventListener('online', update)
      window.removeEventListener('offline', update)
    }
  }, [])

  useEffect(() => {
    if (!notice) return
    const timer = setTimeout(() => setNotice(''), 5000)
    return () => clearTimeout(timer)
  }, [notice])

  return (
    <Context.Provider
      value={{
        drafts,
        setDrafts,
        queue,
        setQueue,
        notice,
        setNotice,
        online,
      }}
    >
      {children}
    </Context.Provider>
  )
}

export const useStore = () => useContext(Context)
