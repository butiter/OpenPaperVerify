"""Editorial review requires a staff account with a second factor and an independent decision."""
from django.conf import settings
from django.contrib import messages
from django.core.exceptions import PermissionDenied
from django.db import transaction
from django.http import Http404
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.utils import timezone
from django.views.decorators.http import require_POST

from .mail import enqueue, notice
from .models import Comment, Decision, DomainRequest, Institution, MailJob, Queue, Report, Researcher, Stage
from .reports import library, participants
from .security import staff_required


@staff_required
def editor(request):
    owner = request.user.email == settings.OWNER_EMAIL
    return render(request, "journal/editor.html", {
        "owner": owner,
        "people": Researcher.objects.select_related("institution").filter(identity=Queue.PENDING).order_by("created"),
        "domains": DomainRequest.objects.filter(status=Queue.PENDING).order_by("created"),
        "reports": library().filter(stage=Stage.PENDING).order_by("submitted"),
        "responses": Comment.objects.filter(response=True, status=Queue.PENDING, removed=False,
                                      report__stage=Stage.PUBLIC).select_related("report__paper", "person"),
        "staff": Researcher.objects.filter(is_staff=True).order_by("created") if owner else [],
        "failed_mail": MailJob.objects.filter(attempts__gte=7).count(),
        "log": Decision.objects.select_related("actor").order_by("-created")[:12] if owner else [],
    })


def action(request):
    choice = request.POST.get("verdict")
    note = request.POST.get("note", "").strip()[:1200]
    if choice not in ("approve", "return") or (choice == "return" and not note):
        return None, "Enter a reason when returning a submission."
    if choice == "approve" and request.POST.get("checked") != "yes":
        return None, "Complete the evidence check before approval."
    return choice == "approve", note


@staff_required
@require_POST
@transaction.atomic
def review(request, kind, key):
    ok, note = action(request)
    if ok is None:
        messages.error(request, note)
        return redirect("editor")
    decision = Queue.APPROVED if ok else Queue.RETURNED
    u = request.user
    if kind == "domain":
        obj = get_object_or_404(DomainRequest.objects.select_for_update(), pk=key, status=Queue.PENDING)
        if obj.email == u.email:
            raise PermissionDenied
        if ok:
            Institution.objects.get_or_create(domain=obj.domain, defaults={"name": obj.name, "homepage": obj.homepage})
            waiting = list(DomainRequest.objects.filter(status=Queue.PENDING, domain=obj.domain))
        else:
            waiting = [obj]
        for req in waiting:
            req.status = decision
            req.save(update_fields=["status"])
            enqueue(req.email, "Organization domain reviewed",
                    ("Your organization has been approved. You can now register with this address." if ok else
                     "We could not approve this domain. " + note), category="accounts",
                    link=settings.ORIGIN + reverse("join"), action="Open registration")
    elif kind == "identity":
        obj = get_object_or_404(Researcher.objects.select_for_update(), pk=key, identity=Queue.PENDING)
        if obj == u or not obj.orcid or not obj.consent_at or not obj.is_active:
            raise PermissionDenied
        if obj.institution_id != obj.email.rsplit("@", 1)[-1]:
            raise PermissionDenied
        obj.identity = decision
        obj.review_note = note
        obj.reviewed_at = timezone.now()
        obj.save(update_fields=["identity", "review_note", "reviewed_at"])
        notice(obj, "Researcher profile reviewed", ("Your public profile is now verified. "
            "You can submit reports, sign contributions and comment." if ok else "Please update your profile. " + note),
               reverse("identity"), "View verification")
    elif kind == "report":
        obj = get_object_or_404(Report.objects.select_for_update(), pk=key, stage=Stage.PENDING)
        if u.pk in participants(obj) or (u.orcid and u.orcid in obj.paper.author_ids):
            raise PermissionDenied
        if request.POST.get("revision") != str(obj.revision):
            messages.warning(request, "This version is out of date. Review the latest report.")
            return redirect(obj)
        if ok:
            signatures = list(obj.signatures.select_related("person"))
            if obj.is_verification and not obj.contributions.exists():
                raise PermissionDenied
            if (not all(s.signed_at and s.person.verified for s in signatures)
                    or not any(s.person_id == obj.lead_id for s in signatures)):
                raise PermissionDenied
            checks = ["publication", "independent",
                      "code" if obj.code_url else "accept_missing_code",
                      "outputs" if obj.results_url else "accept_missing_outputs"]
            if not all(request.POST.get(field) == "yes" for field in checks):
                messages.error(request, "Check the source, conflicts, available evidence and any missing links.")
                return redirect(obj)
        obj.stage = Stage.PUBLIC if ok else Stage.RETURNED
        obj.review_note = note
        obj.published = timezone.now() if ok else None
        obj.save()
        for sig in obj.signatures.select_related("person"):
            notice(sig.person, "Verification published" if ok else "Revision requested",
                f"Your verification of “{obj.paper.title}” is now public." if ok else f"Changes requested for “{obj.paper.title}”.\n\n{note}",
                obj.get_absolute_url(), "View report")
    elif kind == "response":
        obj = get_object_or_404(Comment.objects.select_for_update(), pk=key, response=True, removed=False,
                               status=Queue.PENDING, report__stage=Stage.PUBLIC)
        if obj.person_id == u.pk or u.pk in participants(obj.report) or (ok and not obj.person.verified):
            raise PermissionDenied
        obj.status = decision
        obj.note = note
        obj.save(update_fields=["status", "note"])
        notice(obj.person, "Author response reviewed", "The response has been published." if ok else note)
    else:
        raise Http404
    Decision.objects.create(actor=u, target=f"{kind}/{key}", action=decision, reason=note)
    messages.success(request, "Approved." if ok else "Returned with your note.")
    return redirect("editor")


@staff_required
@require_POST
@transaction.atomic
def team(request):
    if request.user.email != settings.OWNER_EMAIL:
        raise PermissionDenied
    person = Researcher.objects.select_for_update().filter(email=request.POST.get("email", "").strip().lower()).first()
    enable = request.POST.get("change")
    if not person or person == request.user or enable not in ("appoint", "remove"):
        messages.error(request, "Choose another account by its full institutional address.")
        return redirect("editor")
    # A host-appointed editor may not yet have a public researcher profile.
    # The owner must still be able to end that person's editorial access.
    if enable == "appoint" and not person.verified:
        messages.error(request, "New appointments require a verified researcher profile.")
        return redirect("editor")
    if (enable == "appoint") == person.is_staff:
        messages.info(request, "The account already has this role.")
        return redirect("editor")
    person.is_staff = enable == "appoint"
    person.save(update_fields=["is_staff"])
    Decision.objects.create(actor=request.user, target=f"editor/{person.pk}", action=enable)
    notice(person, "Editorial role changed", "You have been appointed as an editor. Sign in again to set up "
           "two-factor authentication." if person.is_staff else "Your editorial access has ended.")
    messages.success(request, "Editorial roles updated.")
    return redirect("editor")
