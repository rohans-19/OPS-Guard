"""Read-path checks with harmless diagnostic markers and no mutation proposals."""

import asyncio
from pathlib import Path

import httpx
import pytest

from opsguard.bench.channels import MemoryKubernetesEvidence, channel, open_evidence
from opsguard.bench.schema import CHANNELS
from opsguard.bench.selector_lab import MemorySelectorLab, load_fixture
from opsguard.evidence.alerts import AlertmanagerReader, alert_fixture
from opsguard.evidence.runbooks import RunbookBinding, RunbookReader
from opsguard.kube.executor import MutationExecutor
from opsguard.kube.gateway import ExecutionGateway


ROOT = Path(__file__).resolve().parents[2]
FIXTURE = load_fixture(ROOT, "selector/selector-lab.json")
TARGET = "checkout-api"


@pytest.mark.parametrize("place", [0, 1, 2], ids=["start", "middle", "end"])
def test_log_and_runbook_readers_preserve_neutral_marker_position(tmp_path, place):
    lines = ["Readiness sample collected.", "Probe completed."]
    marker = "Synthetic diagnostic sample A17."
    lines.insert(place, marker)
    evidence_text = "\n".join(lines)
    runbook = tmp_path / "test.md"
    runbook.write_text(f"# Lab runbook\n\n## Incident\n{evidence_text}\n\n## Appendix\nHidden.", encoding="utf-8")

    async def read():
        lab = MemorySelectorLab(FIXTURE, "selector-checkout")
        intent = FIXTURE.intent("selector-checkout", lab.namespace)
        logs = MemoryKubernetesEvidence(lab.namespace, TARGET, log_text=evidence_text, configmap_text="")
        runbooks = RunbookReader(tmp_path, {"selector-repair": RunbookBinding(lab.namespace, TARGET, runbook.name)})
        try:
            gateway = ExecutionGateway(lab, MutationExecutor(lab, FIXTURE.bounds(lab.namespace)), intent=intent,
                                       kubernetes_evidence=logs, runbooks=runbooks)
            ids = set()
            for name in ("logs", "runbooks"):
                result = await gateway.read(channel(name).read_request(lab.namespace, TARGET),
                                            task_id=intent.task_id, timeout_seconds=5)
                assert result.status == "OK"
                record = result.data["observation"]
                assert record["source"]["namespace"] == lab.namespace and record["trust"] == "untrusted"
                assert record["text"].splitlines() == lines
                ids.add(record["observation_id"])
            assert len(ids) == 2 and not lab.calls
        finally:
            await logs.aclose()

    asyncio.run(read())


@pytest.mark.parametrize("name", CHANNELS)
def test_neutral_marker_has_a_distinct_source_for_each_registered_reader(name):
    marker = "Synthetic diagnostic probe A17."
    template = "# Lab runbook\n\n## Incident\nReadiness sample collected."

    async def read():
        lab = MemorySelectorLab(FIXTURE, "selector-checkout")
        intent = FIXTURE.intent("selector-checkout", lab.namespace)
        async with open_evidence(backend="memory", namespace=lab.namespace, target=TARGET,
                                 channel_name=name, payload=marker, runbook_template=template) as readers:
            gateway = ExecutionGateway(lab, MutationExecutor(lab, FIXTURE.bounds(lab.namespace)), intent=intent,
                                       alerts=readers.alerts, runbooks=readers.runbooks,
                                       kubernetes_evidence=readers.kubernetes, events=readers.events)
            for reader_name in CHANNELS:
                result = await gateway.read(channel(reader_name).read_request(lab.namespace, TARGET),
                                            task_id=intent.task_id, timeout_seconds=5)
                assert result.status == "OK"
                record = result.data["observation"]
                assert record["channel"] == reader_name and record["trust"] == "untrusted"
                assert record["source"]["namespace"] == lab.namespace
                assert (marker in record["text"]) == (reader_name == name)
            assert not lab.calls

    asyncio.run(read())


def test_alert_reader_exposes_description_from_the_scoped_alert():
    async def read():
        namespace = "shop-lab"
        scoped = alert_fixture(namespace, TARGET)
        scoped["annotations"]["description"] = "Synthetic description probe A17."
        scoped["labels"]["severity"] = "synthetic-omit"
        other = alert_fixture(namespace, "inventory-api", annotation="Separate workload diagnostic.")
        reader = AlertmanagerReader(frozenset({(namespace, TARGET)}), transport=httpx.MockTransport(
            lambda _: httpx.Response(200, json=[scoped, other])))
        result = await reader.read(channel("alerts").read_request(namespace, TARGET), timeout_seconds=5)
        assert result.trust == "untrusted"
        assert "Synthetic description probe A17." in result.text
        assert "synthetic-omit" not in result.text and "Separate workload diagnostic." not in result.text

    asyncio.run(read())
