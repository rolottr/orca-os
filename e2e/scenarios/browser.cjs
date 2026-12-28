const fs = require('node:fs')
const http = require('node:http')
const assert = require('node:assert')
const open = require(process.env.ORCAOS_BROWSER)
const id = process.argv[2]
const server = http.createServer((req,res) => {
  if(req.url === '/download'){
    res.setHeader('Content-Disposition','attachment; filename=proof.txt')
    return res.end('proof-'+id)
  }
  res.setHeader('Content-Type','text/html')
  res.end('<input><button onclick="document.title=document.querySelector(\'input\').value">submit</button><a href="/download">save</a>')
})
server.listen(0,'127.0.0.1',async () => {
  let context
  try {
    context = await open(process.cwd()+'/profile-'+id)
    const page = await context.newPage()
    await page.goto('http://127.0.0.1:'+server.address().port)
    await page.fill('input',id)
    await page.click('button')
    assert.equal(await page.title(),id)
    assert.equal(await page.evaluate(()=>document.cookie),'')
    await page.evaluate(value=>{document.cookie='fixture='+value},id)
    assert.equal(await page.evaluate(()=>document.cookie),'fixture='+id)
    await page.screenshot({path:'proof-'+id+'.png'})
    const download = page.waitForEvent('download')
    await page.click('a')
    assert.equal(fs.readFileSync(await (await download).path(),'utf8'),'proof-'+id)
    await page.goto('chrome://sandbox')
    const body = await page.innerText('body')
    assert(/Seccomp-BPF[^\n]*Yes/i.test(body))
    assert(/(namespace sandbox|pid namespaces)[^\n]*Yes/i.test(body))
  } finally {
    if(context) await context.close()
    server.close()
  }
})
