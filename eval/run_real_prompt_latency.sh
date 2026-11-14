#!/bin/bash
cd /home/yang/mojing/mojing_agent
export PYTHONPATH=/home/yang/mojing/mojing_agent
exec .venv/bin/python -u eval/probe_real_prompt_latency.py
