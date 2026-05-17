from __future__ import annotations

import asyncio
import json
import sys
from pathlib import Path

ROOT = Path("/Users/raofenghao/Documents/develop/Agent/SimpleClaw")
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from Mojing.api.container import build_container
from simpleclaw.core.messages import UserMessage


OUT = Path("/Users/raofenghao/Documents/develop/Agent/SimpleClaw/script/logs/prompt_dump_20260517_v2")
TENANT = "292"
STAGE = "novice"


async def main() -> None:
    OUT.mkdir(parents=True, exist_ok=True)
    container = await build_container()
    main_agent = container.main_agent

    tool_schemas = main_agent.make_tool_registry(TENANT, STAGE).schemas()
    (OUT / "main_agent_tool_schemas.json").write_text(
        json.dumps(tool_schemas, ensure_ascii=False, indent=2),
        encoding="utf-8",
    )

    builder = await main_agent.make_context_builder(TENANT, stage=STAGE)
    built = await builder.build(
        history=[UserMessage(content="")],
        metadata={"image_just_uploaded": True},
        query="",
    )
    (OUT / "main_agent_image_turn_messages.json").write_text(
        json.dumps(built, ensure_ascii=False, indent=2),
        encoding="utf-8",
    )
    if built:
        first = built[0]
        (OUT / "main_agent_preview_full_prompt.md").write_text(
            str(first.get("content") or ""),
            encoding="utf-8",
        )
        (OUT / "main_agent_image_turn_system.md").write_text(
            str(first.get("content") or ""),
            encoding="utf-8",
        )
        (OUT / "main_agent_image_turn_stable_prefix.md").write_text(
            str(first.get("_cache_stable_prefix") or ""),
            encoding="utf-8",
        )
        (OUT / "main_agent_image_turn_dynamic_tail.md").write_text(
            str(first.get("_cache_dynamic_tail") or ""),
            encoding="utf-8",
        )
        (OUT / "main_agent_stable_prefix.md").write_text(
            str(first.get("_cache_stable_prefix") or ""),
            encoding="utf-8",
        )
        (OUT / "main_agent_dynamic_sections.md").write_text(
            str(first.get("_cache_dynamic_tail") or ""),
            encoding="utf-8",
        )

    print(
        json.dumps(
            {
                "out_dir": str(OUT),
                "tools_count": len(tool_schemas),
                "tool_names": [item["function"]["name"] for item in tool_schemas],
                "image_turn_messages": len(built),
            },
            ensure_ascii=False,
            indent=2,
        )
    )


if __name__ == "__main__":
    asyncio.run(main())
