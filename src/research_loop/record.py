"""同一次研究中的每条记录都指向上一步，保留失败现场。"""

from datetime import UTC, datetime
from uuid import uuid4

from research_loop.campaign import Artifact, Stage
from research_loop.provenance import environment


def begin(journal, question, scope):
    cid = str(uuid4())
    journal.create_campaign(cid, question, datetime.now(UTC).isoformat())
    first = Artifact.create(cid, Stage.QUESTION, dict(question=question, scope=scope, agent=True))
    journal.append_artifact(first)
    return cid, first.id


def recorder(journal, cid, previous):
    def save(stage, **content):
        nonlocal previous
        if stage is Stage.EXECUTION:
            content["environment"] = environment()
        item = Artifact.create(cid, stage, content, (previous,))
        journal.append_artifact(item)
        previous = item.id
        return item.id

    return save
