from django.conf import settings


def site(request):
    return {"site_origin": settings.ORIGIN, "site_contact": settings.SITE_CONTACT,
            "editor_contact": settings.EDITOR_CONTACT}
