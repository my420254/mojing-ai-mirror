# 领域文档

Engineering skills 探索 codebase 时，应如何消费本工作区的 domain documentation。

## 探索前先读取这些

- 工作区根目录的 **`GLOSSARY-MAP.md`**（`/home/yang/mojing/GLOSSARY-MAP.md`）：它指向每个子仓 context 的 `GLOSSARY.md` 与 `docs/adr/`。读取与当前话题相关的每个文件。
- 各子仓的 **`docs/adr/`**（例如 `mojing_agent/docs/adr/`、`mojing-backend/docs/adr/`）：读取与你即将处理区域相关的 ADRs。

如果某个子仓的 `GLOSSARY.md` 或 `docs/adr/` 尚不存在，**静默继续**。不要标记缺失；不要提前建议创建。`domain-modeling` skill（经由 `grill-with-docs` 等调用）会在 terms 或 decisions 实际被解决时懒创建它们。

## 文件结构

Multi-context 工作区（根目录存在 `GLOSSARY-MAP.md`）：

```
/home/yang/mojing/
├── GLOSSARY-MAP.md
├── mojing_agent/
│   ├── GLOSSARY.md
│   └── docs/adr/
├── mojing-backend/
│   ├── GLOSSARY.md          ← 按需懒创建
│   └── docs/adr/
└── MagicMirrorFrontEndV2/
    ├── GLOSSARY.md          ← 按需懒创建
    └── docs/adr/            ← 按需懒创建
```

## 使用 glossary 的词汇

当你的输出命名某个 domain concept 时（issue title、refactor proposal、hypothesis、test name），使用对应 `GLOSSARY.md` 中定义的 term。不要漂移到 glossary 明确避免（`_Avoid_`）的 synonyms。

如果你需要的概念还不在 glossary 中，这是一个信号：要么你正在发明项目没有使用的语言（重新考虑），要么确实存在缺口（为 `domain-modeling` 记录）。

## 标记 ADR 冲突

如果你的输出与现有 ADR 矛盾，明确指出，而不是静默覆盖：

> _Contradicts ADR-0003 (hard rules in code constants), but worth reopening because…_
