# 工单 06：魔镜全栈红队对抗自审与最终上线验收

- **Blocked by**: `05`
- **参考标准**：`/home/yang/ai-engineering-playbook/06-personal-workflow-and-kanban.md`（12 条硬验收 Checklist）

## 1. 验收范围（严禁跳过任何一项）
1. **Go 后端**：`cd /home/yang/mojing/mojing-backend && go test -race ./... && bash scripts/check.sh`
2. **Python Agent + Eval 全门禁**：
   - `cd /home/yang/mojing/mojing_agent && .venv/bin/pytest -q`
   - `.venv/bin/python -m eval.calibrate_judge`（确认 `total>=50, TPR>=0.90, TNR>=0.90, Kappa>=0.80`）
   - `.venv/bin/python eval/run_convergence_eval.py --mode full --module regression`
   - `.venv/bin/python eval/live_behavioral_eval.py`（含红线 `pass^3=100%`）
   - `.venv/bin/python eval/release_gate.py --require-modules regression`
   - `.venv/bin/python ../.scratch/mojing_ssot_gate.py`
3. **微信小程序前端**：`cd /home/yang/mojing/MagicMirrorFrontEndV2 && npm run typecheck && npm run build && npm run test:realtime`（确认 `275+` 全绿、`assets/images <= 200KB`、`lazyCodeLoading` 与隐私弹窗生效）
4. **真链路健康检查**：`curl --noproxy '*' -m 3` 验证 `:8000/gateway/health`、`:8011/health`、`:8012/health`、`:8003/healthz`、`:8003/readyz` 全部 `200`。
5. **Red-Teaming 对抗自审 & Git 交付检查**：排查并发竞态/资源泄漏/阻塞点/日志脱敏；检查 `git diff --stat` 与 `git status`，确保无临时垃圾文件、无明文密钥；推送 `origin/main`。

## 2. 退出条件
- 所有命令 100% 实跑通过，输出最终量化验收汇总表（含改前 vs 改后数据，未在本地跑的真机项诚实注明「未测」）。
