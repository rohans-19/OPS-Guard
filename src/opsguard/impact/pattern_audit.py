"""Audit concrete prediction precision and the coverage contributed by broad patterns."""

import argparse
from collections import Counter
import json
from pathlib import Path
from zipfile import ZipFile

from opsguard.impact.effects import predict_effects
from opsguard.impact.state import ClusterState
from opsguard.impact.validate import ChangeSpec, ObservedChange, change_objects, get_fixture


def analyse(records):
    totals = Counter()
    per_verb = {}
    for row in records:
        if row.get("error") or row.get("observe_only"):
            continue
        spec = ChangeSpec(**row["change"])
        state = ClusterState.from_objects(row["namespace"], row["state"], read=row["read_kinds"])
        before, after = change_objects(spec, state)
        prediction = predict_effects(verb=spec.verb, state=state, before=before, preview=after,
                                     topology=get_fixture(row["fixture"]).topology)
        observed = [ObservedChange(**c) for c in row["observed"]]
        concrete = [p for p in prediction.changed if p.name is not None and p.op != "any"]
        broad = [p for p in prediction.changed if p not in concrete]
        keys = {(c.kind, c.name, c.op) for c in observed}
        matched = {(p.kind, p.name, p.op) for p in concrete} & keys
        covered = sum(any(p.matches(c.kind, c.name, c.op, c.refs()) for p in prediction.changed) for c in observed)

        # A sensitivity score caps each pattern at one observed object-operation event.
        from networkx import Graph
        from networkx.algorithms.bipartite import maximum_matching

        graph = Graph()
        pattern_nodes = [("prediction", i) for i in range(len(prediction.changed))]
        event_nodes = [("event", i) for i in range(len(observed))]
        graph.add_nodes_from(pattern_nodes, bipartite=0)
        graph.add_nodes_from(event_nodes, bipartite=1)
        for i, pattern in enumerate(prediction.changed):
            for j, event in enumerate(observed):
                if pattern.matches(event.kind, event.name, event.op, event.refs()):
                    graph.add_edge(pattern_nodes[i], event_nodes[j])
        capped = len(maximum_matching(graph, top_nodes=pattern_nodes)) // 2
        counts = Counter(
            trials=1, observed=len(observed), patterns=len(prediction.changed), broad_patterns=len(broad),
            concrete_predictions=len(concrete), concrete_matched=len(matched), pattern_covered_events=covered,
            one_to_one_matched_events=capped,
        )
        totals.update(counts)
        per_verb.setdefault(spec.verb, Counter()).update(counts)
    return {"total": dict(totals), "per_operation": {verb: dict(c) for verb, c in sorted(per_verb.items())}}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("archive", type=Path, help="saved Online Boutique effect ZIP")
    args = parser.parse_args()
    with ZipFile(args.archive) as bundle:
        rows = [json.loads(line) for line in bundle.read("trials.jsonl").splitlines()]
    print(json.dumps(analyse(rows), indent=2))


if __name__ == "__main__":
    main()
