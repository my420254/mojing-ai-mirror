const test = require('node:test')
const assert = require('node:assert/strict')
const fs = require('node:fs')
const os = require('node:os')
const path = require('node:path')

const { buildMiniprogramNpm, removeStaleVendorDir } = require('../scripts/build-npm.cjs')

test('buildMiniprogramNpm removes stale vendor dir and packs official miniprogram_npm dependencies', async () => {
  const rootDir = path.resolve(__dirname, '..')
  const tmpOut = fs.mkdtempSync(path.join(os.tmpdir(), 'wx-npm-build-'))
  const staleVendor = path.join(tmpOut, 'vendor')
  fs.mkdirSync(staleVendor, { recursive: true })
  fs.writeFileSync(path.join(staleVendor, 'axios.js'), '// stale custom bundle')

  try {
    const res = await buildMiniprogramNpm({ rootDir, outDir: tmpOut })
    assert.equal(fs.existsSync(staleVendor), false, 'stale custom vendor directory must be removed')
    assert.equal(fs.existsSync(res.npmDistDir), true, 'official miniprogram_npm directory must be created')

    for (const pkg of [
      'miniprogram-request',
      'centrifuge',
      'eventsource-parser',
      'text-encoding-utf-8',
      'dayjs',
      'mitt',
    ]) {
      assert.equal(
        res.packedDirs.includes(pkg),
        true,
        `expected ${pkg} in miniprogram_npm, got: ${res.packedDirs.join(', ')}`,
      )
      assert.equal(
        fs.existsSync(path.join(res.npmDistDir, pkg, 'index.js')),
        true,
        `expected ${pkg}/index.js inside miniprogram_npm`,
      )
    }
    assert.equal(
      res.packedDirs.includes('towxml'),
      false,
      'towxml belongs in package-report subpackage, not main-package miniprogram_npm',
    )
  } finally {
    fs.rmSync(tmpOut, { recursive: true, force: true })
  }
})

test('removeStaleVendorDir is safe when vendor dir does not exist', () => {
  const tmpOut = fs.mkdtempSync(path.join(os.tmpdir(), 'wx-no-vendor-'))
  try {
    assert.doesNotThrow(() => removeStaleVendorDir(tmpOut))
  } finally {
    fs.rmSync(tmpOut, { recursive: true, force: true })
  }
})
