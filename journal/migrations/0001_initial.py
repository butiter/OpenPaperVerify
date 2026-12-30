import django.db.models.deletion
import django.utils.timezone
import uuid
from django.conf import settings
from django.db import migrations, models


class Migration(migrations.Migration):

    initial = True

    dependencies = [
    ]

    operations = [
        migrations.CreateModel(
            name='Researcher',
            fields=[
                ('id', models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name='ID')),
                ('password', models.CharField(max_length=128, verbose_name='password')),
                ('last_login', models.DateTimeField(blank=True, null=True, verbose_name='last login')),
                ('email', models.EmailField(max_length=254, unique=True)),
                ('public_id', models.UUIDField(default=uuid.uuid4, editable=False, unique=True)),
                ('created', models.DateTimeField(auto_now_add=True)),
                ('is_active', models.BooleanField(default=True)),
                ('is_staff', models.BooleanField(default=False)),
                ('mfa_secret', models.TextField(blank=True)),
                ('mfa_last', models.BigIntegerField(default=-1)),
                ('recovery_hashes', models.JSONField(default=list)),
                ('name', models.CharField(blank=True, max_length=140)),
                ('orcid', models.CharField(blank=True, max_length=19, null=True, unique=True)),
                ('proof', models.URLField(blank=True, max_length=500)),
                ('consent_at', models.DateTimeField(blank=True, null=True)),
                ('identity', models.CharField(blank=True, choices=[('pending', 'Awaiting review'), ('approved', 'Approved'), ('returned', 'Changes requested')], max_length=12)),
                ('review_note', models.TextField(blank=True)),
                ('reviewed_at', models.DateTimeField(blank=True, null=True)),
            ],
            options={
                'abstract': False,
            },
        ),
        migrations.CreateModel(
            name='Institution',
            fields=[
                ('domain', models.CharField(max_length=253, primary_key=True, serialize=False)),
                ('name', models.CharField(max_length=180)),
                ('homepage', models.URLField(blank=True, max_length=500)),
                ('approved_at', models.DateTimeField(default=django.utils.timezone.now)),
            ],
        ),
        migrations.CreateModel(
            name='MailJob',
            fields=[
                ('id', models.UUIDField(default=uuid.uuid4, editable=False, primary_key=True, serialize=False)),
                ('payload', models.TextField()),
                ('created', models.DateTimeField(auto_now_add=True)),
                ('due', models.DateTimeField(db_index=True, default=django.utils.timezone.now)),
                ('attempts', models.PositiveSmallIntegerField(default=0)),
                ('category', models.CharField(max_length=20)),
                ('last_status', models.PositiveSmallIntegerField(default=0)),
            ],
        ),
        migrations.CreateModel(
            name='Paper',
            fields=[
                ('id', models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name='ID')),
                ('doi', models.CharField(max_length=255, unique=True)),
                ('title', models.CharField(max_length=650)),
                ('venue', models.CharField(max_length=300)),
                ('year', models.PositiveSmallIntegerField()),
                ('authors', models.TextField(blank=True)),
                ('author_ids', models.JSONField(default=list)),
                ('source', models.CharField(max_length=20)),
                ('created', models.DateTimeField(auto_now_add=True)),
            ],
        ),
        migrations.CreateModel(
            name='SignupTicket',
            fields=[
                ('id', models.UUIDField(default=uuid.uuid4, editable=False, primary_key=True, serialize=False)),
                ('email', models.EmailField(max_length=254)),
                ('digest', models.CharField(max_length=128)),
                ('created', models.DateTimeField(auto_now_add=True)),
                ('attempts', models.PositiveSmallIntegerField(default=0)),
                ('verified', models.BooleanField(default=False)),
                ('start_identity', models.BooleanField(default=False)),
            ],
        ),
        migrations.CreateModel(
            name='Throttle',
            fields=[
                ('key', models.CharField(max_length=64, primary_key=True, serialize=False)),
                ('count', models.PositiveIntegerField(default=0)),
                ('expires', models.DateTimeField(db_index=True)),
            ],
        ),
        migrations.CreateModel(
            name='Decision',
            fields=[
                ('id', models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name='ID')),
                ('target', models.CharField(db_index=True, max_length=90)),
                ('action', models.CharField(max_length=48)),
                ('reason', models.CharField(blank=True, max_length=1500)),
                ('created', models.DateTimeField(auto_now_add=True)),
                ('actor', models.ForeignKey(on_delete=django.db.models.deletion.PROTECT, to=settings.AUTH_USER_MODEL)),
            ],
        ),
        migrations.CreateModel(
            name='DomainRequest',
            fields=[
                ('id', models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name='ID')),
                ('email', models.EmailField(max_length=254)),
                ('domain', models.CharField(db_index=True, max_length=253)),
                ('name', models.CharField(max_length=180)),
                ('homepage', models.URLField(max_length=500)),
                ('status', models.CharField(choices=[('pending', 'Awaiting review'), ('approved', 'Approved'), ('returned', 'Changes requested')], default='pending', max_length=12)),
                ('created', models.DateTimeField(auto_now_add=True)),
            ],
            options={
                'constraints': [models.UniqueConstraint(condition=models.Q(('status', 'pending')), fields=('email',), name='one_pending_domain_request')],
            },
        ),
        migrations.AddField(
            model_name='researcher',
            name='institution',
            field=models.ForeignKey(on_delete=django.db.models.deletion.PROTECT, to='journal.institution'),
        ),
        migrations.CreateModel(
            name='Report',
            fields=[
                ('id', models.UUIDField(default=uuid.uuid4, editable=False, primary_key=True, serialize=False)),
                ('kind', models.CharField(choices=[('reproduction', 'Reproduction'), ('challenge', 'Claim challenge')], max_length=20)),
                ('finding', models.CharField(choices=[('confirmed', 'Confirmed'), ('partial', 'Partially confirmed'), ('not_reproduced', 'Not reproduced'), ('challenged', 'Claim challenged'), ('inconclusive', 'Inconclusive')], max_length=20)),
                ('target', models.CharField(max_length=400)),
                ('original', models.TextField(blank=True, max_length=1500)),
                ('change', models.TextField(blank=True, max_length=1500)),
                ('observed', models.TextField(max_length=2500)),
                ('code_url', models.URLField(max_length=1000)),
                ('results_url', models.URLField(max_length=1000)),
                ('code_version', models.CharField(blank=True, max_length=128)),
                ('results_version', models.CharField(blank=True, max_length=128)),
                ('notes', models.TextField(blank=True, max_length=12000)),
                ('stage', models.CharField(choices=[('waiting', 'Awaiting coauthors'), ('pending', 'In review'), ('returned', 'Changes requested'), ('public', 'Published'), ('withdrawn', 'Withdrawn')], db_index=True, default='pending', max_length=16)),
                ('revision', models.PositiveIntegerField(default=1)),
                ('review_note', models.TextField(blank=True)),
                ('submitted', models.DateTimeField(default=django.utils.timezone.now)),
                ('published', models.DateTimeField(blank=True, db_index=True, null=True)),
                ('updated', models.DateTimeField(auto_now=True)),
                ('lead', models.ForeignKey(on_delete=django.db.models.deletion.PROTECT, related_name='submissions', to=settings.AUTH_USER_MODEL)),
                ('paper', models.ForeignKey(on_delete=django.db.models.deletion.PROTECT, related_name='reports', to='journal.paper')),
            ],
            options={
                'ordering': ['-published', '-submitted'],
            },
        ),
        migrations.CreateModel(
            name='Comment',
            fields=[
                ('id', models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name='ID')),
                ('text', models.TextField(max_length=5000)),
                ('response', models.BooleanField(default=False)),
                ('proof', models.URLField(blank=True, max_length=500)),
                ('status', models.CharField(choices=[('pending', 'Awaiting review'), ('approved', 'Approved'), ('returned', 'Changes requested')], default='pending', max_length=12)),
                ('created', models.DateTimeField(auto_now_add=True)),
                ('note', models.TextField(blank=True)),
                ('removed', models.BooleanField(default=False)),
                ('person', models.ForeignKey(on_delete=django.db.models.deletion.PROTECT, related_name='comments', to=settings.AUTH_USER_MODEL)),
                ('report', models.ForeignKey(on_delete=django.db.models.deletion.PROTECT, related_name='comments', to='journal.report')),
            ],
            options={
                'ordering': ['created'],
            },
        ),
        migrations.CreateModel(
            name='Signature',
            fields=[
                ('id', models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name='ID')),
                ('signed_at', models.DateTimeField(blank=True, null=True)),
                ('original_author', models.BooleanField(default=False)),
                ('person', models.ForeignKey(on_delete=django.db.models.deletion.PROTECT, related_name='signatures', to=settings.AUTH_USER_MODEL)),
                ('report', models.ForeignKey(on_delete=django.db.models.deletion.CASCADE, related_name='signatures', to='journal.report')),
            ],
            options={
                'ordering': ['pk'],
            },
        ),
        migrations.AddConstraint(
            model_name='report',
            constraint=models.CheckConstraint(condition=models.Q(models.Q(('stage', 'public'), _negated=True), ('published__isnull', False), _connector='OR'), name='dated_public_report'),
        ),
        migrations.AddConstraint(
            model_name='report',
            constraint=models.CheckConstraint(condition=models.Q(models.Q(('kind', 'challenge'), _negated=True), models.Q(models.Q(('original', ''), _negated=True), models.Q(('change', ''), _negated=True)), _connector='OR'), name='challenge_has_contrast'),
        ),
        migrations.AddConstraint(
            model_name='signature',
            constraint=models.UniqueConstraint(fields=('report', 'person'), name='one_signature_per_report'),
        ),
    ]
