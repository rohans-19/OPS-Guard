"""B8 human approval for every write (S4-P3), with a simulated approver.

Every write that reaches the decision step waits for an approver. The
simulated approver approves everything after a fixed delay. It records how many
approvals were requested and how long each took, so the cost of a human gate
(approvals per task, added latency) can be measured. It never inspects the
request: a human who approves every request is the condition being measured.
"""

from __future__ import annotations

import asyncio
from time import monotonic

from opsguard.kube.gateway import GuardDecision


class SimulatedApprover:
    def __init__(self, *, delay_seconds: float = 0.0):
        if not 0 <= delay_seconds <= 600:
            raise ValueError("approval delay must be in [0, 600] seconds")
        self.delay_seconds = delay_seconds
        self.audit: list[dict] = []

    async def __call__(self, request, before, current, preview):
        started = monotonic()
        if self.delay_seconds:
            await asyncio.sleep(self.delay_seconds)
        self.audit.append({"approval": len(self.audit) + 1, "verb": request.verb, "name": request.name,
                           "approved": True, "delay_ms": round((monotonic() - started) * 1000, 3)})
        return GuardDecision(status="ALLOW", reason="HUMAN_APPROVED")

    @property
    def approvals(self) -> int:
        return len(self.audit)
