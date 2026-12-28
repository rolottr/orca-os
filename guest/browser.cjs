const fs = require('node:fs')
const path = require('node:path')
const root = '/opt/orcaos/current'
const { chromium } = require(root + '/playwright/package')
const executablePath = path.join(root, 'chrome', fs.readdirSync(root + '/chrome')[0], 'chrome')
module.exports = async function browser(profile) {
  return chromium.launchPersistentContext(profile, {
    executablePath, chromiumSandbox: true, headless: !process.env.DISPLAY,
    acceptDownloads: true, downloadsPath: path.join(profile, 'downloads')
  })
}
