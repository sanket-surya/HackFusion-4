import { chromium } from 'playwright'
import { existsSync } from 'node:fs'
import assert from 'node:assert/strict'

const chrome='C:/Program Files/Google/Chrome/Application/chrome.exe'
const browser=await chromium.launch({headless:true,...(process.env.BROWSER_PATH ? {executablePath:process.env.BROWSER_PATH} : existsSync(chrome) ? {executablePath:chrome} : {})})
const context=await browser.newContext()
const page=await context.newPage()
const base=process.env.TEST_URL || 'http://127.0.0.1:4173'
const errors=[]
page.on('pageerror',e=>errors.push(e.message))
try {
  await page.goto(base)
  await page.evaluate(async()=>{await navigator.serviceWorker.ready})
  await page.waitForFunction(()=>Boolean(navigator.serviceWorker.controller))
  await page.goto(base+'/officer/case/RSL-26-1041')
  await page.getByRole('button',{name:'Override recommendation'}).click()
  await page.getByLabel('Decision note').fill('Review the supply line.')
  await page.getByRole('button',{name:'Save',exact:true}).click()
  await page.getByText('Review the supply line.').waitFor()
  await page.goto(base+'/officer/policy')
  await page.getByLabel('Select version').selectOption('3')
  await page.getByRole('button',{name:'Activate version'}).click()
  await page.getByRole('button',{name:'Save',exact:true}).click()
  await context.setOffline(true)
  await page.goto(base+'/complaints/new')
  await page.getByLabel('Complaint description').fill('Water pipe is leaking.')
  await page.getByLabel('Location',{exact:true}).fill('Market')
  await page.getByLabel('Nearby landmark').fill('Library')
  await page.getByLabel('Contact preference').selectOption('inApp')
  await page.getByLabel('Choose images or documents').setInputFiles({
    name:'evidence.png',mimeType:'image/png',
    buffer:Buffer.from('iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mP8/x8AAwMCAO+/aS8AAAAASUVORK5CYII=','base64')
  })
  await page.getByText('evidence.png').waitFor()
  await page.getByRole('button',{name:'Save draft'}).click()
  await page.reload()
  await page.getByRole('link',{name:'Resume'}).click()
  assert.equal(await page.getByLabel('Complaint description').inputValue(),'Water pipe is leaking.')
  await page.getByRole('button',{name:'Review complaint'}).click()
  await page.getByRole('button',{name:'Confirm and queue locally'}).click()
  assert.equal(await page.getByRole('button',{name:'Sync demo queue'}).isDisabled(),true)
  await context.setOffline(false)
  await page.getByRole('button',{name:'Sync demo queue'}).click()
  await page.goto(base+'/officer/evidence')
  const id=await page.locator('select option[value^="RSL-D-"]').first().getAttribute('value')
  await page.getByLabel('Choose a complaint').selectOption(id)
  await page.locator('.evidence-frame img').waitFor()
  await page.getByRole('button',{name:'Approve',exact:true}).click()
  assert.deepEqual(errors,[])
  console.log('Production offline, evidence, policy and review flows passed.')
} finally {await browser.close()}
