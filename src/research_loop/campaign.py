"""Small value objects for a research campaign."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, datetime
from enum import StrEnum
from typing import Any
from uuid import uuid4


class Stage(StrEnum):
    QUESTION = "question"
    EVIDENCE = "evidence"  # 现在不写了，早期版本留下的记录里还有
    HYPOTHESES = "hypotheses"
    EXPERIMENT_SPEC = "experiment_spec"
    EXECUTION = "execution"
    ANALYSIS = "analysis"
    DECISION = "decision"


@dataclass(frozen=True)
class Artifact:
    id: str
    campaign_id: str
    stage: Stage
    content: dict[str, Any]
    inputs: tuple[str, ...]
    created_at: str

    @classmethod
    def create(
        cls,
        campaign_id: str,
        stage: Stage,
        content: dict[str, Any],
        inputs: tuple[str, ...] = (),
    ) -> Artifact:
        return cls(
            id=str(uuid4()),
            campaign_id=campaign_id,
            stage=stage,
            content=content,
            inputs=inputs,
            created_at=datetime.now(UTC).isoformat(),
        )
