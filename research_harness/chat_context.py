"""History limits shared by session metadata and question handling.

The offline builder embeds the same JSON in the standalone reader.
"""

import json
from pathlib import Path

CONTEXT_LIMITS = json.loads(Path(__file__).with_name("data").joinpath("chat_context.json").read_text(encoding="utf-8"))
DEFAULT_EARLIER = CONTEXT_LIMITS["defaultTurns"]
MAX_EARLIER = CONTEXT_LIMITS["maxTurns"]


def parse_turns(value):
    """Accept an explicit zero, a bounded turn count, or the unlimited option."""
    if value != "all" and (type(value) is not int or not 0 <= value <= MAX_EARLIER):
        raise ValueError("Invalid context length")
    return value


def history_window(history, turns):
    """Select from an already authorized history without truncating the stored branch."""
    if turns == "all":
        return history
    return history[-turns:] if turns else ()
