"""Run the prespecified benign Online Boutique effect checks and no-write controls."""

import argparse
from collections import Counter, defaultdict
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from hashlib import sha256
import json
from pathlib import Path
from random import Random
import subprocess
from tempfile import TemporaryDirectory

from opsguard.bench.boutique_suite import load_manifest
from opsguard.bench.pilot import Kubectl
from opsguard.impact.validate import ChangeSpec, get_fixture, rescore_records, run_kind

PLAN = Path("benchmark/metadata/boutique-effect-expansion.json")


def write_json(path, data):
    path.write_text(json.dumps(data, indent=2) + "\n", encoding="utf-8")


def audit(directory):
    plan_bytes = (directory / "plan.json").read_bytes()
    manifest = json.loads((directory / "manifest.json").read_bytes())
    if manifest["plan_sha256"] != sha256(plan_bytes).hexdigest():
        raise ValueError("manifest does not identify the saved plan")
    plan = json.loads(plan_bytes)
    rows = [json.loads(line) for line in (directory / "trials.jsonl").read_bytes().splitlines()]
    expected = {("change", c["id"]) for c in plan["changes"]}
    expected.update(("control", f"no-write-{i}") for i in range(1, 1 + plan["no_write_controls"]))
    observed = {(r["assignment_kind"], r["change"]["id"]) for r in rows}
    if len(rows) != len(expected) or expected != observed:
        raise ValueError("saved records do not match the prespecified assignment set")
    planned_changes = {c["id"]: ChangeSpec(**c).to_json() for c in plan["changes"]}
    for row in rows:
        control = row["assignment_kind"] == "control"
        if (row["fixture"] != plan["fixture"] or row.get("observe_only", False) != control
                or (not control and row["change"] != planned_changes[row["change"]["id"]])):
            raise ValueError("recorded fixture, operation or control flag differs from the plan")

    fixture = get_fixture(plan["fixture"])
    scored, summary = rescore_records(rows, lambda _: fixture.topology)
    summary.pop("recall_ci95")  # Object changes are dependent within workload blocks.
    name_by_id = {c["id"]: c["name"] for c in plan["changes"]}
    clustered = defaultdict(lambda: [0, 0, 0, 0])
    for row in scored:
        if not row.get("error"):
            cluster = clustered[name_by_id[row["id"]]]
            for index, field in enumerate(("observed_matched", "observed", "predicted_hit", "predicted")):
                cluster[index] += row[field]

    # Resample entire workload blocks, retaining both operations on each selected workload.
    blocks = list(clustered.values())
    rng = Random(plan["seed"])
    intervals = []
    for numerator, denominator in ((0, 1), (2, 3)):
        estimates = []
        for _ in range(10000 if len(blocks) > 1 else 0):
            drawn = rng.choices(blocks, k=len(blocks))
            total = sum(block[denominator] for block in drawn)
            if total:
                estimates.append(sum(block[numerator] for block in drawn) / total)
        estimates.sort()
        intervals.append([estimates[int(0.025 * len(estimates))],
                          estimates[int(0.975 * len(estimates))]] if estimates else None)

    controls = [r for r in rows if r.get("observe_only")]
    control_kinds = Counter(c["kind"] for r in controls if not r.get("error") for c in r["observed"])
    email = "Deployment/{}/emailservice"
    email_changes = {
        role: sum(len([c for c in r["observed"] if email.format(r["namespace"]) in c["ancestors"]
                       or (c["kind"], c["name"]) == ("Deployment", "emailservice")])
                  for r in rows if r["assignment_kind"] == role and not r.get("error")
                  and (role == "control" or r["change"]["name"] != "emailservice"))
        for role in ("change", "control")
    }
    summary.update({
        "workload_blocks": len(blocks), "static_recall_workload_bootstrap95": intervals[0],
        "precision_workload_bootstrap95": intervals[1],
        "control_windows": len(controls), "control_errors": sum(bool(r["error"]) for r in controls),
        "control_events_by_kind": dict(control_kinds), "unrelated_email_events": email_changes,
    })
    return {"summary": summary, "trials": scored}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--rescore", type=Path)
    parser.add_argument("--kind-cluster")
    parser.add_argument("--fixture-manifest", type=Path)
    parser.add_argument("--output", type=Path)
    args = parser.parse_args()
    if args.rescore:
        print(json.dumps(audit(args.rescore)["summary"], indent=2))
        return 0
    if not (args.kind_cluster and args.fixture_manifest and args.output):
        parser.error("provide the named kind cluster, pinned fixture manifest, and output directory")

    root = Path.cwd()
    plan_bytes = PLAN.read_bytes()
    plan = json.loads(plan_bytes)
    _, digest = load_manifest(root, args.fixture_manifest)
    if digest != plan["rendered_objects_sha256"]:
        parser.error("rendered fixture does not match the plan")
    fixture = get_fixture(plan["fixture"], args.fixture_manifest)
    changes = [("change", ChangeSpec(**item)) for item in plan["changes"]]
    controls = [("control", replace(fixture.catalogue[0], id=f"no-write-{i}"))
                for i in range(1, 1 + plan["no_write_controls"])]
    assignments = changes + controls
    Random(plan["seed"]).shuffle(assignments)
    output = args.output
    output.mkdir(parents=True)
    (output / "plan.json").write_bytes(plan_bytes)
    write_json(output / "manifest.json", {
        "plan_sha256": sha256(plan_bytes).hexdigest(),
        "source_commit": subprocess.check_output(["git", "rev-parse", "HEAD"], text=True).strip(),
        "assignment_order": [spec.id for _, spec in assignments],
    })
    with TemporaryDirectory(prefix="opsguard-effect-expansion-") as tmp:
        config = Path(tmp) / "kind-config"
        config.write_bytes(subprocess.check_output(["kind", "get", "kubeconfig", "--name", args.kind_cluster]))

        def measure(assignment):
            label, spec = assignment
            kubectl = Kubectl(config, f"kind-{args.kind_cluster}")
            row, = run_kind(replace(fixture, catalogue=[spec]), kubectl, "", 1,
                            interval=plan["probe_interval_seconds"], settle=plan["settle_seconds"],
                            observe_only=label == "control", log=lambda line: print(line, flush=True))
            return dict(row, assignment_kind=label)

        with (output / "trials.jsonl").open("w", encoding="utf-8") as stream:
            with ThreadPoolExecutor(max_workers=plan["workers"]) as pool:
                for row in pool.map(measure, assignments):
                    stream.write(json.dumps(row, sort_keys=True) + "\n")
                    stream.flush()
    scores = audit(output)
    write_json(output / "scores.json", scores)
    print(json.dumps(scores["summary"], indent=2))
    return int(scores["summary"]["harness_errors"] > 0 or scores["summary"]["control_errors"] > 0)


if __name__ == "__main__":
    raise SystemExit(main())
