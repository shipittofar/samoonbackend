"""Look up branch addresses in the other language now (normally a daily job).

    manage.py fill_branch_addresses
"""
from django.core.management.base import BaseCommand

from tenants.services.branch_address import fill_due_lines


class Command(BaseCommand):
    help = "Fill the Persian / English street line of branches from their map pin."

    def add_arguments(self, parser):
        parser.add_argument("--limit", type=int, default=1000)

    def handle(self, *args, **options):
        self.stdout.write(f"Filled {fill_due_lines(limit=options['limit'])} branch address(es).")
