import { chromium } from 'playwright'
import assert from 'node:assert/strict'
import { existsSync, mkdirSync } from 'node:fs'
import en from '../src/locales/en/translation.json' with {type:'json'}
import mr from '../src/locales/mr/translation.json' with {type:'json'}
import hi from '../src/locales/hi/translation.json' with {type:'json'}

const edge='C:/Program Files (x86)/Microsoft/Edge/Application/msedge.exe'
const browser=await chromium.launch({headless:true,...(process.env.BROWSER_PATH ? {executablePath:process.env.BROWSER_PATH} : existsSync(edge) ? {executablePath:edge} : {})})
const page=await browser.newPage({viewport:{width:1440,height:900}})
const errors=[]
page.on('pageerror',e=>errors.push(e.message))
const base=process.env.TEST_URL || 'http://127.0.0.1:5173'
try {
  for(const lang of ['en','mr','hi']) {
    await page.goto(base)
    await page.locator('.language-select select').selectOption(lang)
    const dict={en,mr,hi}[lang]
    await page.getByRole('heading',{name:dict.portalEntry}).waitFor()
    await page.locator('.entry-choice').nth(1).click()
    await page.getByRole('heading',{name:dict.dashboard}).waitFor()
    await page.getByRole('link',{name:dict.portalEntry}).click()
    await page.locator('.entry-choice').first().click()
    await page.getByRole('heading',{name:dict.welcome}).waitFor()
    assert.equal(await page.locator('html').getAttribute('lang'),lang)
    await page.getByRole('link',{name:dict.start}).click()
    await page.getByLabel(dict.description).fill('Water / पाणी / पानी')
    await page.getByLabel(dict.location).fill('Market')
    await page.getByLabel(dict.landmarkField).fill('Bus stop')
    await page.locator('.language-select select').selectOption(lang==='en'?'mr':'en')
    assert.equal(await page.locator('textarea').first().inputValue(),'Water / पाणी / पानी')
    await page.locator('.language-select select').selectOption(lang)
    await page.getByRole('button',{name:dict.review}).click()
    assert.equal(await page.locator('textarea').first().inputValue(),'Water / पाणी / पानी')
    await page.getByRole('button',{name:dict.confirm}).click()
    await page.getByRole('button',{name:dict.sync}).click()
    await page.goto(base+'/officer')
    await page.getByRole('heading',{name:dict.dashboard}).waitFor()
    for(const path of ['all','pending','high','sensitive','dependencies','evidence','escalations','hotspots','predictions','policy','audit']) {
      await page.goto(base+'/officer/'+path)
      await page.locator('main h1').waitFor()
    }
    await page.setViewportSize({width:375,height:812})
    await page.goto(base+'/citizen')
    await page.getByRole('heading',{name:dict.welcome}).waitFor()
    assert.ok(await page.evaluate(()=>document.documentElement.scrollWidth<=window.innerWidth),'Citizen horizontal overflow in '+lang)
    mkdirSync('work/screenshots',{recursive:true})
    await page.screenshot({path:'work/screenshots/landing-'+lang+'.png',fullPage:true})
    await page.goto(base+'/officer')
    await page.getByRole('button',{name:dict.menu}).click()
    await page.getByRole('link',{name:dict.policy}).click()
    await page.getByRole('heading',{name:dict.policy}).waitFor()
    assert.ok(await page.evaluate(()=>document.documentElement.scrollWidth<=window.innerWidth),'Officer horizontal overflow in '+lang)
    for(const path of ['all','pending','high','sensitive','dependencies','evidence','escalations','hotspots','predictions','audit','case/RSL-26-1041']) {
      await page.goto(base+'/officer/'+path)
      await page.locator('main h1').waitFor()
      assert.ok(await page.evaluate(()=>document.documentElement.scrollWidth<=window.innerWidth),'Mobile overflow in '+lang+' '+path)
    }
    await page.setViewportSize({width:1440,height:900})
  }
  assert.deepEqual(errors,[])
  console.log('Browser smoke tests passed for English, Marathi and Hindi at desktop and mobile widths.')
} finally {await browser.close()}
