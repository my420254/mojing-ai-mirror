# 本机真链路记录 2026-11-13 22:43

这是本地三端加云端模型的联调记录，不是公网 `test.onrunlab.com`，也不是离线 80 条。
Antigravity 还在改设备注册，镜子还没入库，所以标准场景这一轮没有开跑。

## 当时在听的端口

| 组件 | 端口 | 状态 |
| --- | --- | --- |
| 网关 | 8000 | 在听 |
| mojing-server | 8011 | 在听，进程 22:39 拉起 |
| mojing-worker | 8012 | 在听，进程 22:39 拉起 |
| Redis | 6379 | 在听 |
| Postgres | 15432，库 Mojing | 在听 |
| Kafka | 9092 / 9093 / 9094 | 在听 |
| mojing_agent | 8003 | 不在听 |

## 账户和镜子

- `backend.users` 未删除 25 个，其中近 6 小时新的 5 个。
- `backend.devices` 未删除 0 个。虚拟镜子还没有写进库。

## Agent 这次启动留下的事实

`script/run/logs/2026-11-13/local-agent.log` 在 22:39:48 写到启动完成，pid 文件是 1487638。
随后这个 pid 已经不在，8003 也没有重新监听。日志停在启动完成，没有崩溃栈。

同一次启动里：

- 皮肤分析、肌肤日记、深度调研、护肤柜的 Kafka producer 是关闭的。
- `hardware_dialogue` 的 producer 是打开的。
- `mq_consumers=0`，`mq_publishers=1`。
- Redis 任务队列在用，6 个 worker 起来了。
- Postgres Agent schema 连上了。

这几条异步链路在这次进程里不会经 Kafka 出去。镜子拍照、入柜调研、日记生成如果依赖这些 topic，真链路会停在提交之后。

## 还没做

标准场景、bad case 归档、首字和 token 指标，都等镜子入库并且 8003 重新在听之后再跑。
不把这次空转写成通过率。
