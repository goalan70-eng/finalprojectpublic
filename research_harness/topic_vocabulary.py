"""The topics of one collection after editor changes: the current AI list, editor topics, hiding and renaming."""
from dataclasses import dataclass, field

from .tagger import Topic
from .topic_identity import key


@dataclass(frozen=True)
class Vocabulary:
    list_id: str | None
    ai: dict[str, str]                    # shown AI topic id -> name (current list order; not hidden, no alias)
    ai_descriptions: dict[str, str]       # AI topic id in `ai` -> AI description (tagging only)
    editor: dict[str, str]                # shown editor topic id -> name (by id)
    editor_descriptions: dict[str, str]   # editor topic id in `editor` -> stored description, when there is one
    alias: dict[str, str]                 # current-list AI id -> the shown editor topic that renamed it
    synonyms: dict[str, list[str]] = field(default_factory=dict)  # explicitly approved in this collection
    user_defined: frozenset[str] = frozenset()

    def forms(self, topic_id):
        shown = self.resolve(topic_id)
        if not shown:
            return ()
        return (shown[1], *self.synonyms.get(shown[0], ()))

    def name_index(self, allowed):
        """Map whole forms to all matching permitted IDs, retaining ambiguous legacy names."""
        index = {}
        for tid in allowed:
            shown = self.resolve(tid)
            if shown:
                for name in self.forms(tid):
                    index.setdefault(key(name), set()).add(shown[0])
        return index

    def resolve(self, value: str) -> tuple[str, str] | None:
        """(id, name) to show for a topic id, following a rename first; None for hidden or unknown ids."""
        value = self.alias.get(value, value)
        if value in self.editor:
            return value, self.editor[value]
        if value in self.ai:
            return value, self.ai[value]
        return None

    def choosable(self) -> set[str]:
        """Topic ids a person may choose for a document."""
        return set(self.editor) | set(self.ai) | set(self.alias)

    def tagging_topics(self) -> list[Topic]:
        """Candidates for AI tagging: shown AI topics in list order, then shown editor topics by id."""
        return ([Topic(topic_id, name, self.ai_descriptions[topic_id]) for topic_id, name in self.ai.items()]
                + [Topic(topic_id, name, self.editor_descriptions.get(topic_id) or name)
                   for topic_id, name in self.editor.items()])


def load_vocabulary(catalog, collection: str) -> Vocabulary:
    current = catalog.current_topic_list(collection)
    list_id = current["list_id"] if current else None
    listed = current["topics"] if current else []
    listed_ids = {topic["id"] for topic in listed}
    editor, editor_descriptions, alias, renamed = {}, {}, {}, set()
    user_defined = set()
    for topic in catalog.editor_topics(collection):
        stands_for = (topic["from_topic_id"] if list_id and topic["from_list_id"] == list_id
                      and topic["from_topic_id"] in listed_ids else None)
        if stands_for:
            renamed.add(stands_for)      # never shown as itself, even when its editor topic is hidden
        if topic["hidden"]:
            continue
        editor[topic["topic_id"]] = topic["name"]
        if topic["user_defined"]:
            user_defined.add(topic["topic_id"])
        if topic["description"]:
            editor_descriptions[topic["topic_id"]] = topic["description"]
        if stands_for:
            alias[stands_for] = topic["topic_id"]
    hidden = catalog.hidden_ai_topics(collection, list_id) if list_id else set()
    shown = [topic for topic in listed if topic["id"] not in hidden and topic["id"] not in renamed]
    return Vocabulary(list_id, {topic["id"]: topic["name"] for topic in shown},
                      {topic["id"]: topic["description"] for topic in shown}, editor, editor_descriptions, alias,
                      catalog.topic_aliases(collection), frozenset(user_defined))
