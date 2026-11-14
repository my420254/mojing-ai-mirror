## Agent skills

### Issue tracker

Issues and PRDs are tracked as local markdown files under `.scratch/`. See `docs/agents/issue-tracker.md`.

### Triage labels

This repo uses the default triage vocabulary: `needs-triage`, `needs-info`, `ready-for-agent`, `ready-for-human`, `wontfix`. See `docs/agents/triage-labels.md`.

### Domain docs

This repo uses a single-context domain-doc layout. See `docs/agents/domain.md`.

## Diagram and Visual Communication Guidelines

### Mermaid Generation Standards (Strict Typora & Mermaid 8.14.0+ Compatibility)
Whenever generating Mermaid diagrams (especially `sequenceDiagram`, `flowchart`, `stateDiagram`) in any conversation or documentation:

1. **Absolute Reserved Keyword Ban (Participant/Node IDs)**:
   - **STRICTLY PROHIBITED** as participant IDs or aliases (case-insensitive):
     `loop`, `Loop`, `alt`, `Alt`, `opt`, `Opt`, `par`, `Par`, `critical`, `Critical`, `break`, `Break`, `rect`, `Rect`, `end`, `End`, `note`, `Note`, `over`, `Over`, `actor`, `Actor`, `participant`, `Participant`, `subgraph`, `graph`, `state`, `class`.
   - **Standard Permitted Participant Identifiers**:
     - User actor: `actor User as 用户`
     - ReAct Loop: `participant AgentLoop as ReAct核心循环` (NEVER use `Loop`!)
     - Context Builder: `participant Builder as ContextBuilder`
     - Skill Registry: `participant Registry as SkillRegistry`
     - Tool Invocation: `participant Tool as LoadSkillTool` / `participant Tool as 工具执行`
     - Language Model: `participant LLM as 大语言模型(LLM)`
     - Async Worker: `participant Worker as 后台异步Worker`
     - Persistence: `participant DB as 数据库/存储`

2. **Sequence Diagram Structure & Syntax Rules**:
   - **Preamble**: Always start with `sequenceDiagram` followed by `autonumber` on the second line.
   - **Explicit Declaration**: Explicitly declare all actors and participants at the top with clean IDs and `as "中文或标签"` aliases.
   - **Arrow Standard**:
     - Synchronous request: `Sender->>Receiver: 请求动作`
     - Asynchronous / Return value: `Receiver-->>Sender: 返回响应`
     - Internal processing: `Actor->>Actor: 自调用/内部操作`
   - **Multi-Line Text**: Use `<br/>` for line breaks within messages and notes. Never use raw multiline breaks inside a message string.
   - **Block Pairing**: Every `alt` must have an explicit condition label and must be closed with `end`. If branching, use `alt 条件A` ... `else 条件B` ... `end`.
   - **Phase Demarcation**: Use `Note over ...` across relevant actors to clearly separate initialization, Turn 1, Turn 2, and background async phases.


