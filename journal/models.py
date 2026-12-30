"""Private sign-in fields are kept separate from the selectively public scholar fields."""
import uuid
from django.contrib.auth.base_user import AbstractBaseUser, BaseUserManager
from django.db import models
from django.urls import reverse
from django.utils import timezone


class Institution(models.Model):
    domain = models.CharField(max_length=253, primary_key=True)
    name = models.CharField(max_length=180)
    homepage = models.URLField(max_length=500, blank=True)
    approved_at = models.DateTimeField(default=timezone.now)

    def __str__(self):
        return self.name


class Queue(models.TextChoices):
    PENDING = "pending", "Awaiting review"
    APPROVED = "approved", "Approved"
    RETURNED = "returned", "Changes requested"


class DomainRequest(models.Model):
    email = models.EmailField()
    domain = models.CharField(max_length=253, db_index=True)
    name = models.CharField(max_length=180)
    homepage = models.URLField(max_length=500)
    status = models.CharField(choices=Queue.choices, max_length=12, default=Queue.PENDING)
    created = models.DateTimeField(auto_now_add=True)

    class Meta:
        constraints = [models.UniqueConstraint(fields=["email"], condition=models.Q(status="pending"),
                                                name="one_pending_domain_request")]


class Researchers(BaseUserManager):
    def create_user(self, email, password=None, **kwargs):
        if not email:
            raise ValueError("An institutional address is required")
        obj = self.model(email=email.strip().lower(), **kwargs)
        obj.set_password(password)
        obj.save(using=self._db)
        return obj


class Researcher(AbstractBaseUser):
    email = models.EmailField(unique=True)
    public_id = models.UUIDField(default=uuid.uuid4, unique=True, editable=False)
    institution = models.ForeignKey(Institution, on_delete=models.PROTECT)
    created = models.DateTimeField(auto_now_add=True)
    is_active = models.BooleanField(default=True)
    is_staff = models.BooleanField(default=False)
    mfa_secret = models.TextField(blank=True)
    mfa_last = models.BigIntegerField(default=-1)
    recovery_hashes = models.JSONField(default=list)
    name = models.CharField(max_length=140, blank=True)
    orcid = models.CharField(max_length=19, blank=True, null=True, unique=True)
    proof = models.URLField(max_length=500, blank=True)
    consent_at = models.DateTimeField(null=True, blank=True)
    identity = models.CharField(choices=Queue.choices, max_length=12, blank=True)
    review_note = models.TextField(blank=True)
    reviewed_at = models.DateTimeField(null=True, blank=True)
    USERNAME_FIELD = "email"
    objects = Researchers()

    @property
    def verified(self):
        return bool(self.is_active and self.identity == Queue.APPROVED and self.orcid and self.name and self.consent_at)

    def get_absolute_url(self):
        return reverse("profile", args=[self.public_id])

    def __str__(self):
        return self.name if self.verified else "Private account"


class SignupTicket(models.Model):
    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    email = models.EmailField()
    digest = models.CharField(max_length=128)
    created = models.DateTimeField(auto_now_add=True)
    attempts = models.PositiveSmallIntegerField(default=0)
    verified = models.BooleanField(default=False)
    start_identity = models.BooleanField(default=False)


class Throttle(models.Model):
    key = models.CharField(max_length=64, primary_key=True)
    count = models.PositiveIntegerField(default=0)
    expires = models.DateTimeField(db_index=True)


class Paper(models.Model):
    doi = models.CharField(max_length=255, unique=True)
    title = models.CharField(max_length=650)
    venue = models.CharField(max_length=300)
    year = models.PositiveSmallIntegerField()
    authors = models.TextField(blank=True)
    author_ids = models.JSONField(default=list)
    source = models.CharField(max_length=20)
    created = models.DateTimeField(auto_now_add=True)

    def get_absolute_url(self):
        return reverse("paper", args=[self.pk])

    @property
    def doi_url(self):
        from urllib.parse import quote
        return "https://doi.org/" + quote(self.doi, safe="/():-._;")

    def __str__(self):
        return self.title


class Kind(models.TextChoices):
    VERIFICATION = "verification", "Verification"
    # Retain old values for signed reports and encrypted drafts from the first release.
    REPRODUCTION = "reproduction", "Reproduction"
    CHALLENGE = "challenge", "Claim challenge"


class Finding(models.TextChoices):
    CONFIRMED = "confirmed", "Confirmed"
    PARTIAL = "partial", "Partially confirmed"
    FAILED = "not_reproduced", "Not reproduced"
    CHALLENGED = "challenged", "Claim challenged"
    UNCLEAR = "inconclusive", "Inconclusive"


class Method(models.TextChoices):
    REPRODUCTION = "reproduction", "Reproducibility"
    ABLATION = "ablation", "Ablation study"
    GENERALIZABILITY = "generalizability", "Claim generalizability"
    CHALLENGE = "challenge", "Claim challenge"


class Outcome(models.TextChoices):
    PERFECT = "perfect", "Perfect"
    SUCCESSFUL = "successful", "Successful"
    PARTIAL = "partial", "Partial"
    UNSUCCESSFUL = "unsuccessful", "Unsuccessful"


class Stage(models.TextChoices):
    WAITING = "waiting", "Awaiting coauthors"
    PENDING = "pending", "In review"
    RETURNED = "returned", "Changes requested"
    PUBLIC = "public", "Published"
    WITHDRAWN = "withdrawn", "Withdrawn"


class Report(models.Model):
    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    paper = models.ForeignKey(Paper, on_delete=models.PROTECT, related_name="reports")
    lead = models.ForeignKey(Researcher, on_delete=models.PROTECT, related_name="submissions")
    kind = models.CharField(choices=Kind.choices, max_length=20)
    finding = models.CharField(choices=Finding.choices, max_length=20)
    target = models.CharField(max_length=400)
    original = models.TextField(blank=True, max_length=1500)
    change = models.TextField(blank=True, max_length=1500)
    observed = models.TextField(max_length=2500)
    code_url = models.URLField(max_length=1000, blank=True)
    results_url = models.URLField(max_length=1000, blank=True)
    code_version = models.CharField(max_length=128, blank=True)
    results_version = models.CharField(max_length=128, blank=True)
    notes = models.TextField(max_length=12000, blank=True)
    stage = models.CharField(max_length=16, choices=Stage.choices, default=Stage.PENDING, db_index=True)
    revision = models.PositiveIntegerField(default=1)
    review_note = models.TextField(blank=True)
    submitted = models.DateTimeField(default=timezone.now)
    published = models.DateTimeField(null=True, blank=True, db_index=True)
    updated = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["-published", "-submitted"]
        constraints = [
            models.CheckConstraint(condition=~models.Q(stage="public") | models.Q(published__isnull=False),
                                   name="dated_public_report"),
            models.CheckConstraint(condition=~models.Q(kind="challenge") |
                                   (~models.Q(original="") & ~models.Q(change="")), name="challenge_has_contrast"),
        ]

    @property
    def author_reproduction(self):
        return any(s.original_author for s in self.signatures.all())

    @property
    def is_public(self):
        return self.stage == Stage.PUBLIC

    def get_absolute_url(self):
        return reverse("report", args=[self.pk])

    @property
    def is_verification(self):
        return self.kind == Kind.VERIFICATION

    @property
    def missing_evidence(self):
        if not self.code_url and not self.results_url:
            return "Code and output links missing"
        if not self.code_url:
            return "Code link missing"
        if not self.results_url:
            return "Output link missing"
        return ""

    @property
    def methods(self):
        rows = list(self.contributions.all())
        return [method for method in Method if any(getattr(row, method.value) is not None for row in rows)]

    @property
    def results(self):
        """Keep mixed outcomes visible. Never derive a single verdict for a paper."""
        from collections import Counter
        counts = Counter(c.outcome for c in self.contributions.all() if c.outcome)
        return [(item, counts[item]) for item in Outcome if counts[item]]


class Contribution(models.Model):
    """A method is NULL when absent. An empty string means selected without a note."""
    report = models.ForeignKey(Report, related_name="contributions", on_delete=models.CASCADE)
    position = models.PositiveSmallIntegerField()
    summary = models.CharField(max_length=400)
    outcome = models.CharField(choices=Outcome.choices, max_length=16, blank=True)
    reproduction = models.TextField(max_length=2500, null=True, blank=True)
    ablation = models.TextField(max_length=2500, null=True, blank=True)
    generalizability = models.TextField(max_length=2500, null=True, blank=True)
    challenge = models.TextField(max_length=2500, null=True, blank=True)
    comments = models.TextField(max_length=2500, blank=True)

    class Meta:
        ordering = ["position"]
        constraints = [
            models.UniqueConstraint(fields=["report", "position"], name="unique_contribution_position"),
            models.CheckConstraint(condition=models.Q(position__gt=0) & ~models.Q(summary=""),
                                   name="named_contribution"),
            models.CheckConstraint(condition=(
                models.Q(reproduction__isnull=False) | models.Q(ablation__isnull=False) |
                models.Q(generalizability__isnull=False) | models.Q(challenge__isnull=False)
            ), name="contribution_has_method"),
            models.CheckConstraint(condition=(
                models.Q(reproduction__isnull=True, outcome="") |
                models.Q(reproduction__isnull=False, outcome__in=Outcome.values)
            ), name="only_reproduction_has_outcome"),
        ]

    @property
    def methods(self):
        return [(method, getattr(self, method.value)) for method in Method
                if getattr(self, method.value) is not None]


class Draft(models.Model):
    """Opt-in private work, never part of the editorial or public report tables."""
    owner = models.ForeignKey(Researcher, on_delete=models.CASCADE, related_name="drafts")
    paper = models.ForeignKey(Paper, on_delete=models.CASCADE)
    kind = models.CharField(choices=Kind.choices, max_length=20)
    previous = models.ForeignKey(Report, on_delete=models.CASCADE, null=True, blank=True)
    stamp = models.UUIDField(default=uuid.uuid4, unique=True, editable=False)
    content = models.TextField()
    updated = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["-updated"]
        constraints = [
            models.UniqueConstraint(fields=["owner", "paper", "kind"], condition=models.Q(previous=None),
                                    name="one_working_paper_draft"),
            models.UniqueConstraint(fields=["owner", "previous"], condition=models.Q(previous__isnull=False),
                                    name="one_working_revision"),
        ]

    def get_absolute_url(self):
        if self.previous_id:
            return reverse("revise", args=[self.previous_id])
        return reverse("compose", args=[self.paper_id, self.kind])


class Signature(models.Model):
    report = models.ForeignKey(Report, on_delete=models.CASCADE, related_name="signatures")
    person = models.ForeignKey(Researcher, on_delete=models.PROTECT, related_name="signatures")
    signed_at = models.DateTimeField(null=True, blank=True)
    original_author = models.BooleanField(default=False)

    class Meta:
        ordering = ["pk"]
        constraints = [models.UniqueConstraint(fields=["report", "person"], name="one_signature_per_report")]


class Comment(models.Model):
    report = models.ForeignKey(Report, on_delete=models.PROTECT, related_name="comments")
    person = models.ForeignKey(Researcher, on_delete=models.PROTECT, related_name="comments")
    text = models.TextField(max_length=5000)
    response = models.BooleanField(default=False)
    proof = models.URLField(max_length=500, blank=True)
    status = models.CharField(max_length=12, choices=Queue.choices, default=Queue.PENDING)
    created = models.DateTimeField(auto_now_add=True)
    note = models.TextField(blank=True)
    removed = models.BooleanField(default=False)

    class Meta:
        ordering = ["created"]


class Decision(models.Model):
    actor = models.ForeignKey(Researcher, on_delete=models.PROTECT)
    target = models.CharField(max_length=90, db_index=True)
    action = models.CharField(max_length=48)
    reason = models.CharField(max_length=1500, blank=True)
    created = models.DateTimeField(auto_now_add=True)


class MailJob(models.Model):
    """A short-lived encrypted delivery queue. No credentials or full payloads are logged."""
    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    payload = models.TextField()
    created = models.DateTimeField(auto_now_add=True)
    due = models.DateTimeField(default=timezone.now, db_index=True)
    attempts = models.PositiveSmallIntegerField(default=0)
    category = models.CharField(max_length=20)
    last_status = models.PositiveSmallIntegerField(default=0)
