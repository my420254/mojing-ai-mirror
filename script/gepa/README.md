# SimpleClaw GEPA Harness

This folder is the prompt optimization experiment harness.

Phase 1 does not mutate prompts. It only runs scenario YAML files, scores the
current prompt behavior, and writes reviewable artifacts:

- `summary.json`: run-level pass/fail/stability summary
- `scenario_scores.json`: per-scenario scores and compact traces
- `failed_cases.json`: high-signal failure records for prompt reflection
- `traces/*.json`: compact runner output for each scenario run

Run a small calibration set:

```bash
cd /Users/raofenghao/Documents/develop/Agent/SimpleClaw
source .env
python -m script.gepa.evaluate_baseline --set script/gepa/scenario_sets/tool_smoke.txt --repeat 3
```

Run selected scenarios:

```bash
python -m script.gepa.evaluate_baseline \
  script/scenarios/main/M07_novice_no_dispatch.yaml \
  script/scenarios/skincare_cabinet/C1_00_image_first_turn_prompt.yaml \
  --repeat 3
```

Only after the baseline output is stable should we add the real GEPA adapter.

## Novice Day 1

For the first formal prompt-optimization target, use a GEPA case file instead
of reusing old runner scenarios. The case file is the human-facing source of
truth:

- `user_query`: what the user says in this turn
- `intent`: why this turn exists
- `expected_behavior`: what the Agent should do
- `success`: hard assertions / waits that decide pass or fail
- `prompt_candidates`: prompt surfaces GEPA may modify later

Default case:

```text
script/gepa/cases/novice_day1_mock.yaml
```

Inspect the case:

```bash
python -m script.gepa.evaluate_novice_day1 --print-plan
```

Compile it to the runner scenario without executing:

```bash
python -m script.gepa.evaluate_novice_day1 --dry-run
```

Run it once:

```bash
python -m script.gepa.evaluate_novice_day1 --repeat 1
```

Run the real image-analysis path:

```bash
python -m script.gepa.evaluate_novice_day1 script/gepa/cases/novice_day1_real.yaml --repeat 1
```

Run it multiple times for stability:

```bash
python -m script.gepa.evaluate_novice_day1 --repeat 3
```

The evaluator writes:

- `cases.json`: raw GEPA case definitions used in the run
- `compiled_scenarios.json`: runner input generated from the case
- `case_scores.json`: per-run scores and compact traces
- `failed_cases.json`: high-signal failures for prompt reflection
- `summary.json`: stable pass/fail/flaky summary

The mock case is the controlled prompt-routing test. The real case is the
end-to-end acceptance test and can fail because of image-analysis latency,
network, DB state, or prompt behavior.
