"""Run automation scenarios."""

from __future__ import annotations

import argparse
import asyncio
from pathlib import Path

from script.runner.runner import run_scenario


async def _main() -> None:
    parser = argparse.ArgumentParser(description="Run automation scenarios")
    parser.add_argument(
        "--scenario",
        default="script/scenarios/main/M01_normal_chat.yaml",
        help="Scenario YAML to run. MVP defaults to M01.",
    )
    args = parser.parse_args()
    result = await run_scenario(Path(args.scenario))
    if result["verdict"] != "PASS":
        raise SystemExit(1)


if __name__ == "__main__":
    asyncio.run(_main())
