import i18n from 'i18next'
import { initReactI18next } from 'react-i18next'
import en from './locales/en/translation.json'
import mr from './locales/mr/translation.json'
import hi from './locales/hi/translation.json'

export const languages = ['en', 'mr', 'hi']
let initial = 'en'
try {
  const saved = localStorage.getItem('resolve-language')
  if (languages.includes(saved)) initial = saved
} catch {}

i18n.use(initReactI18next).init({
  resources: { en: { translation: en }, mr: { translation: mr }, hi: { translation: hi } },
  lng: initial, fallbackLng: 'en', interpolation: { escapeValue: false },
})
i18n.on('languageChanged', lng => {
  document.documentElement.lang = lng
  try { localStorage.setItem('resolve-language', lng) } catch {}
})
document.documentElement.lang = initial
export default i18n
