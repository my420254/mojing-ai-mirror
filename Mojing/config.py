"""Mojing 应用配置。"""

from __future__ import annotations

import os
from pathlib import Path

from dotenv import load_dotenv

from simpleclaw.llm.config import VolcengineConfig

load_dotenv()

_WORKSPACE = Path(__file__).parent / "workspace"

# 构成共享系统提示词前缀的稳定工作区文件，按顺序排列。
# compliance.md 是跨主 Agent + 子 Agent 共用的合规约束；同样通过 load_compliance() 注入到子 Agent。
_STABLE_FILES = ("Agent.md", "SOUL.md", "TOOL.md", "compliance.md")
_JOURNEY_DIR = _WORKSPACE / " journey"   # 阶段策略文件目录（注意前置空格）
_COMPLIANCE_FILE = "compliance.md"
_DEVICE_FILE = "device.md"
_DEVICE_PROMPT_DIR = _WORKSPACE / "device"
_DEVICE_PROMPT_FILES = ("Agent.md", "TOOL.md")


def make_image_analysis_url() -> str:
    return os.environ["MOJING_IMAGE_ANALYSIS_URL"]


def make_deep_research_url() -> str:
    return os.environ["MOJING_DEEP_RESEARCH_URL"]


def make_cabinet_import_url() -> str:
    return os.getenv(
        "MOJING_CABINET_IMPORT_URL",
        "http://118.145.101.96:3000/api/cabinet/products/import-by-name",
    ).strip()


def make_skin_diary_crop_url() -> str:
    return os.getenv("SKIN_DIARY_CROP_ENDPOINT_URL", "").strip()


def make_skin_diary_crop_timeout_s() -> int:
    return max(1, int(os.getenv("SKIN_DIARY_CROP_TIMEOUT_S", "20")))


def make_cabinet_product_research_timeout_min() -> int:
    return max(1, int(os.getenv("CABINET_PRODUCT_RESEARCH_TIMEOUT_MIN", "3")))


def make_deep_research_timeout_min() -> int:
    return max(1, int(os.getenv("DEEP_RESEARCH_TIMEOUT_MIN", "30")))


def make_device_command_url() -> str:
    return os.getenv(
        "DEVICE_COMMAND_API_URL",
        "https://www.onrunlab.com/mojing/app-api/agent/device/command",
    )


def make_device_command_timeout_s() -> float:
    return float(os.getenv("DEVICE_COMMAND_TIMEOUT_S", "10"))


def make_device_status_url() -> str:
    return os.getenv(
        "DEVICE_STATUS_API_URL",
        "https://www.onrunlab.com/mojing/app-api/agent/device/status",
    )


def make_device_status_timeout_s() -> float:
    return float(os.getenv("DEVICE_STATUS_TIMEOUT_S", "10"))


def make_baidu_weather_url() -> str:
    return os.getenv("BAIDU_WEATHER_URL", "https://api.map.baidu.com/weather/v1/").strip()


def make_baidu_map_ak() -> str:
    return os.getenv("BAIDU_MAP_AK", "").strip()


def make_weather_timeout_s() -> float:
    return float(os.getenv("WEATHER_TIMEOUT_S", "3"))


def make_llm_config() -> VolcengineConfig:
    """主 Agent / 子 Agent 用的 pro 模型，启用 prefix cache。
    """
    return VolcengineConfig(
        api_key=os.environ["VOLCENGINE_API_KEY"],
        api_base=os.getenv("VOLCENGINE_API_BASE"),
        model=os.getenv("VOLCENGINE_MODEL", "doubao-seed-2-0-pro-260215"),
        thinking=False,
    )


def make_hook_llm_config() -> VolcengineConfig:
    """后台异步任务（postprocess / cold path）用的 lite 模型，独立实例。

    """
    return VolcengineConfig(
        api_key=os.environ["VOLCENGINE_API_KEY"],
        api_base=os.getenv("VOLCENGINE_API_BASE"),
        model=os.getenv("VOLCENGINE_HOOK_MODEL", "doubao-seed-2-0-lite-260215"),
        thinking=False,
    )


def make_first_token_llm_config() -> VolcengineConfig:
    """first_token_llm 用的无工具 lite 模型，走 Responses session cache。"""
    return VolcengineConfig(
        api_key=os.environ["VOLCENGINE_API_KEY"],
        api_base=os.getenv("VOLCENGINE_API_BASE"),
        model=os.getenv(
            "VOLCENGINE_FIRST_TOKEN_MODEL",
            os.getenv("VOLCENGINE_HOOK_MODEL", "doubao-seed-2-0-lite-260215"),
        ),
        temperature=float(os.getenv("FIRST_TOKEN_TEMPERATURE", "0.6")),
        max_tokens=int(os.getenv("FIRST_TOKEN_MAX_TOKENS", "48")),
        thinking=False,
        prefix_cache=False,
    )


def make_first_token_enabled() -> bool:
    value = os.getenv("FIRST_TOKEN_LLM_ENABLED", "true").strip().lower()
    return value not in {"0", "false", "no", "off"}


def make_first_token_timeout_s() -> float:
    return max(float(os.getenv("FIRST_TOKEN_TIMEOUT_MS", "2500")) / 1000.0, 0.05)


def make_task_queue():
    """返回 InMemoryTaskQueue 或 RedisTaskQueue，取决于 REDIS_URL 是否配置。

    本地开发无需 Redis，留空 REDIS_URL 即可用内存队列。
    """
    from simpleclaw.runtime.task_queue import InMemoryTaskQueue, RedisTaskQueue

    redis_url = os.getenv("REDIS_URL", "").strip()
    if redis_url:
        return RedisTaskQueue(url=redis_url, stream_prefix=make_task_stream_prefix())
    return InMemoryTaskQueue()


def make_task_stream_prefix() -> str:
    return os.getenv("MOJING_TASK_STREAM_PREFIX", "mojing:tasks").strip() or "mojing:tasks"


def make_task_consumer_group() -> str:
    return os.getenv("MOJING_TASK_CONSUMER_GROUP", "mojing").strip() or "mojing"


def make_db_kwargs() -> dict:
    return dict(
        host=os.environ["MYSQL_HOST"],
        port=int(os.getenv("MYSQL_PORT", "3306")),
        user=os.environ["MYSQL_USER"],
        password=os.environ["MYSQL_PASSWORD"],
        db=os.environ["MYSQL_DB"],
        minsize=int(os.getenv("MYSQL_POOL_MIN", "2")),
        maxsize=int(os.getenv("MYSQL_POOL_MAX", "30")),
    )


def load_compliance() -> str:
    """读取共享合规约束文本（主 Agent + 子 Agent 共用）。

    主 Agent 通过 load_stable_sections() 自动包含；子 Agent 在 make_context_builder()
    里显式调用此函数追加到 stable_sections。
    """
    p = _WORKSPACE / _COMPLIANCE_FILE
    if not p.exists():
        return ""
    return p.read_text(encoding="utf-8").strip()


def load_workspace_section(name: str) -> str:
    """读取 workspace 下的单个稳定提示词文件。"""
    filename = str(name or "").strip()
    if not filename or "/" in filename or "\\" in filename:
        return ""
    p = _WORKSPACE / filename
    if not p.exists():
        return ""
    return p.read_text(encoding="utf-8").strip()


def load_stable_sections(stage: str = "novice", prompt_surface: str = "app") -> list[str]:
    """从 workspace 目录读取稳定段落，按顺序返回字符串列表。

    顺序：Agent.md → SOUL.md → TOOL.md → journey/{stage}.md → device overlay（仅硬件入口）

    journey policy 追加在中后段，使主 Agent 行为规则优先于阶段策略；
    device overlay 放在最后，仅在硬件入口覆盖表面表达差异。
    """
    sections = []
    for name in _STABLE_FILES:
        p = _WORKSPACE / name
        if p.exists():
            content = p.read_text(encoding="utf-8").strip()
            if content:
                sections.append(content)

    # 注入当前阶段的 Journey Policy（novice / explore / mature）
    journey_p = _JOURNEY_DIR / f"{stage}.md"
    if journey_p.exists():
        content = journey_p.read_text(encoding="utf-8").strip()
        if content:
            sections.append(content)

    surface_key = str(prompt_surface or "app").strip().lower()
    if surface_key == "device":
        for name in _DEVICE_PROMPT_FILES:
            device_p = _DEVICE_PROMPT_DIR / name
            if not device_p.exists():
                continue
            content = device_p.read_text(encoding="utf-8").strip()
            if content:
                sections.append(content)

    return sections


def load_device_sections() -> list[str]:
    """读取仅在本轮具备设备上下文时注入的稳定硬件能力提示词。"""
    p = _WORKSPACE / _DEVICE_FILE
    if not p.exists():
        return []
    content = p.read_text(encoding="utf-8").strip()
    return [content] if content else []


# ---------------------------------------------------------------------------
# 历史兼容辅助函数（保留以兼容旧接口）
# ---------------------------------------------------------------------------

def load_system_prompt(tenant_key: str = "__default__") -> str:
    """返回单一字符串格式的系统提示词（旧版接口，不含记忆/动态尾部）。"""
    sections = load_stable_sections()
    return "\n\n---\n\n".join(sections)
