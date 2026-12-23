"""
python manage.py check_overdue_tasks [--every SECONDS]

Marks tasks past their due date and time as overdue and sends the assignee's in-app notification
and email (Project/overdue.py). Celery Beat runs the same check every few minutes in production
(myproject/celery.py); use this where Beat isn't running - once from cron / Task Scheduler, or with
--every to keep checking. Safe to run alongside Beat: nothing is notified twice.
"""

import time

from django.core.management.base import BaseCommand

from Project.overdue import check_overdue_tasks


class Command(BaseCommand):
    help = "Mark overdue tasks and notify their assignees (in-app and email), once per overdue event."

    def add_arguments(self, parser):
        parser.add_argument(
            "--every", type=int, default=0, metavar="SECONDS",
            help="Keep running, checking every SECONDS (at least 30). Default: check once and exit.",
        )

    def handle(self, *args, **options):
        every = options["every"]
        if every and every < 30:
            every = 30
        while True:
            summary = check_overdue_tasks()
            self.stdout.write(", ".join(f"{key}: {value}" for key, value in summary.items()))
            if not every:
                return
            time.sleep(every)
