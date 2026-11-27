from __future__ import annotations

import os
from pathlib import Path
from urllib.parse import urlsplit

from dotenv import load_dotenv

from Mojing.llm.volcengine_chat_model import VolcengineConfig
from Mojing.runtime.kafka.kafka_adapter import AgentKafkaMqSettings

load_dotenv()

_WORKSPACE = Path(__file__).parent / "workspace"

_APP_PROMPT_FILES = ("Agent.md", "SOUL.md", "TOOL.md")
_DEVICE_PROMPT_FILES = ("Agent.md", "SOUL.md", "TOOL.md")
_STABLE_FILES = (*_APP_PROMPT_FILES, "compliance.md")
_COMPLIANCE_FILE = "compliance.md"
_DEVICE_PROMPT_DIR = _WORKSPACE / "device"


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

    return os.getenv("VOLCENGINE_SEARCH_URL", "https://open.feedcoopapi.com/search_api/web_search").strip()


def make_volcengine_search_api_key() -> str:

    return os.getenv("VOLCENGINE_SEARCH_API_KEY", "").strip()


def make_weather_timeout_s() -> float:
    return float(os.getenv("WEATHER_TIMEOUT_S", "3"))


def make_llm_config() -> VolcengineConfig:
    api_key = os.getenv("VOLCENGINE_MAIN_API_KEY", "").strip() or os.environ["VOLCENGINE_API_KEY"]
    return VolcengineConfig(
        api_key=api_key,
        api_base=os.getenv("VOLCENGINE_API_BASE"),
        model=os.getenv("VOLCENGINE_MODEL", "doubao-seed-2-0-pro-260215"),
        thinking=False,
    )


def make_hook_llm_config() -> VolcengineConfig:
    api_key = os.getenv("VOLCENGINE_HOOK_API_KEY", "").strip() or os.environ["VOLCENGINE_API_KEY"]
    return VolcengineConfig(
        api_key=api_key,
        api_base=os.getenv("VOLCENGINE_API_BASE"),
        model=os.getenv("VOLCENGINE_HOOK_MODEL", "doubao-seed-2-0-lite-260428"),
        thinking=False,
    )


def make_llm_fallback_config() -> VolcengineConfig:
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


def make_lite_llm_config() -> VolcengineConfig:
    api_key = (
        os.getenv("VOLCENGINE_LITE_API_KEY", "").strip()
        or os.getenv("VOLCENGINE_HOOK_API_KEY", "").strip()
        or os.getenv("VOLCENGINE_MAIN_API_KEY", "").strip()
        or os.environ["VOLCENGINE_API_KEY"]
    )
    return VolcengineConfig(
        api_key=api_key,
        api_base=os.getenv("VOLCENGINE_API_BASE"),
        model=os.getenv(
            "VOLCENGINE_LITE_MODEL",
            os.getenv("VOLCENGINE_HOOK_MODEL", "doubao-seed-2-0-lite-260428"),
        ),
        temperature=0.35,
        max_tokens=1024,
        thinking=False,
        prefix_cache=True,
    )


def make_mini_agent_llm_config() -> VolcengineConfig:
    api_key = (
        os.getenv("VOLCENGINE_MINI_API_KEY", "").strip()
        or os.getenv("VOLCENGINE_LITE_API_KEY", "").strip()
        or os.getenv("VOLCENGINE_HOOK_API_KEY", "").strip()
        or os.getenv("VOLCENGINE_MAIN_API_KEY", "").strip()
        or os.environ["VOLCENGINE_API_KEY"]
    )
    return VolcengineConfig(
        api_key=api_key,
        api_base=os.getenv("VOLCENGINE_API_BASE"),
        model=os.getenv(
            "VOLCENGINE_MINI_MODEL",
            os.getenv("VOLCENGINE_FIRST_TOKEN_MODEL", "doubao-seed-2-0-mini-260428"),
        ),
        temperature=0.3,
        max_tokens=1024,
        thinking=False,
        prefix_cache=True,
    )


def make_redis_url() -> str:
    return (
        os.getenv("RUNTIME_TASK_REDIS_URL", "").strip()
        or os.getenv("REDIS_URL", "").strip()
    )


def make_task_queue():
    from Mojing.runtime.task_queue import InMemoryTaskQueue

    return InMemoryTaskQueue()


def make_task_stream_prefix() -> str:
    return os.getenv("MOJING_TASK_STREAM_PREFIX", "mojing:tasks").strip() or "mojing:tasks"


def make_task_consumer_group() -> str:
    return os.getenv("MOJING_TASK_CONSUMER_GROUP", "mojing").strip() or "mojing"


def make_dream_mutation_enabled(tenant_key: str = "") -> bool:

    value = os.getenv("MOJING_DREAM_MUTATION_ENABLED", "test").strip().lower()
    if value in {"1", "true", "yes", "on", "all"}:
        return True
    if value in {"0", "false", "no", "off", "none"}:
        return False
    return str(tenant_key or "").startswith("test_")


def make_agent_postgres_kwargs() -> dict:
    readonly_dsn = os.getenv("AGENT_POSTGRES_READONLY_DSN", "").strip() or None
    return dict(
        dsn=os.environ["AGENT_POSTGRES_DSN"],
        readonly_dsn=readonly_dsn,
        min_size=int(os.getenv("AGENT_POSTGRES_POOL_MIN", "1")),
        max_size=int(os.getenv("AGENT_POSTGRES_POOL_MAX", "25")),
        command_timeout=float(os.getenv("AGENT_POSTGRES_COMMAND_TIMEOUT", "30")),
    )


def load_compliance() -> str:
    p = _WORKSPACE / _COMPLIANCE_FILE
    if not p.exists():
        return ""
    return p.read_text(encoding="utf-8").strip()


def load_workspace_section(name: str) -> str:
    filename = str(name or "").strip()
    if not filename or "/" in filename or "\\" in filename:
        return ""
    p = _WORKSPACE / filename
    if not p.exists():
        return ""
    return p.read_text(encoding="utf-8").strip()


def load_stable_sections(stage: str = "novice", prompt_surface: str = "app") -> list[str]:
    surface_key = _normalize_prompt_surface(prompt_surface)
    if surface_key == "device":
        return _load_device_stable_sections(stage)
    return _load_app_stable_sections(stage)


def _load_app_stable_sections(stage: str = "novice") -> list[str]:
    del stage
    sections = _load_existing_files(_WORKSPACE / name for name in _APP_PROMPT_FILES)
    compliance = load_compliance()
    if compliance:
        sections.append(compliance)
    return sections


def _load_device_stable_sections(stage: str = "novice") -> list[str]:
    del stage
    sections = _load_existing_files(_DEVICE_PROMPT_DIR / name for name in _DEVICE_PROMPT_FILES)
    compliance = load_compliance()
    if compliance:
        sections.append(compliance)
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


def _normalize_prompt_surface(prompt_surface: str = "app") -> str:
    surface = str(prompt_surface or "app").strip().lower()
    return surface if surface in {"app", "device"} else "app"
