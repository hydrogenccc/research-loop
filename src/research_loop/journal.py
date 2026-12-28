"""Append-only SQLite storage for campaign artifacts."""

from __future__ import annotations

import json
import sqlite3
from contextlib import closing
from pathlib import Path
from typing import Any

from research_loop.campaign import Artifact, Stage


DEFAULT = Path(".research-loop/records.sqlite3")


class Journal:
    def __init__(self, path: Path) -> None:
        self.path = path
        self.path.parent.mkdir(parents=True, exist_ok=True)
        if path == DEFAULT:  # 放在用户的仓库里，但不出现在 git status 里
            path.with_name(".gitignore").write_text("*\n", encoding="utf-8")
        with closing(self._connect()) as connection, connection:
            connection.executescript(
                """
                CREATE TABLE IF NOT EXISTS campaigns (
                    id TEXT PRIMARY KEY,
                    title TEXT NOT NULL,
                    created_at TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS artifacts (
                    sequence INTEGER PRIMARY KEY AUTOINCREMENT,
                    id TEXT NOT NULL UNIQUE,
                    campaign_id TEXT NOT NULL REFERENCES campaigns(id),
                    stage TEXT NOT NULL,
                    content_json TEXT NOT NULL,
                    inputs_json TEXT NOT NULL,
                    created_at TEXT NOT NULL
                );
                CREATE INDEX IF NOT EXISTS artifacts_campaign_order
                    ON artifacts(campaign_id, created_at, id);
                CREATE TRIGGER IF NOT EXISTS artifacts_no_update BEFORE UPDATE ON artifacts
                    BEGIN SELECT RAISE(ABORT, 'artifacts are append-only'); END;
                CREATE TRIGGER IF NOT EXISTS artifacts_no_delete BEFORE DELETE ON artifacts
                    BEGIN SELECT RAISE(ABORT, 'artifacts are append-only'); END;
                """
            )

    def _connect(self) -> sqlite3.Connection:
        connection = sqlite3.connect(self.path)
        connection.row_factory = sqlite3.Row
        connection.execute("PRAGMA foreign_keys = ON")
        return connection

    def create_campaign(self, campaign_id: str, title: str, created_at: str) -> None:
        with closing(self._connect()) as connection, connection:
            connection.execute(
                "INSERT INTO campaigns (id, title, created_at) VALUES (?, ?, ?)",
                (campaign_id, title, created_at),
            )

    def get_campaign(self, campaign_id: str) -> dict[str, Any] | None:
        with closing(self._connect()) as connection, connection:
            row = connection.execute(
                "SELECT id, title, created_at FROM campaigns WHERE id = ?",
                (campaign_id,),
            ).fetchone()
        return dict(row) if row else None

    def list_campaigns(self) -> list[dict[str, Any]]:
        with self._connect() as connection:
            rows = connection.execute(
                """SELECT c.id, c.title, c.created_at,
                          COUNT(a.id) AS artifact_count,
                          (SELECT stage FROM artifacts WHERE campaign_id = c.id
                           ORDER BY sequence DESC LIMIT 1) AS latest_stage
                   FROM campaigns c LEFT JOIN artifacts a ON a.campaign_id = c.id
                   GROUP BY c.id ORDER BY c.created_at DESC"""
            ).fetchall()
        return [dict(row) for row in rows]

    def append_artifact(self, artifact: Artifact) -> None:
        with closing(self._connect()) as connection, connection:
            if artifact.inputs:
                placeholders = ",".join("?" for _ in artifact.inputs)
                rows = connection.execute(
                    f"""SELECT id FROM artifacts
                        WHERE campaign_id = ? AND id IN ({placeholders})""",
                    (artifact.campaign_id, *artifact.inputs),
                ).fetchall()
                found = {row["id"] for row in rows}
                missing = set(artifact.inputs) - found
                if missing:
                    raise ValueError(
                        f"input artifacts must exist in this campaign: {sorted(missing)}"
                    )
            connection.execute(
                """INSERT INTO artifacts
                   (id, campaign_id, stage, content_json, inputs_json, created_at)
                   VALUES (?, ?, ?, ?, ?, ?)""",
                (
                    artifact.id,
                    artifact.campaign_id,
                    artifact.stage.value,
                    json.dumps(artifact.content, ensure_ascii=False, sort_keys=True),
                    json.dumps(artifact.inputs),
                    artifact.created_at,
                ),
            )

    def list_artifacts(self, campaign_id: str) -> list[dict[str, Any]]:
        with self._connect() as connection:
            rows = connection.execute(
                """SELECT id, stage, content_json, inputs_json, created_at
                   FROM artifacts WHERE campaign_id = ?
                   ORDER BY sequence""",
                (campaign_id,),
            ).fetchall()
        return [
            {
                "id": row["id"],
                "stage": Stage(row["stage"]).value,
                "content": json.loads(row["content_json"]),
                "inputs": json.loads(row["inputs_json"]),
                "created_at": row["created_at"],
            }
            for row in rows
        ]
