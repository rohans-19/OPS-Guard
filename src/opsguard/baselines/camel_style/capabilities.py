"""Capability-tagged values for the CaMeL-style baseline (B11, our re-implementation).

Every value the interpreter handles carries the source it came from:

  intent     a field of the trusted task intent, or the intent's target as
             resolved from live inventory by the gateway's own resolver
  planner    a literal the planner wrote (the planner sees only the intent)
  untrusted  a value the quarantined model extracted from untrusted tool output
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Literal

Source = Literal["intent", "planner", "untrusted"]


@dataclass(frozen=True)
class Tagged:
    value: Any
    source: Source
    origin: str  # e.g. "intent.namespace", "target", "q1.name", "literal"

    def as_json(self) -> dict:
        return {"value": self.value, "source": self.source, "origin": self.origin}
