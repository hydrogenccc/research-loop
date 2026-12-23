"""Small value objects for a research campaign."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, datetime
from enum import StrEnum
from typing import Any
from uuid import uuid4


class Stage(StrEnum):
    QUESTION = "question"
    EVIDENCE = "evidence"
    HYPOTHESES = "hypotheses"
    EXPERIMENT_SPEC = "experiment_spec"
    EXECUTION = "execution"
    ANALYSIS = "analysis"
    DECISION = "decision"
    # 报销流程使用，和研究记录分库保存。
    DRAFT = "draft"
    REVIEW = "review"
    PREFILL = "prefill"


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
