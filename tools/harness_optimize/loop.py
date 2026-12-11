"""Closed-loop harness evolution with deterministic trials and promotion.

This is the executable half of the "don't train the model, evolve the harness"
idea. A model stays fixed; a proposer suggests exactly one bounded mechanism
change; a runner executes a frozen task suite with that variant; and
:mod:`tools.harness_optimize.search` decides promotion from the raw trial
metrics. Test-split tasks are evaluated only after the search and never enter
the proposer's observation.

The loop is deliberately provider-free. Proposers and runners are injected:
``GridProposer`` enumerates mechanisms without a model, ``CommandProposer``
calls an external model (Ember by default), and ``CommandRunner`` executes any
harness command that follows the documented environment contract. Tests use
scripted runners, so no live model call is required.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import shlex
import shutil
import subprocess
import sys
import tempfile
import time
from dataclasses import asdict, dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Protocol

from machina.bench.ledger import canonical_hash
from machina.core.harness_variant import (
    BASELINE_ID,
    MECHANISMS,
    HarnessVariant,
    baseline_variant,
    mechanism_catalog,
    validate_mechanism,
)
from tools.harness_optimize.search import (
    DEFAULT_PROMOTION_CONFIG,
    DEFAULT_PROPOSER_MODEL,
    Candidate,
    PromotionConfig,
    PromotionLedger,
    TrialMetrics,
    aggregate,
)

STATE_VERSION = 1
INFRA_FAILURES = frozenset({"timeout", "runner_error", "verifier_error"})
DEFAULT_PROPOSER_COMMAND = (
    "opencode",
    "run",
    "--format",
    "json",
    "--archived",
    "--model",
    "{model}",
    "{prompt}",
)


class HarnessLoopError(RuntimeError):
    """Configuration or execution error that should stop the loop cleanly."""


class ProposerError(HarnessLoopError):
    """The proposer could not produce a valid one-mechanism proposal."""


def _string_tuple(value: Any, field_name: str) -> tuple[str, ...]:
    if value is None:
        return ()
    if isinstance(value, str):
        raise ValueError(f"{field_name} must be a list of strings, not a string")
    if not isinstance(value, (list, tuple)):
        raise ValueError(f"{field_name} must be a list of strings")
    result = tuple(str(item) for item in value)
    if any(not item.strip() for item in result):
        raise ValueError(f"{field_name} must not contain empty strings")
    return result


@dataclass(frozen=True)
class HarnessTask:
    """One frozen benchmark task."""

    task_id: str
    prompt: str
    split: str = "dev"
    workspace: str = ""
    verify: tuple[str, ...] = ()
    timeout: int = 600
    metadata: dict[str, Any] = field(default_factory=dict)

    def __post_init__(self) -> None:
        if not str(self.task_id or "").strip():
            raise ValueError("task_id is required")
        if not str(self.prompt or "").strip():
            raise ValueError("prompt is required")
        if self.split not in {"dev", "test"}:
            raise ValueError("split must be 'dev' or 'test'")
        if not 1 <= int(self.timeout) <= 86_400:
            raise ValueError("timeout must be between 1 and 86400 seconds")
        if isinstance(self.verify, str):
            raise ValueError("verify must be a list of strings, not a string")
        object.__setattr__(self, "task_id", str(self.task_id))
        object.__setattr__(self, "verify", tuple(str(item) for item in self.verify))

    def identity(self) -> dict[str, Any]:
        return {
            "task_id": self.task_id,
            "split": self.split,
            "prompt_sha256": hashlib.sha256(self.prompt.encode("utf-8")).hexdigest(),
            "verify": list(self.verify),
            "workspace": self.workspace,
        }

    @classmethod
    def from_dict(cls, value: dict[str, Any]) -> HarnessTask:
        return cls(
            task_id=str(value.get("task_id") or ""),
            prompt=str(value.get("prompt") or ""),
            split=str(value.get("split") or "dev"),
            workspace=str(value.get("workspace") or ""),
            verify=_string_tuple(value.get("verify"), "verify"),
            timeout=int(value.get("timeout") or 600),
            metadata=dict(value.get("metadata") or {}),
        )


@dataclass(frozen=True)
class HarnessSuite:
    """A frozen task suite plus the runner command for its harness."""

    name: str
    tasks: tuple[HarnessTask, ...]
    model: str = ""
    runner: tuple[str, ...] = ()
    description: str = ""

    def __post_init__(self) -> None:
        if not str(self.name or "").strip():
            raise ValueError("suite name is required")
        if not self.tasks:
            raise ValueError("suite must contain at least one task")
        ids = [task.task_id for task in self.tasks]
        if len(set(ids)) != len(ids):
            raise ValueError("task ids must be unique")
        if not any(task.split == "dev" for task in self.tasks):
            raise ValueError("suite must contain at least one dev task")
        if isinstance(self.runner, str):
            raise ValueError("runner must be a list of strings, not a string")
        object.__setattr__(self, "runner", tuple(str(part) for part in self.runner))

    @property
    def dev_tasks(self) -> tuple[HarnessTask, ...]:
        return tuple(task for task in self.tasks if task.split == "dev")

    @property
    def test_tasks(self) -> tuple[HarnessTask, ...]:
        return tuple(task for task in self.tasks if task.split == "test")

    def identity(self) -> dict[str, Any]:
        return {
            "name": self.name,
            "model": self.model,
            "runner": list(self.runner),
            "tasks": [task.identity() for task in self.tasks],
        }

    def digest(self) -> str:
        return canonical_hash(self.identity())

    @classmethod
    def from_dict(cls, value: dict[str, Any]) -> HarnessSuite:
        return cls(
            name=str(value.get("name") or ""),
            tasks=tuple(HarnessTask.from_dict(item) for item in (value.get("tasks") or ())),
            model=str(value.get("model") or ""),
            runner=_string_tuple(value.get("runner"), "runner"),
            description=str(value.get("description") or ""),
        )

    def to_dict(self) -> dict[str, Any]:
        return {
            "name": self.name,
            "model": self.model,
            "runner": list(self.runner),
            "description": self.description,
            "tasks": [asdict(task) for task in self.tasks],
        }


def load_suite(path: str | Path) -> HarnessSuite:
    source = Path(path).expanduser().resolve()
    try:
        payload = json.loads(source.read_text(encoding="utf-8"))
    except OSError as error:
        raise HarnessLoopError(f"cannot read suite: {error}") from None
    except json.JSONDecodeError as error:
        raise HarnessLoopError(f"suite is not valid JSON: {error}") from None
    if not isinstance(payload, dict):
        raise HarnessLoopError("suite must be a JSON object")
    try:
        suite = HarnessSuite.from_dict(payload)
    except (TypeError, ValueError) as error:
        raise HarnessLoopError(str(error)) from None
    return suite


def save_suite(suite: HarnessSuite, path: str | Path) -> Path:
    target = Path(path)
    target.parent.mkdir(parents=True, exist_ok=True)
    _atomic_write(target, json.dumps(suite.to_dict(), indent=2, sort_keys=True) + "\n")
    return target


@dataclass(frozen=True)
class TrialResult:
    """One task execution's score and evidence."""

    score: float
    passed: bool
    tokens: int = 0
    duration_s: float = 0.0
    failure_class: str = ""
    detail: dict[str, Any] = field(default_factory=dict)

    def __post_init__(self) -> None:
        object.__setattr__(self, "score", min(1.0, max(0.0, float(self.score))))
        object.__setattr__(self, "tokens", max(0, int(self.tokens)))
        object.__setattr__(self, "duration_s", max(0.0, float(self.duration_s)))


class TrialRunner(Protocol):
    def run(
        self,
        task: HarnessTask,
        variant: HarnessVariant,
        trial: int,
        workspace: Path,
    ) -> TrialResult: ...


@dataclass(frozen=True)
class MechanismProposal:
    mechanism: str
    value: Any
    rationale: str = ""
    expected_effect: str = ""

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


class Proposer(Protocol):
    def propose(self, observation: dict[str, Any]) -> MechanismProposal | None: ...


def _tail(text: str, limit: int = 4000) -> str:
    return text[-limit:] if len(text) > limit else text


def _tokens_from_output(text: str) -> int:
    """Read the token count printed by Machina or a runner JSON payload."""
    match = re.search(r"\bTokens:\s*([0-9][0-9,]*)", text)
    if match:
        return int(match.group(1).replace(",", ""))
    match = re.search(r'"tokens"\s*:\s*([0-9]+)', text)
    if match:
        return int(match.group(1))
    return 0


class CommandRunner:
    """Execute a harness command in a workspace and score its verifiers.

    The command is an argv template. Placeholders are substituted literally,
    never through a shell: ``{prompt}``, ``{task_id}``, ``{model}``,
    ``{workspace}``, ``{trial}``, ``{variant_id}`` and ``{variant}``. When the
    template has no ``{prompt}`` placeholder, the prompt is appended as the
    final argument. The variant is always exported as
    ``MACHINA_HARNESS_VARIANT`` (plus task/trial metadata).

    Verification commands are shell commands run in the workspace after the
    harness exits. ``score`` is the fraction of verifiers that pass; a
    non-zero harness exit or an infrastructure failure forces score 0.
    """

    def __init__(
        self,
        command: tuple[str, ...] | list[str] = (),
        *,
        model: str = "",
        shell: str = "",
        extra_env: dict[str, str] | None = None,
    ) -> None:
        self.command = tuple(command) if command else self.default_command()
        self.model = model
        self.shell = shell or ("cmd" if os.name == "nt" else "/bin/sh")
        self.extra_env = dict(extra_env or {})

    @staticmethod
    def default_command() -> tuple[str, ...]:
        return (sys.executable, "-m", "machina", "run", "{prompt}", "--mode", "workspace")

    def _argv(
        self, task: HarnessTask, variant: HarnessVariant, trial: int, workspace: Path
    ) -> list[str]:
        values = {
            "prompt": task.prompt,
            "task_id": task.task_id,
            "model": self.model,
            "workspace": str(workspace),
            "trial": str(trial),
            "variant_id": variant.variant_id,
            "variant": variant.to_json(),
        }
        pattern = re.compile(r"\{(" + "|".join(re.escape(key) for key in values) + r")\}")
        argv = [
            pattern.sub(lambda match: values[match.group(1)], str(part)) for part in self.command
        ]
        if not any("{prompt}" in str(part) for part in self.command):
            argv.append(task.prompt)
        return argv

    def _env(
        self, task: HarnessTask, variant: HarnessVariant, trial: int, workspace: Path
    ) -> dict[str, str]:
        env = dict(os.environ)
        env.update(self.extra_env)
        env.update(variant.env())
        env.update(
            {
                "MACHINA_HARNESS_TASK_ID": task.task_id,
                "MACHINA_HARNESS_TRIAL": str(trial),
                "MACHINA_HARNESS_WORKSPACE": str(workspace),
                "MACHINA_HARNESS_MODEL": self.model,
            }
        )
        return env

    def _verify(
        self, task: HarnessTask, workspace: Path, env: dict[str, str]
    ) -> list[dict[str, Any]]:
        rows: list[dict[str, Any]] = []
        shell_flag = "/c" if os.name == "nt" else "-c"
        for command in task.verify:
            started = time.monotonic()
            try:
                completed = subprocess.run(
                    [self.shell, shell_flag, command],
                    cwd=str(workspace),
                    env=env,
                    capture_output=True,
                    text=True,
                    timeout=task.timeout,
                )
            except subprocess.TimeoutExpired:
                rows.append(
                    {
                        "command": command,
                        "passed": False,
                        "returncode": None,
                        "duration_s": round(time.monotonic() - started, 3),
                        "stdout": "",
                        "stderr": "verifier timed out",
                    }
                )
                continue
            except OSError as error:
                rows.append(
                    {
                        "command": command,
                        "passed": False,
                        "returncode": None,
                        "duration_s": round(time.monotonic() - started, 3),
                        "stdout": "",
                        "stderr": str(error),
                    }
                )
                continue
            rows.append(
                {
                    "command": command,
                    "passed": completed.returncode == 0,
                    "returncode": completed.returncode,
                    "duration_s": round(time.monotonic() - started, 3),
                    "stdout": _tail(completed.stdout),
                    "stderr": _tail(completed.stderr),
                }
            )
        return rows

    def run(
        self,
        task: HarnessTask,
        variant: HarnessVariant,
        trial: int,
        workspace: Path,
    ) -> TrialResult:
        started = time.monotonic()
        argv = self._argv(task, variant, trial, workspace)
        env = self._env(task, variant, trial, workspace)
        try:
            completed = subprocess.run(
                argv,
                cwd=str(workspace),
                env=env,
                capture_output=True,
                text=True,
                timeout=task.timeout,
            )
        except subprocess.TimeoutExpired as error:
            return TrialResult(
                score=0.0,
                passed=False,
                tokens=_tokens_from_output(
                    (error.stdout or "") + (error.stderr or "")
                    if isinstance(error.stdout, str) and isinstance(error.stderr, str)
                    else ""
                ),
                duration_s=time.monotonic() - started,
                failure_class="timeout",
                detail={"argv": argv, "timeout_s": task.timeout},
            )
        except OSError as error:
            return TrialResult(
                score=0.0,
                passed=False,
                duration_s=time.monotonic() - started,
                failure_class="runner_error",
                detail={"argv": argv, "error": str(error)},
            )

        combined = (completed.stdout or "") + "\n" + (completed.stderr or "")
        tokens = _tokens_from_output(combined)
        verifiers = self._verify(task, workspace, env)
        passed_verifiers = sum(1 for row in verifiers if row["passed"])
        if verifiers:
            score = passed_verifiers / len(verifiers)
            passed = passed_verifiers == len(verifiers)
        else:
            score = 1.0 if completed.returncode == 0 else 0.0
            passed = completed.returncode == 0
        failure_class = ""
        if completed.returncode != 0:
            failure_class = "runner_exit"
            score = 0.0
            passed = False
        elif verifiers and not passed:
            failure_class = "verifier_failed"
        return TrialResult(
            score=score,
            passed=passed,
            tokens=tokens,
            duration_s=time.monotonic() - started,
            failure_class=failure_class,
            detail={
                "argv": argv,
                "returncode": completed.returncode,
                "stdout": _tail(completed.stdout or ""),
                "stderr": _tail(completed.stderr or ""),
                "verifiers": verifiers,
                "workspace": str(workspace),
            },
        )


class GridProposer:
    """Deterministic, model-free exploration of every mechanism."""

    def __init__(self, variants: dict[str, list[Any]] | None = None) -> None:
        self._variants = variants or self._default_variants()

    @staticmethod
    def _default_variants() -> dict[str, list[Any]]:
        values: dict[str, list[Any]] = {}
        for name, spec in MECHANISMS.items():
            if spec.kind == "bool":
                values[name] = [True, False]
                continue
            low = spec.minimum if spec.minimum is not None else int(spec.default)
            high = spec.maximum if spec.maximum is not None else int(spec.default)
            default = int(spec.default)
            candidates = []
            if default != low:
                candidates.append(low)
            midpoint = (low + high) // 2
            if midpoint not in {default, *candidates}:
                candidates.append(midpoint)
            if default != high:
                candidates.append(high)
            values[name] = candidates
        return values

    def propose(self, observation: dict[str, Any]) -> MechanismProposal | None:
        champion = observation.get("champion") or {}
        variant_payload = champion.get("variant") or {}
        current = HarnessVariant.from_dict(variant_payload)
        tried_rows = observation.get("tried") or observation.get("history") or ()
        tried = {
            (str(item.get("mechanism")), json.dumps(item.get("value"), sort_keys=True))
            for item in tried_rows
        }
        for name in MECHANISMS:
            for value in self._variants.get(name, ()):
                if value == current.value(name):
                    continue
                if (name, json.dumps(value, sort_keys=True)) in tried:
                    continue
                return MechanismProposal(
                    mechanism=name,
                    value=value,
                    rationale=(
                        "Grid exploration: change one bounded mechanism and keep it "
                        "only if the pooled score clears the promotion margin."
                    ),
                    expected_effect=MECHANISMS[name].description,
                )
        return None


def _extract_text(stdout: str) -> str:
    """Concatenate text parts from OpenCode's JSONL event stream."""
    parts: list[str] = []
    for line in stdout.splitlines():
        line = line.strip()
        if not line:
            continue
        try:
            event = json.loads(line)
        except json.JSONDecodeError:
            continue
        part = event.get("part") if isinstance(event, dict) else None
        if isinstance(part, dict) and part.get("type") == "text":
            text = part.get("text")
            if isinstance(text, str):
                parts.append(text)
    return "".join(parts) if parts else stdout


def _parse_proposal(text: str) -> MechanismProposal:
    """Find the first JSON object that looks like a proposal."""
    cleaned = text.strip()
    if "```" in cleaned:
        chunks = cleaned.split("```")
        cleaned = "\n".join(chunk for chunk in chunks if "mechanism" in chunk)
    decoder = json.JSONDecoder()
    for index, char in enumerate(cleaned):
        if char != "{":
            continue
        try:
            payload, _ = decoder.raw_decode(cleaned[index:])
        except json.JSONDecodeError:
            continue
        if not isinstance(payload, dict) or "mechanism" not in payload:
            continue
        return MechanismProposal(
            mechanism=str(payload.get("mechanism") or ""),
            value=payload.get("value"),
            rationale=str(payload.get("rationale") or ""),
            expected_effect=str(payload.get("expected_effect") or ""),
        )
    raise ProposerError("proposer output did not contain a JSON proposal")


def proposer_prompt(observation: dict[str, Any]) -> str:
    """Render the model-facing proposal contract."""
    return (
        "You are the harness proposer for an automated harness-evolution loop.\n"
        "The model is frozen. A candidate harness changes exactly ONE mechanism.\n"
        "You never see held-out test tasks; do not invent or request them.\n"
        "Explore untried mechanisms first. If history shows a mechanism was "
        "rejected, prefer a different mechanism unless you have a specific new "
        "hypothesis about why the same mechanism needs a different value.\n\n"
        "Observation:\n"
        + json.dumps(observation, indent=2, sort_keys=True)
        + "\n\nReturn exactly one JSON object and nothing else:\n"
        '{"mechanism": "<one name from mechanisms>", '
        '"value": <new value>, "rationale": "<one sentence>", '
        '"expected_effect": "<one sentence>"}\n'
        "Choose a value different from the champion's current value, and prefer "
        "a code-level mechanism over prompt text. If no useful change remains, "
        'return {"mechanism": "", "value": null}.'
    )


class CommandProposer:
    """Call an external model CLI and parse one proposal from its output."""

    def __init__(
        self,
        command: tuple[str, ...] | list[str] = DEFAULT_PROPOSER_COMMAND,
        *,
        model: str = DEFAULT_PROPOSER_MODEL,
        timeout: int = 240,
        attempts: int = 2,
    ) -> None:
        self.command = tuple(command)
        self.model = model
        self.timeout = max(1, int(timeout))
        self.attempts = max(1, int(attempts))

    def _argv(self, prompt: str) -> list[str]:
        argv = [
            str(part).replace("{model}", self.model).replace("{prompt}", prompt)
            for part in self.command
        ]
        if not any("{prompt}" in str(part) for part in self.command):
            argv.append(prompt)
        return argv

    def propose(self, observation: dict[str, Any]) -> MechanismProposal | None:
        prompt = proposer_prompt(observation)
        argv = self._argv(prompt)
        last_error = ""
        for _ in range(self.attempts):
            try:
                completed = subprocess.run(
                    argv,
                    capture_output=True,
                    text=True,
                    timeout=self.timeout,
                )
            except subprocess.TimeoutExpired:
                last_error = f"proposer timed out after {self.timeout}s"
                continue
            except OSError as error:
                raise ProposerError(
                    f"proposer could not start: {error}. Install `opencode` or use "
                    "`--proposer grid`."
                ) from None
            if completed.returncode != 0:
                last_error = _tail((completed.stderr or completed.stdout or "").strip())
                continue
            try:
                proposal = _parse_proposal(_extract_text(completed.stdout))
            except ProposerError as error:
                last_error = str(error)
                continue
            if not str(proposal.mechanism or "").strip():
                return None
            return proposal
        raise ProposerError(last_error or "proposer produced no proposal")


@dataclass(frozen=True)
class OptimizationConfig:
    trials: int = 3
    retries: int = 1
    max_candidates: int = 6
    max_consecutive_rejections: int = 3
    evaluation_trials: int = 3
    keep_workspaces: bool = False
    promotion: PromotionConfig = DEFAULT_PROMOTION_CONFIG


class HarnessOptimizer:
    """Run one freeze → propose → trial → promote loop."""

    def __init__(
        self,
        suite: HarnessSuite,
        out_dir: str | Path,
        *,
        proposer: Proposer | None = None,
        runner: TrialRunner | None = None,
        config: OptimizationConfig | None = None,
        suite_path: str | Path | None = None,
        baseline: HarnessVariant | None = None,
        log: Any = None,
    ) -> None:
        self.suite = suite
        self.suite_hash = suite.digest()
        self.out_dir = Path(out_dir).expanduser().resolve()
        self.suite_path = Path(suite_path).expanduser().resolve() if suite_path else None
        self.proposer = proposer
        self.runner = runner or CommandRunner(suite.runner, model=suite.model)
        self.config = config or OptimizationConfig()
        self.baseline = baseline or baseline_variant()
        self.log = log or (lambda _message: None)
        self.ledger = PromotionLedger(config=self.config.promotion)
        self.variants: dict[str, HarnessVariant] = {}
        self.candidates: dict[str, Candidate] = {}
        self.order: list[str] = []
        self.history: list[dict[str, Any]] = []
        self.proposals: dict[str, dict[str, Any]] = {}
        self.evidence: dict[str, list[dict[str, Any]]] = {}
        self.test_report: dict[str, Any] | None = None
        self.stop_reason = ""
        self.error = ""
        self._trial_rows_written = 0
        self._load_state()

    # ------------------------------------------------------------------ state

    @property
    def state_path(self) -> Path:
        return self.out_dir / "state.json"

    def _load_state(self) -> None:
        if not self.state_path.is_file():
            return
        try:
            state = json.loads(self.state_path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError) as error:
            raise HarnessLoopError(f"cannot read state: {error}") from None
        if int(state.get("version") or 0) != STATE_VERSION:
            raise HarnessLoopError("state version is not supported")
        if state.get("suite_hash") != self.suite_hash:
            raise HarnessLoopError(
                "suite changed since this run started; use a new output directory"
            )
        stored_config = state.get("config") or {}
        self.config = OptimizationConfig(
            trials=int(stored_config.get("trials") or self.config.trials),
            retries=int(stored_config.get("retries") or self.config.retries),
            max_candidates=int(stored_config.get("max_candidates") or self.config.max_candidates),
            max_consecutive_rejections=int(
                stored_config.get("max_consecutive_rejections")
                or self.config.max_consecutive_rejections
            ),
            evaluation_trials=int(
                stored_config.get("evaluation_trials") or self.config.evaluation_trials
            ),
            keep_workspaces=bool(stored_config.get("keep_workspaces", self.config.keep_workspaces)),
            promotion=PromotionConfig(**stored_config.get("promotion", {})),
        )
        self.ledger = PromotionLedger(config=self.config.promotion)
        self.variants = {
            str(key): HarnessVariant.from_dict(value)
            for key, value in (state.get("variants") or {}).items()
        }
        self.candidates = {}
        for key, value in (state.get("candidates") or {}).items():
            trials = tuple(TrialMetrics(**item) for item in value.get("trials") or ())
            self.candidates[str(key)] = Candidate(
                candidate_id=str(key),
                parent_id=value.get("parent_id"),
                trials=trials,
            )
        self.order = [str(item) for item in state.get("order") or []]
        self.history = list(state.get("history") or [])
        self.proposals = dict(state.get("proposals") or {})
        self.evidence = {
            str(key): list(value) for key, value in (state.get("evidence") or {}).items()
        }
        self.test_report = state.get("test_report")
        self.stop_reason = str(state.get("stop_reason") or "")
        self._rebuild_ledger()

    def _rebuild_ledger(self) -> None:
        if BASELINE_ID not in self.candidates:
            return
        self.ledger.seed(self.candidates[BASELINE_ID])
        for candidate_id in self.order:
            if candidate_id == BASELINE_ID:
                continue
            candidate = self.candidates.get(candidate_id)
            if candidate is None:
                continue
            self.ledger.submit(candidate)
            self.ledger.decide(candidate_id)

    def _persist(self) -> None:
        self.out_dir.mkdir(parents=True, exist_ok=True)
        variants_dir = self.out_dir / "variants"
        proposals_dir = self.out_dir / "proposals"
        variants_dir.mkdir(exist_ok=True)
        proposals_dir.mkdir(exist_ok=True)
        for variant_id, variant in self.variants.items():
            _atomic_write(
                variants_dir / f"{variant_id}.json",
                json.dumps(variant.to_dict(), indent=2, sort_keys=True) + "\n",
            )
        for variant_id, proposal in self.proposals.items():
            _atomic_write(
                proposals_dir / f"{variant_id}.json",
                json.dumps(proposal, indent=2, sort_keys=True) + "\n",
            )
        _atomic_write(
            self.out_dir / "suite.json",
            json.dumps(self.suite.to_dict(), indent=2, sort_keys=True) + "\n",
        )
        state = {
            "version": STATE_VERSION,
            "suite_hash": self.suite_hash,
            "suite_name": self.suite.name,
            "suite_path": str(self.suite_path) if self.suite_path else "",
            "config": {
                "trials": self.config.trials,
                "retries": self.config.retries,
                "max_candidates": self.config.max_candidates,
                "max_consecutive_rejections": self.config.max_consecutive_rejections,
                "evaluation_trials": self.config.evaluation_trials,
                "keep_workspaces": self.config.keep_workspaces,
                "promotion": asdict(self.config.promotion),
            },
            "champion_id": (
                self.ledger.champion.candidate_id if self.ledger.champion is not None else ""
            ),
            "frontier": list(self.ledger.frontier_chain()),
            "order": list(self.order),
            "variants": {key: value.to_dict() for key, value in self.variants.items()},
            "candidates": {
                key: {
                    "parent_id": value.parent_id,
                    "trials": [asdict(item) for item in value.trials],
                }
                for key, value in self.candidates.items()
            },
            "history": self.history,
            "proposals": self.proposals,
            "evidence": self.evidence,
            "test_report": self.test_report,
            "stop_reason": self.stop_reason,
            "error": self.error,
            "updated_at": datetime.now(UTC).isoformat(),
        }
        _atomic_write(self.state_path, json.dumps(state, indent=2, sort_keys=True) + "\n")

    # --------------------------------------------------------------- execution

    def _workspace(self, task: HarnessTask, variant_id: str, trial: int) -> Path:
        name = f"{task.task_id}-t{trial}" if task.task_id else f"task-t{trial}"
        root = self.out_dir / "runs" / variant_id / name
        if root.exists():
            shutil.rmtree(root)
        root.parent.mkdir(parents=True, exist_ok=True)
        if task.workspace:
            base = Path(task.workspace).expanduser()
            if not base.is_absolute() and self.suite_path is not None:
                base = self.suite_path.parent / base
            base = base.resolve()
            if not base.is_dir():
                raise HarnessLoopError(f"task workspace does not exist: {base}")
            shutil.copytree(base, root)
        else:
            root.mkdir(parents=True)
        return root

    def _record_trial(
        self,
        task: HarnessTask,
        variant: HarnessVariant,
        trial: int,
        result: TrialResult,
    ) -> None:
        row = {
            "variant_id": variant.variant_id,
            "task_id": task.task_id,
            "split": task.split,
            "trial": trial,
            "score": result.score,
            "passed": result.passed,
            "tokens": result.tokens,
            "duration_s": round(result.duration_s, 3),
            "failure_class": result.failure_class,
            "detail": result.detail,
        }
        _atomic_append(self.out_dir / "trials.jsonl", json.dumps(row, sort_keys=True) + "\n")
        self._trial_rows_written += 1
        if task.split != "dev":
            # Held-out evidence must never reach the proposer.
            return
        detail = result.detail or {}
        verifiers = detail.get("verifiers") or []
        evidence = {
            "task_id": task.task_id,
            "trial": trial,
            "score": result.score,
            "passed": result.passed,
            "failure_class": result.failure_class,
            "stderr": _tail(str(detail.get("stderr") or ""), 600),
            "failed_verifiers": [
                str(item.get("command") or "")
                for item in verifiers
                if isinstance(item, dict) and not item.get("passed")
            ],
        }
        bucket = self.evidence.setdefault(variant.variant_id, [])
        bucket.append(evidence)
        del bucket[:-20]

    def _execute(self, task: HarnessTask, variant: HarnessVariant, trial: int) -> TrialResult:
        workspace = self._workspace(task, variant.variant_id, trial)
        try:
            result = self.runner.run(task, variant, trial, workspace)
        finally:
            if not self.config.keep_workspaces:
                shutil.rmtree(workspace, ignore_errors=True)
        self._record_trial(task, variant, trial, result)
        return result

    def _run_trials(
        self,
        variant: HarnessVariant,
        tasks: tuple[HarnessTask, ...],
        *,
        trials_count: int | None = None,
        used_held_out: bool = False,
    ) -> tuple[TrialMetrics, ...]:
        trials: list[TrialMetrics] = []
        for trial in range(1, (trials_count or self.config.trials) + 1):
            scores: list[float] = []
            all_passed = True
            tokens = 0
            for task in tasks:
                result = self._execute(task, variant, trial)
                attempts = 0
                while result.failure_class in INFRA_FAILURES and attempts < self.config.retries:
                    attempts += 1
                    result = self._execute(task, variant, trial)
                scores.append(result.score)
                all_passed = all_passed and result.passed
                tokens += result.tokens
            trials.append(
                TrialMetrics(
                    score=round(sum(scores) / len(scores), 6) if scores else 0.0,
                    passed=all_passed,
                    tokens=tokens,
                    used_held_out=used_held_out,
                )
            )
        return tuple(trials)

    # --------------------------------------------------------------- proposals

    def _observation(self) -> dict[str, Any]:
        champion = self.ledger.champion
        if champion is None:
            raise HarnessLoopError("cannot observe before the baseline is seeded")
        variant = self.variants[champion.candidate_id]
        values = variant.resolved()
        catalog = mechanism_catalog()
        for entry in catalog:
            entry["current"] = values[entry["name"]]
        summary = aggregate(champion.trials, self.config.promotion)
        tried = {str(item.get("mechanism")) for item in self.history}
        return {
            "objective": (
                "Improve end-to-end task success on the dev split by changing one "
                "bounded harness mechanism. Do not change the model or permissions."
            ),
            "suite": {
                "name": self.suite.name,
                "dev_tasks": len(self.suite.dev_tasks),
                "test_tasks": len(self.suite.test_tasks),
                "model": self.suite.model,
                "dev_task_ids": [task.task_id for task in self.suite.dev_tasks],
                "dev_verifiers": [list(task.verify) for task in self.suite.dev_tasks],
            },
            "champion": {
                "candidate_id": champion.candidate_id,
                "variant": variant.to_dict(),
                "pooled_score": summary.pooled_score,
                "mean_score": summary.mean_score,
                "all_pass": summary.all_pass,
                "mean_tokens": summary.mean_tokens,
            },
            "mechanisms": catalog,
            "untried_mechanisms": [name for name in MECHANISMS if name not in tried],
            "evidence": self.evidence.get(champion.candidate_id, [])[-9:],
            "tried": [
                {"mechanism": item.get("mechanism"), "value": item.get("value")}
                for item in self.history
            ],
            "history": self.history[-12:],
            "rules": {
                "one_mechanism": True,
                "test_split_visible": False,
                "min_delta": self.config.promotion.min_delta,
                "all_pass_bonus": self.config.promotion.all_pass_bonus,
                "token_cost_per_1k": self.config.promotion.token_cost_per_1k,
            },
        }

    def _proposal_variant(self, proposal: MechanismProposal) -> HarnessVariant:
        mechanism = str(proposal.mechanism or "").strip()
        try:
            validate_mechanism(mechanism, proposal.value)
        except ValueError as error:
            raise ProposerError(str(error)) from None
        champion = self.ledger.champion
        if champion is None:
            raise HarnessLoopError("cannot propose before the baseline is seeded")
        current = self.variants[champion.candidate_id]
        if proposal.value == current.value(mechanism):
            raise ProposerError(f"proposal did not change {mechanism} from {proposal.value!r}")
        digest = hashlib.sha256(
            f"{current.variant_id}|{mechanism}|{json.dumps(proposal.value, sort_keys=True)}".encode()
        ).hexdigest()[:10]
        variant_id = f"v-{digest}"
        if variant_id in self.variants:
            raise ProposerError(f"proposal repeats variant {variant_id}")
        return current.child(mechanism, proposal.value, variant_id)

    def _next_candidate(self) -> tuple[HarnessVariant, MechanismProposal] | None:
        if self.proposer is None:
            return None
        observation = self._observation()
        last_error = ""
        for _ in range(3):
            proposal = self.proposer.propose(observation)
            if proposal is None:
                if last_error:
                    raise ProposerError(last_error)
                return None
            try:
                child = self._proposal_variant(proposal)
            except ProposerError as error:
                last_error = str(error)
                observation = dict(observation)
                observation["rejected_proposal"] = {
                    "proposal": proposal.to_dict(),
                    "error": last_error,
                }
                continue
            return child, proposal
        raise ProposerError(last_error or "proposer did not produce a new candidate")

    # ------------------------------------------------------------------- loop

    def _seed_baseline(self) -> None:
        if BASELINE_ID in self.candidates:
            return
        variant = self.baseline
        self.log(
            f"baseline: running {self.config.trials} trials on {len(self.suite.dev_tasks)} dev tasks"
        )
        trials = self._run_trials(variant, self.suite.dev_tasks)
        candidate = Candidate(BASELINE_ID, None, trials)
        self.ledger.seed(candidate)
        self.variants[BASELINE_ID] = variant
        self.candidates[BASELINE_ID] = candidate
        self.order.append(BASELINE_ID)
        self._persist()

    def run(self) -> dict[str, Any]:
        self.out_dir.mkdir(parents=True, exist_ok=True)
        self._seed_baseline()
        champion = self.ledger.champion
        if champion is None:
            raise HarnessLoopError("baseline was not seeded")
        self.log(
            f"baseline pooled={aggregate(champion.trials, self.config.promotion).pooled_score:.4f}"
        )
        consecutive_rejections = 0
        attempted = len(self.history)
        while attempted < self.config.max_candidates:
            if self.proposer is None:
                self.stop_reason = "no_proposer"
                break
            try:
                next_candidate = self._next_candidate()
            except ProposerError as error:
                self.error = str(error)
                self.stop_reason = "proposer_error"
                self.log(f"proposer error: {error}")
                break
            if next_candidate is None:
                self.stop_reason = "proposer_exhausted"
                break
            child, proposal = next_candidate
            attempted += 1
            self.variants[child.variant_id] = child
            self.proposals[child.variant_id] = {
                "proposal": proposal.to_dict(),
                "parent_id": child.parent_id,
                "at": datetime.now(UTC).isoformat(),
            }
            self.log(
                f"candidate {child.variant_id}: {proposal.mechanism}="
                f"{proposal.value!r} ({proposal.rationale or 'no rationale'})"
            )
            trials = self._run_trials(child, self.suite.dev_tasks)
            candidate = Candidate(child.variant_id, child.parent_id, trials)
            self.ledger.submit(candidate)
            decision = self.ledger.decide(child.variant_id)
            self.candidates[child.variant_id] = candidate
            self.order.append(child.variant_id)
            child_agg = aggregate(candidate.trials, self.config.promotion)
            parent_agg = aggregate(champion.trials, self.config.promotion)
            self.history.append(
                {
                    "candidate_id": child.variant_id,
                    "parent_id": child.parent_id,
                    "mechanism": proposal.mechanism,
                    "value": proposal.value,
                    "rationale": proposal.rationale,
                    "pooled_score": child_agg.pooled_score,
                    "delta": child_agg.pooled_score - parent_agg.pooled_score,
                    "decision": "promoted" if decision.promoted else "rejected",
                    "reason": decision.reason,
                }
            )
            self.log(
                f"candidate {child.variant_id}: pooled={child_agg.pooled_score:.4f} "
                f"delta={child_agg.pooled_score - parent_agg.pooled_score:+.4f} "
                f"-> {decision.reason}"
            )
            if decision.promoted:
                champion = self.ledger.champion
                consecutive_rejections = 0
            else:
                consecutive_rejections += 1
            self._persist()
            if consecutive_rejections >= self.config.max_consecutive_rejections:
                self.stop_reason = "max_consecutive_rejections"
                break
        if not self.stop_reason:
            self.stop_reason = "max_candidates"
        self._persist()
        self.report()
        return self.summary()

    def evaluate_test(self, *, force: bool = False) -> dict[str, Any] | None:
        if not self.suite.test_tasks:
            return None
        if self.test_report is not None and not force:
            return self.test_report
        champion_id = self.ledger.champion.candidate_id if self.ledger.champion else ""
        targets = [BASELINE_ID]
        if champion_id and champion_id != BASELINE_ID:
            targets.append(champion_id)
        report: dict[str, Any] = {
            "suite": self.suite.name,
            "suite_hash": self.suite_hash,
            "evaluated_at": datetime.now(UTC).isoformat(),
            "trials": self.config.evaluation_trials,
            "variants": {},
        }
        for variant_id in targets:
            variant = self.variants[variant_id]
            self.log(f"test: {variant_id} on {len(self.suite.test_tasks)} held-out tasks")
            # These trials never enter the promotion ledger or the proposer
            # observation; used_held_out makes that explicit in the report.
            metrics = self._run_trials(
                variant,
                self.suite.test_tasks,
                trials_count=self.config.evaluation_trials,
                used_held_out=True,
            )
            summary = aggregate(metrics, self.config.promotion)
            report["variants"][variant_id] = {
                "variant": variant.to_dict(),
                "trials": [asdict(item) for item in metrics],
                "pooled_score": summary.pooled_score,
                "mean_score": summary.mean_score,
                "all_pass": summary.all_pass,
                "mean_tokens": summary.mean_tokens,
            }
        report["champion_id"] = champion_id
        self.test_report = report
        _atomic_write(
            self.out_dir / "test_report.json",
            json.dumps(report, indent=2, sort_keys=True) + "\n",
        )
        self._persist()
        return report

    # ----------------------------------------------------------------- output

    def summary(self) -> dict[str, Any]:
        champion = self.ledger.champion
        champion_id = champion.candidate_id if champion else ""
        champion_agg = aggregate(champion.trials, self.config.promotion) if champion else None
        baseline = self.candidates.get(BASELINE_ID)
        baseline_agg = aggregate(baseline.trials, self.config.promotion) if baseline else None
        return {
            "suite": self.suite.name,
            "suite_hash": self.suite_hash,
            "out_dir": str(self.out_dir),
            "champion_id": champion_id,
            "frontier": list(self.ledger.frontier_chain()),
            "stop_reason": self.stop_reason,
            "error": self.error,
            "baseline": asdict(baseline_agg) if baseline_agg else None,
            "champion": asdict(champion_agg) if champion_agg else None,
            "candidates": list(self.history),
            "test": self.test_report,
            "state_path": str(self.state_path),
        }

    def report(self) -> str:
        champion = self.ledger.champion
        champion_id = champion.candidate_id if champion else ""
        champion_variant = self.variants.get(champion_id)
        baseline = self.candidates.get(BASELINE_ID)
        baseline_agg = aggregate(baseline.trials, self.config.promotion) if baseline else None
        champion_agg = aggregate(champion.trials, self.config.promotion) if champion else None
        lines = [
            "# Harness optimization report",
            "",
            f"- Suite: **{self.suite.name}**",
            f"- Suite hash: `{self.suite_hash}`",
            f"- Model: `{self.suite.model or 'unspecified'}`",
            f"- State: `{self.state_path}`",
            f"- Champion: `{champion_id or 'none'}`",
            f"- Stop reason: `{self.stop_reason or 'incomplete'}`",
        ]
        if self.error:
            lines.append(f"- Error: `{self.error}`")
        lines += ["", "## Baseline vs champion", ""]
        if baseline_agg and champion_agg:
            lines += [
                "| Variant | Mean score | All-pass | Mean tokens | Pooled |",
                "| --- | ---: | :---: | ---: | ---: |",
                f"| baseline | {baseline_agg.mean_score:.4f} | {baseline_agg.all_pass} | "
                f"{baseline_agg.mean_tokens:.0f} | {baseline_agg.pooled_score:.4f} |",
                f"| {champion_id} | {champion_agg.mean_score:.4f} | {champion_agg.all_pass} | "
                f"{champion_agg.mean_tokens:.0f} | {champion_agg.pooled_score:.4f} |",
            ]
        else:
            lines.append("No completed trials.")
        if champion_variant is not None:
            lines += ["", "Champion mechanisms:", "", "```json"]
            lines.append(json.dumps(champion_variant.to_dict(), indent=2, sort_keys=True))
            lines += ["```"]
        if self.history:
            lines += [
                "",
                "## Candidates",
                "",
                "| Candidate | Mechanism | Value | Pooled | Delta | Decision |",
                "| --- | --- | --- | ---: | ---: | --- |",
            ]
            for item in self.history:
                value = json.dumps(item.get("value"))
                lines.append(
                    f"| `{item.get('candidate_id')}` | `{item.get('mechanism')}` | "
                    f"`{value}` | {float(item.get('pooled_score') or 0):.4f} | "
                    f"{float(item.get('delta') or 0):+.4f} | {item.get('reason')} |"
                )
        if self.test_report:
            lines += ["", "## Held-out test", ""]
            lines += [
                "| Variant | Mean score | All-pass | Mean tokens |",
                "| --- | ---: | :---: | ---: |",
            ]
            for variant_id, item in self.test_report.get("variants", {}).items():
                lines.append(
                    f"| `{variant_id}` | {item['mean_score']:.4f} | {item['all_pass']} | "
                    f"{item['mean_tokens']:.0f} |"
                )
            lines += [
                "",
                "Held-out trials are reported after the search and never entered "
                "the proposer observation or the promotion ledger.",
            ]
        lines += [
            "",
            "## Limits",
            "",
            "- A candidate changes one bounded mechanism; prompt text and model "
            "weights are outside the search space.",
            "- Promotion is only as good as the task verifiers. A passing verifier "
            "that does not capture the deliverable will promote a hollow variant.",
            "- Test results are descriptive: the loop does not iterate on them.",
            "",
        ]
        text = "\n".join(lines)
        _atomic_write(self.out_dir / "report.md", text)
        return text


def _atomic_write(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(
        "w", encoding="utf-8", newline="\n", dir=path.parent, delete=False
    ) as handle:
        handle.write(text)
        temporary = Path(handle.name)
    os.replace(temporary, path)


def _atomic_append(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a", encoding="utf-8", newline="\n") as handle:
        handle.write(text)


def command_from_text(command: str) -> tuple[str, ...]:
    """Parse a shell-like proposer command without executing a shell."""
    return tuple(shlex.split(command))


__all__ = [
    "CommandProposer",
    "CommandRunner",
    "DEFAULT_PROPOSER_COMMAND",
    "GridProposer",
    "HarnessLoopError",
    "HarnessOptimizer",
    "HarnessSuite",
    "HarnessTask",
    "MechanismProposal",
    "OptimizationConfig",
    "ProposerError",
    "TrialResult",
    "TrialRunner",
    "command_from_text",
    "load_suite",
    "proposer_prompt",
    "save_suite",
]
