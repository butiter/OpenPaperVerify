"""Publication metadata and reproducibility checks. No user-provided repository URL is fetched."""
import html
import re
from urllib.parse import quote, urlsplit, unquote

import httpx
from django.conf import settings
from django.core.exceptions import ValidationError
from django.utils import timezone
from django.utils.html import strip_tags

from .models import Paper
from .security import public_https


def normalize_doi(raw):
    value = re.sub(r"^(?:https?://(?:dx\.)?doi\.org/|doi:\s*)", "", raw.strip(), flags=re.I)
    value = unquote(value).lower()
    if (len(value) > 255 or not re.fullmatch(r"10\.[0-9]{4,9}/[-._;()/:a-z0-9+]+", value)
            or ".." in value.split("/") or "." in value.split("/")):
        raise ValidationError("Enter a DOI such as 10.1038/nature14539 or its doi.org link.")
    if value.startswith(("10.48550/arxiv.", "10.1101/", "10.21203/rs.", "10.20944/preprints.",
                         "10.2139/ssrn.", "10.31234/osf.io/", "10.26434/chemrxiv")):
        raise ValidationError("Please use the DOI of the final journal or conference publication.")
    return value


def clean_text(value, limit=300):
    return " ".join(strip_tags(html.unescape(str(value))).split())[:limit]


def first(values):
    return values[0] if isinstance(values, list) and values else ""


def fetch_record(base, doi):
    try:
        resp = httpx.get(base + quote(doi, safe="/"), timeout=httpx.Timeout(7, connect=4),
                         headers={"Accept": "application/json",
                                  "User-Agent": f"OpenPaperVerify/1.0 (mailto:{settings.SITE_CONTACT})"})
        if resp.status_code == 404:
            return None
        resp.raise_for_status()
        return resp.json()
    except (httpx.HTTPError, ValueError) as exc:
        raise ConnectionError from exc


def author_record(people):
    names, ids = [], []
    for person in people:
        name = clean_text(person.get("name") or " ".join(
            str(person.get(p) or "") for p in ("given", "family")), 160)
        if name and len(names) < 12:
            names.append(name)
        linked = [person.get("ORCID")] + [n.get("nameIdentifier") for n in person.get("nameIdentifiers", [])]
        for value in linked:
            if value and "orcid.org/" in value.lower():
                ids.append(value.strip("/").split("/")[-1].upper())
    if len(people) > 12:
        names.append("et al.")
    return ", ".join(names), ids


WRONG_TYPE = "This record is not a published journal article or conference paper. Use the final publication DOI."


def parse_record(data, doi, source):
    try:
        if source == "Crossref":
            meta = data["message"]
            registered = meta["DOI"].lower()
            if meta["type"] not in ("journal-article", "proceedings-article") or meta.get("subtype") == "preprint":
                raise ValidationError(WRONG_TYPE)
            title = first(meta.get("title"))
            venue = first(meta.get("container-title")) or (meta.get("event") or {}).get("name")
            date = meta.get("published-online") or meta.get("published") or meta.get("issued")
            year = int(date["date-parts"][0][0])
            authors, ids = author_record(meta.get("author", []))
        else:
            meta = data["data"]["attributes"]
            registered = meta["doi"].lower()
            kind = meta["types"].get("resourceTypeGeneral")
            if kind not in ("JournalArticle", "ConferencePaper") or meta.get("state") != "findable":
                raise ValidationError(WRONG_TYPE)
            title = meta["titles"][0]["title"]
            venue = (meta.get("container") or {}).get("title") or meta["publisher"]
            year = int(meta["publicationYear"])
            authors, ids = author_record(meta.get("creators", []))
        if registered != doi or not title or not venue or year > timezone.now().year + 1 or year < 1000:
            raise ValueError
        if "preprint" in str(venue).lower():
            raise ValidationError(WRONG_TYPE)
        return dict(title=clean_text(title, 650), venue=clean_text(venue), year=year, authors=authors,
                    author_ids=ids, source=source)
    except (LookupError, TypeError, ValueError, AttributeError) as exc:
        raise ValidationError("Publication details are incomplete. Contact the editors with the DOI.") from exc


def publication(raw, create=False):
    doi = normalize_doi(raw)
    cached = Paper.objects.filter(doi=doi).first()
    if cached:
        return cached
    temporary = False
    for source, base in [("Crossref", "https://api.crossref.org/works/"),
                         ("DataCite", "https://api.datacite.org/dois/")]:
        try:
            record = fetch_record(base, doi)
        except ConnectionError:
            temporary = True
            continue
        if record is not None:
            attrs = parse_record(record, doi, source)
            if create:
                return Paper.objects.get_or_create(doi=doi, defaults=attrs)[0]
            return Paper(doi=doi, **attrs)
    if temporary:
        raise ValidationError("The DOI registry is temporarily unavailable. Try again shortly.")
    raise ValidationError("We could not locate a formal publication at this DOI. Check the identifier.")


def pin(url, version, role):
    """Accept commit URLs, versioned research archives or full independent hashes."""
    public_https(url)
    parsed = urlsplit(url)
    host = (parsed.hostname or "").lower()
    path = unquote(parsed.path).strip("/")
    pieces = path.split("/")
    if parsed.query or (parsed.fragment and re.search(r"(?i)token|credential|secret|access_key|password", parsed.fragment)):
        raise ValidationError("Use a permanent public URL without query parameters or access tokens.")
    if version and not re.fullmatch(r"(?:[a-f0-9]{40}|[a-f0-9]{64})", version, re.I):
        raise ValidationError("Enter a 40-character commit ID or a 64-character SHA-256, or leave the version blank for a pinned link.")
    if not path or any(x.lower() in (".", "..", "latest", "master", "main", "head") for x in pieces):
        raise ValidationError("Link to a fixed commit or an immutable archive. Branch and latest links can change.")
    commit = re.search(r"(?:^|/)(?:tree|commit|blob|src|raw|resolve|commits)/([0-9a-f]{40})(?:/|$)", path, re.I)
    if commit:
        if len(version) == 40 and version.lower() != commit[1].lower():
            raise ValidationError("The commit ID does not match the permalink.")
        return
    if host in {"github.com", "gitlab.com", "huggingface.co", "bitbucket.org"} and re.search(
            r"/(?:tree|commit|blob|src|raw|resolve|commits)/", path, re.I):
        raise ValidationError("Replace the branch or tag in the URL with the full commit ID.")
    if host in {"zenodo.org", "www.zenodo.org"} and re.fullmatch(r"records?/[1-9][0-9]*(?:/files/[^/]+)?", path):
        return
    if host == "doi.org" and re.fullmatch(r"10\.5281/zenodo\.[1-9][0-9]*", path, re.I):
        return
    if host == "archive.softwareheritage.org" and re.search(r"swh:1:(rev|dir|rel|snp):[0-9a-f]{40}", path):
        return
    if not re.fullmatch(r"(?:[a-f0-9]{40}|[a-f0-9]{64})", version, re.I):
        raise ValidationError("Use a full commit permalink or version-specific Zenodo record. "
                              f"Otherwise include the full commit or SHA-256 below for the {role}.")
    if host in {"github.com", "gitlab.com", "huggingface.co", "bitbucket.org"} and len(pieces) < 2:
        raise ValidationError("Link directly to a repository, not an account.")
