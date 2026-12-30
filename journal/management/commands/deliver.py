import time
from datetime import timedelta
from django.conf import settings
from django.contrib.sessions.models import Session
from django.core.management.base import BaseCommand
from django.db import close_old_connections
from django.utils import timezone
from journal.mail import send_next
from journal.models import MailJob, SignupTicket, Throttle


class Command(BaseCommand):
    help = "Deliver user-requested transactional email and expire short-lived application data."

    def handle(self, *args, **options):
        if not settings.LIVE:
            raise RuntimeError("The mail worker runs only in production.")
        cleanup_at = 0
        while True:
            close_old_connections()
            if time.monotonic() >= cleanup_at:
                now = timezone.now()
                Session.objects.filter(expire_date__lt=now).delete()
                SignupTicket.objects.filter(created__lt=now - timedelta(hours=1)).delete()
                Throttle.objects.filter(expires__lt=now).delete()
                MailJob.objects.filter(created__lt=now - timedelta(hours=24)).delete()
                cleanup_at = time.monotonic() + 1800
            time.sleep(0.8 if send_next() else 3)
