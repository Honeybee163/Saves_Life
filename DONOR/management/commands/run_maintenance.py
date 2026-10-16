from django.core.management.base import BaseCommand

from DONOR.views.matching import run_housekeeping


class Command(BaseCommand):
    help = (
        "Expire blood requests nobody answered in time, restore donors whose "
        "rest period is over and email them 'you can donate again'. "
        "Safe to run as often as you like (e.g. hourly from cron)."
    )

    def handle(self, *args, **options):
        result = run_housekeeping()
        self.stdout.write(
            self.style.SUCCESS(
                f"Expired {result['needs_expired']} request(s), "
                f"restored {result['donors_restored']} donor(s), "
                f"sent {result['cooldown_reminders_sent']} reminder email(s)."
            )
        )
