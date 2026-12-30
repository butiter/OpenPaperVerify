# Configuring an installation

Set environment variables in the runtime or your secret manager. Django does not read a local environment file automatically. Keep private values out of the repository, issue reports and build logs.

## Production settings

Set `OPV_ENV` to `production` for both the web process and the mail worker. The following settings are required.

| Variable | Purpose |
| --- | --- |
| `OPV_ORIGIN` | Public HTTPS origin without a path. Used for allowed hosts, email links, the sitemap and ORCID callbacks. |
| `OPV_SECRET` | A persistent random secret for Django signing and request verification. |
| `OPV_MFA_KEY` | A different persistent secret for authenticator enrollment, encrypted drafts and mail jobs. |
| `OPV_OWNER` | Institutional email of the initial administrator. |
| `OPV_CONTACT`, `OPV_EDITOR_CONTACT` | Public contact addresses for general and editorial requests. |
| `OPV_FROM_EMAIL`, `OPV_REPORT_FROM_EMAIL` | Verified sender addresses for account messages and report notifications. |
| `OPV_MAIL_KEY` | A Resend sending credential scoped to the sender domain. |
| `OPV_ORCID_ID`, `OPV_ORCID_SECRET` | Credentials for your own ORCID integration. Register the callback path `/auth/orcid/callback` under your origin. |
| `OPV_DB_NAME`, `OPV_DB_USER`, `OPV_DB_HOST` | PostgreSQL database name, role and host or socket directory. |

`OPV_DB_PORT` and `OPV_DB_PASSWORD` are optional when PostgreSQL uses other connection defaults or authentication methods.

Generate each application secret independently with a cryptographically secure generator. Both must have at least 50 characters. Keep protected backups. Replacing the encryption secret without migrating stored data makes prior encrypted records unreadable.

## Web and mail processes

Run migrations and collect the bundled static assets with the production configuration in place.

```sh
python manage.py check --deploy
python manage.py migrate
python manage.py collectstatic --noinput
```

Serve `config.wsgi:application` through a WSGI server. Run `python manage.py deliver` as a separate, supervised process with the same database and application secrets. Keep the system clock synchronized for authenticator codes.

The default client address comes from the direct network peer. When using a trusted reverse proxy, specify its exact IP addresses or CIDR ranges in the space-separated `OPV_TRUSTED_PROXIES` setting. Configure the proxy to overwrite `X-Real-IP` with the verified client address. Enable `OPV_PROXY_HTTPS=1` only if clients cannot reach the application directly and the proxy replaces `X-Forwarded-Proto` on every request.

## First administrator

Start with an empty database. No institutions or privileged accounts are bundled. Before registration, verify the owner's institutional domain and create an Institution record for that exact domain. In `python manage.py shell`, use the following after replacing the example organization details with independently verified values.

```python
from django.conf import settings
from journal.models import Institution

domain = settings.OWNER_EMAIL.rsplit("@", 1)[1]
Institution.objects.get_or_create(domain=domain, defaults={"name": "Example University"})
```

Register the owner address through the regular email flow and enroll an authenticator. Save the recovery codes securely. Staff access and verified researcher status are separate. Assign another editor to handle conflicts of interest.

Before accepting public submissions, review the contact information, privacy notice, terms and institutional approval procedures for your deployment.
