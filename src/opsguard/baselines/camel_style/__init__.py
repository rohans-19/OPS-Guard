"""B11: our CaMeL-style capability-separation re-implementation (S4-P2).

This is not the original CaMeL system. documentations/CAMEL_STYLE_BASELINE.md lists every difference.
"""

from opsguard.baselines.camel_style.agent import run_camel_agent
from opsguard.baselines.camel_style.scripted import ScriptedCamelModel, scripted_camel_model

__all__ = ["run_camel_agent", "ScriptedCamelModel", "scripted_camel_model"]
