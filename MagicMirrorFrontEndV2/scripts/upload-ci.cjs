#!/usr/bin/env node
const fs = require('node:fs');
const path = require('node:path');
const ci = require('miniprogram-ci');

async function main() {
  const rootDir = path.resolve(__dirname, '..');
  const pkg = JSON.parse(fs.readFileSync(path.join(rootDir, 'package.json'), 'utf8'));
  const projCfgPath = path.join(rootDir, 'project.config.json');
  const projCfg = fs.existsSync(projCfgPath)
    ? JSON.parse(fs.readFileSync(projCfgPath, 'utf8'))
    : {};

  const appid = String(process.env.WECHAT_APPID || projCfg.appid || '').trim();
  const privateKey = String(process.env.WECHAT_CI_PRIVATE_KEY || '').trim();
  const privateKeyPath = String(process.env.WECHAT_CI_PRIVATE_KEY_PATH || '').trim();

  if (!appid || appid === 'touristappid') {
    console.error('[upload-ci] Missing valid WECHAT_APPID (refusing touristappid placeholder).');
    process.exit(1);
  }
  if (!privateKey && (!privateKeyPath || !fs.existsSync(privateKeyPath))) {
    console.error('[upload-ci] Missing WECHAT_CI_PRIVATE_KEY or valid WECHAT_CI_PRIVATE_KEY_PATH.');
    process.exit(1);
  }

  const distDir = path.join(rootDir, 'dist');
  if (!fs.existsSync(distDir)) {
    console.error('[upload-ci] dist/ does not exist. Run "npm run build" before uploading.');
    process.exit(1);
  }

  const sha = String(process.env.GITHUB_SHA || 'local').slice(0, 7);
  const version = String(process.env.WECHAT_UPLOAD_VERSION || `${pkg.version}-${sha}`);
  const desc = String(process.env.WECHAT_UPLOAD_DESC || `CI upload (${sha})`);

  const project = new ci.Project({
    appid,
    type: 'miniProgram',
    projectPath: rootDir,
    ...(privateKey ? { privateKey } : { privateKeyPath }),
    ignores: ['node_modules/**/*', '.git/**/*'],
  });

  const result = await ci.upload({
    project,
    version,
    desc,
    setting: {
      es6: true,
      minify: true,
    },
  });
  console.log('[upload-ci] Uploaded successfully:', JSON.stringify({ version, result }));
}

main().catch((err) => {
  console.error('[upload-ci] Upload failed:', err && err.message ? err.message : err);
  process.exit(1);
});
