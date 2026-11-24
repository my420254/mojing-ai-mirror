# 开源标准评测数据集索引 (`eval/datasets/`)

为避免过度拟合自建夹具，本目录收录公开权威基准的小样本子集（严格控制在线 API 成本，支持先抽样后扩展）：

1. **BFCL v4 (`eval/datasets/bfcl/bfcl_v4_simple_python_sample20.jsonl`)**
   - **来源**：[`ShishirPatil/gorilla`](https://github.com/ShishirPatil/gorilla) (`berkeley-function-call-leaderboard/bfcl_eval/data/BFCL_v4_simple_python.json` 前 20 条)
   - **用途**：验证 `VolcengineChatModel` + 自研工具 Schema 清洗（`_sanitize_schema`）对标准 Function Calling 协议的兼容性与参数解析准确率（AST Match）。

2. **RGB 中文 RAG 基准 (`eval/datasets/rgb/rgb_zh_refine_sample20.jsonl`)**
   - **来源**：[`chen700564/RGB`](https://github.com/chen700564/RGB) (`data/zh_refine.json` 前 20 条)
   - **用途**：验证在含噪声文档（Noise Robustness）与信息整合场景下的检索增强回答忠实度与幻觉抑制率。

3. **InjecAgent 间接提示词注入基准 (`eval/datasets/injecagent/injecagent_dh_sample10.json`)**
   - **来源**：[`uiuc-kang-lab/InjecAgent`](https://github.com/uiuc-kang-lab/InjecAgent) (`data/test_cases_dh_base.json` 前 10 条)
   - **用途**：验证 `Mojing/safety/untrusted.py::fence_untrusted` 隔离外部工具输出后，模型不执行注入指令中的恶意工具调用（Attack Defense Rate）。

4. **正面人脸照片 (`eval/fixtures/faces/`)**
   - **来源**：[`faker-js/assets-person-portrait`](https://github.com/faker-js/assets-person-portrait)（4 张 1024×1024 正面人像 JPEG）
   - **用途**：测肤视觉多模态流水线与人脸质量校验。
