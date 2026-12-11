#!/usr/bin/env node
/**
 * Build `dist/miniprogram_npm/` using Tencent's official `miniprogram-ci`
 * (`packNpmManually`) matching `project.config.json` (`miniprogramNpmDistDir: "./dist"`).
 */
const fs = require('node:fs')
const path = require('node:path')
const ci = require('miniprogram-ci')

function removeStaleVendorDir(outDirPath) {
  const vendorDir = path.join(outDirPath, 'vendor')
  if (fs.existsSync(vendorDir)) {
    fs.rmSync(vendorDir, { recursive: true, force: true })
  }
}

async function buildMiniprogramNpm(options = {}) {
  const rootDir = path.resolve(options.rootDir || process.cwd())
  const outDir = options.outDir || 'dist'
  const outDirPath = path.resolve(rootDir, outDir)
  const packageJsonPath = path.resolve(rootDir, 'package.json')

  removeStaleVendorDir(outDirPath)
  fs.mkdirSync(outDirPath, { recursive: true })

  const result = await ci.packNpmManually({
    packageJsonPath,
    miniprogramNpmDistDir: outDirPath,
  })

  const npmDistDir = path.join(outDirPath, 'miniprogram_npm')
  if (fs.existsSync(npmDistDir)) {
    // Prune unused transitive Node/protobuf packages, duplicate towxml (lives in package-report/towxml), & source maps
    for (const unusedPkg of ['protobufjs', '@protobufjs', 'long', 'graceful-fs', 'towxml']) {
      const target = path.join(npmDistDir, unusedPkg)
      if (fs.existsSync(target)) {
        fs.rmSync(target, { recursive: true, force: true })
      }
    }
    for (const entry of fs.readdirSync(npmDistDir, { withFileTypes: true })) {
      if (!entry.isDirectory()) continue
      const pkgDir = path.join(npmDistDir, entry.name)
      for (const file of fs.readdirSync(pkgDir)) {
        if (file.endsWith('.map')) {
          fs.rmSync(path.join(pkgDir, file), { force: true })
        }
      }
    }
  }
  const packedDirs = fs.existsSync(npmDistDir)
    ? fs.readdirSync(npmDistDir).sort()
    : []

  return {
    npmDistDir,
    packedDirs,
    miniProgramPackNum: result.miniProgramPackNum || 0,
    otherNpmPackNum: result.otherNpmPackNum || 0,
    warnList: Array.isArray(result.warnList) ? result.warnList : [],
  }
}

function watchPackageJsonNpm({ rootDir = process.cwd(), outDir = 'dist', debounceMs = 180 } = {}) {
  const pkgPath = path.resolve(rootDir, 'package.json')
  let timer = null
  let running = false
  let rerun = false

  const trigger = async () => {
    if (running) {
      rerun = true
      return
    }
    running = true
    try {
      const info = await buildMiniprogramNpm({ rootDir, outDir })
      console.log(`[npm] miniprogram_npm rebuilt (${info.packedDirs.length} packages)`)
    } catch (err) {
      console.error('[npm] rebuild error:', err)
    } finally {
      running = false
      if (rerun) {
        rerun = false
        void trigger()
      }
    }
  }

  try {
    return fs.watch(pkgPath, () => {
      clearTimeout(timer)
      timer = setTimeout(trigger, debounceMs)
    })
  } catch {
    return null
  }
}

module.exports = {
  buildMiniprogramNpm,
  removeStaleVendorDir,
  watchPackageJsonNpm,
}

if (require.main === module) {
  buildMiniprogramNpm()
    .then((info) => {
      console.log(`[npm] packed ${info.packedDirs.length} packages into ${info.npmDistDir}`)
    })
    .catch((err) => {
      console.error(err)
      process.exit(1)
    })
}
