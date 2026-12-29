"""Preview or cancel only #381 campaign mail; never dispatch from the CLI."""

from django.conf import settings
from django.core.management.base import BaseCommand, CommandError, CommandParser
from django.db.models import Count
from django.utils import timezone

from toxtempass.models import EmailLog
from toxtempass.transition_campaign import KIND, WAVES, schedule


class Command(BaseCommand):
    help = "Preview campaign counts, show progress or cancel pending campaign mail."

    def add_arguments(self, parser: CommandParser) -> None:
        """Keep writes explicit and separate from previews."""
        modes = parser.add_mutually_exclusive_group(required=True)
        for mode in ("dry-run", "status", "cancel-pending"):
            modes.add_argument(f"--{mode}", action="store_true")
        parser.add_argument("--limit", type=int, default=50)
        parser.add_argument("--wave", type=int, choices=WAVES)

    def handle(self, *args, **options) -> None:
        """Print aggregate counts without account details or links."""
        rows = EmailLog.objects.filter(kind=KIND)
        if options["dry_run"]:
            if options["limit"] < 1:
                raise CommandError("Choose a positive limit")
            counts = schedule(
                timezone.now(),
                limit=options["limit"],
                dry_run=True,
                preview_wave=options["wave"],
            )
            self.stdout.write(
                " ".join(f"{key}={counts[key]}" for key in ("email", "orcid", "both"))
            )
        elif options["cancel_pending"]:
            if settings.ORCID_CAMPAIGN_ENABLED:
                raise CommandError("Pause campaign mail on all workers first")
            count = rows.filter(status=EmailLog.Status.PENDING).update(
                status=EmailLog.Status.SKIPPED,
                error="Campaign cancelled",
                updated_at=timezone.now(),
            )
            self.stdout.write(f"Cancelled: {count}")
        else:
            for row in (
                rows.values("payload__wave", "status")
                .annotate(n=Count("pk"))
                .order_by("payload__wave", "status")
            ):
                self.stdout.write(
                    f"Wave {row['payload__wave']} {row['status']}: {row['n']}"
                )
