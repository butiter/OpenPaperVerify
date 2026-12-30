from django.conf import settings
from django.db import connection
from django.http import HttpResponse
from django.urls import reverse
from django.views.decorators.http import require_GET
from xml.sax.saxutils import escape

from .models import Report, Stage


def health(request):
    with connection.cursor() as cur:
        cur.execute("SELECT 1")
        cur.fetchone()
    return HttpResponse("ok", content_type="text/plain")


@require_GET
def robots(request):
    return HttpResponse("User-agent: *\nDisallow: /account/\nDisallow: /editor/\nDisallow: /auth/\n"
                        "Disallow: /login/\nDisallow: /join/\nDisallow: /submit/\nDisallow: /revise/\n"
                        f"Sitemap: {settings.ORIGIN}/sitemap.xml\n", content_type="text/plain")


@require_GET
def sitemap(request):
    paths = [reverse(p) for p in ("home", "reports", "about", "guide", "guidelines", "privacy", "terms")]
    paths.extend(r.get_absolute_url() for r in Report.objects.filter(stage=Stage.PUBLIC).only("id")[:49000])
    urls = "".join(f"<url><loc>{escape(settings.ORIGIN + path)}</loc></url>\n" for path in paths)
    return HttpResponse('<?xml version="1.0" encoding="UTF-8"?>\n'
                        '<urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">'
                        + urls + "</urlset>", content_type="application/xml")
