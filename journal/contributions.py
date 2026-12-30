"""Contribution editor shared by drafts, preview, submission and revision."""
import re

from django import forms
from django.forms import BaseFormSet, formset_factory

from .models import Contribution, Method, Outcome


MAX_CONTRIBUTIONS = 20

PROMPTS = {
    Method.REPRODUCTION: (
        "Can you reproduce the results under the reported settings?",
        "Identify the table, settings and seeds. Compare reported and observed values, with any tolerance."),
    Method.ABLATION: (
        "What changes when you remove a component?",
        "Which component did you remove? Compare results with and without it."),
    Method.GENERALIZABILITY: (
        "Does the claim hold under different settings?",
        "Identify the claim, describe the new conditions and report where the result holds or changes."),
    Method.CHALLENGE: (
        "Do the baselines, metrics and comparisons justify the claim?",
        "Quote the claim and explain how the evidence, comparison or reasoning affects it."),
}

OUTCOME_GUIDE = {
    Outcome.PERFECT: "All target results match at the precision reported in the paper.",
    Outcome.SUCCESSFUL: "All primary results fall within the stated tolerance.",
    Outcome.PARTIAL: "Some target results were reproduced, while others differed.",
    Outcome.UNSUCCESSFUL: "None of the target results could be reproduced.",
}


def text_field(label, limit, placeholder, rows=2, required=False):
    return forms.CharField(label=label, max_length=limit, required=required,
                           widget=forms.Textarea(attrs={"rows": rows, "placeholder": placeholder}))


class ContributionForm(forms.Form):
    summary = text_field("In your own words", 400, "Summarize one contribution of the paper…", required=True)
    outcome = forms.ChoiceField(choices=Outcome.choices, widget=forms.RadioSelect, required=False,
                                label="Reproduction outcome")
    comments = text_field("Comments", 2500, "Add a comment about this contribution…")

    def __init__(self, *args, incomplete=False, **kwargs):
        # Every visible row must be accounted for. Empty rows must never vanish on signing.
        kwargs["empty_permitted"] = False
        super().__init__(*args, **kwargs)
        self.incomplete = incomplete
        self.fields["summary"].required = not incomplete
        for method in Method:
            self.fields[method.value] = forms.BooleanField(
                label=method.label, required=False, initial=method == Method.REPRODUCTION)
            self.fields[method.value + "_details"] = text_field(
                method.label + " details", 2500, PROMPTS[method][1], rows=3)

    @property
    def methods(self):
        return [(self[m.value], PROMPTS[m][0], self[m.value + "_details"]) for m in Method]

    @property
    def outcomes(self):
        return zip(self["outcome"], OUTCOME_GUIDE.values())

    def clean(self):
        data = super().clean()
        if not data.get("reproduction"):
            data["outcome"] = ""
        elif len(self.data.getlist(self.add_prefix("outcome"))) > 1:
            self.add_error("outcome", "Choose a single reproduction outcome.")
        elif not self.incomplete and not data.get("outcome") and "outcome" not in self.errors:
            self.add_error("outcome", "Select the outcome of your reproduction.")
        if not self.incomplete and not any(data.get(m.value) for m in Method):
            raise forms.ValidationError("Select at least one verification method for this contribution.")
        return data

    def record(self, position):
        data = self.cleaned_data
        return Contribution(position=position, summary=data["summary"], comments=data["comments"],
                            outcome=data["outcome"], **{
                                m.value: data[m.value + "_details"] if data[m.value] else None
                                for m in Method
                            })


def row_initial(row):
    values = {"summary": row.summary, "outcome": row.outcome, "comments": row.comments}
    for method in Method:
        note = getattr(row, method.value)
        values[method.value] = note is not None
        values[method.value + "_details"] = note or ""
    return values


class ContributionSet(BaseFormSet):
    def clean(self):
        super().clean()
        count = self.total_form_count()
        for key in self.data:
            match = re.match(r"^contributions-([0-9]+)-", key)
            if match and (len(match[1]) > 2 or int(match[1]) >= count):
                raise forms.ValidationError("The contribution list changed. Check the entries before continuing.")

    def records(self):
        return [row.record(i) for i, row in enumerate(self.forms, 1)]


Contributions = formset_factory(ContributionForm, formset=ContributionSet, min_num=1,
                                max_num=MAX_CONTRIBUTIONS, absolute_max=MAX_CONTRIBUTIONS,
                                extra=0, validate_min=True, validate_max=True)


def contribution_set(data=None, initial=None, incomplete=False):
    return Contributions(data=data, initial=initial, prefix="contributions",
                         form_kwargs={"incomplete": incomplete})
