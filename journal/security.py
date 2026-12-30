import base64
import hashlib
import hmac
import ipaddress
import secrets
import time
from datetime import timedelta
from functools import wraps
from urllib.parse import urlsplit

from cryptography.fernet import Fernet
from django.conf import settings
from django.contrib.auth import logout
from django.contrib.auth.decorators import login_required
from django.core.exceptions import PermissionDenied, ValidationError
from django.db import transaction
from django.http import HttpResponse
from django.shortcuts import redirect
from django.utils import timezone

from .models import Throttle


class Headers:
    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        u = request.user
        if u.is_authenticated and u.is_staff:
            age = time.time() - request.session.get("second_factor_at", 0)
            if not u.mfa_secret or age > 8 * 3600:
                logout(request)
        response = self.get_response(request)
        response["Content-Security-Policy"] = (
            "default-src 'self'; object-src 'none'; base-uri 'none'; form-action 'self' https://orcid.org; "
            "frame-ancestors 'none'; img-src 'self' data:; connect-src 'self'"
        )
        response["Permissions-Policy"] = "camera=(), microphone=(), geolocation=(), payment=()"
        response["Cache-Control"] = "private, no-store, no-transform"
        if request.path.startswith(("/account/", "/auth/", "/editor/", "/join/", "/login/", "/submit/")):
            response["X-Robots-Tag"] = "noindex, nofollow"
        if request.path.startswith("/auth/orcid/callback") or (
                request.path.startswith("/account/reset/") and not request.path.endswith("/continue/")):
            response["Referrer-Policy"] = "no-referrer"
        return response


def otp_time():
    return time.time()


def box(purpose):
    raw = hmac.digest(settings.MFA_KEY.encode(), purpose.encode(), "sha256")
    return Fernet(base64.urlsafe_b64encode(raw))


def digest(data):
    return hmac.new(settings.SECRET_KEY.encode(), data.encode(), hashlib.sha256).hexdigest()


def over(bucket, key, limit, seconds):
    """Fixed windows shared by all application processes. Keys are one-way digests."""
    now = timezone.now()
    slot = int(now.timestamp()) // seconds
    ident = digest(f"{bucket}|{key}|{slot}")
    with transaction.atomic():
        entry, _ = Throttle.objects.select_for_update().get_or_create(
            key=ident, defaults={"expires": now + timedelta(seconds=seconds)})
        if entry.count >= limit:
            return True
        entry.count += 1
        entry.save(update_fields=["count"])
    return False


def ip(request):
    """Only a configured, trusted direct peer may supply a client address."""
    try:
        peer = ipaddress.ip_address(request.META.get("REMOTE_ADDR", ""))
    except ValueError:
        return "unknown"
    if any(peer in block for block in settings.TRUSTED_PROXIES):
        try:
            peer = ipaddress.ip_address(request.META.get("HTTP_X_REAL_IP", ""))
        except ValueError:
            pass
    if peer.version == 6:
        return str(ipaddress.ip_network((peer, 64), strict=False))
    return str(peer)


def busy():
    return HttpResponse("Too many attempts. Please wait a few minutes before trying again.",
                        status=429, content_type="text/plain", headers={"Retry-After": "300"})


def staff_required(view):
    @login_required
    @wraps(view)
    def guard(request, *args, **kwargs):
        if not request.user.is_staff or not request.session.get("second_factor_at"):
            raise PermissionDenied
        return view(request, *args, **kwargs)
    return guard


def verified_required(view):
    @login_required
    @wraps(view)
    def guard(request, *args, **kwargs):
        if not request.user.verified:
            if request.method == "POST":
                raise PermissionDenied
            return redirect("identity")
        return view(request, *args, **kwargs)
    return guard


def public_https(value):
    if not value:
        return
    try:
        parsed = urlsplit(value)
        hostname = (parsed.hostname or "").lower()
        if (parsed.scheme != "https" or not hostname or "." not in hostname or parsed.username is not None
                or parsed.password is not None or "\\" in value or parsed.port not in (None, 443)
                or hostname.endswith((".localhost", ".local", ".internal", ".invalid", ".test", ".onion"))
                or "%" in hostname or any(ord(c) < 32 for c in value)):
            raise ValueError
        try:
            ipaddress.ip_address(hostname)
        except ValueError:
            if not hostname.rsplit(".", 1)[-1].isalpha():
                raise ValueError
        else:
            raise ValueError
    except ValueError:
        raise ValidationError("Enter a public HTTPS link with a domain name and no credentials.")
