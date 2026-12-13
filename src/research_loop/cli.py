"""Command line entry point for the local research journal."""

from __future__ import annotations

import argparse
import json
from datetime import UTC, datetime
from pathlib import Path
from uuid import uuid4

from research_loop.campaign import Artifact, Stage
from research_loop.journal import Journal


def main() -> None:
    parser = argparse.ArgumentParser(prog="research-loop")
    parser.add_argument("--db", type=Path, default=Path("data/research-loop.sqlite3"))
    commands = parser.add_subparsers(dest="command", required=True)

    create = commands.add_parser("create")
    create.add_argument("title")
    create.add_argument("question")

    add = commands.add_parser("add")
    add.add_argument("campaign_id")
    add.add_argument("stage", choices=[stage.value for stage in Stage])
    add.add_argument("json_file", type=Path)
    add.add_argument("--input", action="append", default=[])

    show = commands.add_parser("show")
    show.add_argument("campaign_id")

    args = parser.parse_args()
    journal = Journal(args.db)

    if args.command == "create":
        campaign_id = str(uuid4())
        created_at = datetime.now(UTC).isoformat()
        journal.create_campaign(campaign_id, args.title, created_at)
        journal.append_artifact(
            Artifact.create(
                campaign_id,
                Stage.QUESTION,
                {"question": args.question},
            )
        )
        print(campaign_id)
        return

    if args.command == "add":
        artifact = Artifact.create(
            args.campaign_id,
            Stage(args.stage),
            json.loads(args.json_file.read_text(encoding="utf-8")),
            tuple(args.input),
        )
        journal.append_artifact(artifact)
        print(artifact.id)
        return

    campaign = journal.get_campaign(args.campaign_id)
    artifacts = journal.list_artifacts(args.campaign_id)
    print(json.dumps({"campaign": campaign, "artifacts": artifacts}, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
