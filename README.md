# OpenPaperVerify

*Beyond Peer Review, Toward Verified Science.*

This repository contains the source code for [openpaperverify.com](https://openpaperverify.com/). The project’s developer personally covers the cost of hosting the site.

OpenPaperVerify is a Django application for publishing signed reports on research findings. Readers can search by title, DOI or researcher. Contributors describe each claim in their own words, document what they tested, and share the evidence for their conclusions.

## Contributing

We welcome code contributions from everyone. To fix a bug or improve the site, [run the project locally](#run-locally), [check your changes](#check-a-change) and open a pull request. Once we merge your code, we’ll deploy it to the live site as part of a release.

## What a report contains

| Method | Question |
| --- | --- |
| Reproducibility | Can the reported result be recovered under the original settings? |
| Ablation study | What happens when a component is removed or replaced? |
| Claim generalizability | Does the result hold across seeds, datasets or evaluation settings? |
| Claim challenge | Do the comparisons, data and analysis support the claim? |

These methods can be combined in one report. A contributor can also submit a claim challenge on its own. Reproduction badges describe the contributor’s assessment of an original-setting run. The other methods are reported separately.

The application supports institutional email verification, ORCID sign-in for identity checks, editorial review, coauthor signatures, private drafts and public discussion. Code and output links are optional at submission. An editor can decline a report when evidence is missing.

## Run locally

Use Python 3.11. The application starts in development mode with SQLite. Run the following from the repository root.

```sh
python -m venv .venv
```

Activate the virtual environment with `source .venv/bin/activate` on macOS or Linux, or `.\.venv\Scripts\Activate.ps1` in PowerShell. Then run

```sh
python -m pip install -r requirements.txt
python manage.py migrate
python manage.py runserver
```

Open [the local site](http://127.0.0.1:8000/). You can explore the guide and interactive example immediately.

For a local registration demo, add a fictional institution in a second terminal using the same virtual environment.

```sh
python manage.py shell -c "from journal.models import Institution; Institution.objects.get_or_create(domain='university.example', defaults={'name':'Example University'})"
```

Register with `reader@university.example`. Read the verification code from the development server's terminal, then choose a password. Development email goes to the console. Avoid real personal information in local demos.

Local signing and encryption keys are random per process. To keep sessions and encrypted drafts across restarts, provide persistent, independent `OPV_DEV_SECRET` and `OPV_DEV_MFA_KEY` values through your local environment. Live ORCID authorization is disabled in development. The test suite exercises that flow with mocked responses. Looking up an actual DOI contacts Crossref or DataCite.

## Check a change

```sh
python manage.py check
python manage.py makemigrations --check --dry-run
python manage.py test
```

Tests use an isolated database, generated test credentials and a local mail outbox. They cover registration, identity approval, editorial roles, signatures, evidence validation, publication and moderation.

## Project layout

- [config](config/) contains Django settings and URL routing.
- [journal](journal/) contains the application, migrations, mail worker and tests.
- [templates](templates/) contains server-rendered pages and email templates.
- [static](static/) contains the stylesheet, scripts, illustrations and fonts.

See [Configuration](CONFIGURATION.md) for self-hosting. The distribution contains application source and static assets. Each installation supplies its own infrastructure and credentials.

## License

OpenPaperVerify uses the [MIT + NO CLAUDE License (MITNC-1.0)](LICENSE).
It permits commercial use by eligible licensees. Section 2 excludes Anthropic,
its affiliates and other parties defined there. It also explains the rights of
independent users who choose their own tools. Redistributors must retain the
required notices and pass on the Section 2 restrictions.

Third-party components retain their own licenses.

## Third-party assets

The Inter and Newsreader fonts include their respective [Inter license](static/fonts/inter-LICENSE.txt) and [Newsreader license](static/fonts/newsreader-LICENSE.txt). The ORCID iD icon identifies the ORCID integration.
