import json
import time
from datetime import timedelta
import httpx
from cryptography.fernet import InvalidToken
from django.conf import settings
from django.core.mail import send_mail
from django.db import transaction
from django.template.loader import render_to_string
from django.urls import reverse
from django.utils import timezone

from .models import MailJob
from .security import box


def enqueue(to, subject, message, *, link="", action="", category="reports"):
    sender = settings.DEFAULT_FROM_EMAIL if category == "accounts" else settings.REPORT_FROM_EMAIL
    if link and not link.startswith(settings.ORIGIN + "/"):
        raise ValueError("Only first-party email links are allowed.")
    text = message + (f"\n\n{action}: {link}" if link else "") + "\n\nOpenPaperVerify\n" + settings.ORIGIN
    html = render_to_string("journal/email.html", {"subject": subject, "message": message, "link": link, "action": action, "site_origin": settings.ORIGIN})
    if not settings.LIVE:
        return send_mail(subject, text, sender, [to], html_message=html)
    payload = {"from": sender, "to": [to], "subject": subject, "text": text, "html": html,
               "reply_to": settings.SITE_CONTACT if category == "accounts" else settings.EDITOR_CONTACT}
    cipher = box("mail").encrypt(json.dumps(payload).encode()).decode()
    return MailJob.objects.create(payload=cipher, category=category)


def notice(member, subject, text, path=None, action="View my account"):
    return enqueue(member.email, subject, text, link=settings.ORIGIN + (path or reverse("account")), action=action)


def send_next():
    """Claim a job, release locks before network I/O, then use a stable idempotency key."""
    now = timezone.now()
    with transaction.atomic():
        jobs = MailJob.objects.select_for_update(skip_locked=True).filter(due__lte=now, attempts__lt=7)
        job = jobs.order_by("due").first()
        if not job:
            return False
        if job.created < now - timedelta(minutes=14 if job.category == "accounts" else 720):
            job.delete()
            return True
        job.attempts += 1
        job.due = now + timedelta(seconds=max(30, 4 ** job.attempts))
        job.save(update_fields=["attempts", "due"])
    try:
        payload = json.loads(box("mail").decrypt(job.payload.encode()))
        response = httpx.post("https://api.resend.com/emails", json=payload, timeout=12,
                              headers={"Authorization": "Bearer " + settings.MAIL_KEY,
                                       "Idempotency-Key": f"opv-{job.pk}", "User-Agent": "OpenPaperVerify/1.0"})
        status = response.status_code
    except httpx.HTTPError:
        status = 599
    except (InvalidToken, ValueError):
        status = 498
    if 200 <= status < 300:
        job.delete()
    else:
        fields = {"last_status": status}
        if 400 <= status < 500 and status not in (408, 409, 429):
            fields["attempts"] = 7
        MailJob.objects.filter(pk=job.pk).update(**fields)
        print("Transactional mail delivery failed", status, flush=True)
    return True
