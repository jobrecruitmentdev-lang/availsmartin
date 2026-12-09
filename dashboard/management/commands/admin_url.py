from django.core.exceptions import ValidationError
from django.core.management.base import BaseCommand, CommandError

from dashboard.portal_config import get_active_admin_slug, update_admin_portal_slug


class Command(BaseCommand):
    help = "Inspect or update the dynamic admin portal URL slug (emergency SSH recovery)."

    def add_arguments(self, parser):
        parser.add_argument(
            '--show',
            action='store_true',
            help='Print the currently active admin portal URL path.',
        )
        parser.add_argument(
            '--set',
            dest='new_slug',
            type=str,
            help='Set a new active admin portal URL slug (e.g. --set access).',
        )

    def handle(self, *args, **options):
        new_slug = options.get('new_slug')
        show = options.get('show')

        if not new_slug:
            current = get_active_admin_slug()
            self.stdout.write(self.style.SUCCESS(f"Active admin portal path: /{current}/"))
            if not show:
                self.stdout.write("Tip: pass --set <slug> to update it.")
            return

        try:
            _, old_slug, validated = update_admin_portal_slug(new_slug, user=None, ip_address=None)
        except ValidationError as exc:
            raise CommandError("; ".join(exc.messages))

        self.stdout.write(
            self.style.SUCCESS(
                f"Admin portal URL updated: /{old_slug}/ -> /{validated}/. "
                f"Old path /{old_slug}/ now returns 404."
            )
        )
