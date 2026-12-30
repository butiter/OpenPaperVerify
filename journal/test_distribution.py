"""Checks for a fresh, independently configured installation."""
from django.core import mail
from django.test import TestCase, override_settings

from .mail import enqueue
from .models import Institution, Researcher


@override_settings(ORIGIN="https://papers.example.org",
                   SITE_CONTACT="contact@example.org",
                   EDITOR_CONTACT="desk@example.org",
                   REPORT_FROM_EMAIL="reports@example.org",
                   DEFAULT_FROM_EMAIL="accounts@example.org")
class DistributionTests(TestCase):
    def test_empty_install(self):
        self.assertFalse(Researcher.objects.exists())
        self.assertFalse(Institution.objects.exists())

    def test_public_links_follow_configuration(self):
        self.assertContains(self.client.get("/robots.txt"), "https://papers.example.org/sitemap.xml")
        self.assertContains(self.client.get("/sitemap.xml"), "<loc>https://papers.example.org/</loc>")
        self.assertContains(self.client.get("/"), 'href="mailto:contact@example.org"')
        self.assertContains(self.client.get("/guidelines/"), "mailto:desk@example.org")
        self.assertContains(self.client.get("/guide/"), 'href="https://papers.example.org/guide/"')

    def test_email_follows_configuration(self):
        for category, sender in (("accounts", "accounts@example.org"), ("reports", "reports@example.org")):
            enqueue("reader@example.org", "Example", "Sample", category=category)
            message = mail.outbox[-1]
            self.assertEqual(message.from_email, sender)
            self.assertIn("https://papers.example.org", message.body)
            self.assertIn('href="https://papers.example.org"', message.alternatives[0].content)
        with self.assertRaises(ValueError):
            enqueue("reader@example.org", "Example", "Sample", link="https://different.example.org/")
