"""The test runner always uses isolated settings. No external credentials or messages."""
import re
import ipaddress
import secrets
from datetime import timedelta
from unittest.mock import patch
from urllib.parse import urlsplit, parse_qs
import httpx
import pyotp
from django.conf import settings
from django.core import mail
from django.core.exceptions import ValidationError
from django.test import Client, RequestFactory, TestCase, override_settings
from django.urls import reverse
from django.utils import timezone

from .accounts import valid_orcid
from .evidence import normalize_doi, parse_record, pin, publication
from .mail import enqueue, send_next
from .models import (Researcher, Institution, Report, Paper, Queue, Stage, MailJob, DomainRequest,
                     Comment, Decision, Signature, SignupTicket)
from .security import box, otp_time, ip
from .models import Contribution, Draft, Kind, Method, Outcome
from .contributions import MAX_CONTRIBUTIONS

TEST_PASS = secrets.token_urlsafe(24)


def orcid(n):
    raw = f"{n:015}"
    rest = 0
    for d in raw:
        rest = (rest + int(d)) * 2
    final = raw + "0123456789X"[(12 - rest % 11) % 11]
    return "-".join(final[i:i+4] for i in range(0, 16, 4))


def signed_in(person, elevated=False):
    c = Client()
    c.force_login(person)
    if elevated:
        s = c.session
        s["second_factor_at"] = int(timezone.now().timestamp())
        s.save()
    return c


def crossref():
    return {"message": {"DOI": "10.1234/fixture", "type": "journal-article", "title": ["A <i>fixture</i>"],
                        "container-title": ["Test Journal"], "published": {"date-parts": [[2024]]},
                        "author": [{"given": "Author", "family": "One", "ORCID": "https://orcid.org/"+orcid(90)}]}}


def submission():
    return {"target": "Table 1", "original": "The reported score is 70%.",
            "change": "The split was unspecified. We use a later split.",
            "observed": "Our test yields 67.3%.", "finding": "partial",
            "code_url": "https://github.com/fixtures/reproduction/tree/" + "a"*40,
            "results_url": "https://zenodo.org/records/12345", "attest": "on"}


def verification(*rows, **fields):
    data = {key: submission()[key] for key in ("code_url", "results_url", "attest")}
    if not rows:
        rows = [{"summary": "The reranker improves accuracy", "reproduction": "on", "outcome": "perfect"}]
    data.update({"contributions-TOTAL_FORMS": len(rows), "contributions-INITIAL_FORMS": 0})
    for i, row in enumerate(rows):
        data.update({f"contributions-{i}-{k}": v for k,v in row.items()})
    data.update(fields)
    return data


@override_settings(PASSWORD_HASHERS=["django.contrib.auth.hashers.MD5PasswordHasher"],
                   OWNER_EMAIL="owner@university.example")
class SiteCase(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.uni = Institution.objects.create(domain="university.example", name="Example University")
        cls.paper = Paper.objects.create(doi="10.1234/fixture", **parse_record(crossref(), "10.1234/fixture", "Crossref"))
        def member(i, name, staff=False, approved=True):
            return Researcher.objects.create_user(email=f"{name.lower()}@university.example", password=TEST_PASS,
                name=name, institution=cls.uni, orcid=orcid(i) if approved else None, is_staff=staff,
                mfa_secret=box("totp").encrypt(pyotp.random_base32().encode()).decode() if staff else "",
                identity=Queue.APPROVED if approved else "", consent_at=timezone.now() if approved else None)
        cls.lead = member(1, "Rae")
        cls.co = member(2, "Lee")
        cls.anon = member(3, "Account", approved=False)
        cls.editor = member(4, "Editor", staff=True)
        cls.owner = member(5, "Owner", staff=True)
        cls.author = member(90, "Writer")

    def setUp(self):
        self.researcher = signed_in(self.lead)
        self.reviewer = signed_in(self.editor, True)
        self.compose = reverse("compose", args=[self.paper.pk, "challenge"])
        self.write = reverse("compose", args=[self.paper.pk, Kind.VERIFICATION])

    def registration(self, email):
        resp = self.client.post("/join/", dict(email=email, consent=True))
        self.assertEqual(resp.status_code, 302)
        code = re.search(r"code is ([0-9]{6})", mail.outbox[-1].body)[1]
        self.assertRedirects(self.client.post("/join/verify/", {"code":code}),"/join/finish/")
        return code

    def test_standard_registration_and_password_reset(self):
        email = "New@university.example"
        self.registration(email)
        response = self.client.post("/join/finish/", {"new_password1":TEST_PASS,"new_password2":TEST_PASS})
        self.assertRedirects(response, "/account/")
        person = Researcher.objects.get(email=email.lower())
        self.assertFalse(person.verified)
        self.assertFalse(person.is_staff)
        self.assertFalse(SignupTicket.objects.exists())
        self.assertEqual(self.client.get("/logout/").status_code, 405)
        self.client.post("/logout/")
        self.assertRedirects(self.client.post("/login/?next=//other.example", {"email":email, "password":TEST_PASS}),"/account/")
        self.client.post("/logout/")
        self.client.post("/account/forgot/",{"email":email})
        link = re.search(r"/account/reset/\S+",mail.outbox[-1].body)[0]
        change_url = self.client.get(link).url
        p = TEST_PASS+" new"
        self.assertRedirects(self.client.post(change_url, {"new_password1":p,"new_password2":p}), "/login/")
        self.assertRedirects(self.client.get(link),"/account/forgot/")

    def test_mailbox_limits_expiry_and_replay(self):
        with patch("journal.accounts.CONSUMER", {"public.example"}):
            self.client.post("/join/", {"email":"reader@public.example","consent":"on"})
        self.assertFalse(SignupTicket.objects.exists())
        self.client.post("/join/",{"email":"wrong@university.example","consent":"on"})
        for _ in range(6):
            self.client.post("/join/verify/",{"code":"999998" if "999999" in mail.outbox[-1].body else "999999"})
        self.assertRedirects(self.client.get("/join/verify/"),"/join/")
        self.client.post("/join/",{"email":"late@university.example","consent":"on"})
        SignupTicket.objects.update(created=timezone.now()-timedelta(minutes=20))
        self.assertRedirects(self.client.get("/join/finish/"),"/join/")
        self.assertEqual(Client(enforce_csrf_checks=True).post("/join/",{}).status_code,403)

    def test_new_domain_review_and_registration(self):
        self.registration("person@company.example")
        r = self.client.post("/join/finish/", {"name":"Example Company","homepage":"https://company.example/"})
        self.assertContains(r, "Domain review requested")
        self.assertFalse(Researcher.objects.filter(email="person@company.example").exists())
        obj = DomainRequest.objects.get()
        url=reverse("review",args=["domain",obj.pk])
        self.assertEqual(self.researcher.post(url,{"verdict":"approve","checked":"yes"}).status_code,403)
        self.reviewer.post(url,{"verdict":"approve","checked":"yes"})
        self.assertEqual(Institution.objects.get(domain=obj.domain).name,"Example Company")
        self.registration("person@company.example")
        self.assertRedirects(self.client.post("/join/finish/",{"new_password1":TEST_PASS,"new_password2":TEST_PASS}),"/account/")

    def test_staff_setup_auth_replay_and_recovery(self):
        self.owner.mfa_secret=""
        self.owner.save()
        resp = self.client.post("/login/",{"email":self.owner.email, "password":TEST_PASS})
        self.assertRedirects(resp, "/login/second-factor/")
        self.assertNotIn("_auth_user_id",self.client.session)
        self.assertContains(self.client.get("/login/second-factor/setup.svg"),"<svg")
        seed=box("totp").decrypt(self.client.session["setup"].encode()).decode()
        code=pyotp.TOTP(seed).now()
        resp=self.client.post("/login/second-factor/",{"code":code})
        codes=resp.context["codes"]
        self.assertEqual(len(codes),8)
        self.assertContains(self.client.get("/editor/"),"Editorial desk")
        self.assertEqual(self.client.get("/login/second-factor/setup.svg").status_code,403)
        self.client.post("/logout/")
        self.client.post("/login/",{"email":self.owner.email,"password":TEST_PASS})
        self.assertContains(self.client.post("/login/second-factor/",{"code":code}),"already used")
        self.assertRedirects(self.client.post("/login/second-factor/",{"code":codes[0]}),"/account/")
        self.client.post("/logout/")
        self.client.post("/login/",{"email":self.owner.email,"password":TEST_PASS})
        self.assertContains(self.client.post("/login/second-factor/",{"code":codes[0]}),"already used")
        self.assertEqual(signed_in(self.editor).get("/editor/").status_code,302)

    @override_settings(ORCID_CLIENT_ID=secrets.token_hex(10), ORCID_SECRET=secrets.token_urlsafe(32))
    @patch("journal.accounts.httpx.post")
    def test_orcid_state_and_human_review(self,post):
        c = signed_in(self.anon)
        self.assertRedirects(c.get(self.compose),"/account/identity/")
        self.assertEqual(c.post(self.compose,submission()).status_code,403)
        self.assertEqual(c.post("/submit/",{}).status_code,403)
        self.assertEqual(c.post("/account/identity/",{"name":"A","consent":"on"}).status_code,403)
        c.post("/auth/orcid/")
        c.get("/auth/orcid/callback?code=fake&state=wrong")
        post.assert_not_called()
        start=c.post("/auth/orcid/")
        params=parse_qs(urlsplit(start.url).query)
        self.assertEqual(params["scope"],["/authenticate"])
        self.assertEqual(params["redirect_uri"],[settings.ORIGIN+"/auth/orcid/callback"])
        post.return_value=httpx.Response(200,json={"orcid":orcid(11)},request=httpx.Request("POST","https://orcid.org"))
        params={"code":"fake","state":params["state"][0]}
        c.get("/auth/orcid/callback",params)
        c.get("/auth/orcid/callback",params)
        post.assert_called_once()
        c.post("/account/identity/",{"name":"Verified Applicant","consent":"on"})
        self.anon.refresh_from_db()
        self.assertEqual(self.anon.identity,Queue.PENDING)
        self.assertEqual(self.client.get(self.anon.get_absolute_url()).status_code,404)
        self.reviewer.post(reverse("review",args=["identity",self.anon.pk]),{"verdict":"approve","checked":"yes"})
        self.anon.refresh_from_db()
        self.assertTrue(self.anon.verified)
        pub=self.client.get(self.anon.get_absolute_url())
        self.assertContains(pub,self.anon.name)
        self.assertNotContains(pub,self.anon.email)

    def make_report(self, co=None, author=None, subject=None):
        p=submission()
        if co:p["coauthors"]=co.orcid
        if subject:p["target"]=subject
        c=signed_in(author, author.is_staff) if author else self.researcher
        resp=c.post(self.compose,p)
        self.assertEqual(resp.status_code,302)
        obj=Report.objects.get(target=p["target"])
        self.assertEqual(resp.url,obj.get_absolute_url())
        return obj

    def verdict(self, obj, c=None, **overrides):
        payload=dict(verdict="approve",checked="yes",revision=obj.revision,code="yes",
                     publication="yes",outputs="yes",independent="yes")
        return (c or self.reviewer).post(reverse("review",args=["report",obj.pk]),dict(payload,**overrides))

    def test_single_doi_entry_and_legacy_bookmarks(self):
        c = self.researcher
        for url in ("/submit/", "/submit/?kind=challenge", "/submit/?kind=reproduction"):
            self.assertNotContains(c.get(url), "Choose a report type")
            self.assertRedirects(c.post(url, {"doi": self.paper.doi}), self.write)
        for url in (self.compose, self.write):
            response = c.get(url)
            self.assertContains(response, 'action="' + self.write + '"')
            self.assertNotContains(response, 'name="finding"')
            for method in Method:
                self.assertContains(response, method.label)
        self.assertEqual(signed_in(self.anon).post(self.write, verification()).status_code, 403)
        self.assertRedirects(signed_in(self.anon).get(self.write), "/account/identity/")

    def test_reproduction_alone_earns_exactly_the_selected_badge(self):
        for outcome in Outcome:
            with self.subTest(outcome=outcome):
                data = verification({"summary": "Single run " + outcome, "reproduction": "on", "outcome": outcome})
                response = self.researcher.post(self.write, data)
                self.assertEqual(response.status_code, 302)
                report = Report.objects.get(target="Single run " + outcome)
                self.assertEqual(report.kind, Kind.VERIFICATION)
                self.assertEqual(report.finding, "")
                self.assertEqual(report.methods, [Method.REPRODUCTION])
                self.assertEqual(report.results, [(outcome, 1)])
                self.assertEqual(report.stage, Stage.PENDING)
                self.assertNotContains(self.client.get("/"), report.target)
                self.assertEqual(self.verdict(report).status_code, 302)
                page = self.client.get(report.get_absolute_url())
                self.assertContains(page, 'class="medal ' + outcome + '"', count=1)
                self.assertContains(page, outcome.label + " reproduction")
                self.assertContains(self.client.get("/reports/", {"outcome":outcome}), report.target)
                self.assertContains(self.client.get("/"), report.target)

    def test_multiple_contributions_can_disagree_and_filter_independently(self):
        first = dict(summary="Model matches the benchmark", reproduction="on", outcome="perfect",
                     generalizability="on", generalizability_details="Six wins with ten new seeds.",
                     challenge="on", challenge_details="The baseline had no tuning budget.",
                     comments="Check the sensitivity files <script>alert(1)</script>.")
        second = dict(summary="Latency decreases with caching", reproduction="on", outcome="partial",
                      ablation="on", ablation_details="Removing the cache added one second.")
        third = dict(summary="The training cost comparison", challenge="on", outcome="successful",
                     reproduction_details="Deselected private text", challenge_details="No matched baseline.")
        fourth = dict(summary="Greater robustness", reproduction="on", outcome="perfect")
        data = verification(first, second, third, fourth, kind="challenge", finding="confirmed", target="Injected")
        c = self.researcher
        c.post(self.write, data)
        obj = Report.objects.get()
        self.assertEqual(obj.target, first["summary"])
        self.assertEqual(obj.results, [(Outcome.PERFECT, 2), (Outcome.PARTIAL, 1)])
        self.assertEqual(obj.methods, list(Method))
        self.assertEqual(obj.contributions.get(position=3).outcome, "")
        self.assertIsNone(obj.contributions.get(position=3).reproduction)
        self.assertRedirects(c.post(self.write, data), obj.get_absolute_url())
        self.assertEqual(Report.objects.count(), 1)
        self.assertEqual(c.post(self.write, verification(first, second)).status_code, 302)
        self.assertEqual(Report.objects.count(), 2)
        self.verdict(obj)
        result = self.client.get(obj.get_absolute_url())
        for phrase in [first["generalizability_details"], first["challenge_details"], second["ablation_details"],
                       third["challenge_details"], "&lt;script&gt;", "Partial reproduction"]:
            self.assertContains(result, phrase)
        self.assertNotContains(result, "Deselected private text")
        self.assertNotContains(result, "Successful reproduction")
        self.assertContains(result, "Perfect reproduction", count=2)
        for method in Method:
            self.assertContains(self.client.get("/reports/", {"method": method}), obj.target, count=1)
        for method, outcome, yes in [("challenge","perfect",True), ("ablation","partial",True),
                                    ("challenge","partial",False), ("generalizability","partial",False),
                                    ("challenge","successful",False), ("ablation","perfect",False)]:
            response = self.client.get("/reports/", {"method":method, "outcome":outcome})
            self.assertEqual(response.context["page"].paginator.count, int(yes))
        self.assertContains(self.client.get("/reports/", {"q":"Latency decreases"}), obj.target)
        for url in ["/", self.lead.get_absolute_url(), self.paper.get_absolute_url()]:
            self.assertContains(self.client.get(url), "Perfect × 2")
        self.assertContains(self.client.get(reverse("citation",args=[obj.pk])), "Verification of ")

    def test_non_reproduction_has_no_badge_and_no_automatic_verdict(self):
        data = verification({"summary":"The comparison is fair", "challenge":"on",
                             "challenge_details":"Only A received tuning."})
        self.researcher.post(self.write, data)
        obj = Report.objects.get()
        self.assertFalse(obj.results)
        self.assertEqual(obj.methods, [Method.CHALLENGE])
        self.verdict(obj)
        self.assertNotContains(self.client.get(obj.get_absolute_url()), 'class="medal ')
        self.assertContains(self.client.get("/reports/?method=challenge"), obj.target)
        self.assertNotContains(self.client.get("/reports/?method=reproduction"), obj.target)

    def test_verification_server_validation_and_draft_limits(self):
        for fields in [
            {"contributions-0-summary":"  "}, {"contributions-0-outcome":""},
            {"contributions-0-reproduction":""}, {"contributions-0-outcome":"confirmed"},
            {"contributions-0-outcome":["perfect","successful"]}, {"contributions-0-comments":"x"*2501},
            {"contributions-TOTAL_FORMS":"-1"}, {"contributions-TOTAL_FORMS":0},
            {"contributions-TOTAL_FORMS":MAX_CONTRIBUTIONS+1}, {"contributions-TOTAL_FORMS":"bad"},
            {"contributions-1-summary":"Do not silently omit me"}, {"attest":""},
            {"code_url":"https://github.com/example/test/tree/main"}, {"results_url":"https://example.org/archive"},
            {"coauthors": self.lead.orcid}]:
            with self.subTest(fields=list(fields)):
                res = self.researcher.post(self.write, verification(**fields))
                self.assertContains(res, "highlighted fields")
                self.assertFalse(Report.objects.exists())
        self.assertFalse(Contribution.objects.exists())
        payload = verification(intent="save", **{"contributions-0-challenge_details":"x"*2501})
        self.assertContains(self.researcher.post(self.write, payload), "highlighted fields")
        self.assertFalse(Draft.objects.exists())
        self.assertEqual(len(mail.outbox), 0)

    def test_contribution_preview_draft_saves_incomplete_private_text_without_consent(self):
        c = self.researcher
        initial = dict(summary="Original text", reproduction="on", outcome="perfect",
                       comments="Private draft note", challenge="on", challenge_details="Fairness matters")
        last = dict(summary="A second test", ablation="on", ablation_details="Measured without X")
        data = verification(initial, last, coauthors=self.co.orcid, code_url="", results_url="", attest="")
        result = c.post(self.write, dict(data, intent="preview"))
        self.assertContains(result, "Private preview")
        self.assertContains(result, "Perfect reproduction")
        self.assertContains(result, "Output link not provided")
        self.assertContains(result, "editor may reject")
        self.assertFalse(Report.objects.exists())
        self.assertFalse(Contribution.objects.exists())
        self.assertFalse(Draft.objects.exists())
        save = dict(data, intent="save", attest="on")
        save["contributions-0-outcome"] = ""
        self.assertRedirects(c.post(self.write, save), self.write)
        draft = Draft.objects.get()
        self.assertNotIn("Private draft note", draft.content)
        response = c.get(self.write)
        self.assertContains(response, "Fairness matters")
        self.assertContains(response, "Measured without X")
        self.assertFalse(response.context["form"]["attest"].value())
        self.assertNotContains(signed_in(self.co).get(self.write), "Private draft note")
        self.assertNotContains(self.reviewer.get(self.write), "Fairness matters")
        self.assertNotContains(self.client.get("/reports/"), "Private draft note")
        self.assertContains(c.post(self.write, save), "changed in another tab")
        self.assertEqual(len(mail.outbox), 0)
        self.assertContains(c.post(self.write, dict(data, draft_stamp=draft.stamp)), "highlighted fields")
        c.post(self.write, verification(initial, last, draft_stamp=draft.stamp, coauthors=self.co.orcid))
        self.assertFalse(Draft.objects.exists())
        self.assertEqual(Report.objects.get().stage, Stage.WAITING)
        self.assertEqual(len(mail.outbox), 1)

    def test_contribution_revision_preserves_signatures_until_replacement(self):
        c = self.researcher
        c.post(self.write, verification(coauthors=self.co.orcid))
        obj = Report.objects.get()
        co = signed_in(self.co)
        sign = reverse("sign", args=[obj.pk])
        co.post(sign, dict(revision=1,choice="sign",consent="yes"))
        self.verdict(obj, verdict="return", note="Please verify the exact output.")
        path = reverse("revise",args=[obj.pk])
        self.assertContains(c.get(path), "The reranker improves accuracy")
        self.assertEqual(signed_in(self.co).get(path).status_code, 404)
        data = verification({"summary":"Updated comparison", "challenge":"on"},
                            {"summary":"New test", "reproduction":"on", "outcome":"unsuccessful"},
                            revision=1, coauthors=self.co.orcid)
        c.post(path, dict(data, intent="save"))
        draft = Draft.objects.get()
        self.assertEqual(obj.contributions.get().outcome, "perfect")
        self.assertEqual(obj.signatures.filter(signed_at__isnull=False).count(), 2)
        response = c.get(path)
        self.assertContains(response, "Updated comparison")
        self.assertContains(response, "New test")
        c.post(path, dict(data, draft_stamp=draft.stamp))
        obj.refresh_from_db()
        self.assertEqual(obj.revision, 2)
        self.assertEqual(obj.stage, Stage.WAITING)
        self.assertEqual(list(obj.contributions.values_list("outcome",flat=True)), ["","unsuccessful"])
        self.assertEqual(obj.signatures.filter(signed_at__isnull=False).count(), 1)
        co.post(sign, dict(revision=1,choice="sign",consent="yes"))
        self.assertEqual(self.verdict(obj).status_code,404)
        co.post(sign, dict(revision=2,choice="sign",consent="yes"))
        self.verdict(obj, revision=1)
        self.assertNotContains(self.client.get("/"), "Updated comparison")
        self.verdict(obj)
        self.assertContains(self.client.get("/"), "Updated comparison")

    def test_no_script_row_controls_and_independent_review(self):
        data = verification(attest="on", coauthors=self.co.orcid)
        response = self.researcher.post(self.write, dict(data, intent="add"))
        self.assertEqual(response.context["entries"].total_form_count(), 2)
        self.assertFalse(response.context["form"]["attest"].value())
        self.assertContains(response, 'name="contributions-1-summary"')
        response = self.researcher.post(self.write, verification(
            {"summary":"First"}, {"summary":"Keep this row", "challenge":"on"}, intent="remove-0"))
        self.assertContains(response, "Keep this row")
        self.assertEqual(response.context["entries"].total_form_count(), 1)
        self.assertFalse(Report.objects.exists())
        self.reviewer.post(self.write, verification())
        self.assertEqual(self.verdict(Report.objects.get()).status_code, 403)
        self.assertEqual(Report.objects.get().stage, Stage.PENDING)

    def test_all_four_evidence_combinations_and_explicit_review(self):
        for code, outputs in [(False,False),(False,True),(True,False),(True,True)]:
            with self.subTest(code=code, outputs=outputs):
                title = f"Experiment {code} {outputs}"
                data = verification({"summary":title,"reproduction":"on","outcome":"successful"})
                if not code:
                    del data["code_url"]
                if not outputs:
                    del data["results_url"]
                preview = self.researcher.post(self.write, dict(data,intent="preview"))
                self.assertContains(preview, "Private preview")
                self.assertContains(preview, "editor may reject")
                self.assertFalse(preview.context["form"].fields["code_url"].required)
                self.assertFalse(preview.context["form"].fields["results_url"].required)
                self.assertEqual(self.researcher.post(self.write, data).status_code, 302)
                obj = Report.objects.get(target=title)
                self.assertEqual(bool(obj.code_url), code)
                self.assertEqual(bool(obj.results_url), outputs)
                self.assertEqual(obj.stage, Stage.PENDING)
                self.assertNotContains(self.client.get("/"), title)
                page = self.reviewer.get(obj.get_absolute_url())
                self.assertContains(page, 'class="missing-link"', count=2-int(code)-int(outputs))
                self.assertContains(page, 'name="accept_missing_code"', count=int(not code))
                self.assertContains(page, 'name="accept_missing_outputs"', count=int(not outputs))
                if not code or not outputs:
                    self.verdict(obj)
                    obj.refresh_from_db()
                    self.assertEqual(obj.stage,Stage.PENDING)
                    self.assertContains(self.reviewer.get("/editor/"), obj.missing_evidence)
                updates = {"code":"yes" if code else "", "outputs":"yes" if outputs else "",
                           "accept_missing_code":"yes" if not code else "",
                           "accept_missing_outputs":"yes" if not outputs else ""}
                self.verdict(obj,**updates)
                obj.refresh_from_db()
                self.assertEqual(obj.stage,Stage.PUBLIC)
                page = self.client.get(obj.get_absolute_url())
                self.assertNotContains(page, 'href=""')
                self.assertContains(page, "Code link not provided", count=int(not code))
                self.assertContains(page, "Output link not provided", count=int(not outputs))
                self.assertContains(page, "Successful reproduction")
                if not code or not outputs:
                    self.assertContains(self.client.get("/reports/"), obj.missing_evidence)

    def test_missing_link_does_not_disable_pin_checks_on_other_link(self):
        c = self.researcher
        for data in ({"code_url":"", "results_url":"https://github.com/example/repo/tree/main"},
                     {"results_url":"", "code_url":"https://example.org/working"},
                     {"results_url":"", "code_version":"b"*40},
                     {"code_url":"", "code_version":"not-a-commit"},
                     {"code_url":"", "results_url":"", "attest":""}):
            self.assertContains(c.post(self.write,verification(**data)), "highlighted fields")
            self.assertFalse(Report.objects.exists())

    def test_draft_with_no_links_can_add_output_after_editorial_return(self):
        c = self.researcher
        data = verification(code_url="", results_url="", coauthors=self.co.orcid)
        c.post(self.write,dict(data,intent="save"))
        draft = Draft.objects.get()
        c.post(self.write,dict(data,draft_stamp=draft.stamp))
        obj = Report.objects.get()
        co = signed_in(self.co)
        page = co.get(obj.get_absolute_url())
        self.assertContains(page, "Code link not provided")
        self.assertNotContains(page, "checked the complete code")
        co.post(reverse("sign",args=[obj.pk]),dict(choice="sign",consent="yes",revision=1))
        self.verdict(obj,verdict="return",note="Please attach an output archive.")
        obj.refresh_from_db()
        self.assertEqual(obj.stage,Stage.RETURNED)
        target = reverse("revise",args=[obj.pk])
        self.assertContains(c.get(target), "Please attach an output archive.")
        c.post(target, dict(data,revision=1,results_url=submission()["results_url"]))
        obj.refresh_from_db()
        self.assertEqual(obj.results_url,submission()["results_url"])
        self.assertEqual(obj.stage,Stage.WAITING)
        self.assertEqual(obj.code_url, "")
        self.assertEqual(obj.revision,2)
        self.assertContains(co.get(obj.get_absolute_url()),"Actual outputs")
        self.assertNotContains(co.get(obj.get_absolute_url()),"Output link not provided")

    def test_report_fields_and_version_guard(self):
        for fields in [{"change":""},{"original":""},{"observed":""},{"target":""},
                       {"attest":""},{"coauthors":self.lead.orcid},
                       {"code_url":"https://github.com/a/b/tree/main", "code_version":"b"*40},
                       {"results_url":"https://example.com/archive"},
                       {"code_url":"https://localhost/secret","code_version":"2"*40},
                       {"coauthors":"123"}]:
            resp=self.researcher.post(self.compose,dict(submission(),**fields))
            self.assertContains(resp,"highlighted fields")
            self.assertFalse(Report.objects.exists())
        self.assertEqual(self.researcher.get(self.compose).status_code,200)
        obj=self.make_report()
        self.verdict(obj,outputs="")
        obj.refresh_from_db()
        self.assertEqual(obj.stage,Stage.PENDING)
        self.assertEqual(self.client.get(reverse("citation",args=[obj.pk])).status_code,404)

    def test_coauthor_signatures_revision_and_public_attribution(self):
        obj=self.make_report(self.co)
        self.assertEqual(obj.stage,Stage.WAITING)
        self.assertEqual(self.verdict(obj).status_code,404)
        self.assertNotContains(self.client.get("/"),obj.paper.title)
        self.assertEqual(signed_in(self.anon).get(obj.get_absolute_url()).status_code,404)
        co=signed_in(self.co)
        sign=reverse("sign",args=[obj.pk])
        co.post(sign,dict(revision=1,choice="decline"))
        obj.refresh_from_db()
        self.assertEqual(obj.stage,Stage.RETURNED)
        p=dict(submission(),coauthors=self.co.orcid,revision=1)
        self.researcher.post(reverse("revise",args=[obj.pk]),p)
        obj.refresh_from_db()
        self.assertEqual(obj.revision,2)
        co.post(sign,dict(revision=1,choice="sign",consent="yes"))
        obj.refresh_from_db()
        self.assertEqual(obj.stage,Stage.WAITING)
        co.post(sign,dict(revision=2,choice="sign",consent="yes",author="yes"))
        obj.refresh_from_db()
        self.assertEqual(obj.stage,Stage.PENDING)
        self.assertTrue(obj.author_reproduction)
        self.verdict(obj)
        obj.refresh_from_db()
        self.assertEqual(obj.stage,Stage.PUBLIC)
        pub=self.client.get(obj.get_absolute_url())
        self.assertContains(pub,"Author reproduction")
        self.assertNotContains(pub,self.lead.email)
        self.assertNotContains(pub,self.co.email)
        self.assertContains(self.client.get("/"),self.paper.title)
        self.assertContains(self.client.get("/reports/",{"q":self.co.name}),self.paper.title)
        self.assertContains(self.client.get("/reports/",{"q":"https://orcid.org/"+self.co.orcid}),self.paper.title)
        self.assertNotContains(self.client.get("/reports/",{"kind":"reproduction"}),self.paper.title)
        self.assertContains(self.client.get(self.paper.get_absolute_url()),self.paper.title)
        bib=self.client.get(reverse("citation",args=[obj.pk]))
        self.assertContains(bib,self.co.name)
        self.assertNotContains(bib,"  doi =")
        self.assertNotContains(self.client.get("/reports/",{"finding":"confirmed"}),self.paper.title)
        self.researcher.post(reverse("withdraw",args=[obj.pk]),{"reason":"Outdated run","confirm":"yes"})
        self.assertNotContains(self.client.get("/"),self.paper.title)

    def test_independent_review_and_staff_roles(self):
        obj=self.make_report(author=self.editor)
        self.assertEqual(self.verdict(obj).status_code,403)
        self.assertEqual(self.reviewer.post("/editor/team/",{"email":self.co.email,"change":"appoint"}).status_code,403)
        admin=signed_in(self.owner,True)
        admin.post("/editor/team/",{"email":self.co.email,"change":"appoint"})
        self.co.refresh_from_db()
        self.assertTrue(self.co.is_staff)
        self.verdict(obj,admin)
        self.assertContains(self.client.get("/"),obj.paper.title)
        self.assertEqual(self.verdict(obj,admin).status_code,404)
        self.editor.identity=Queue.PENDING
        self.editor.save()
        self.assertEqual(self.reviewer.post(reverse("review",args=["identity",self.editor.pk]),
                         {"verdict":"approve","checked":"yes"}).status_code,403)

    def test_owner_can_revoke_before_profile_approval(self):
        admin=signed_in(self.owner,True)
        user=self.anon
        data={"email":user.email,"change":"appoint"}
        admin.post("/editor/team/",data)
        user.refresh_from_db()
        self.assertFalse(user.is_staff)
        old_session=signed_in(user)
        user.is_staff=True
        user.save(update_fields=["is_staff"])
        self.assertEqual(old_session.get("/editor/").status_code,302)
        c=Client()
        self.assertRedirects(c.post("/login/",{"email":user.email,"password":TEST_PASS}),reverse("mfa"))
        seed=box("totp").decrypt(c.session["setup"].encode()).decode()
        c.post(reverse("mfa"),{"code":pyotp.TOTP(seed).now()})
        self.assertContains(c.get("/editor/"),"Editorial desk")
        self.assertEqual(c.post("/editor/team/",data).status_code,403)
        self.assertEqual(c.post(self.compose,submission()).status_code,403)
        admin.post("/editor/team/",dict(data,change="remove"))
        user.refresh_from_db()
        self.assertFalse(user.is_staff)
        self.assertFalse(user.verified)
        self.assertEqual(c.get("/editor/").status_code,403)

    def test_private_draft_previews_and_conflicts(self):
        c = self.researcher
        save = {"intent":"save","notes":"A provisional measurement","attest":"on","coauthors":self.co.orcid}
        self.assertRedirects(c.post(self.compose,save),self.compose)
        draft = Draft.objects.get()
        self.assertNotIn(save["notes"],draft.content)
        self.assertNotIn(self.co.orcid,draft.content)
        self.assertFalse(Report.objects.exists())
        self.assertEqual(len(mail.outbox),0)
        self.assertContains(c.get("/account/"),"Resume draft")
        self.assertNotContains(signed_in(self.co).get("/account/"),"Resume draft")
        self.assertNotContains(self.reviewer.get(self.compose),save["notes"])
        self.assertNotContains(signed_in(self.co).get(self.compose),save["notes"])
        self.assertContains(c.get(self.compose),save["notes"])
        self.assertFalse(c.get(self.compose).context["form"]["attest"].value())
        p=dict(submission(),intent="preview",draft_stamp=str(draft.stamp),coauthors=self.co.orcid)
        del p["attest"]
        response=c.post(self.compose,p)
        self.assertContains(response,"Private preview")
        self.assertContains(response,self.co.name)
        self.assertFalse(Report.objects.exists())
        self.assertEqual(len(mail.outbox),0)
        c.post(self.compose,dict(save,draft_stamp=p["draft_stamp"],notes="Version two"))
        self.assertContains(c.post(self.compose,dict(p,intent="save")),"changed in another tab")
        self.assertContains(c.post(self.compose,dict(p,intent="submit",attest="on")),"changed in another tab")
        self.assertFalse(Report.objects.exists())
        draft.refresh_from_db()
        self.assertContains(c.get(self.compose),"Version two")
        p.update(intent="submit",draft_stamp=str(draft.stamp))
        self.assertContains(c.post(self.compose,p),"highlighted fields")
        c.post(self.compose,dict(p,attest="on"))
        self.assertEqual(len(mail.outbox),1)
        self.assertFalse(Draft.objects.exists())
        self.assertEqual(Report.objects.get().stage,Stage.WAITING)

    def test_draft_owner_and_revisions(self):
        obj=self.make_report()
        self.verdict(obj,verdict="return",note="Please clarify the comparator")
        path=reverse("revise",args=[obj.pk])
        self.researcher.post(path,dict(intent="save",target="New draft",revision=1))
        obj.refresh_from_db()
        self.assertEqual(obj.target,submission()["target"])
        draft=Draft.objects.get()
        self.assertEqual(draft.get_absolute_url(),path)
        url=reverse("discard",args=[draft.stamp])
        self.assertEqual(self.reviewer.post(url,{"confirm":"yes"}).status_code,404)
        self.assertEqual(self.researcher.post(url).status_code,403)
        self.assertTrue(Draft.objects.exists())
        self.researcher.post(url,{"confirm":"yes"})
        self.assertFalse(Draft.objects.exists())
        self.assertTrue(Report.objects.exists())

    def test_origin_headers(self):
        r = RequestFactory()
        def address(remote, forwarded):
            return ip(r.get("/", REMOTE_ADDR=remote, HTTP_X_REAL_IP=forwarded))
        self.assertEqual(address("192.0.2.1", "198.51.100.2"), "192.0.2.1")
        with self.settings(TRUSTED_PROXIES=(ipaddress.ip_network("192.0.2.1/32"),)):
            self.assertEqual(address("192.0.2.1", "198.51.100.2"), "198.51.100.2")
            self.assertEqual(address("192.0.2.2", "198.51.100.2"), "192.0.2.2")
            self.assertEqual(address("192.0.2.1", "invalid"), "192.0.2.1")
        self.assertIn("no-transform",self.client.get("/")["Cache-Control"])
        self.assertIn("no-store",self.client.get("/join/")["Cache-Control"])
        self.assertIn("https://orcid.org",self.client.get("/")["Content-Security-Policy"])
        self.assertEqual(Client(enforce_csrf_checks=True).post("/join/",{"email":"test@university.example"}).status_code,403)

    def test_pinned_hash_consistency(self):
        link=submission()["code_url"]
        pin(link,"a"*40,"code")
        for u, v in [(link,"b"*40),(link,"v1"),(link[:-40]+"development","a"*40),(link+"?private=1","")]:
            with self.assertRaises(ValidationError):
                pin(u,v,"code")

    def test_author_reproduction_comments_and_responses(self):
        obj=self.make_report(author=self.author)
        self.assertTrue(obj.author_reproduction)
        self.verdict(obj)
        url=reverse("comment",args=[obj.pk])
        self.assertEqual(signed_in(self.anon).post(url,{"text":"Hello"}).status_code,403)
        self.researcher.post(url,{"text":"<script>alert(0)</script>"})
        self.assertContains(self.client.get(obj.get_absolute_url()),"&lt;script&gt;")
        signed_in(self.author).post(url,{"text":"Original author statement","response":"on","proof":"https://university.example/me"})
        response=Comment.objects.get(response=True)
        self.assertNotContains(self.client.get(obj.get_absolute_url()),response.text)
        self.reviewer.post(reverse("review",args=["response",response.pk]),{"checked":"yes","verdict":"approve"})
        page=self.client.get(obj.get_absolute_url())
        self.assertContains(page,response.text)
        self.assertNotContains(page,response.proof)
        self.assertEqual(self.researcher.post(reverse("remove_comment",args=[response.pk])).status_code,403)
        self.reviewer.post(reverse("remove_comment",args=[response.pk]))
        self.assertNotContains(self.client.get(obj.get_absolute_url()),response.text)

    def test_doi_and_registry_data(self):
        self.assertEqual(normalize_doi("https://doi.org/10.1234/FIXTURE"),self.paper.doi)
        for value in ["10.48550/arXiv.1234", "10.1101/foo","OpenReview", "10.1000/../escape","10.1234/x?y=1"]:
            with self.assertRaises(ValidationError):normalize_doi(value)
        self.assertEqual(parse_record(crossref(),self.paper.doi,"Crossref")["title"],"A fixture")
        data=crossref()
        data["message"]["type"]="posted-content"
        with self.assertRaises(ValidationError):parse_record(data,self.paper.doi,"Crossref")
        self.assertTrue(valid_orcid("0000-0002-1825-0097"))
        self.assertFalse(valid_orcid("0000-0002-1825-0098"))
        meta={"data":{"attributes":{"doi":"10.1234/entry","types":{"resourceTypeGeneral":"ConferencePaper"},
              "publisher":"Science","publicationYear":2025,"titles":[{"title":"Sample"}],"state":"findable"}}}
        with patch("journal.evidence.fetch_record",side_effect=[None,meta]):
            self.assertEqual(publication("10.1234/entry").title,"Sample")
        self.assertFalse(Paper.objects.filter(doi="10.1234/entry").exists())
        with patch("journal.evidence.fetch_record",side_effect=ConnectionError):
            self.assertContains(self.client.get("/reports/",{"q":"10.1010/test"}),"temporarily unavailable")

    @override_settings(LIVE=True, MAIL_KEY=secrets.token_urlsafe(32))
    @patch("journal.mail.httpx.post")
    def test_encrypted_mail_retry(self,post):
        job=enqueue(self.co.email,"Test mail","Sample test message")
        self.assertNotIn(self.co.email,job.payload)
        post.side_effect=[httpx.Response(429),httpx.Response(200)]
        send_next()
        job.refresh_from_db()
        self.assertEqual(job.last_status,429)
        MailJob.objects.update(due=timezone.now())
        send_next()
        self.assertFalse(MailJob.objects.exists())
        self.assertEqual(post.call_args_list[0].kwargs["headers"]["Idempotency-Key"],post.call_args_list[1].kwargs["headers"]["Idempotency-Key"])

    def test_otp_uses_system_time(self):
        with patch("journal.security.time.time", return_value=5000):
            self.assertEqual(otp_time(), 5000)
