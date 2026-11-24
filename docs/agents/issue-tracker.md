# Issue tracker：本地 Markdown

本仓库及跨端需求的 issues 和 specs 作为 Markdown 文件统一存放在 `/home/yang/mojing/.scratch/` 中。

## 约定

- 每个 feature 一个目录：`/home/yang/mojing/.scratch/<feature-slug>/`
- Spec 是 `/home/yang/mojing/.scratch/<feature-slug>/spec.md`
- Implementation issues 每个 ticket 一个独立文件，路径为 `/home/yang/mojing/.scratch/<feature-slug>/issues/<NN>-<slug>.md`，从 `01` 开始编号；绝不要写成一个 combined tickets file
- 状态记录为每个 issue 文件顶部附近的 `Status:` 行，默认状态词表（canonical triage / lifecycle vocabulary）：
  - `ready-for-agent`：`to-spec` / `to-tickets` 产出的规格与工单默认状态，可直接由 `implement` 领取
  - `claimed` / `resolved`：领取执行中 / 已完成
  - `needs-triage` / `needs-info` / `ready-for-human` / `wontfix`：预留标准状态词（未安装 `triage` 技能时无需额外分拣流程）
- Comments 和 conversation history 追加到文件底部的 `## Comments` heading 下

## 当 skill 说 "publish to the issue tracker" 时

在 `/home/yang/mojing/.scratch/<feature-slug>/` 下创建新文件（必要时创建目录）。

## 当 skill 说 "fetch the relevant ticket" 时

读取引用路径处的文件。用户通常会直接传入路径或 issue number。

## Wayfinding 操作

供 `/wayfinder` 使用。**map** 是一个文件，每个 ticket 对应一个 **child** 文件。

- **Map**: `/home/yang/mojing/.scratch/<effort>/map.md`（Notes / Decisions-so-far / Fog body）。
- **Child ticket**: `/home/yang/mojing/.scratch/<effort>/issues/NN-<slug>.md`，从 `01` 开始编号，body 中是问题。`Type:` 行记录 ticket 类型（`research`/`prototype`/`grilling`/`task`）；`Status:` 行记录 `claimed`/`resolved`。
- **Blocking**: 顶部附近的 `Blocked by: NN, NN` 行。当它列出的每个文件都是 `resolved` 时，ticket 即为 unblocked。
- **Frontier**: 扫描 `/home/yang/mojing/.scratch/<effort>/issues/` 中 open、unblocked 且 unclaimed 的文件；按编号第一个胜出。
- **Claim**: 在任何工作开始前设置 `Status: claimed` 并保存。
- **Resolve**: 把答案追加到 `## Answer` heading 下，设置 `Status: resolved`，然后向 `map.md` 中 map 的 Decisions-so-far 追加 context pointer（gist + link）。
