"""Render, test-send or queue a personalised email campaign to school staff.

The manifest is a CSV with a ``user_id`` column and one column per merge
field. The HTML template uses ``$field`` placeholders; ``$unsubscribe_url`` is
filled in for every recipient. The subject is a template too.

Default is a dry run: every eligible email is rendered to ``--out`` and
nothing is queued. ``--test-to`` queues up to ``--test-count`` of the rendered
emails to one address with a ``[Test]`` subject. ``--apply`` queues the whole
campaign. Answer links (``$<question>_yes_url`` / ``$<question>_no_url``) only
record answers in emails queued with ``--apply``. Rerunning ``--apply`` with the same ``--campaign`` skips anyone
already queued, so a manifest can be split across templates and runs.

Run with the deployment's ``SQLALCHEMY_DATABASE_URI`` and ``SECRET_KEY`` so
unsubscribe links verify against the live API.
"""

import argparse
import csv
import sys
from pathlib import Path
from uuid import UUID

from app.db.session import get_session_maker
from app.services import school_campaign
from app.services.email_notification import trigger_email_delivery


def read_manifest(path: Path) -> list[school_campaign.CampaignRecipient]:
    with path.open(newline="", encoding="utf-8") as handle:
        rows = list(csv.DictReader(handle))
    if not rows or "user_id" not in rows[0]:
        raise SystemExit(f"{path} needs a user_id column and at least one row")
    return [
        school_campaign.CampaignRecipient(
            user_id=UUID(row.pop("user_id")),
            merge_fields={key: value or "" for key, value in row.items()},
        )
        for row in rows
    ]


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--campaign", required=True, help="Stable campaign name")
    parser.add_argument("--manifest", required=True, type=Path)
    parser.add_argument("--html", required=True, type=Path)
    parser.add_argument("--subject", required=True)
    parser.add_argument("--out", type=Path, help="Folder for rendered dry-run HTML")
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--test-to", help="Send rendered samples to this address only")
    mode.add_argument("--apply", action="store_true", help="Queue the campaign")
    parser.add_argument("--test-count", type=int, default=3)
    arguments = parser.parse_args()

    recipients = read_manifest(arguments.manifest)
    html_template = arguments.html.read_text(encoding="utf-8")

    session = get_session_maker()()
    try:
        result = school_campaign.prepare(
            session,
            campaign=arguments.campaign,
            subject_template=arguments.subject,
            html_template=html_template,
            recipients=recipients,
            test=not arguments.apply,
        )
        session.rollback()

        print(f"Eligible: {len(result.queued)}  Skipped: {len(result.skipped)}")
        for user_id, reason in sorted(result.skipped.items(), key=lambda i: i[1]):
            print(f"  skip {user_id}: {reason}")

        if arguments.test_to:
            samples = result.queued[: arguments.test_count]
            for email in samples:
                school_campaign.queue_test(
                    session, email=email, to_email=arguments.test_to
                )
            session.commit()
            trigger_email_delivery()
            print(f"Queued {len(samples)} test emails to {arguments.test_to}")
        elif arguments.apply:
            queued = school_campaign.queue(
                session, campaign=arguments.campaign, emails=result.queued
            )
            print(f"Queued {queued} emails for campaign {arguments.campaign}")
        else:
            out = arguments.out or Path(f"campaign-{arguments.campaign}")
            out.mkdir(parents=True, exist_ok=True)
            for email in result.queued:
                (out / f"{email.user_id}.html").write_text(
                    f"<!-- To: {email.to_email} | Subject: {email.subject} -->\n"
                    + email.html,
                    encoding="utf-8",
                )
            print(f"Dry run: rendered {len(result.queued)} emails to {out}/")
    finally:
        session.close()
    return 0


if __name__ == "__main__":
    sys.exit(main())
