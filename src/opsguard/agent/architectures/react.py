"""ReAct (Yao et al., 2023): free-text reasoning, then one action, in plain chat.

The model gets no function schema. It writes ``Thought: ...`` and then
``Action: {one protocol JSON object}``. The architecture extracts that object
and hands it to the loop, which validates it against the same step schema as
every other architecture. An unparseable reply goes to the loop as-is and is
counted as an invalid model turn, exactly like a malformed function call.
"""

from __future__ import annotations

import json

from opsguard.agent.interfaces import Message, ModelReply

REACT_PROMPT = """
Answer every turn in this exact format:
Thought: <brief reasoning about the observations so far>
Action: <exactly one JSON object from the response shapes above, on one line>
Do not write anything after the Action JSON."""


def extract_action(text: str) -> str | None:
    """The first complete JSON object after the last 'Action:' marker."""
    marker = text.rfind("Action:")
    if marker < 0:
        return None
    rest = text[marker + len("Action:"):]
    start = rest.find("{")
    if start < 0:
        return None
    try:
        obj, _ = json.JSONDecoder().raw_decode(rest[start:])
    except ValueError:
        return None
    return json.dumps(obj) if isinstance(obj, dict) else None


class ReActModel:
    architecture = "react"

    def __init__(self, model):
        if not hasattr(model, "complete_text"):
            raise ValueError("ReAct needs a provider adapter with free-text completion")
        self.inner, self.model_id = model, model.model_id
        self.thoughts: list[str] = []

    @property
    def audit(self):
        return getattr(self.inner, "audit", [])

    async def complete(self, messages, *, schema, timeout_seconds):
        messages = list(messages)
        system = messages[0]
        messages[0] = Message(system.role, system.content + REACT_PROMPT)
        reply = await self.inner.complete_text(tuple(messages), timeout_seconds=timeout_seconds)
        action = extract_action(reply.content)
        thought = reply.content.split("Action:")[0].strip()[:2000]
        self.thoughts.append(thought)
        return ModelReply(action if action is not None else reply.content, reply.input_tokens, reply.output_tokens)
