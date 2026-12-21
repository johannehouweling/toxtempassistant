import json

from django.contrib.auth import get_user_model
from django.core.management.base import BaseCommand, CommandError, CommandParser
from django.db import transaction

from toxtempass.models import Question, QuestionSet
from toxtempass.views import create_questionset_from_json


class Command(BaseCommand):
    help = "Create a QuestionSet from a ToxTemp_<label>.json file."

    def add_arguments(self, parser: CommandParser) -> None:
        """Add the command's options."""
        parser.add_argument(
            "--label",
            required=True,
            help="Label matching the JSON filename: ToxTemp_<label>.json",
        )
        parser.add_argument(
            "--user-email",
            dest="user_email",
            help="Email of the user recorded as created_by. "
            "Defaults to the first superuser.",
        )
        parser.add_argument(
            "--if-missing",
            action="store_true",
            help="Skip if the set has its questions already; with no superuser, "
            "record no creator. For the start script.",
        )
        parser.add_argument(
            "--current",
            action="store_true",
            help="Offer only this set for new ToxTemps; existing ones keep theirs.",
        )
        parser.add_argument(
            "--display-name",
            dest="display_name",
            help="The name shown for the set.",
        )

    def handle(self, *args: object, **options: object) -> None:
        """Load ToxTemp_<label>.json as a question set."""
        label = options["label"]
        user_email = options.get("user_email")
        if options["if_missing"] and Question.objects.filter(
            subsection__section__question_set__label=label
        ).exists():
            offered = QuestionSet.objects.filter(is_visible=True).order_by("label")
            self.stdout.write(
                f"QuestionSet '{label}' exists already; nothing to do. Offered for "
                f"new ToxTemps: {', '.join(str(q.label) for q in offered) or 'none'}."
            )
            return

        UserModel = get_user_model()

        if user_email:
            try:
                user = UserModel.objects.get(email=user_email)
            except UserModel.DoesNotExist:
                raise CommandError(f"User with email '{user_email}' does not exist")
        else:
            user = UserModel.objects.filter(is_superuser=True).first()
            if user is None and not options["if_missing"]:
                raise CommandError(
                    "No superuser found. Provide one with --user-email."
                )

        try:
            with transaction.atomic():
                questionset = create_questionset_from_json(
                    label=label, created_by=user
                )
                if options["display_name"]:
                    questionset.display_name = options["display_name"]
                    questionset.save(update_fields=["display_name"])
                if options["current"]:
                    QuestionSet.objects.exclude(pk=questionset.pk).update(
                        is_visible=False
                    )
                    QuestionSet.objects.filter(pk=questionset.pk).update(
                        is_visible=True
                    )
        except FileNotFoundError as exc:
            raise CommandError(str(exc))
        except json.JSONDecodeError as exc:
            raise CommandError(f"JSON parse error: {exc}")
        except ValueError as exc:
            raise CommandError(str(exc))

        self.stdout.write(
            self.style.SUCCESS(
                f"QuestionSet '{questionset.label}' successfully created."
            )
        )
