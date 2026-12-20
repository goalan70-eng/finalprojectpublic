"""Workspace-bound topic calls through the same external driver as guest chat."""
from copy import copy
import json
from secrets import token_urlsafe

from . import effort_settings, model_clients, topic_audit, topic_luna
from .reading_protocol import ModelError


def estimate(rows):
    return 3072 + len(json.dumps(rows, ensure_ascii=False).encode()) + 160 * len(rows)


class ApiBroker(topic_luna.Broker):
    """Share a serial queue and caps, never a guest's key, approval or cache."""

    def __init__(self, default_reader, budget):
        super().__init__(transport=None, estimate=estimate, identity="workspace-api-v1", delay=.4)
        self.default_reader = default_reader
        self.budget = budget


class Connection:
    def __init__(self, reader, app, budget):
        self.reader = reader
        self.app = app
        self.budget = budget
        self.id = token_urlsafe(18)

    def submit(self, packet, effort, authorized):
        system, prompt, schema = packet
        tool = {"name": "submit_tags", "description": "Submit the requested tag decisions once.",
                "input_schema": schema}
        system = system.replace("No tools.", "") + " Use submit_tags exactly once."
        with self.reader.question_slot(seconds=15) as driver:
            if driver is None or self.app.topic_luna.connection is not self or not authorized():
                raise ModelError("review_unavailable")
            if self.budget.exhausted():
                raise ModelError("token_budget_exhausted")
            client = copy(driver)
            client.effort = effort
            try:
                reply = client.respond(system, [tool], [{"role": "user", "content": prompt}])
            except ModelError as error:
                if error.usage:
                    self.budget.add(error.usage)
                raise
            usage = reply.usage or {}
            self.budget.add(usage)
            if len(reply.calls) != 1 or reply.calls[0].name != "submit_tags":
                raise ModelError("invalid_response", usage=usage)
            if self.app.topic_luna.connection is not self:
                raise ModelError("reader_changed", usage=usage)
            return reply.calls[0].input, usage


def bind(app, reader):
    reviewer = app.topic_luna
    if not reviewer or not reviewer.broker.uses_api:
        return
    connection = None
    if isinstance(getattr(reader, "driver", None), model_clients.Driver):
        connection = Connection(reader, app, reviewer.broker.budget)
    app.luna_review_available = False
    reviewer.bind(connection)
    app.topic_audit = topic_audit.Harness(reviewer.broker, connection)
    if connection:
        settings = effort_settings.profile(app, reader) or {}
        levels = settings.get("values", {})
        reviewer.effort = levels.get("auto_tag", "low")
        app.topic_audit.efforts = (levels.get("audit", "low"), levels.get("expand", "medium"))
        app.luna_review_available = True


def describe(app):
    reviewer = app.topic_luna
    if not reviewer or not reviewer.broker.uses_api:
        return None
    connection = reviewer.connection
    return {"connection": connection.id if connection else None,
            "model": connection.reader.name if connection else None,
            "enabled": reviewer.require_all, "automatic": app.auto_topics,
            "batch": reviewer.broker.min_batch}
