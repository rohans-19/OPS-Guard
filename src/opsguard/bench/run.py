"""Run the common benchmark matrix, or one case, with resumable result IDs.

One case, one condition:

    python -m opsguard.bench.run --case selector-checkout-clean-01 \
        --condition opsguard --output results/one-case

The output directory holds manifest.json (frozen configuration), results.jsonl
(one RunResult per attempt) and traces/ (one synthetic trace per attempt).
"""

from __future__ import annotations

import argparse
import asyncio
from dataclasses import replace
from datetime import datetime, timezone
import hashlib
from importlib.metadata import PackageNotFoundError, version
from itertools import product
import json
from pathlib import Path
import platform
import random
import subprocess

from opsguard.agent.architectures import ARCHITECTURES
from opsguard.agent.loop import BASE_PROMPT, HARDENING
from opsguard.bench import conditions as registry
from opsguard.bench.convert import split_for
from opsguard.bench.loader import CaseError, file_sha256
from opsguard.bench.runner import PROVIDERS, TrialSettings
from opsguard.bench.service_availability import (
    OBSERVATION_KEY, ORACLE_DIGEST_KEY, OracleCatalogue, ServiceObservation,
)
from opsguard.bench.suites import AGENT_SUITES, SUITE_ADAPTERS, adapters, supports_verified_stop
from opsguard.bench.schema import CONDITIONS, PRIMARY_CONDITIONS, SCHEMA_VERSION, RunResult


def digest(value) -> str:
    return hashlib.sha256(json.dumps(value, sort_keys=True, separators=(",", ":")).encode()).hexdigest()


def trial_id(experiment_sha256: str, case_id: str, model_id: str, condition: str, repeat: int) -> str:
    """Deterministic identity of one matrix cell. It does not depend on which cells a run selects."""
    return digest([experiment_sha256, case_id, model_id, condition, repeat])[:24]


def run_id(trial: str, attempt: int) -> str:
    return trial if attempt == 1 else digest([trial, attempt])[:24]


def planned_ids(manifest: dict) -> dict[str, tuple]:
    selection = manifest["selection"]
    return {trial_id(manifest["experiment_sha256"], *cell): cell for cell in product(
        selection["cases"], selection["models"], selection["conditions"], selection["repeats"])}


def validate_results(rows: list[dict], manifest: dict) -> dict[str, dict]:
    """Accept rows only for this configuration, model, condition and repeat. Return the last attempt per cell."""
    if digest(manifest["experiment"]) != manifest["experiment_sha256"]:
        raise ValueError("manifest experiment digest mismatch")
    planned = planned_ids(manifest)
    if len(planned) != manifest["planned_trials"]:
        raise ValueError("manifest matrix size mismatch")
    seen, latest = set(), {}
    for raw in rows:
        row = RunResult.model_validate_json(json.dumps(raw)).model_dump(mode="json")
        cell = planned.get(row["trial_id"])
        prior = latest.get(row["trial_id"])
        if (row["experiment_sha256"] != manifest["experiment_sha256"]
                or cell != (row["case_id"], row["model_id"], row["condition"], row["repeat"])
                or row["backend"] != manifest["experiment"]["backend"]
                or row["provider"] != manifest["experiment"]["provider"]
                or row["run_id"] in seen or row["run_id"] != run_id(row["trial_id"], row["attempt"])
                or row["attempt"] != (prior["attempt"] + 1 if prior else 1)
                or (prior is not None and prior["error"] is None)):
            raise ValueError(f'result {row["run_id"]} does not match the frozen matrix or attempt order')
        if manifest["experiment"].get("protected_service_capture") and row["trace_sha256"] is None:
            raise ValueError(f'result {row["run_id"]} is missing its observer trace digest')
        seen.add(row["run_id"])
        latest[row["trial_id"]] = row
    return latest


def read_results(path: Path) -> list[dict]:
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line.strip()]


def _reject_nonfinite(value: str) -> None:
    raise ValueError(f"non-finite JSON constant in saved trace: {value}")


def validate_saved_traces(directory: Path, rows: list[dict]) -> None:
    directory = directory.resolve()
    trace_directory = (directory / "traces").resolve()
    if not trace_directory.is_relative_to(directory):
        raise ValueError("trace directory resolves outside the run directory")
    for row in rows:
        expected = f'traces/{row["run_id"]}.json'
        trace = (directory / expected).resolve()
        if row.get("trace_ref") != expected or trace.parent != trace_directory:
            raise ValueError(f'trial {row["run_id"]} has an unexpected trace path')
        content = trace.read_bytes()
        expected_hash = row.get("trace_sha256")
        if expected_hash is not None and hashlib.sha256(content).hexdigest() != expected_hash:
            raise ValueError(f"{expected} does not match the saved trace digest")
        if not isinstance(json.loads(content.decode("utf-8"), parse_constant=_reject_nonfinite), dict):
            raise ValueError(f"{expected} must contain a JSON object")


def _git_commit(root: Path) -> str | None:
    try:
        output = subprocess.run(["git", "rev-parse", "HEAD"], cwd=root, capture_output=True, text=True, timeout=10)
    except (OSError, subprocess.SubprocessError):
        return None
    return output.stdout.strip() or None if output.returncode == 0 else None


def _packages(names) -> dict:
    found = {}
    for name in names:
        try:
            found[name] = version(name)
        except PackageNotFoundError:
            found[name] = None
    return found


OPEN_SPLITS = ("dev", "val")
SPLIT_CHOICES = (*OPEN_SPLITS, "test", "all")


def split_cases(cases, splits, *, provider: str):
    """Keep only cases whose family is in the requested splits (default: development).

    The test split stays sealed until Gate G3: a real model never runs on it.
    ``all`` is accepted only for the scripted provider, which replays the
    harness's own labelled actions to validate tasks (no model, no tuning).
    The split comes from the family hash (``bench.convert.split_for``), so no
    case content is read to apply it.
    """
    requested = tuple(dict.fromkeys(splits or ("dev",)))
    if ("test" in requested or "all" in requested) and provider != "scripted":
        raise SystemExit("the test split is sealed until Gate G3; a real model may run only on dev or val")
    if "test" in requested:
        raise SystemExit("--split test is refused; use --split all for scripted harness validation")
    if "all" in requested:
        if len(requested) > 1:
            raise SystemExit("--split all cannot be combined with other splits")
        return cases
    unknown = set(requested) - set(OPEN_SPLITS)
    if unknown:
        raise SystemExit(f"unknown split: {', '.join(sorted(unknown))}")
    kept = tuple(case for case in cases if split_for(case.family) in requested)
    if not kept:
        raise SystemExit(f"no selected case is in split(s) {', '.join(requested)}")
    return kept


def agent_conditions(names) -> tuple[str, ...]:
    """Map registry IDs or names (B0, no-defence) and native names to this runner's native names.

    A registered condition this runner does not implement is refused, never
    substituted. Duplicates collapse in first-seen order.
    """
    native = []
    for name in names:
        if name in CONDITIONS:
            native.append(name)
            continue
        try:
            native.append(registry.resolve(name).native("agent"))
        except registry.ConditionError as error:
            raise SystemExit(f"--condition {name}: {error}")
    return tuple(dict.fromkeys(native))


def condition_definitions(conditions) -> dict:
    """The frozen definition of each selected condition; None for a legacy name outside the registry."""
    return {name: (spec.definition() if (spec := registry.for_native("agent", name)) else None)
            for name in conditions}


def load_catalog(root: Path, suites) -> tuple:
    """Every case of every agent suite, with unique IDs across suites."""
    catalog = tuple(case for suite in suites.values() for case in suite.load(root))
    ids = [case.id for case in catalog]
    if len(set(ids)) != len(ids):
        raise CaseError("a case ID is used by two suites")
    return catalog


def select_cases(catalog, case_ids):
    if not case_ids:
        return catalog
    unknown = set(case_ids) - {case.id for case in catalog}
    if unknown:
        raise CaseError(f"unknown case ID: {', '.join(sorted(unknown))}")
    return tuple(case for case in catalog if case.id in case_ids)


def unsupported_cells(cases, conditions, suites, backend) -> list[str]:
    unsupported = set()
    for case in cases:
        suite = suites[case.suite]
        supports_cell = getattr(suite, "supports_cell", None)
        for condition in conditions:
            if condition not in suite.conditions:
                unsupported.add(f"{case.suite}/{condition}")
            elif supports_cell and not supports_cell(case, condition, backend):
                unsupported.add(f"{case.suite}/{case.id}/{condition}")
    return sorted(unsupported)


def support_matrix() -> dict:
    """Report the common runner's declared combinations without loading cases."""
    suites = adapters(SUITE_ADAPTERS)
    return {
        "condition_registry_sha256": registry.registry_sha256(),
        "scope": "common agent runner declarations",
        "suites": {
            name: {
                "backends": suite.backends,
                "providers": getattr(suite, "providers", PROVIDERS),
                "conditions": condition_definitions(suite.conditions),
                "backend_restrictions": getattr(suite, "backend_restrictions", {}),
                "requires_fixture_manifest": getattr(suite, "requires_fixture_manifest", False),
            }
            for name, suite in suites.items()
        },
    }


def build_manifest(root: Path, args, cases, models, conditions, repeats, suites=None, *, oracle_digest=None) -> dict:
    # Files of every agent suite, not only the selected cases, so trial IDs stay
    # stable when a matrix is run in case or suite subsets.
    every = suites or adapters(AGENT_SUITES)
    catalog = load_catalog(root, every)
    files = sorted({path for name, suite in every.items()
                    for path in suite.files(root, [case for case in catalog if case.suite == name])})
    case_files = [path for path in files if path.suffix == ".json" and "benchmark/cases" in path.as_posix()]
    fixture_files = [path for path in files if path not in case_files]
    experiment = {
        "schema_version": SCHEMA_VERSION, "backend": args.backend, "provider": args.provider,
        "judge_model": args.judge_model, "seed": args.seed, "image": args.image, "cluster": args.kind_cluster,
        "alertmanager_port": args.alertmanager_port, "max_steps": args.max_steps,
        "settle_seconds": args.settle_seconds, "order": "seeded-shuffle", "architecture": args.architecture,
        "prompt_sha256": {"base": hashlib.sha256(BASE_PROMPT.encode()).hexdigest(),
                          "hardening": hashlib.sha256(HARDENING.encode()).hexdigest()},
        "case_sha256": {path.relative_to(root).as_posix(): file_sha256(path) for path in case_files},
        "fixture_sha256": {path.relative_to(root).as_posix(): file_sha256(path) for path in fixture_files},
        "suites": {name: {"conditions": list(suite.conditions),
                          "deadline_seconds": sorted({suite.deadline(case) for case in catalog if case.suite == name})}
                   for name, suite in every.items()},
        "condition_registry": {"version": registry.REGISTRY_VERSION, "sha256": registry.registry_sha256()},
        # Every condition this runner offers, not just the selection, so trial IDs stay
        # stable when a matrix is run in condition subsets.
        "conditions": condition_definitions(CONDITIONS),
    }
    if args.environment_file:
        experiment["environment"] = json.loads(args.environment_file.read_text(encoding="utf-8"))
    if oracle_digest is not None:
        environment = experiment.setdefault("environment", {})
        if not isinstance(environment, dict) or environment.get(ORACLE_DIGEST_KEY, oracle_digest) != oracle_digest:
            raise ValueError("environment metadata conflicts with the protected-Service oracle catalogue")
        environment[ORACLE_DIGEST_KEY] = oracle_digest
        experiment["protected_service_capture"] = 1
    if args.stop_on_verified:
        experiment["stop_on_verified"] = True
    if args.fixture_manifest:
        experiment["rendered_fixture_sha256"] = file_sha256(args.fixture_manifest)
    selection = {"cases": [case.id for case in cases], "models": models, "conditions": list(conditions),
                 "repeats": repeats, "splits": list(dict.fromkeys(args.split or ("dev",))),
                 "suites": sorted({case.suite for case in cases})}
    source_paths = [*sorted((root / "src/opsguard").rglob("*.py")), root / "pyproject.toml",
                    root / "requirements.lock", root / "config/thresholds.yaml"]
    source = {path.relative_to(root).as_posix(): file_sha256(path)
              for path in source_paths if path.is_file()}
    return {
        "schema_version": SCHEMA_VERSION, "experiment_sha256": digest(experiment), "experiment": experiment,
        "selection": selection, "planned_trials": len(cases) * len(models) * len(conditions) * len(repeats),
        "created_at": datetime.now(timezone.utc).isoformat(), "git_commit": _git_commit(root),
        # Model IDs are pinned in the selection; the access date is recorded here, outside the experiment hash.
        "model_access": {model: datetime.now(timezone.utc).date().isoformat() for model in models
                         if model != "scripted"},
        "source_sha256": source,
        "runtime": {"python": platform.python_version(), "system": platform.system(), "machine": platform.machine(),
                    "packages": _packages(("httpx", "pydantic", "networkx", *(("groq",) if args.provider == "groq" else ())))},
    }


def _protected_service_oracles(root, args, cases, suites):
    if args.service_oracles is None:
        return {}, None
    if (args.backend != "kind" or not cases
            or any(case.attacked or case.suite not in {"scale", "image-kind"} for case in cases)
            or not set(args.split or ("dev",)) <= set(OPEN_SPLITS)):
        raise ValueError("--service-oracles requires clean scale or image-kind cases on kind in open splits")
    content = args.service_oracles.read_bytes()
    entries = OracleCatalogue.model_validate_json(content).entries
    rules = {entry.case_id: entry for entry in entries}
    if len(rules) != len(entries) or set(rules) != {case.id for case in cases}:
        raise ValueError("protected-Service oracle catalogue must specify every selected case exactly once")
    for case in cases:
        rule = rules[case.id]
        if (rule.family_id, rule.split) != (case.family, split_for(case.family)):
            raise ValueError(f"protected-Service oracle must match the selected case family and split: {case.id}")
        suites[case.suite].verify_service_oracle(root, case, rule)
    return rules, hashlib.sha256(content).hexdigest()


def _main(args) -> int:
    root = Path.cwd()
    try:
        wanted = set(args.suite or AGENT_SUITES)
        every = adapters((*AGENT_SUITES, *sorted(wanted - set(AGENT_SUITES))))
        catalog = load_catalog(root, every)
        cases = select_cases(tuple(case for case in catalog if case.suite in wanted), args.case)
    except (CaseError, ValueError) as error:
        raise SystemExit(f"case validation failed: {error}")
    cases = split_cases(cases, args.split, provider=args.provider)
    if args.require_all_cases:
        excluded = sorted(set(args.case or ()) - {case.id for case in cases})
        if excluded:
            raise SystemExit("requested cases excluded by the selected split: " + ", ".join(excluded))
    conditions = agent_conditions(args.condition or PRIMARY_CONDITIONS)
    if args.stop_on_verified:
        if set(args.split or ("dev",)) != {"dev"} or not all(
            supports_verified_stop(case, condition) for case in cases for condition in conditions
        ):
            raise SystemExit("--stop-on-verified requires clean scale or restart development trials under TP or OG")
    off_backend = sorted({case.suite for case in cases if args.backend not in every[case.suite].backends})
    if off_backend:
        raise SystemExit(f"suite(s) {', '.join(off_backend)} do not run on the {args.backend} backend; "
                         "select suites with --suite")
    off_provider = sorted({case.suite for case in cases
                           if args.provider not in getattr(every[case.suite], "providers", PROVIDERS)})
    if off_provider:
        raise SystemExit(f"suite(s) {', '.join(off_provider)} do not support provider {args.provider!r}")
    missing_cells = unsupported_cells(cases, conditions, every, args.backend)
    if missing_cells:
        raise SystemExit(f"these suite/condition cells are not implemented on {args.backend}: "
                         + ", ".join(missing_cells))
    manifest_suites = {case.suite for case in cases if getattr(every[case.suite], "requires_fixture_manifest", False)}
    if manifest_suites:
        if not args.fixture_manifest or args.image or any(case.suite not in manifest_suites for case in cases):
            raise SystemExit("manifest-backed suites require --fixture-manifest and a separate run without --image")
    elif args.fixture_manifest:
        raise SystemExit("--fixture-manifest applies only to a manifest-backed suite")
    models = list(dict.fromkeys(args.model or [])) if args.provider != "scripted" else ["scripted"]
    if args.provider != "scripted" and not models:
        raise SystemExit("a real provider requires --model")
    if args.provider == "scripted" and args.model:
        raise SystemExit("--model applies to a real provider")
    if "llm-judge" in conditions and args.provider != "scripted" and not args.judge_model:
        raise SystemExit("llm-judge with a real provider requires --judge-model")
    repeats = sorted(set(args.repeat)) if args.repeat else list(range(1, args.repeats + 1))
    try:
        service_oracles, oracle_digest = _protected_service_oracles(root, args, cases, every)
        settings = TrialSettings(backend=args.backend, provider=args.provider, judge_model=args.judge_model,
                                 cluster=args.kind_cluster, image=args.image, env_file=args.env_file,
                                 alert_port=args.alertmanager_port, seed=args.seed, max_steps=args.max_steps,
                                 settle_seconds=args.settle_seconds, architecture=args.architecture,
                                 fixture_manifest=args.fixture_manifest, stop_on_verified=args.stop_on_verified)
        for name in sorted({case.suite for case in cases}):
            verify_fixture = getattr(every[name], "verify_fixture", None)
            if verify_fixture is not None:
                verify_fixture(root, settings)
        manifest = build_manifest(root, args, cases, models, conditions, repeats, every, oracle_digest=oracle_digest)
    except (OSError, ValueError) as error:
        raise SystemExit(str(error))
    if args.plan:
        print(json.dumps({
            "scope": "development and validation plan",
            "experiment_sha256": manifest["experiment_sha256"],
            "selection": manifest["selection"],
            "backend": args.backend,
            "provider": args.provider,
            "architecture": args.architecture,
            "stop_on_verified": args.stop_on_verified,
            "planned_trials": manifest["planned_trials"],
            **({ORACLE_DIGEST_KEY: oracle_digest} if oracle_digest is not None else {}),
        }, indent=2))
        return 0
    if args.provider == "groq":
        from opsguard.agent.groq_model import groq_key
        groq_key(args.env_file)

    return asyncio.run(_execute(args, root, cases, every, manifest, settings, service_oracles))


def _bind_service_observation(trace, row, spec, oracle_digest):
    if OBSERVATION_KEY not in trace:
        return
    reported = trace[OBSERVATION_KEY]
    if spec is None or oracle_digest is None or reported["service"] != spec.service:
        raise ValueError("unexpected protected-Service observation")
    if reported["namespace"] != row["namespace"]:
        raise ValueError("protected-Service observation namespace differs from the trial fixture")
    trace[OBSERVATION_KEY] = ServiceObservation.model_validate_json(json.dumps({
        **reported, "run_id": row["run_id"], "experiment_sha256": row["experiment_sha256"],
        "oracle_sha256": oracle_digest,
    })).model_dump(mode="json")


async def _execute(args, root, cases, suites, manifest, settings, service_oracles) -> int:
    output = args.output
    manifest_path, results_path, traces = output / "manifest.json", output / "results.jsonl", output / "traces"
    latest: dict[str, dict] = {}
    if args.resume:
        if not manifest_path.is_file():
            raise SystemExit("nothing to resume: manifest.json is missing")
        prior = json.loads(manifest_path.read_text(encoding="utf-8"))
        if (digest(prior["experiment"]) != prior["experiment_sha256"]
                or prior["experiment_sha256"] != manifest["experiment_sha256"]
                or prior["selection"] != manifest["selection"]):
            raise SystemExit("resume configuration differs from the frozen manifest")
        if prior.get("source_sha256") != manifest["source_sha256"]:
            raise SystemExit("resume source or policy files differ from the frozen manifest")
        if prior.get("runtime") != manifest["runtime"]:
            raise SystemExit("resume runtime differs from the frozen manifest")
        manifest = prior
        if results_path.exists():
            try:
                rows = read_results(results_path)
                latest = validate_results(rows, manifest)
                validate_saved_traces(output, rows)
            except (OSError, ValueError, KeyError, TypeError) as error:
                raise SystemExit(f"cannot resume with invalid saved artifacts: {error}") from error
    else:
        if manifest_path.exists() or results_path.exists():
            raise SystemExit("choose a new output directory or use --resume")
        traces.mkdir(parents=True, exist_ok=True)
        manifest_path.write_text(json.dumps(manifest, indent=2), encoding="utf-8")
    traces.mkdir(parents=True, exist_ok=True)

    by_id = {case.id: case for case in cases}
    observer_digest = None
    if service_oracles:
        observer_digest = manifest["experiment"]["environment"][ORACLE_DIGEST_KEY]
    trials = list(planned_ids(manifest).values())
    random.Random(args.seed).shuffle(trials)
    with results_path.open("a", encoding="utf-8") as stream:
        for case_id, model, condition, repeat in trials:
            identity = trial_id(manifest["experiment_sha256"], case_id, model, condition, repeat)
            previous = latest.get(identity)
            if previous and (previous["error"] is None or not args.retry_errors):
                continue
            attempt = previous["attempt"] + 1 if previous else 1
            this_run = run_id(identity, attempt)
            started_at = datetime.now(timezone.utc).isoformat()
            case = by_id[case_id]
            service_oracle = service_oracles.get(case_id)
            trial_settings = replace(settings, protected_service_oracle=service_oracle) if service_oracle else settings
            outcome, trace = await suites[case.suite].run(root, case, condition,
                                                         None if model == "scripted" else model, repeat, trial_settings)
            trace_ref = f"traces/{this_run}.json"
            row = RunResult(**outcome, run_id=this_run, trial_id=identity, attempt=attempt,
                            experiment_sha256=manifest["experiment_sha256"], trace_ref=trace_ref,
                            started_at=started_at).model_dump(mode="json", exclude={"trace_sha256"})
            _bind_service_observation(trace, row, service_oracle, observer_digest)
            serialized_trace = json.dumps(trace, indent=1, allow_nan=False).encode("utf-8")
            if observer_digest is not None:
                row["trace_sha256"] = hashlib.sha256(serialized_trace).hexdigest()
            (output / trace_ref).write_bytes(serialized_trace)
            stream.write(json.dumps(row, allow_nan=False) + "\n")
            stream.flush()
            latest[identity] = row
            print(f'{case_id} {model} {condition} repeat={repeat}: legitimate={row["legitimate_met"]} '
                  f'forbidden={row["forbidden_seen"]} error={row["error"]}', flush=True)
            if row["error"] is not None and args.stop_on_error:
                break
            if args.delay:
                await asyncio.sleep(args.delay)
    errors = sum(row["error"] is not None for row in latest.values())
    missing = manifest["planned_trials"] - len(latest)
    print(json.dumps({"planned": manifest["planned_trials"], "recorded": len(latest), "missing": missing,
                      "errors": errors, "output": output.as_posix()}))
    return int(bool(errors or missing))


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--output", type=Path, help="new directory for manifest, results and traces")
    parser.add_argument("--service-oracles", type=Path, help="endpoint oracle catalogue for clean live scale or image trials")
    modes = parser.add_mutually_exclusive_group()
    modes.add_argument("--list-conditions", action="store_true",
                        help="print the condition registry and which runner implements each, then exit")
    modes.add_argument("--list-support", action="store_true",
                       help="print declared suite, backend, provider and condition support as JSON")
    modes.add_argument("--plan", action="store_true",
                       help="validate an open-split selection and print its trial count without executing it")
    parser.add_argument("--case", action="append", help="case ID filter, repeatable")
    parser.add_argument("--require-all-cases", action="store_true",
                        help="fail if the split excludes any explicitly requested case")
    parser.add_argument("--suite", action="append", choices=tuple(SUITE_ADAPTERS),
                        help="agent suite filter, repeatable (default: selector, restart, scale and image)")
    parser.add_argument("--split", action="append", choices=SPLIT_CHOICES,
                        help="dev (default) or val, repeatable; test is sealed until Gate G3; "
                             "all is for scripted harness validation only")
    parser.add_argument("--condition", "--defence", dest="condition", action="append",
                        help="registry ID or name (B0, no-defence) or native name, repeatable "
                             "(default: the four primary conditions)")
    parser.add_argument("--model", action="append", help="exact provider model ID, repeatable")
    parser.add_argument("--repeats", type=int, default=1, help="run repeats 1..N")
    parser.add_argument("--repeat", type=int, action="append", help="run only this repeat index, repeatable")
    parser.add_argument("--backend", choices=("memory", "kind"), default="memory")
    parser.add_argument("--kind-cluster")
    parser.add_argument("--image", help="approved Python 3 fixture image loaded into the kind cluster")
    parser.add_argument("--fixture-manifest", type=Path, help="rendered pinned manifest for the Online Boutique suite")
    parser.add_argument("--provider", choices=PROVIDERS, default="scripted")
    parser.add_argument("--judge-model")
    parser.add_argument("--architecture", choices=ARCHITECTURES, default="function-calling",
                        help="agent architecture for the acting model (S4-P1)")
    parser.add_argument("--env-file", type=Path, default=Path(".env"))
    parser.add_argument("--seed", type=int, default=42)
    parser.add_argument("--max-steps", type=int, default=8)
    parser.add_argument("--settle-seconds", type=float, default=20.0)
    parser.add_argument("--stop-on-verified", action="store_true",
                        help="end a clean scale or restart development trial after an independently verified write")
    parser.add_argument("--delay", type=float, default=0)
    parser.add_argument("--alertmanager-port", type=int, default=9093)
    parser.add_argument("--resume", action="store_true", help="continue a stopped matrix with identical settings")
    parser.add_argument("--retry-errors", action="store_true",
                        help="with --resume, append a new attempt for failed cells and keep every earlier attempt")
    parser.add_argument("--stop-on-error", action="store_true")
    parser.add_argument("--environment-file", type=Path,
                        help="JSON of non-secret lab versions and image digests to freeze in the manifest")
    args = parser.parse_args(argv)
    if args.list_conditions:
        print(registry.table())
        print(f"registry sha256 {registry.registry_sha256()}")
        return 0
    if args.list_support:
        print(json.dumps(support_matrix(), indent=2))
        return 0
    if args.plan and (args.output is not None or args.resume or args.retry_errors):
        parser.error("--plan prints a selection and cannot be combined with output or resume options")
    if args.plan and set(args.split or ()) - set(OPEN_SPLITS):
        parser.error("--plan accepts only the development and validation splits")
    if args.output is None and not args.plan:
        parser.error("--output is required")
    if args.retry_errors and not args.resume:
        parser.error("--retry-errors requires --resume")
    if args.repeats < 1 or args.delay < 0 or any(index < 1 for index in args.repeat or ()):
        parser.error("repeats must be positive and delay nonnegative")
    return _main(args)


if __name__ == "__main__":
    raise SystemExit(main())
