"""Mojing 应用配置。"""

from __future__ import annotations

import os
from pathlib import Path
from urllib.parse import urlsplit

from dotenv import load_dotenv

from Mojing.llm.volcengine_chat_model import VolcengineConfig
from Mojing.runtime.kafka.kafka_adapter import AgentKafkaMqSettings

load_dotenv()

_WORKSPACE = Path(__file__).parent / "workspace"

# App 与 Device 使用同一个主 Agent/loop，但静态 prompt bundle 分开装配。
# compliance.md 是跨主 Agent + 子 Agent 共用的合规约束；同样通过 load_compliance() 注入到子 Agent。
_APP_PROMPT_FILES = ("Agent.md", "SOUL.md", "TOOL.md")
_DEVICE_PROMPT_FILES = ("Agent.md", "SOUL.md", "TOOL.md")
_STABLE_FILES = (*_APP_PROMPT_FILES, "compliance.md")  # 兼容外部测试与工具链的历史文件名别名
_JOURNEY_DIR = (_WORKSPACE / "journey") if (_WORKSPACE / "journey").is_dir() else (_WORKSPACE / " journey")
_COMPLIANCE_FILE = "compliance.md"
_DEVICE_PROMPT_DIR = _WORKSPACE / "device"
_DEVICE_JOURNEY_DIR = _DEVICE_PROMPT_DIR / "journey"


def make_agent_skin_analysis_mq_settings() -> AgentKafkaMqSettings:
    return AgentKafkaMqSettings(
        driver=os.getenv("AGENT_MQ_DRIVER", "disabled").strip(),
        bootstrap_servers=os.getenv("AGENT_KAFKA_BOOTSTRAP_SERVERS", "").strip(),
        consumer_group=os.getenv("AGENT_KAFKA_CONSUMER_GROUP", "").strip(),
        producer_client_id=os.getenv("AGENT_KAFKA_PRODUCER_CLIENT_ID", "mojing-agent-producer").strip(),
        consumer_client_id=os.getenv("AGENT_KAFKA_CONSUMER_CLIENT_ID", "mojing-agent-consumer").strip(),
        topic=os.getenv("AGENT_SKIN_ANALYSIS_TOPIC", "skin_analysis").strip() or "skin_analysis",
        security_protocol=os.getenv("AGENT_KAFKA_SECURITY_PROTOCOL", "SASL_SSL").strip() or "SASL_SSL",
        sasl_mechanism=os.getenv("AGENT_KAFKA_SASL_MECHANISM", "SCRAM-SHA-256").strip() or "SCRAM-SHA-256",
        username=(
            os.getenv("AGENT_KAFKA_USERNAME")
            or os.getenv("AGENT_KAFKA_SASL_USERNAME")
            or ""
        ).strip(),
        password=(
            os.getenv("AGENT_KAFKA_PASSWORD")
            or os.getenv("AGENT_KAFKA_SASL_PASSWORD")
            or ""
        ).strip(),
        ssl_ca_location=os.getenv("AGENT_KAFKA_SSL_CA_LOCATION", "").strip(),
        ssl_verify=_env_bool("AGENT_KAFKA_SSL_VERIFY", True),
        request_timeout_s=float(os.getenv("AGENT_KAFKA_REQUEST_TIMEOUT_S", "30")),
        poll_timeout_s=float(os.getenv("AGENT_KAFKA_POLL_TIMEOUT_S", "1")),
        batch_max_messages=int(os.getenv("AGENT_KAFKA_BATCH_MAX_MESSAGES", "8")),
        auto_offset_reset=os.getenv("AGENT_KAFKA_AUTO_OFFSET_RESET", "latest").strip() or "latest",
    )


def make_agent_skin_diary_mq_settings() -> AgentKafkaMqSettings:
    base = make_agent_skin_analysis_mq_settings()
    return AgentKafkaMqSettings(
        driver=base.driver,
        bootstrap_servers=base.bootstrap_servers,
        consumer_group=os.getenv("AGENT_SKIN_DIARY_KAFKA_CONSUMER_GROUP", base.consumer_group).strip(),
        producer_client_id=os.getenv(
            "AGENT_SKIN_DIARY_KAFKA_PRODUCER_CLIENT_ID",
            f"{base.producer_client_id}-skin-diary",
        ).strip(),
        consumer_client_id=os.getenv(
            "AGENT_SKIN_DIARY_KAFKA_CONSUMER_CLIENT_ID",
            f"{base.consumer_client_id}-skin-diary",
        ).strip(),
        topic=os.getenv("AGENT_SKIN_DIARY_TOPIC", "skin_diary").strip() or "skin_diary",
        security_protocol=base.security_protocol,
        sasl_mechanism=base.sasl_mechanism,
        username=base.username,
        password=base.password,
        ssl_ca_location=base.ssl_ca_location,
        ssl_verify=base.ssl_verify,
        request_timeout_s=base.request_timeout_s,
        poll_timeout_s=base.poll_timeout_s,
        batch_max_messages=base.batch_max_messages,
        auto_offset_reset=base.auto_offset_reset,
    )


def make_agent_deep_research_mq_settings() -> AgentKafkaMqSettings:
    base = make_agent_skin_analysis_mq_settings()
    return AgentKafkaMqSettings(
        driver=base.driver,
        bootstrap_servers=base.bootstrap_servers,
        consumer_group=os.getenv("AGENT_DEEP_RESEARCH_KAFKA_CONSUMER_GROUP", base.consumer_group).strip(),
        producer_client_id=os.getenv(
            "AGENT_DEEP_RESEARCH_KAFKA_PRODUCER_CLIENT_ID",
            f"{base.producer_client_id}-deep-research",
        ).strip(),
        consumer_client_id=os.getenv(
            "AGENT_DEEP_RESEARCH_KAFKA_CONSUMER_CLIENT_ID",
            f"{base.consumer_client_id}-deep-research",
        ).strip(),
        topic=os.getenv("AGENT_DEEP_RESEARCH_TOPIC", "deep_research").strip() or "deep_research",
        security_protocol=base.security_protocol,
        sasl_mechanism=base.sasl_mechanism,
        username=base.username,
        password=base.password,
        ssl_ca_location=base.ssl_ca_location,
        ssl_verify=base.ssl_verify,
        request_timeout_s=base.request_timeout_s,
        poll_timeout_s=base.poll_timeout_s,
        batch_max_messages=base.batch_max_messages,
        auto_offset_reset=base.auto_offset_reset,
    )


def make_agent_skincare_cabinet_mq_settings() -> AgentKafkaMqSettings:
    base = make_agent_skin_analysis_mq_settings()
    return AgentKafkaMqSettings(
        driver=base.driver,
        bootstrap_servers=base.bootstrap_servers,
        consumer_group=os.getenv("AGENT_SKINCARE_CABINET_KAFKA_CONSUMER_GROUP", base.consumer_group).strip(),
        producer_client_id=os.getenv(
            "AGENT_SKINCARE_CABINET_KAFKA_PRODUCER_CLIENT_ID",
            f"{base.producer_client_id}-skincare-cabinet",
        ).strip(),
        consumer_client_id=os.getenv(
            "AGENT_SKINCARE_CABINET_KAFKA_CONSUMER_CLIENT_ID",
            f"{base.consumer_client_id}-skincare-cabinet",
        ).strip(),
        topic=os.getenv("AGENT_SKINCARE_CABINET_TOPIC", "skincare_cabinet").strip() or "skincare_cabinet",
        security_protocol=base.security_protocol,
        sasl_mechanism=base.sasl_mechanism,
        username=base.username,
        password=base.password,
        ssl_ca_location=base.ssl_ca_location,
        ssl_verify=base.ssl_verify,
        request_timeout_s=base.request_timeout_s,
        poll_timeout_s=base.poll_timeout_s,
        batch_max_messages=base.batch_max_messages,
        auto_offset_reset=base.auto_offset_reset,
    )


def make_agent_hardware_dialogue_mq_settings() -> AgentKafkaMqSettings:
    base = make_agent_skin_analysis_mq_settings()
    driver = os.getenv("AGENT_HARDWARE_DIALOGUE_MQ_DRIVER", base.driver).strip() or base.driver
    return AgentKafkaMqSettings(
        driver=driver,
        bootstrap_servers=base.bootstrap_servers,
        consumer_group=base.consumer_group,
        producer_client_id=os.getenv(
            "AGENT_HARDWARE_DIALOGUE_KAFKA_PRODUCER_CLIENT_ID",
            f"{base.producer_client_id}-hardware-dialogue",
        ).strip(),
        consumer_client_id=base.consumer_client_id,
        topic=os.getenv("AGENT_HARDWARE_DIALOGUE_TOPIC", "hardware_dialogue").strip() or "hardware_dialogue",
        security_protocol=base.security_protocol,
        sasl_mechanism=base.sasl_mechanism,
        username=base.username,
        password=base.password,
        ssl_ca_location=base.ssl_ca_location,
        ssl_verify=base.ssl_verify,
        request_timeout_s=base.request_timeout_s,
        poll_timeout_s=base.poll_timeout_s,
        batch_max_messages=base.batch_max_messages,
        auto_offset_reset=base.auto_offset_reset,
    )


def _env_bool(key: str, default: bool) -> bool:
    value = os.getenv(key)
    if value is None or str(value).strip() == "":
        return default
    return str(value).strip().lower() in {"1", "true", "yes", "y", "on"}


def make_cabinet_import_url() -> str:
    explicit_url = os.getenv("MOJING_CABINET_IMPORT_URL", "").strip()
    if explicit_url:
        return explicit_url
    base_url = (
        os.getenv("SKINCARE_CABINET_SERVICE_BASE_URL")
        or os.getenv("SKINVAULT_SERVICE_BASE_URL")
        or ""
    ).strip().rstrip("/")
    if not base_url:
        return ""
    return f"{base_url}/api/cabinet/products/import-by-name"


def make_skincare_cabinet_service_base_url() -> str:
    value = (
        os.getenv("SKINCARE_CABINET_SERVICE_BASE_URL")
        or os.getenv("SKINVAULT_SERVICE_BASE_URL")
        or ""
    ).strip().rstrip("/")
    if value:
        return value

    legacy_import_url = make_cabinet_import_url()
    if "/api/" not in legacy_import_url:
        return legacy_import_url.rstrip("/")
    parsed = urlsplit(legacy_import_url)
    if not parsed.scheme or not parsed.netloc:
        return ""
    return f"{parsed.scheme}://{parsed.netloc}"


def make_skincare_cabinet_service_timeout_s() -> float:
    return max(1.0, float(os.getenv("SKINCARE_CABINET_SERVICE_TIMEOUT_S", "5")))


def make_skin_diary_service_base_url() -> str:
    return os.getenv("SKIN_DIARY_SERVICE_BASE_URL", "").strip().rstrip("/")


def make_skin_diary_service_timeout_s() -> float:
    return max(1.0, float(os.getenv("SKIN_DIARY_SERVICE_TIMEOUT_S", "5")))


def make_skin_processor_service_base_url() -> str:
    return os.getenv("SKIN_PROCESSOR_SERVICE_BASE_URL", "").strip().rstrip("/")


def make_skin_processor_service_timeout_s() -> float:
    return max(1.0, float(os.getenv("SKIN_PROCESSOR_SERVICE_TIMEOUT_S", "5")))


def make_deep_research_service_base_url() -> str:
    return os.getenv("DEEP_RESEARCH_SERVICE_BASE_URL", "").strip().rstrip("/")


def make_deep_research_service_timeout_s() -> float:
    return max(1.0, float(os.getenv("DEEP_RESEARCH_SERVICE_TIMEOUT_S", "5")))


def make_backend_agent_message_enabled() -> bool:
    return _env_bool("BACKEND_AGENT_MESSAGE_ENABLED", False)


def make_backend_service_base_url() -> str:
    return os.getenv("BACKEND_SERVICE_BASE_URL", "").strip().rstrip("/")


def make_backend_agent_message_base_url() -> str:
    return make_backend_service_base_url()


def make_backend_agent_projection_token() -> str:
    return (
        os.getenv("MOJING_AGENT_PROJECTION_TOKEN")
        or os.getenv("AGENT_PROJECTION_TOKEN")
        or ""
    ).strip()


def make_backend_agent_message_timeout_s() -> float:
    return max(1.0, float(os.getenv("BACKEND_AGENT_MESSAGE_TIMEOUT_S", "5")))


def make_backend_agent_message_max_attempts() -> int:
    return max(1, int(os.getenv("BACKEND_AGENT_MESSAGE_MAX_ATTEMPTS", "3")))


def make_device_command_url() -> str:
    return _make_backend_api_url("DEVICE_COMMAND_API_URL", "/internal/agent/device-commands")


def make_device_command_timeout_s() -> float:
    return float(os.getenv("DEVICE_COMMAND_TIMEOUT_S", "90"))


def make_device_status_url() -> str:
    return _make_backend_api_url("DEVICE_STATUS_API_URL", "/internal/agent/device-status")


def make_device_status_timeout_s() -> float:
    return float(os.getenv("DEVICE_STATUS_TIMEOUT_S", "10"))


def _make_backend_api_url(override_key: str, path: str) -> str:
    explicit_url = os.getenv(override_key, "").strip()
    if explicit_url:
        return explicit_url
    base_url = make_backend_service_base_url()
    if not base_url:
        return ""
    return f"{base_url}{path}"


def make_volcengine_search_url() -> str:
    """返回天气卡片与外网检索专用的豆包定制搜索接口地址。"""

    return os.getenv("VOLCENGINE_SEARCH_URL", "https://open.feedcoopapi.com/search_api/web_search").strip()


def make_volcengine_search_api_key() -> str:
    """返回专用于豆包搜索服务的独立 API Key。

    安全边界：该密钥具有独立的计费配额与访问权限域，严禁静默回退读取主对话模型 Key。
    """

    return os.getenv("VOLCENGINE_SEARCH_API_KEY", "").strip()


def make_weather_timeout_s() -> float:
    return float(os.getenv("WEATHER_TIMEOUT_S", "3"))


def make_llm_config() -> VolcengineConfig:
    """主 Agent / 子 Agent 用的 pro 模型，启用 prefix cache。
    """
    api_key = os.getenv("VOLCENGINE_MAIN_API_KEY", "").strip() or os.environ["VOLCENGINE_API_KEY"]
    return VolcengineConfig(
        api_key=api_key,
        api_base=os.getenv("VOLCENGINE_API_BASE"),
        model=os.getenv("VOLCENGINE_MODEL", "doubao-seed-2-0-pro-260215"),
        thinking=False,
    )


def make_hook_llm_config() -> VolcengineConfig:
    """后台异步任务（postprocess / cold path）用的 lite 模型，独立实例。

    """
    api_key = os.getenv("VOLCENGINE_HOOK_API_KEY", "").strip() or os.environ["VOLCENGINE_API_KEY"]
    return VolcengineConfig(
        api_key=api_key,
        api_base=os.getenv("VOLCENGINE_API_BASE"),
        model=os.getenv("VOLCENGINE_HOOK_MODEL", "doubao-seed-2-0-lite-260428"),
        thinking=False,
    )


def make_llm_fallback_config() -> VolcengineConfig:
    """主链路熔断/容灾备用模型配置 (默认降级为 Lite 模型，保证高可用不宕机)。"""
    api_key = (
        os.getenv("VOLCENGINE_FALLBACK_API_KEY", "").strip()
        or os.getenv("VOLCENGINE_HOOK_API_KEY", "").strip()
        or os.getenv("VOLCENGINE_MAIN_API_KEY", "").strip()
        or os.environ.get("VOLCENGINE_API_KEY", "")
    )
    return VolcengineConfig(
        api_key=api_key,
        api_base=os.getenv("VOLCENGINE_API_BASE"),
        model=os.getenv("VOLCENGINE_FALLBACK_MODEL", os.getenv("VOLCENGINE_HOOK_MODEL", "doubao-seed-2-0-lite-260428")),
        thinking=False,
    )


def make_simple_knowledge_llm_config() -> VolcengineConfig:
    """简单·知识路用的无工具 lite 模型，走独立前缀缓存。"""
    api_key = (
        os.getenv("VOLCENGINE_LITE_API_KEY", "").strip()
        or os.getenv("VOLCENGINE_MAIN_API_KEY", "").strip()
        or os.environ["VOLCENGINE_API_KEY"]
    )
    return VolcengineConfig(
        api_key=api_key,
        api_base=os.getenv("VOLCENGINE_API_BASE"),
        model=os.getenv("VOLCENGINE_LITE_MODEL", "doubao-seed-2-0-lite-260428"),
        temperature=0.2,
        max_tokens=512,
        thinking=False,
        prefix_cache=True,
    )


def make_simple_action_llm_config() -> VolcengineConfig:
    """简单·动作路用的控灯/音量 lite 模型，仅挂载 device_command 和 device_status。"""
    api_key = (
        os.getenv("VOLCENGINE_LITE_API_KEY", "").strip()
        or os.getenv("VOLCENGINE_MAIN_API_KEY", "").strip()
        or os.environ["VOLCENGINE_API_KEY"]
    )
    return VolcengineConfig(
        api_key=api_key,
        api_base=os.getenv("VOLCENGINE_API_BASE"),
        model=os.getenv("VOLCENGINE_LITE_MODEL", "doubao-seed-2-0-lite-260428"),
        temperature=0.1,
        max_tokens=256,
        thinking=False,
        prefix_cache=True,
    )


def make_task_queue():
    """构建 Agent 内部轻量异步任务队列后端（默认优先使用 Redis Streams，未配时退化为内存队列）。

    架构区分：
    - 外部 4 类高耗时任务生命周期事件由 AGENT_MQ_DRIVER（生产环境为 Kafka + PG Outbox）承载；
    - 本队列专责后处理/记忆抽取等可重做短任务；优先读 RUNTIME_TASK_REDIS_URL，保留 REDIS_URL 兼容旧配置。
    """
    from Mojing.runtime.task_queue import InMemoryTaskQueue, RedisTaskQueue

    redis_url = (
        os.getenv("RUNTIME_TASK_REDIS_URL", "").strip()
        or os.getenv("REDIS_URL", "").strip()
    )
    if redis_url:
        maxlen_raw = os.getenv("MOJING_TASK_STREAM_MAXLEN", "").strip()
        maxlen = int(maxlen_raw) if maxlen_raw.isdigit() and int(maxlen_raw) > 0 else None
        return RedisTaskQueue(
            url=redis_url,
            stream_prefix=make_task_stream_prefix(),
            maxlen=maxlen,
        )
    return InMemoryTaskQueue()


def make_task_stream_prefix() -> str:
    return os.getenv("MOJING_TASK_STREAM_PREFIX", "mojing:tasks").strip() or "mojing:tasks"


def make_task_consumer_group() -> str:
    return os.getenv("MOJING_TASK_CONSUMER_GROUP", "mojing").strip() or "mojing"


def make_dream_mutation_enabled(tenant_key: str = "") -> bool:
    """控制 DreamSubagent 空闲整理阶段是否允许直接覆写用户长期记忆或文档。

    默认值 'test' 仅对 scenario 自动化测试租户（test_*）开放直写；线上生产租户保守产出提案产物而不直接修改记忆。
    """

    value = os.getenv("MOJING_DREAM_MUTATION_ENABLED", "test").strip().lower()
    if value in {"1", "true", "yes", "on", "all"}:
        return True
    if value in {"0", "false", "no", "off", "none"}:
        return False
    return str(tenant_key or "").startswith("test_")


def make_agent_postgres_kwargs() -> dict:
    return dict(
        dsn=os.environ["AGENT_POSTGRES_DSN"],
        min_size=int(os.getenv("AGENT_POSTGRES_POOL_MIN", "1")),
        max_size=int(os.getenv("AGENT_POSTGRES_POOL_MAX", "25")),
        command_timeout=float(os.getenv("AGENT_POSTGRES_COMMAND_TIMEOUT", "30")),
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

    App surface:
        workspace/Agent.md → SOUL.md → TOOL.md → compliance.md → workspace/ journey/{stage}.md

    Device surface:
        workspace/device/Agent.md → SOUL.md → TOOL.md → compliance.md
        → workspace/device/journey/{stage}.md（缺失时只回退到 device/journey/novice.md）

    Device 是独立 prompt bundle，不再继承 App 的 Agent/SOUL/TOOL/journey。
    """
    surface_key = _normalize_prompt_surface(prompt_surface)
    if surface_key == "device":
        return _load_device_stable_sections(stage)
    return _load_app_stable_sections(stage)


def _load_app_stable_sections(stage: str = "novice") -> list[str]:
    sections = _load_existing_files(_WORKSPACE / name for name in _APP_PROMPT_FILES)
    compliance = load_compliance()
    if compliance:
        sections.append(compliance)
    journey_content = _read_prompt_file(_JOURNEY_DIR / f"{_safe_stage_name(stage)}.md")
    if journey_content:
        sections.append(journey_content)
    return sections


def _load_device_stable_sections(stage: str = "novice") -> list[str]:
    sections = _load_existing_files(_DEVICE_PROMPT_DIR / name for name in _DEVICE_PROMPT_FILES)
    compliance = load_compliance()
    if compliance:
        sections.append(compliance)
    journey_path = _resolve_device_journey_path(stage)
    if journey_path is not None:
        journey_content = _read_prompt_file(journey_path)
        if journey_content:
            sections.append(journey_content)
    return sections


def _load_existing_files(paths) -> list[str]:
    sections: list[str] = []
    for path in paths:
        content = _read_prompt_file(path)
        if content:
            sections.append(content)
    return sections


def _read_prompt_file(path: Path) -> str:
    if not path.exists():
        return ""
    return path.read_text(encoding="utf-8").strip()


def _resolve_device_journey_path(stage: str = "novice") -> Path | None:
    stage_name = _safe_stage_name(stage)
    requested = _DEVICE_JOURNEY_DIR / f"{stage_name}.md"
    if requested.exists():
        return requested
    fallback = _DEVICE_JOURNEY_DIR / "novice.md"
    if fallback.exists():
        return fallback
    return None


def _safe_stage_name(stage: str = "novice") -> str:
    name = str(stage or "novice").strip() or "novice"
    if "/" in name or "\\" in name:
        return "novice"
    return name


def _normalize_prompt_surface(prompt_surface: str = "app") -> str:
    surface = str(prompt_surface or "app").strip().lower()
    return surface if surface in {"app", "device"} else "app"
