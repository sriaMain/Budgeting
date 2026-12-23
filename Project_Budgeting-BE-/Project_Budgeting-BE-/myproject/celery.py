import os
from celery import Celery

os.environ.setdefault('DJANGO_SETTINGS_MODULE', 'myproject.settings')

app = Celery('myproject')
app.config_from_object('django.conf:settings', namespace='CELERY')
app.autodiscover_tasks()

# Celery Beat Schedule for periodic tasks
app.conf.beat_schedule = {
    'check-running-timers-every-minute': {
        'task': 'Project.tasks.check_running_timers',
        'schedule': 60.0,  # Run every 60 seconds
    },
    # Ended resource assignments -> Completed; milestones follow their resources.
    'auto-update-resource-and-milestone-statuses': {
        'task': 'Project.tasks.auto_update_statuses',
        'schedule': 3600.0,  # hourly
    },
    # Pull employees from AIRA HRMS (replaces the old Refresh button).
    'sync-hrms-employees': {
        'task': 'hrms_integration.tasks.sync_hrms_employees',
        'schedule': float(os.environ.get('HRMS_AUTO_SYNC_EVERY_SECONDS', 900)),  # default every 15 min
    },
    # Tasks past their due date and time: mark overdue, notify in-app and email the
    # assignee once per overdue event, then follow-up reminders on the
    # TASK_OVERDUE_REMINDER_* schedule (Project/overdue.py).
    'check-overdue-tasks': {
        'task': 'Project.tasks.check_overdue_tasks',
        'schedule': float(os.environ.get('TASK_OVERDUE_CHECK_EVERY_SECONDS', 300)),  # default every 5 min
    },
}