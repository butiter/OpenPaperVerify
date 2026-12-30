import re
from django import forms
from django.core.exceptions import ValidationError

from .accounts import valid_orcid
from .evidence import pin
from .models import Comment, Finding, Kind, Report, Researcher, Queue
from .security import public_https


class DoiForm(forms.Form):
    doi = forms.CharField(max_length=320, label="Published paper DOI",
                          widget=forms.TextInput(attrs={"placeholder": "10.… or https://doi.org/…",
                                                        "autocomplete": "off", "spellcheck": "false"}))


class ReportForm(forms.ModelForm):
    coauthors = forms.CharField(required=False, max_length=1800, label="Coauthors’ ORCID iDs",
        help_text="Optional. Enter verified contributors in credit order, separated by commas. "
                  "Each must sign before review.",
        widget=forms.Textarea(attrs={"rows": 2, "placeholder": "0000-0000-0000-0000, …"}))
    original_author = forms.BooleanField(label="I am an author of the original paper.", required=False)
    attest = forms.BooleanField(label="I accurately described the work I performed. I have permission to publish "
                                "this report and any materials I shared. I accept responsibility for this submission.")
    class Meta:
        model = Report
        fields = ["target", "finding", "original", "change", "observed", "code_url", "code_version",
                  "results_url", "results_version", "notes"]
        labels = {"target": "Experiment or claim", "original": "Original result or prediction",
                  "change": "Setting changed", "observed": "Observed result", "code_url": "Code repository (optional)",
                  "results_url": "Output repository (optional)", "notes": "Report notes",
                  "code_version": "Code commit or SHA-256", "results_version": "Output commit or SHA-256",
                  "finding": "Your assessment"}
        widgets = {k: forms.Textarea(attrs={"rows": rows}) for k, rows in
                   (("target", 2), ("original", 3), ("change", 3), ("observed", 4), ("notes", 6))}
        help_texts = {
            "target": "Identify the exact table, figure or statement being tested.",
            "change": "Which detail did the paper leave open? Explain what changed and what stayed fixed.",
            "observed": "Give the metric, units and actual values, including uncertainty where available.",
            "original": "Quote the numbers or state the comparison from the paper.",
            "notes": "Optional. Add context, limitations or details of AI assistance if useful.",
            "code_url": "Include dependencies, environment and run commands in the repository.",
            "results_url": "Link to raw run outputs or intermediate files for every selected method.",
            "code_version": "Leave blank if you omit the link or use a commit permalink or versioned Zenodo record.",
            "results_version": "Leave blank if you omit the link or use a commit permalink or versioned Zenodo record.",
        }

    def __init__(self, *args, user, kind, paper, **kw):
        super().__init__(*args, **kw)
        self.user = user
        self.kind = kind
        self.paper = paper
        self.fields["finding"].choices = [("", "Select a finding")] + list(Finding.choices)
        for key in ("code_url", "results_url"):
            self.fields[key].assume_scheme = "https"
            self.fields[key].widget.attrs["placeholder"] = "https://"
        for key in ("code_version", "results_version"):
            self.fields[key].widget.attrs["spellcheck"] = "false"
        if kind == Kind.VERIFICATION:
            for field in ("target", "finding", "original", "change", "observed"):
                self.fields.pop(field)
        elif kind == Kind.CHALLENGE:
            self.fields["change"].required = True
            self.fields["original"].required = True
        else:
            self.fields.pop("change")
            self.fields["finding"].choices = [v for v in self.fields["finding"].choices if v[0] != Finding.CHALLENGED]
            self.fields["original"].label = "Original result (optional)"
        if user.orcid in paper.author_ids:
            self.fields["original_author"].initial = True
            self.fields["original_author"].disabled = True
            self.initial["original_author"] = True

    def clean_coauthors(self):
        entries = self.cleaned_data["coauthors"].strip()
        if not entries:
            return []
        people = []
        for raw in re.split(r"[\s,;]+", entries):
            if not raw:
                continue
            value = raw.removeprefix("https://orcid.org/").rstrip("/").upper()
            if not valid_orcid(value):
                raise ValidationError("Check each ORCID iD. Use the full 16-character identifier with hyphens.")
            person = Researcher.objects.filter(orcid=value, is_active=True, identity=Queue.APPROVED).first()
            if not person or not person.verified:
                raise ValidationError(f"{value} needs a verified profile on OpenPaperVerify before you can invite them.")
            if person.pk == self.user.pk or person in people:
                raise ValidationError("List each coauthor once and leave out your own iD.")
            people.append(person)
        return people

    def clean(self):
        data = super().clean()
        for role in ("code", "results"):
            if data.get(role+"_url"):
                try:
                    pin(data[role+"_url"], data.get(role+"_version", ""), role)
                except ValidationError as e:
                    self.add_error(role+"_url", e)
            elif data.get(role+"_version") and not re.fullmatch(r"(?:[0-9a-f]{40}|[0-9a-f]{64})",
                                                                 data[role+"_version"], re.I):
                self.add_error(role+"_version", "Enter a full commit ID or SHA-256, or leave this field blank.")
        return data


class CommentForm(forms.ModelForm):
    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["proof"].assume_scheme = "https"

    class Meta:
        model = Comment
        fields = ("text", "response", "proof")
        widgets = {"text": forms.Textarea(attrs={"rows": 4, "placeholder": "Discuss the method, evidence or limits of this report…"})}
        labels = {"text": "Your comment", "response": "Submit as an original author’s response",
                  "proof": "Evidence of authorship"}
        help_texts = {"response": "An editor checks original authorship before the response is published.",
                      "proof": "For author responses only. Link to a public profile or publication record. "
                               "Only editors see this link."}

    def clean(self):
        data = super().clean()
        if not data.get("response"):
            data["proof"] = ""
        elif data.get("proof"):
            try:
                public_https(data["proof"])
            except ValidationError as exc:
                self.add_error("proof", exc)
        return data
