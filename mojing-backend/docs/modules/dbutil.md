# `internal/dbutil` 模块文档（跨模块文本与空值参数归一化工具）

> 对应源码：[text.go](file:///home/yang/mojing/mojing-backend/internal/dbutil/text.go)

## 1. 核心职责与组件清单

`internal/dbutil` 收敛原本散落在多个业务包中的空字符串/SQL `NULL` 与首非空文本选择工具，避免 SQL 参数拼接重复造轮子：

| 函数 | 位置 | 核心职责 |
| :--- | :--- | :--- |
| `NullText(value string) any` | [text.go](file:///home/yang/mojing/mojing-backend/internal/dbutil/text.go#L7-L13) | 去除首尾空白；为空时返回 `nil` 使 PostgreSQL 写入 SQL `NULL`，否则返回裁剪后字符串 |
| `FirstText(values ...string) string` | [text.go](file:///home/yang/mojing/mojing-backend/internal/dbutil/text.go#L16-L23) | 按顺序返回首个去除空白后非空的字符串；全部为空时返回 `""` |
