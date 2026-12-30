from django.urls import path
from django.views.generic import TemplateView, RedirectView
from journal import accounts as a, editor as e, reports as r, views
from journal.contributions import OUTCOME_GUIDE


def editorial(name, section=None):
    return TemplateView.as_view(template_name=f"journal/{name}.html",
                                extra_context={"section": section or name, "canonical": f"/{name}/",
                                               "outcome_guide": OUTCOME_GUIDE.items()})


urlpatterns = [
    path("", r.home, name="home"),
    path("reports/", r.reports, name="reports"),
    path("reports/<uuid:pk>/", r.report, name="report"),
    path("reports/<uuid:pk>/sign/", r.sign, name="sign"),
    path("reports/<uuid:pk>/withdraw/", r.withdraw, name="withdraw"),
    path("reports/<uuid:pk>/comment/", r.comment, name="comment"),
    path("reports/<uuid:pk>/cite.bib", r.citation, name="citation"),
    path("comments/<int:pk>/remove/", r.remove_comment, name="remove_comment"),
    path("papers/<int:pk>/", r.paper, name="paper"),
    path("people/<uuid:public_id>/", r.profile, name="profile"),
    path("submit/", r.submit, name="submit"),
    path("submit/<int:paper_id>/<slug:kind>/", r.compose, name="compose"),
    path("revise/<uuid:report_id>/", r.compose, name="revise"),
    path("drafts/<uuid:stamp>/discard/", r.discard, name="discard"),
    path("join/", a.join, name="join"),
    path("join/verify/", a.verify_email, name="verify_email"),
    path("join/finish/", a.complete, name="complete"),
    path("login/", a.sign_in, name="login"),
    path("login/second-factor/", a.mfa, name="mfa"),
    path("login/second-factor/setup.svg", a.mfa_qr, name="mfa_qr"),
    path("logout/", a.sign_out, name="logout"),
    path("account/", a.account, name="account"),
    path("account/identity/", a.identity, name="identity"),
    path("account/forgot/", a.forgot, name="forgot"),
    path("account/password/", a.password_change, name="password"),
    path("account/reset/<uuid:public_id>/<str:token>/", a.reset, name="reset"),
    path("auth/orcid/", a.orcid_begin, name="orcid_begin"),
    path("auth/orcid/callback", a.orcid_callback, name="orcid_callback"),
    path("editor/", e.editor, name="editor"),
    path("editor/team/", e.team, name="team"),
    path("editor/review/<slug:kind>/<str:key>/", e.review, name="review"),
    path("guide/", editorial("guide"), name="guide"),
    path("about/", editorial("about"), name="about"),
    path("guidelines/", editorial("guidelines"), name="guidelines"),
    path("terms/", editorial("terms"), name="terms"),
    path("privacy/", editorial("privacy"), name="privacy"),
    path("robots.txt", views.robots),
    path("sitemap.xml", views.sitemap),
    path("healthz", views.health),
    path("favicon.ico", RedirectView.as_view(url="/static/mark.svg")),
]
