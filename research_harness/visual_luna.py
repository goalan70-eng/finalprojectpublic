"""Serve an approved Luna replay only for the exact authorized local candidate set."""
from hashlib import file_digest
import json
import re


def reference(value):
    version,page,position = value
    if (not isinstance(version,str) or not re.fullmatch("[0-9a-f]{64}",version)
            or type(page) is not int or page<1 or type(position) is not int or position<0):
        raise ValueError("Invalid visual replay source identity")
    return version,page,position


def ref_for_api(row):
    return row.version,row.page,row.position


class VisualLunaReplay:
    def __init__(self, path, visual_index):
        if path.stat().st_size > 2*1024*1024 or visual_index is None:
            raise ValueError("Invalid visual replay configuration")
        with visual_index.open("rb") as stream:
            digest = file_digest(stream,"sha256").hexdigest()
        document = json.loads(path.read_text(encoding="utf-8-sig"))
        if (document["schema"]!="akasha-visual-luna-replay-v1" or document["model"]!="gpt-6-luna"
                or document["prompt_version"]!="visual-evidence-rerank-v1"
                or document["visual_index_sha256"]!=digest):
            raise ValueError("Visual replay is not bound to this index and model")
        self._queries = {}
        for q in document["queries"]:
            question = q["question"]
            baseline = tuple(reference(p) for p in q["input"])
            output = tuple(reference(p) for p in q["order"])
            if (not isinstance(question,str) or not question.strip() or len(question)>512
                    or not 1<=len(baseline)<=5 or len(set(baseline))!=len(baseline)
                    or sorted(baseline)!=sorted(output) or type(q["confirmed"]) is not bool):
                raise ValueError("Invalid visual replay ordering")
            key = question.strip(),baseline
            if key in self._queries:
                raise ValueError("Duplicate visual replay request")
            self._queries[key] = output,q["confirmed"]

    def select(self, question, ranked):
        keys = tuple(ref_for_api(row) for row,_ in ranked)
        value = self._queries.get((question.strip(),keys))
        if value is None:
            return None
        by_key = dict(zip(keys,ranked,strict=True))
        output,confirmed = value
        order = [by_key[key] for key in output]
        return (order[:1],order[1:]) if confirmed else ([],order)
