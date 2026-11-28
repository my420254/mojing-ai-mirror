#!/usr/bin/env node
const path = require('node:path');
const { Command } = require('commander');
const { build, watch, createBuilder, createConfigLoader } = require('@weapp-tailwindcss/cli');
const { buildMiniprogramNpm, watchPackageJsonNpm } = require('./build-npm.cjs');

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
