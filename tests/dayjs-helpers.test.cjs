const assert = require('node:assert/strict')
const fs = require('node:fs')
const path = require('node:path')
const test = require('node:test')
const ts = require('typescript')

function loadTs(relativePath) {
  const filename = path.resolve(__dirname, relativePath)
  const output = ts.transpileModule(fs.readFileSync(filename, 'utf8'), {
    compilerOptions: { module: ts.ModuleKind.CommonJS, target: ts.ScriptTarget.ES2020 },
  }).outputText
  const mod = { exports: {} }
  const localRequire = (spec) => {
    if (spec.startsWith('.')) {
      const target = path.resolve(path.dirname(filename), spec)
      const resolved = fs.existsSync(target) ? target : `${target}.ts`
      if (fs.existsSync(resolved)) return loadTs(path.relative(__dirname, resolved))
    }
    return require(spec)
  }
  new Function('require', 'module', 'exports', output)(localRequire, mod, mod.exports)
  return mod.exports
}

test('skin-diary-calendar dayjs helpers handle strict validation, year rollover, and leap years', () => {
  const cal = loadTs('../miniprogram/utils/skin-diary-calendar.ts')

  assert.equal(cal.calendarMonthKey('2026-09-15'), '2026-09')
  assert.equal(cal.calendarMonthKey('2026-02-31'), '')
  assert.equal(cal.calendarMonthLabel('2026-09'), '2026年9月')
  assert.equal(cal.calendarMonthLabel('2026-13'), '')
  assert.equal(cal.shiftCalendarMonth('2026-01', -1), '2025-12')
  assert.equal(cal.shiftCalendarMonth('2026-12', 1), '2027-01')

  const leapDays = cal.buildSkinDiaryCalendarMonthDays('2024-02', '2024-02-29', '2024-02-29', {})
  const realDays = leapDays.filter((d) => !d.isPlaceholder)
  assert.equal(realDays.length, 29)
  assert.equal(realDays[28].date, '2024-02-29')
  assert.equal(realDays[28].isToday, true)
})

test('hardware-dialogue-segments dayjs formatters preserve exact copy', () => {
  const seg = loadTs('../miniprogram/utils/hardware-dialogue-segments.ts')

  assert.equal(
    seg.formatHardwareSegmentTime('2026-11-13 09:05:00', '2026-11-13 09:12:00', false),
    '11月13日 09:05—09:12',
  )
  assert.equal(
    seg.formatHardwareSegmentTime('2026-11-13 23:55:00', '2026-11-14 00:05:00', false),
    '11月13日 23:55—11月14日 00:05',
  )
  assert.equal(
    seg.formatHardwareSegmentTime('2026-11-13 09:05:00', '2026-11-13 09:12:00', true),
    '09:05',
  )
  assert.equal(seg.formatHardwareSegmentTime('invalid', '2026-11-13', false), '')
})
