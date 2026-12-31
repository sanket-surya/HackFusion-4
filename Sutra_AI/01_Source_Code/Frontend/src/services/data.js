const day = 86400000
const stamp = offset => new Date(Date.now() + offset * day).toISOString()
export const categories = ['water', 'roads', 'waste', 'other']
export const departments = { water: 'waterDept', roads: 'roadsDept', waste: 'wasteDept', other: 'generalDept' }
export const statuses = ['pending', 'progress', 'resolved', 'disputed']
export const sampleLocations = ['market', 'station', 'garden']
export const sampleDescriptions = ['sampleWater', 'sampleRoad', 'sampleWaste']

export function seedData() {
  const specs = [
    ['water','pending','high',0,0,'W01'], ['roads','progress','high',1,1,'R01'],
    ['waste','resolved','normal',2,2,'S01'], ['water','progress','normal',0,0,'W01'],
    ['roads','pending','normal',1,1,'R02'], ['waste','pending','normal',2,2,'S02'],
    ['water','disputed','high',0,0,'W02'],
  ]
  const complaints = specs.map(([category,status,priority,loc,desc,incident], i) => {
    const created = stamp(-i-1)
    const events = [{ type:'receivedEvent', at:created, actor:'citizen' }]
    if (i===1) events.push({ type:'reviewEvent', at:stamp(-i-0.8), actor:'demoOfficer' })
    if (status !== 'pending') events.push({ type:'workEvent', at:stamp(-i-0.5), actor:'demoOfficer' })
    if (status === 'resolved' || status === 'disputed') events.push({ type:'resolvedEvent', at:stamp(-i-0.2), actor:'demoOfficer' })
    if (status === 'disputed') events.push({ type:'dispute', at:stamp(-i-0.1), actor:'citizen' })
    if (i===6) events.push({type:'slaBreachEvent',at:stamp(5-i),actor:'demoOfficer'})
    if (i===0) events.push(
      {type:'handoffEvent',at:stamp(-0.8),actor:'demoOfficer',from:'waterDept',to:'roadsDept'},
      {type:'handoffEvent',at:stamp(-0.6),actor:'demoOfficer',from:'roadsDept',to:'waterDept'},
    )
    return { id:'RSL-26-' + String(1041+i), category, department:departments[category], status, priority,
      locationKey:sampleLocations[loc], descriptionKey:sampleDescriptions[desc], incident, created,
      due:stamp(5-i), events, files:[], sensitive:i===6, evidenceState:'pending',
      handoffs:category==='water' && i===0 ? [
        {from:'waterDept',to:'roadsDept',at:stamp(-0.8)},
        {from:'roadsDept',to:'waterDept',at:stamp(-0.6)},
      ] : [] }
  })
  return { complaints, drafts:[], queue:[], activePolicy:2, policyHistory:[{ version:2, at:stamp(-3) },{version:1,at:stamp(-30)}], audit:[] }
}

export function suggestCategory(value) {
  const s = value.toLowerCase()
  if (/water|पाणी|पानी|जल|नळ|नल/.test(s)) return 'water'
  if (/road|pothole|street|रस्त|खड्ड|सड़क|गड्ढ/.test(s)) return 'roads'
  if (/waste|garbage|trash|कचरा|कूड़ा/.test(s)) return 'waste'
  return 'other'
}
export function newComplaint(form, policyVersion=2) {
  const now = new Date().toISOString()
  return { ...form, id:'RSL-D-' + crypto.randomUUID().slice(0,8).toUpperCase(), created:now,
    due:new Date(Date.now()+({1:7,2:5,3:5}[policyVersion] || 7)*day).toISOString(), status:'pending', priority:'normal',
    department:form.department || departments[form.category], events:[{type:'receivedEvent', at:now, actor:'citizen'}],
    evidenceState:'pending', incident:'', sensitive:false }
}
export function summarize(value) {
  const text=value.trim().replace(/\s+/g,' ')
  const first=text.match(/^.*?[.!?।](?:\s|$)/)?.[0]?.trim() || text
  return first.length>240 ? first.slice(0,237).trimEnd()+'…' : first
}
export function addEvent(record, type, actor = 'demoOfficer', note = '') {
  return { ...record, events:[...record.events, {type, actor, note, at:new Date().toISOString()}] }
}
export function loadData() {
  try { const raw = localStorage.getItem('resolve-data-v1'); return raw ? JSON.parse(raw) : seedData() }
  catch { return seedData() }
}
export function saveData(data) {
  try { localStorage.setItem('resolve-data-v1', JSON.stringify(data)) } catch {}
}
