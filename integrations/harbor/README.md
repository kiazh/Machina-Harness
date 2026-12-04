# Harbor adapter

`machina_agent.py` exposes Machina as a Harbor installed agent.

## What it does

1. Installs Python, pip, PostgreSQL, and pgvector in the task container.
2. Uploads and installs a locally built Machina wheel.
3. Starts a task-local PostgreSQL instance and runs `machina init`.
4. Runs Machina's headless full-mode CLI in `/app`.
5. Leaves the agent log at `/logs/agent/machina.txt`, writes durable token/cost
   accounting to `/logs/agent/machina-usage.json`, and always lets Harbor run
   the task verifier, even when Machina exits nonzero.
6. Copies prompt, cache, completion, and cost totals into Harbor's
   `AgentContext` for benchmark comparison.

## Build and run

From the Machina repository:

```bash
uv build --wheel
export PYTHONPATH="$PWD/integrations/harbor"
# Optional: the adapter auto-discovers the newest dist/machina-*.whl when unset.
export MACHINA_HARBOR_WHEEL="$PWD/dist/machina-2.4.2-py3-none-any.whl"
export DEEPSEEK_API_KEY=...

harbor run -p /path/to/terminal-bench-task \
  --agent machina_agent:Machina \
  --model deepseek/deepseek-chat \
  --api-key-name DEEPSEEK_API_KEY \
  --n-concurrent 1 --yes
```

The adapter hardcodes the task workdir to `/app`, matching Terminal-Bench 2.0
tasks. It uses a task-local PostgreSQL database at
`postgresql://postgres:postgres@127.0.0.1:5432/machina`; pgvector is required by
Machina's schema.

When running `custom_agent:CustomAgent`, `--ak run_timeout_sec=<seconds>` sets a
process deadline inside the task environment. Set it slightly below Harbor's agent
timeout so the process can stop and export its transcript and usage even if the
controller loses contact with the runtime. Harbor still runs the task verifier
and records a deadline as a timeout.

For an evaluation environment that already runs an OpenAI-compatible model
proxy, use `--ak api_base=http://127.0.0.1:4011/v1` with the proxy's model ID.
If Harbor injects an API key under a different name, specify it with
`--ak model_api_key_name=OPENAI_API_KEY`. The explicit proxy takes precedence
over the local OpenCode Go login.

Run `python integrations/harbor/report.py jobs/<job-folder>` for the verifier
reward, end-to-end wall time, agent and verifier times, input and output tokens,
cache-read tokens, and reported model cost. When the job predates Harbor's
usage import, the report uses the original Machina usage artifact. Cache reads
are part of input token usage. Missing measurements appear as `null`.

To measure a bounded provider working set, pass
`--ae MACHINA_REQUEST_WORKING_SET_TOKENS=100000`. The target keeps instructions
and recent tool results while trimming older execution rounds from the provider
request. If required context exceeds the target, the request
can use the model's full window. Compare verifier reward, total input, cache
reads, and cost with a run on the same task and provider before choosing a
production target.

## Offline RSI calibration

Use the same Harness build, model route, pinned tasks, and runtime settings for
the baseline and the candidate. Set the baseline working set to zero and
freeze the candidate before running the disjoint holdout tasks.
The adapter pins model selection for planner and worker calls. The calibration
also checks observed model routes and cost accounting from each trial.

```bash
python -m integrations.harbor.calibrate --target 100000 \
  --training-baseline jobs/<train-baseline> --training-candidate jobs/<train-candidate> \
  --heldout-baseline jobs/<holdout-baseline> --heldout-candidate jobs/<holdout-candidate>
```

The report proposes a config default after the candidate preserves verifier
success on every task and improves input tokens without increasing total model
cost or agent-plus-verifier time on tasks where the target took effect. Each
split must exercise the proposed request target. Review the evidence in
the release before applying the setting. Setup picks up reviewed defaults
through normal package config without running the benchmark on user devices.

## Verified trial

On 2026-11-10 the adapter completed a real `data-anonymization` trial:

- Harbor trials: 1
- Exceptions: 0
- Reward: 0.0
- Runtime: 6m 35s

This verifies the integration path: wheel installation, pgvector schema
initialization, PostgreSQL startup, Machina execution, and verifier handoff.
It does not claim that Machina solved the task.

## Limits

- Installing PostgreSQL and pgvector per trial is slower than using a prebuilt
  agent image. A production Harbor integration should publish a Machina agent
  image or use a database sidecar.
- The adapter currently assumes Debian/Ubuntu task images and `/app`.
- Model credentials are supplied through Harbor's normal environment contract.
