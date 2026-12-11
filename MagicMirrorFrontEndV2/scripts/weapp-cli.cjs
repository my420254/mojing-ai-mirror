#!/usr/bin/env node
const fs = require('node:fs');
const path = require('node:path');
const { Command } = require('commander');
const { build, watch, createBuilder, createConfigLoader } = require('@weapp-tailwindcss/cli');
const swc = require('@swc/core');
const { buildMiniprogramNpm, watchPackageJsonNpm } = require('./build-npm.cjs');

async function pruneAndMinifyDist(outDirPath) {
  // Remove dead compiled style partials (already inlined into page/component .wxss by Sass)
  const stylesDir = path.join(outDirPath, 'styles');
  if (fs.existsSync(stylesDir)) {
    fs.rmSync(stylesDir, { recursive: true, force: true });
  }
  // Minify all non-vendor .js files in dist/ with @swc/core to keep main package comfortably under WeChat 1.5MB quality gate
  const walk = (dir) => {
    const out = [];
    for (const entry of fs.readdirSync(dir, { withFileTypes: true })) {
      const full = path.join(dir, entry.name);
      if (entry.isDirectory()) {
        if (entry.name === 'miniprogram_npm' || entry.name === 'towxml') continue;
        out.push(...walk(full));
      } else if (entry.isFile() && entry.name.endsWith('.js')) {
        out.push(full);
      }
    }
    return out;
  };
  let savedBytes = 0;
  for (const file of walk(outDirPath)) {
    const src = fs.readFileSync(file, 'utf8');
    const res = swc.minifySync(src, { compress: true, mangle: true, format: { comments: false } });
    if (res && typeof res.code === 'string' && res.code.length < src.length) {
      savedBytes += src.length - res.code.length;
      fs.writeFileSync(file, res.code, 'utf8');
    }
  }
  console.log(`[minify] pruned dist/styles and minified JS via @swc/core (-${(savedBytes / 1024).toFixed(1)} KB)`);
}

async function main() {
  const cwd = process.cwd();
  const rootDir = path.resolve(cwd);
  const configLoader = createConfigLoader(cwd);
  const loaded = configLoader.search(cwd);
  const baseOptions = Object.assign({ root: cwd, outDir: 'dist' }, loaded && loaded.config);
  const cleanOutDir = async () => {
    const builder = await createBuilder(baseOptions);
    await builder.clean();
  };

  const program = new Command();

  program
    .command('dev')
    .alias('serve')
    .action(async () => {
      await watch(baseOptions);
      const { packedDirs } = await buildMiniprogramNpm({ rootDir, outDir: baseOptions.outDir });
      console.log(`[npm] packed ${packedDirs.length} packages into ${baseOptions.outDir}/miniprogram_npm`);
      const watcher = watchPackageJsonNpm({ rootDir, outDir: baseOptions.outDir });
      const closeWatcher = () => watcher && watcher.close();
      process.once('SIGINT', closeWatcher);
      process.once('SIGTERM', closeWatcher);
    });

  program.command('build').action(async () => {
    await cleanOutDir();
    await build(baseOptions);
    const { packedDirs, otherNpmPackNum } = await buildMiniprogramNpm({ rootDir, outDir: baseOptions.outDir });
    await pruneAndMinifyDist(path.resolve(rootDir, baseOptions.outDir));
    console.log(
      `[npm] packed ${packedDirs.length} top-level entries (${otherNpmPackNum} npm modules) into ${baseOptions.outDir}/miniprogram_npm`,
    );
  });

  program.command('clean').action(async () => {
    await cleanOutDir();
  });

  await program.parseAsync(process.argv);
}

main().catch((err) => {
  console.error(err);
  process.exit(1);
});
