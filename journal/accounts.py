"""Email-verified registration, ORCID consent and editor two-factor authentication."""
import io
import re
import secrets
import time
from datetime import datetime, timedelta, timezone as dt_timezone
from urllib.parse import urlencode

import httpx
import pyotp
import qrcode
from qrcode.image.svg import SvgPathImage
from django import forms
from django.conf import settings
from django.contrib import messages
from django.contrib.auth import authenticate, login, logout, update_session_auth_hash
from django.contrib.auth.decorators import login_required
from django.contrib.auth.forms import SetPasswordForm, PasswordChangeForm
from django.contrib.auth.tokens import default_token_generator
from django.core.exceptions import PermissionDenied
from django.db import IntegrityError, transaction
from django.db.models import Q
from django.http import HttpResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.utils import timezone
from django.utils.http import url_has_allowed_host_and_scheme
from django.views.decorators.cache import never_cache
from django.views.decorators.debug import sensitive_post_parameters
from django.views.decorators.http import require_GET, require_POST

from .mail import enqueue
from .models import (DomainRequest, Institution, Queue, Researcher, Report, Signature, Comment, SignupTicket)
from .security import box, busy, digest, ip, over, public_https, otp_time

CONSUMER = frozenset("""
gmail.com hotmail.com outlook.com live.com icloud.com yahoo.com yahoo.co.uk outlook.co.nz
gmail.co.uk googlemail.com msn.com me.com protonmail.com proton.me pm.me aol.com qq.com
163.com 126.com foxmail.com yeah.net sina.com mail.com yandex.ru tutanota.com gmx.com
example.com example.org example.net mailinator.com yopmail.com
""".split())


def safe_next(request, value, default="account"):
    if value and value.startswith("/") and url_has_allowed_host_and_scheme(value, {request.get_host()}):
        return value
    return reverse(default)


def page(request, form, title, subtitle, button, *, mode="", **kw):
    return render(request, "journal/form.html", {"form": form, "title": title, "subtitle": subtitle,
                  "button": button, "mode": mode, **kw})


class EmailForm(forms.Form):
    email = forms.EmailField(max_length=254, label="Institutional email",
                             widget=forms.EmailInput(attrs={"autocomplete": "email",
                                                          "placeholder": "name@university.example"}))

    def clean_email(self):
        return self.cleaned_data["email"].strip().lower()


class JoinForm(EmailForm):
    start_identity = forms.BooleanField(required=False, label="Start researcher verification after registration")
    consent = forms.BooleanField(label="I agree to the community terms and privacy notice.")

    def clean_email(self):
        email = super().clean_email()
        domain = email.rsplit("@", 1)[-1]
        if domain in CONSUMER or not re.fullmatch(r"[a-z0-9.-]+\.[a-z]{2,63}", domain):
            raise forms.ValidationError("Use an email issued by your university, research institute or company.")
        return email


class CodeForm(forms.Form):
    code = forms.RegexField(r"^[0-9]{6}$", label="Six-digit code", max_length=6,
                           widget=forms.TextInput(attrs={"autocomplete": "one-time-code", "inputmode": "numeric"}))


class OrganizationForm(forms.Form):
    name = forms.CharField(max_length=180, label="Organization name")
    homepage = forms.URLField(max_length=500, label="Official website", assume_scheme="https",
                              validators=[public_https])


class LoginForm(EmailForm):
    password = forms.CharField(max_length=4096, strip=False, widget=forms.PasswordInput(
        attrs={"autocomplete": "current-password"}))


class IdentityForm(forms.Form):
    name = forms.CharField(max_length=140, label="Full name", widget=forms.TextInput(attrs={"autocomplete": "name"}))
    proof = forms.URLField(label="Public staff or research profile", required=False, validators=[public_https],
                           max_length=500, assume_scheme="https", help_text="Optional. Visible to editors only.")
    consent = forms.BooleanField(label="I agree to publish my name, affiliation and ORCID iD if approved.")


def ticket_for(request):
    code = request.session.get("signup")
    if not code:
        return None
    return SignupTicket.objects.filter(pk=code, created__gt=timezone.now()-timedelta(minutes=15),
                                       attempts__lt=6).first()


def join(request):
    if request.user.is_authenticated:
        return redirect("account")
    form = JoinForm(request.POST or None)
    if request.method == "POST" and form.is_valid():
        email = form.cleaned_data["email"]
        if over("join-ip", ip(request), 25, 3600) or over("join-email", email, 4, 3600):
            return busy()
        number = f"{secrets.randbelow(1000000):06}"
        ticket = SignupTicket(email=email, start_identity=form.cleaned_data["start_identity"])
        ticket.digest = digest(f"{ticket.id}:{number}")
        with transaction.atomic():
            ticket.save()
            enqueue(email, "Verify your email",
                    f"Your OpenPaperVerify code is {number}.\n\nEnter it in the browser where you started registration. "
                    "It expires in 15 minutes. If you did not request it, ignore this email.", category="accounts")
        request.session.cycle_key()
        request.session["signup"] = str(ticket.pk)
        return redirect("verify_email")
    return page(request, form, "Create an account", "Use your university, research institute or company email. "
                "You can verify your researcher identity later.", "Send verification code", mode="join")


@sensitive_post_parameters()
def verify_email(request):
    ticket = ticket_for(request)
    if not ticket:
        messages.info(request, "Start registration again to get a fresh code.")
        return redirect("join")
    if ticket.verified:
        return redirect("complete")
    form = CodeForm(request.POST or None)
    if request.method == "POST" and form.is_valid():
        with transaction.atomic():
            ticket = SignupTicket.objects.select_for_update().get(pk=ticket.pk)
            if ticket.attempts >= 6 or ticket.verified:
                return redirect("join")
            if secrets.compare_digest(digest(f"{ticket.pk}:{form.cleaned_data['code']}"), ticket.digest):
                ticket.verified = True
                ticket.digest = ""
                ticket.save()
                request.session.cycle_key()
                return redirect("complete")
            ticket.attempts += 1
            ticket.save(update_fields=["attempts"])
            form.add_error("code", "That code did not match. Check the latest message and try again.")
    return page(request, form, "Check your inbox", f"We sent a code to {ticket.email}. It expires in 15 minutes.",
                "Verify email", mode="code")


@sensitive_post_parameters()
def complete(request):
    ticket = ticket_for(request)
    if not ticket or not ticket.verified:
        return redirect("join")
    if Researcher.objects.filter(email=ticket.email).exists():
        request.session.pop("signup", None)
        messages.info(request, "This address already has an account. Sign in or reset your password.")
        return redirect("login")
    domain = ticket.email.rsplit("@", 1)[1]
    inst = Institution.objects.filter(pk=domain).first()
    if not inst:
        form = OrganizationForm(request.POST or None)
        if request.method == "POST" and form.is_valid():
            DomainRequest.objects.get_or_create(
                email=ticket.email, status=Queue.PENDING, defaults={"domain": domain, **form.cleaned_data})
            request.session.pop("signup", None)
            ticket.delete()
            return render(request, "journal/notice.html", {"title": "Domain review requested",
                          "text": "An editor will check your organization. Once the domain is approved, "
                                  "you can register using this address. We will email you the decision."})
        return page(request, form, "Verify your organization", f"We have verified your email. The domain {domain} "
                    "needs an editor’s approval before we can open your account.", "Request domain review")
    user = Researcher(email=ticket.email, institution=inst, is_staff=ticket.email == settings.OWNER_EMAIL)
    form = SetPasswordForm(user, request.POST or None)
    if request.method == "POST" and form.is_valid():
        try:
            with transaction.atomic():
                claim = SignupTicket.objects.select_for_update().filter(pk=ticket.pk, verified=True).first()
                if not claim:
                    return redirect("join")
                form.save()
                claim.delete()
        except IntegrityError:
            return redirect("login")
        request.session.pop("signup", None)
        return begin_session(request, user, reverse("identity" if ticket.start_identity else "account"))
    return page(request, form, "Choose a password", f"{ticket.email} has been verified for {inst.name}.",
                "Create account", mode="password")


def begin_session(request, user, destination):
    if user.is_staff:
        request.session.flush()
        request.session["mfa"] = {"user": user.pk, "expires": time.time() + 600, "next": destination,
                                  "proof": user.get_session_auth_hash(), "new": not user.mfa_secret}
        if not user.mfa_secret:
            request.session["setup"] = box("totp").encrypt(pyotp.random_base32().encode()).decode()
        return redirect("mfa")
    login(request, user)
    return redirect(destination)


@sensitive_post_parameters()
def sign_in(request):
    if request.user.is_authenticated:
        return redirect("account")
    form = LoginForm(request.POST or None)
    if request.method == "POST" and form.is_valid():
        email = form.cleaned_data["email"]
        if over("login-ip", ip(request), 55, 600) or over("login-user", email, 12, 600):
            return busy()
        user = authenticate(request, username=email, password=form.cleaned_data["password"])
        if user:
            return begin_session(request, user, safe_next(request, request.GET.get("next")))
        form.add_error(None, "The email or password did not match an active account.")
    return page(request, form, "Welcome back", "Sign in with your institutional email.", "Sign in", mode="login")


@require_POST
def sign_out(request):
    logout(request)
    return redirect("home")


def pending_staff(request):
    stage = request.session.get("mfa") or {}
    if stage.get("expires", 0) <= time.time():
        return None
    user = Researcher.objects.filter(pk=stage["user"], is_active=True, is_staff=True).first()
    if not user or not secrets.compare_digest(user.get_session_auth_hash(), stage["proof"]):
        return None
    return user


@never_cache
@require_GET
def mfa_qr(request):
    user = pending_staff(request)
    secret = request.session.get("setup")
    if not user or user.mfa_secret or not secret:
        raise PermissionDenied
    seed = box("totp").decrypt(secret.encode()).decode()
    uri = pyotp.TOTP(seed).provisioning_uri(name=user.email, issuer_name="OpenPaperVerify")
    picture = qrcode.make(uri, image_factory=SvgPathImage, border=3)
    buffer = io.BytesIO()
    picture.save(buffer)
    return HttpResponse(buffer.getvalue(), content_type="image/svg+xml")


@sensitive_post_parameters()
def mfa(request):
    user = pending_staff(request)
    if not user:
        return redirect("login")
    stage = request.session["mfa"]
    setup = request.session.get("setup")
    if bool(user.mfa_secret) == bool(setup):
        return redirect("login")
    cipher = setup or user.mfa_secret
    seed = box("totp").decrypt(cipher.encode()).decode()
    form = forms.Form(request.POST or None)
    form.fields["code"] = forms.CharField(label="Authenticator code" if setup else "Authenticator or recovery code",
        max_length=32, widget=forms.TextInput(attrs={"autocomplete": "one-time-code"}))
    if request.method == "POST" and form.is_valid():
        if over("second-factor", str(user.pk), 8, 600):
            return busy()
        value = form.cleaned_data["code"].replace(" ", "").replace("-", "").upper()
        slot = int(otp_time()) // 30
        new_codes = []
        with transaction.atomic():
            user = Researcher.objects.select_for_update().get(pk=user.pk)
            if not user.is_staff or not user.is_active or user.mfa_secret != ("" if setup else cipher):
                raise PermissionDenied
            if not secrets.compare_digest(stage["proof"], user.get_session_auth_hash()):
                raise PermissionDenied
            matched = next((t for t in [slot, slot - 1, slot + 1]
                            if t > user.mfa_last and value.isascii() and
                            secrets.compare_digest(pyotp.TOTP(seed).at(t * 30), value)), None)
            if matched is not None:
                user.mfa_last = matched
                if setup:
                    user.mfa_secret = setup
                    new_codes = [secrets.token_hex(8).upper() for _ in range(8)]
                    user.recovery_hashes = [digest(f"recovery:{user.pk}:{v}") for v in new_codes]
            elif not setup and digest(f"recovery:{user.pk}:{value}") in user.recovery_hashes:
                user.recovery_hashes.remove(digest(f"recovery:{user.pk}:{value}"))
                messages.warning(request, "Recovery code used. Keep your remaining codes safe.")
            else:
                form.add_error("code", "Invalid or already used. Check your authenticator and try the next code.")
            if not form.errors:
                user.save(update_fields=["mfa_last", "mfa_secret", "recovery_hashes"])
                request.session.flush()
                login(request, user)
                request.session["second_factor_at"] = int(time.time())
                if new_codes:
                    return render(request, "journal/notice.html", {"title": "Save these recovery codes",
                        "text": "Store them in a password manager. Each works once and this is the only time they are shown.",
                        "codes": new_codes, "next": stage["next"]})
                return redirect(stage["next"])
    title = "Set up two-factor sign-in" if setup else "Confirm your sign-in"
    copy = ("Scan the QR code in your authenticator app and enter the six digits." if setup else
            "Use your authenticator or one of the recovery codes saved during setup.")
    return page(request, form, title, copy, "Continue", mode="mfa", seed=seed if setup else None)


def forgot(request):
    form = EmailForm(request.POST or None)
    if request.method == "POST" and form.is_valid():
        email = form.cleaned_data["email"]
        if over("reset-ip", ip(request), 12, 3600) or over("reset-email", email, 3, 3600):
            return busy()
        user = Researcher.objects.filter(email=email, is_active=True).first()
        if user:
            link = reverse("reset", args=[user.public_id, default_token_generator.make_token(user)])
            enqueue(email, "Reset your password", "This link expires in one hour. If you did not request a "
                    "password reset, ignore this message.", link=settings.ORIGIN + link,
                    action="Choose a new password", category="accounts")
        return render(request, "journal/notice.html", {"title": "Check your email",
                      "text": "If an account exists for this address, a password reset link is on its way."})
    return page(request, form, "Reset your password", "We’ll send a password reset link to your institutional email.",
                "Send reset link", mode="forgot")


@sensitive_post_parameters()
def reset(request, public_id, token):
    user = get_object_or_404(Researcher, public_id=public_id, is_active=True)
    if token != "continue" and default_token_generator.check_token(user, token):
        request.session["reset_token"] = token
        return redirect("reset", public_id=public_id, token="continue")
    if token != "continue" or not default_token_generator.check_token(user, request.session.get("reset_token", "")):
        messages.error(request, "This reset link is invalid or expired. Request a new one.")
        return redirect("forgot")
    form = SetPasswordForm(user, request.POST or None)
    if request.method == "POST" and form.is_valid():
        form.save()
        logout(request)
        messages.success(request, "Your password was updated. Sign in again.")
        return redirect("login")
    return page(request, form, "Choose a new password", "Your other sessions will end.", "Save password")


@login_required
@sensitive_post_parameters()
def password_change(request):
    form = PasswordChangeForm(request.user, request.POST or None)
    if request.method == "POST" and form.is_valid():
        user = form.save()
        update_session_auth_hash(request, user)
        messages.success(request, "Password changed.")
        return redirect("account")
    return page(request, form, "Change password", "Use a unique password of at least ten characters.", "Save password")


@login_required
def account(request):
    signatures = Signature.objects.filter(person=request.user).select_related("report__paper").prefetch_related(
        "report__contributions").order_by("-report__updated")
    discussions = Comment.objects.filter(person=request.user, removed=False, report__stage="public").select_related(
        "report__paper").order_by("-created")
    drafts = request.user.drafts.select_related("paper").defer("content")
    return render(request, "journal/account.html", {"signatures": signatures, "discussions": discussions, "drafts": drafts,
                                                   "owner": request.user.email == settings.OWNER_EMAIL})


@login_required
def identity(request):
    u = request.user
    form = IdentityForm(request.POST or None, initial={"name": u.name, "proof": u.proof})
    if request.method == "POST" and form.is_valid():
        with transaction.atomic():
            locked = Researcher.objects.select_for_update().get(pk=u.pk)
            if not locked.orcid or locked.identity in (Queue.PENDING, Queue.APPROVED):
                raise PermissionDenied
            locked.name = form.cleaned_data["name"]
            locked.proof = form.cleaned_data["proof"]
            locked.consent_at = timezone.now()
            locked.identity = Queue.PENDING
            locked.review_note = ""
            locked.save()
        messages.success(request, "Your identity is in the editorial queue.")
        return redirect("identity")
    return render(request, "journal/identity.html", {"form": form})


def callback_url():
    return settings.ORIGIN + reverse("orcid_callback")


@login_required
@require_POST
def orcid_begin(request):
    if request.user.orcid:
        return redirect("identity")
    if not settings.ORCID_CLIENT_ID:
        messages.info(request, "The live ORCID connection is disabled in this local preview.")
        return redirect("identity")
    state = secrets.token_urlsafe(32)
    request.session["orcid_state"] = [state, int(time.time()), request.user.pk]
    return redirect("https://orcid.org/oauth/authorize?" + urlencode({
        "client_id": settings.ORCID_CLIENT_ID, "response_type": "code", "scope": "/authenticate",
        "redirect_uri": callback_url(), "state": state, "show_login": "true",
    }))


def valid_orcid(value):
    if not re.fullmatch(r"\d{4}-\d{4}-\d{4}-\d{3}[\dX]", value, re.ASCII):
        return False
    check = 0
    for digit in value.replace("-", "")[:15]:
        check = (check + int(digit)) * 2
    return "0123456789X"[(12 - check % 11) % 11] == value[-1]


@require_GET
@never_cache
def orcid_callback(request):
    if not request.user.is_authenticated:
        return redirect("login")
    state = request.session.pop("orcid_state", None)
    given = request.GET.get("state", "")
    code = request.GET.get("code", "")
    if (not state or not given.isascii() or not secrets.compare_digest(state[0], given)
            or state[1] < time.time() - 900 or state[2] != request.user.pk or not code
            or request.user.orcid or request.GET.get("error") or not settings.ORCID_CLIENT_ID):
        messages.warning(request, "ORCID authorization was cancelled or expired. Please connect again.")
        return redirect("identity")
    try:
        result = httpx.post("https://orcid.org/oauth/token", headers={"Accept": "application/json"},
                            data={"client_id": settings.ORCID_CLIENT_ID, "client_secret": settings.ORCID_SECRET,
                                  "grant_type": "authorization_code", "redirect_uri": callback_url(),
                                  "code": code}, timeout=12)
        result.raise_for_status()
        identifier = str(result.json().get("orcid", ""))
        if not valid_orcid(identifier):
            raise ValueError
        with transaction.atomic():
            if Researcher.objects.filter(pk=request.user.pk, orcid__isnull=True).update(orcid=identifier):
                messages.success(request, "ORCID connected. Confirm the details for your public profile.")
    except IntegrityError:
        messages.error(request, "This iD is linked to another account. Please contact the editorial team.")
    except (httpx.HTTPError, ValueError, AttributeError):
        messages.error(request, "ORCID could not confirm this connection. Please try again.")
    return redirect("identity")
