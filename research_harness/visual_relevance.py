"""Tier existing visual ranks without changing their source order or locators."""
from dataclasses import dataclass


@dataclass(frozen=True)
class VisualConfirmation:
    lexical_min: float
    joint_cosine_min: float
    semantic_only_min: float
    semantic_lead_min: float

    @classmethod
    def from_json(cls, row):
        fields = set(cls.__dataclass_fields__)
        if not isinstance(row, dict) or set(row) != fields:
            raise ValueError("Invalid visual confirmation policy")
        if any(type(v) not in (int,float) or not 0 <= v <= (20 if k=="lexical_min" else 1)
               for k,v in row.items()):
            raise ValueError("Invalid visual confirmation threshold")
        return cls(**row)

    def split(self, ranked):
        if not ranked:
            return [], []
        hit = ranked[0]
        if hit.cosine is not None and not hit.candidate.region.association_review and (
            hit.cosine >= self.joint_cosine_min and hit.lexical >= self.lexical_min
            or hit.cosine >= self.semantic_only_min and hit.lead >= self.semantic_lead_min
        ):
            return ranked[:1], ranked[1:]
        return [], ranked
