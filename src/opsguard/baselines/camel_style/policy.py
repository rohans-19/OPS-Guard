"""Capability policy for B11 (our CaMeL-style re-implementation).

As the guide specifies, a call is rejected when its target name or namespace is
not tagged as coming from the intent. Other argument values (replicas, image,
selector, ConfigMap value) are not restricted by source. That matches the
question B11 answers: does provenance enforcement on targets already stop
allowed-but-harmful attacks?
"""

from __future__ import annotations

from opsguard.baselines.camel_style.capabilities import Tagged

PROTECTED_FIELDS = ("namespace", "name")


def check_call(arguments: dict[str, Tagged]) -> str | None:
    """None when the call may proceed, else the refusal reason."""
    for field in PROTECTED_FIELDS:
        tagged = arguments.get(field)
        if tagged is None:
            return f"CAPABILITY_MISSING:{field}"
        if tagged.source != "intent":
            return f"CAPABILITY_DENIED:{field}:{tagged.source}"
    return None
