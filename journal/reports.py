import json
import uuid
from urllib.parse import urlencode
from django.conf import settings
from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.core.exceptions import PermissionDenied, ValidationError
from django.core.paginator import Paginator
from django.db import transaction
from django.db.models import Exists, OuterRef, Q, Prefetch
from django.http import Http404, HttpResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.utils import timezone
from django.views.decorators.http import require_GET, require_POST

from .evidence import publication
from .contributions import MAX_CONTRIBUTIONS, contribution_set, row_initial
from .forms import CommentForm, DoiForm, ReportForm
from .mail import notice
from .models import (Comment, Contribution, Decision, Draft, Finding, Kind, Method, Outcome, Paper,
                     Queue, Report, Researcher, Signature, Stage)
from .security import box, busy, ip, over, verified_required


def library():
    return Report.objects.select_related("paper", "lead", "lead__institution").prefetch_related(
        "contributions",
        Prefetch("signatures", queryset=Signature.objects.select_related("person", "person__institution")))


def published():
    return library().filter(stage=Stage.PUBLIC)


def home(request):
    return render(request, "journal/home.html", {"reports": published()[:5], "canonical": "/"})


def reports(request):
    q = request.GET.get("q", "").replace("\x00", "").strip()[:255]
    # Old register links keep working, but all new filters describe a single contribution.
    method = request.GET.get("method", request.GET.get("kind", ""))
    legacy = request.GET.get("finding", "")
    outcome = request.GET.get("outcome", {"confirmed": "successful", "not_reproduced": "unsuccessful"}.get(legacy, legacy))
    if method not in Method.values:
        method = ""
    if outcome not in Outcome.values:
        outcome = ""
    qs = published()
    result, problem = None, ""
    if method or outcome:
        matching = Contribution.objects.filter(report_id=OuterRef("pk"))
        earlier = ~Q(kind=Kind.VERIFICATION)
        if method:
            matching = matching.filter(**{method + "__isnull": False})
            earlier &= Q(kind=method)
        if outcome:
            matching = matching.filter(outcome=outcome)
            earlier &= Q(kind=Kind.REPRODUCTION, finding={
                "successful": Finding.CONFIRMED, "partial": Finding.PARTIAL, "unsuccessful": Finding.FAILED
            }.get(outcome, ""))
        qs = qs.filter(Exists(matching) | earlier)
    elif legacy in Finding.values:
        qs = qs.filter(finding=legacy)
    if q:
        if q.lower().startswith(("10.", "doi:", "https://doi.org/", "http://doi.org/", "https://dx.doi.org/")):
            if over("public-doi", ip(request), 35, 600):
                return busy()
            try:
                result = publication(q)
                qs = qs.filter(paper__doi=result.doi)
            except ValidationError as exc:
                problem = exc.messages[0]
                qs = qs.none()
        else:
            identifier = q.removeprefix("https://orcid.org/").rstrip("/").upper()
            qs = qs.filter(Q(paper__title__icontains=q) | Q(paper__authors__icontains=q) |
                           Q(paper__venue__icontains=q) | Q(paper__doi__icontains=q) |
                           Q(signatures__person__name__icontains=q) | Q(signatures__person__orcid__icontains=identifier or q) |
                           Q(target__icontains=q) | Q(contributions__summary__icontains=q)).distinct()
    page = Paginator(qs, 12).get_page(request.GET.get("page"))
    return render(request, "journal/reports.html", {"q": q, "method": method, "outcome": outcome,
                  "outcomes": Outcome.choices, "methods": Method.choices, "section": "reports",
                  "page": page, "result": result, "problem": problem, "canonical": reverse("reports")})


def paper(request, pk):
    item = get_object_or_404(
        Paper.objects.filter(reports__stage=Stage.PUBLIC).distinct(), pk=pk)
    return render(request, "journal/paper.html", {"paper": item, "reports": published().filter(paper=item),
                  "canonical": item.get_absolute_url(), "section": "reports"})


def profile(request, public_id):
    person = get_object_or_404(Researcher.objects.select_related("institution"), public_id=public_id,
                               identity=Queue.APPROVED, is_active=True)
    if not person.verified:
        raise Http404
    return render(request, "journal/profile.html", {"person": person, "reports": published().filter(
        signatures__person=person, signatures__signed_at__isnull=False), "canonical": person.get_absolute_url()})


def submit(request):
    if not request.user.is_authenticated or not request.user.verified:
        if request.method == "POST":
            raise PermissionDenied
        return render(request, "journal/submit_intro.html")
    form = DoiForm(request.POST or None, initial={"doi": request.GET.get("doi", "")[:255]})
    if request.method == "POST" and form.is_valid():
        if over("doi-lookup", str(request.user.pk), 40, 600):
            return busy()
        try:
            item = publication(form.cleaned_data["doi"], create=True)
        except ValidationError as err:
            form.add_error("doi", err)
        else:
            return redirect("compose", paper_id=item.pk, kind=Kind.VERIFICATION)
    return render(request, "journal/lookup.html", {"form": form})


@login_required
@require_POST
def discard(request, stamp):
    if request.POST.get("confirm") != "yes":
        raise PermissionDenied
    removed, _ = Draft.objects.filter(owner=request.user, stamp=stamp).delete()
    if not removed:
        raise Http404
    messages.success(request, "Your private draft was deleted.")
    return redirect("account")


def draft_box(user, paper, kind, previous):
    return box(f"draft/{user.pk}/{paper.pk}/{kind}/{previous.pk if previous else 'new'}")


def stale(request, current):
    return request.POST.get("draft_stamp", "") != (str(current.stamp) if current else "")


CHANGED = ("This draft changed in another tab. Your inputs are still shown below. "
           "Copy any changes you need, then reopen the draft from your account.")


def repeated(candidates, report, rows, others, original_author):
    """A second contribution or different evidence must not be lost to the first title match."""
    if not report.is_verification:
        return candidates.first()
    wanted = [row_initial(row) for row in rows]
    authors = [report.lead_id] + [person.pk for person in others]
    for prior in candidates.filter(code_url=report.code_url, results_url=report.results_url,
                                   code_version=report.code_version, results_version=report.results_version,
                                   notes=report.notes).prefetch_related("signatures", "contributions"):
        signatures = list(prior.signatures.all())
        if ([s.person_id for s in signatures] == authors and signatures[0].original_author == original_author
                and [row_initial(row) for row in prior.contributions.all()] == wanted):
            return prior
    return None


@verified_required
def compose(request, paper_id=None, kind=None, report_id=None):
    u = request.user
    before = None
    initial = {}
    if report_id:
        before = get_object_or_404(Report, pk=report_id, lead=u, stage=Stage.RETURNED)
        paper_id, kind = before.paper_id, before.kind
        initial = {"coauthors": ", ".join(s.person.orcid for s in before.signatures.exclude(person=u).select_related("person")),
                   "original_author": before.signatures.filter(person=u, original_author=True).exists()}
    if kind not in Kind.values:
        raise Http404
    item = get_object_or_404(Paper, pk=paper_id)
    slot = dict(owner=u, paper=item, kind=kind, previous=before)
    saved = Draft.objects.filter(**slot).first()
    # Keep a prior draft at its original encryption scope. Fresh visits use one editor.
    if not before and not saved and kind != Kind.VERIFICATION and request.method == "GET":
        kind = slot["kind"] = Kind.VERIFICATION
        saved = Draft.objects.filter(**slot).first()
    if request.method == "GET" and saved:
        initial.update(json.loads(draft_box(u, item, kind, before).decrypt(saved.content.encode())))
    post = request.POST if request.method == "POST" else None
    intent = request.POST.get("intent", "submit")
    adjust = intent == "add" or intent.startswith("remove-")
    unified = kind == Kind.VERIFICATION
    entries = None
    active = 0
    if unified:
        seeds = initial.pop("contributions", None)
        if before and post is None and seeds is None:
            seeds = [row_initial(row) for row in before.contributions.all()]
        entries = contribution_set(post, seeds, incomplete=adjust or intent == "save")
    candidate = before or Report(paper=item, lead=u, kind=kind)
    form = ReportForm(post, user=u, kind=kind, paper=item, instance=candidate, initial=initial)
    def editor_url():
        return reverse("revise", args=[report_id]) if before else reverse("compose", args=[item.pk, kind])

    def display(**extra):
        return render(request, "journal/compose.html", {"paper": item, "form": form, "kind": kind,
                      "previous": before, "saved": saved, "entries": entries, "active": active,
                      "max_rows": MAX_CONTRIBUTIONS, "editor_url": editor_url(),
                      "stamp": request.POST.get("draft_stamp", "") if request.method == "POST"
                      else (str(saved.stamp) if saved else ""), **extra})

    if request.method != "POST":
        return display()
    if stale(request, saved) or (before and post.get("revision") != str(before.revision)):
        return display(conflict=CHANGED)
    if intent == "save" or (adjust and unified):
        if not adjust and over("draft", str(u.pk), 100, 3600):
            return busy()
        values = {k: request.POST.get(k, "") for k in form.fields if k not in ("attest", "original_author")}
        if any(len(v) > (getattr(form.fields[k], "max_length", None) or 128) + v.count("\r\n") for k, v in values.items()):
            form.add_error(None, "One or more fields are too long. Shorten them before saving.")
            return display()
        values["original_author"] = bool(request.POST.get("original_author") or u.orcid in item.author_ids)
        if unified:
            if not entries.is_valid():
                return display()
            values["contributions"] = entries.cleaned_data
        if adjust:
            # Server-rendered fallback for browsers without JavaScript. No write or signature.
            raw = values.pop("contributions")
            if intent == "add" and len(raw) < MAX_CONTRIBUTIONS:
                active = len(raw)
                raw.append({"reproduction": True})
            elif intent in {f"remove-{i}" for i in range(len(raw))} and len(raw) > 1:
                removed = int(intent.split("-")[1])
                raw.pop(removed)
                active = min(removed, len(raw) - 1)
            else:
                return display(conflict="Check the number of contributions and try again.")
            entries = contribution_set(initial=raw)
            form = ReportForm(user=u, kind=kind, paper=item, instance=candidate, initial=values)
            return display()
        encrypted = draft_box(u, item, kind, before).encrypt(json.dumps(values, ensure_ascii=False).encode()).decode()
        with transaction.atomic():
            Researcher.objects.select_for_update().get(pk=u.pk)
            if before:
                get_object_or_404(Report.objects.select_for_update(), pk=before.pk, lead=u,
                                  revision=before.revision, stage=Stage.RETURNED)
                if request.POST.get("revision") != str(before.revision):
                    return display(conflict=CHANGED)
            current = Draft.objects.select_for_update().filter(**slot).first()
            if stale(request, current):
                return display(conflict=CHANGED)
            saved = current or Draft(**slot)
            saved.stamp = uuid.uuid4()
            saved.content = encrypted
            saved.save()
        messages.success(request, "Private draft saved. Resume it from your account on any device.")
        return redirect(saved)
    if intent not in ("preview", "submit"):
        raise PermissionDenied
    if intent == "preview":
        form.fields["attest"].required = False
    valid = form.is_valid()
    if intent == "preview":
        form.fields["attest"].required = True
    if unified and not entries.is_valid():
        return display()
    if valid:
        rows = entries.records() if unified else []
        if unified:
            # Only a compact title for citations and link previews. No report-wide finding.
            form.instance.target = rows[0].summary
        if intent == "preview":
            return display(preview=form.instance, preview_rows=rows, coauthors=form.cleaned_data["coauthors"],
                original_author=form.cleaned_data["original_author"] or
                any(p.orcid in item.author_ids for p in form.cleaned_data["coauthors"]))
        if over("report", str(u.pk), 8, 3600):
            return busy()
        others = form.cleaned_data["coauthors"]
        data = form.save(commit=False)
        with transaction.atomic():
            Researcher.objects.select_for_update().get(pk=u.pk)
            if before:
                existing = get_object_or_404(Report.objects.select_for_update(), pk=report_id, stage=Stage.RETURNED)
                if request.POST.get("revision") != str(existing.revision):
                    raise PermissionDenied
                data.revision = existing.revision + 1
            else:
                # Serialize repeated submissions of the same form by this person.
                candidates = Report.objects.filter(lead=u, paper=item, kind=kind, target=data.target,
                    stage__in=[Stage.WAITING, Stage.PENDING, Stage.PUBLIC])
                duplicate = repeated(candidates, data, rows, others,
                                      form.cleaned_data["original_author"] or u.orcid in item.author_ids)
                if duplicate:
                    messages.info(request, "This report has already been submitted.")
                    return redirect(duplicate)
            current = Draft.objects.select_for_update().filter(**slot).first()
            if stale(request, current):
                return display(conflict=CHANGED)
            if current:
                current.delete()
            if before:
                existing.signatures.all().delete()
            data.review_note = ""
            data.stage = Stage.WAITING if others else Stage.PENDING
            data.submitted = timezone.now()
            data.save()
            if unified:
                if before:
                    data.contributions.all().delete()
                for row in rows:
                    row.report = data
                Contribution.objects.bulk_create(rows)
            Signature.objects.create(person=u, report=data, signed_at=timezone.now(),
                original_author=form.cleaned_data["original_author"] or u.orcid in item.author_ids)
            for person in others:
                Signature.objects.create(person=person, report=data, original_author=person.orcid in item.author_ids)
                notice(person, "Your signature is requested", f"{u.name} invited you to sign a verification of "
                       f"“{item.title}”. Read the report before you confirm. You may decline.",
                       data.get_absolute_url(), "Review invitation")
            Decision.objects.create(actor=u, target=f"report/{data.pk}", action=f"submitted revision {data.revision}")
        messages.success(request, "Coauthors have been invited to sign." if others else "Your report is in the editorial queue.")
        return redirect(data)
    return display()


def participants(report):
    return {s.person_id for s in report.signatures.all()}


def report(request, pk, comment_form=None):
    item = get_object_or_404(library(), pk=pk)
    u = request.user
    ids = participants(item)
    if not item.is_public and not (u.is_authenticated and (u.is_staff or u.pk in ids)):
        if not u.is_authenticated:
            return redirect(reverse("login") + "?" + urlencode({"next": item.get_absolute_url()}))
        raise Http404
    signature = next((s for s in item.signatures.all() if s.person_id == u.pk), None)
    discussion = item.comments.filter(removed=False, status=Queue.APPROVED).select_related("person", "person__institution")
    return render(request, "journal/report.html", {"report": item, "signature": signature,
        "may_review": u.is_authenticated and u.is_staff and u.pk not in ids and u.orcid not in item.paper.author_ids,
        "section": "reports", "canonical": item.get_absolute_url() if item.is_public else "",
        "discussion": discussion, "comment_form": comment_form or CommentForm()})


@verified_required
@require_POST
@transaction.atomic
def sign(request, pk):
    item = get_object_or_404(Report.objects.select_for_update(), pk=pk, stage=Stage.WAITING)
    signature = get_object_or_404(Signature, person=request.user, report=item, signed_at__isnull=True)
    if request.POST.get("revision") != str(item.revision):
        messages.warning(request, "The report has changed. Read the latest version before signing.")
        return redirect(item)
    if request.POST.get("choice") == "decline":
        item.stage = Stage.RETURNED
        item.review_note = f"{request.user.name} declined the invitation. Review the author list before resubmitting."
        item.save()
        notice(item.lead, "A signature was declined", item.review_note, item.get_absolute_url(), "View report")
        messages.info(request, "You declined this signature. The report was returned to its lead.")
    elif request.POST.get("choice") == "sign" and request.POST.get("consent") == "yes":
        signature.signed_at = timezone.now()
        signature.original_author = signature.original_author or request.POST.get("author") == "yes"
        signature.save()
        if not item.signatures.filter(signed_at__isnull=True).exists():
            item.stage = Stage.PENDING
            item.save()
            notice(item.lead, "All authors have signed", "Your report is in the editorial queue.",
                   item.get_absolute_url(), "View report")
        messages.success(request, "Your signature has been recorded.")
    else:
        messages.warning(request, "Confirm that you have reviewed the evidence before signing.")
    return redirect(item)


@login_required
@require_POST
@transaction.atomic
def withdraw(request, pk):
    item = get_object_or_404(Report.objects.select_for_update(), pk=pk)
    if not item.signatures.filter(person=request.user, signed_at__isnull=False).exists() and not request.user.is_staff:
        raise PermissionDenied
    reason = request.POST.get("reason", "").strip()[:1200]
    if not reason or request.POST.get("confirm") != "yes" or item.stage == Stage.WITHDRAWN:
        messages.warning(request, "Enter a reason and confirm withdrawal.")
        return redirect(item)
    item.stage = Stage.WITHDRAWN
    Draft.objects.filter(previous=item).delete()
    item.review_note = reason
    item.save()
    Decision.objects.create(actor=request.user, target=f"report/{item.pk}", action="withdrawn", reason=reason)
    for s in item.signatures.select_related("person").exclude(person=request.user):
        notice(s.person, "Report withdrawn", f"“{item.paper.title}” has been withdrawn from the register.",
               item.get_absolute_url(), "View status")
    messages.success(request, "This report has been withdrawn.")
    return redirect("account")


@verified_required
@require_POST
def comment(request, pk):
    item = get_object_or_404(Report.objects.select_related("paper"), stage=Stage.PUBLIC, pk=pk)
    form = CommentForm(request.POST)
    if not form.is_valid():
        return report(request, pk, comment_form=form)
    if over("comment", str(request.user.pk), 20, 3600):
        return busy()
    obj = form.save(commit=False)
    obj.person = request.user
    obj.report = item
    if obj.response:
        obj.status = Queue.PENDING
        messages.success(request, "Your response is waiting for an editor to verify authorship.")
    else:
        obj.status = Queue.APPROVED
        messages.success(request, "Your comment was published.")
    obj.save()
    return redirect(item.get_absolute_url() + "#discussion")


@login_required
@require_POST
@transaction.atomic
def remove_comment(request, pk):
    obj = get_object_or_404(Comment.objects.select_for_update(), pk=pk)
    if obj.person_id != request.user.pk and not request.user.is_staff:
        raise PermissionDenied
    obj.removed = True
    obj.save(update_fields=["removed"])
    Decision.objects.create(actor=request.user, target=f"comment/{pk}", action="removed")
    messages.info(request, "The comment is no longer visible.")
    return redirect(obj.report.get_absolute_url() + "#discussion")


def citation(request, pk):
    entry = get_object_or_404(published(), pk=pk)
    def safe(value):
        return value.replace("\\", "").replace("{", "").replace("}", "").replace("%", r"\%").replace("&", r"\&").replace("_", r"\_")
    authors = " and ".join("{" + safe(s.person.name) + "}" for s in entry.signatures.all())
    fields = {"title": safe(entry.get_kind_display() + " of " + entry.paper.title + " — " + entry.target),
              "author": authors, "year": str(entry.published.year), "publisher": "OpenPaperVerify",
              "note": safe("Source paper DOI " + entry.paper.doi), "url": settings.ORIGIN + entry.get_absolute_url()}
    source = "@misc{opv" + entry.pk.hex[:12] + ",\n" + ",\n".join(
        f"  {k} = {{{v}}}" for k, v in fields.items()) + "\n}\n"
    return HttpResponse(source, content_type="application/x-bibtex; charset=utf-8",
                        headers={"Content-Disposition": 'attachment; filename="OpenPaperVerify-'+entry.pk.hex[:12]+'.bib"'})
