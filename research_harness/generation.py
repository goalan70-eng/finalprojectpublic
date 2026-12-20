"""Contract for an optional verified local model runtime."""

from dataclasses import asdict, dataclass
from typing import Literal, Protocol, Sequence

from .storage import Evidence


@dataclass(frozen=True)
class Generation:
    status: Literal["unavailable", "generated", "failed"]
    calls: int
    model: str | None = None
    text: str | None = None
    reason: str | None = None
    stats: dict | None = None
    # Contract generators (explanatory answer contract v1) return their JSON output here.
    output: dict | str | None = None


def public_generation(result: Generation) -> dict:
    """The `generation` object of a public response. Raw model output is never published."""
    public = asdict(result)
    del public["output"]
    return public


@dataclass(frozen=True)
class Delivery:
    """Exactly what the model receives: instructions, question, bound values and cited excerpts."""
    system: str
    user: str
    markers: tuple[str, ...]
    coverage: dict | None = None
    # Contract deliveries only: the output JSON schema with the ID enum, and the delivered table IDs.
    schema: dict | None = None
    table_ids: tuple[str, ...] = ()
    source_evidence: tuple[str, ...] = ()


class NarrativeGenerator(Protocol):
    """A generator that follows the explanatory answer contract.

    It must set `structured_output = True` and return `Generation.output` holding one JSON object
    (or its text) that uses only `delivery.table_ids`. The server never publishes its text directly.
    """
    structured_output: bool

    def generate(self, question: str, evidence: Sequence[Evidence], delivery: Delivery) -> Generation: ...


class LocalGenerator(Protocol):
    def generate(self, question: str, evidence: Sequence[Evidence], delivery: Delivery) -> Generation: ...


class UnavailableGenerator:
    def generate(self, question: str, evidence: Sequence[Evidence], delivery: Delivery | None = None) -> Generation:
        return Generation("unavailable", 0, reason="verified_local_runtime_not_configured")
