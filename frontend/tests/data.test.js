import test from 'node:test'
import assert from 'node:assert/strict'
import { seedData, suggestCategory, newComplaint, addEvent, departments } from '../src/services/data.js'
import { readFileSync } from 'node:fs'

test('translations have matching nonempty keys',()=>{
  const dictionaries=['en','mr','hi'].map(l=>JSON.parse(readFileSync(new URL('../src/locales/'+l+'/translation.json',import.meta.url),'utf8')))
  const keys=Object.keys(dictionaries[0]).sort()
  for(const d of dictionaries) {
    assert.deepEqual(Object.keys(d).sort(),keys)
    assert.ok(Object.values(d).every(v=>typeof v==='string'&&v.trim()))
  }
})
test('local suggestions recognize all three languages',()=>{
  for(const text of ['water leak','पाणी गळती','पानी की कमी']) assert.equal(suggestCategory(text),'water')
  for(const text of ['road repair','रस्त्यावर खड्डा','सड़क का गड्ढा']) assert.equal(suggestCategory(text),'roads')
  for(const text of ['garbage','कचरा','कूड़ा']) assert.equal(suggestCategory(text),'waste')
})
test('sample and new records have consistent departments and event history',()=>{
  for(const c of seedData().complaints) assert.equal(c.department,departments[c.category])
  const c=newComplaint({description:'Water leak',location:'Market',category:'water',files:[]})
  assert.equal(c.status,'pending')
  assert.equal(c.department,'waterDept')
  const updated=addEvent(c,'approvedEvent')
  assert.equal(updated.events.length,2)
  assert.equal(c.events.length,1)
})
