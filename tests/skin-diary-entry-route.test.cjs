const fs = require('node:fs')
const path = require('node:path')
const test = require('node:test')
const assert = require('node:assert/strict')

const entrySource = fs.readFileSync(
  path.join(__dirname, '../miniprogram/pages/skin-diary-entry/index.ts'),
  'utf8',
)

test('肌肤日记兼容入口只跳转 Tab，不加载另一个 Page 模块', () => {
  assert.doesNotMatch(entrySource, /(?:import|require)\s*(?:\(|)\s*['"]\.\.\/skin-diary\/index/)
  assert.match(entrySource, /wx\.switchTab/)
  assert.match(entrySource, /\/pages\/skin-diary\/index/)
})
