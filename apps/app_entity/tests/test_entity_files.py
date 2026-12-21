"""Entity file upload / download views and model.

Files (images, pdf, txt, …) attach to a person or project, carry a title and a
date, are listed on the entity detail page and can be viewed inline or
downloaded.
"""

from datetime import date
from io import BytesIO

from django.contrib.auth import get_user_model
from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import Client, TestCase
from django.urls import reverse

from apps.app_entity.models import Entity, EntityFile, EntityType
from apps.app_base.dates import as_business_date

User = get_user_model()


class EntityFileTests(TestCase):
    def setUp(self):
        self.client = Client()
        self.officer = User.objects.create_user(
            username="officer_files", password="testpass", is_staff=True
        )
        self.entity = Entity.create(EntityType.PROJECT, name="Files Project")
        self.client.login(username="officer_files", password="testpass")

    def _upload(self, name="note.txt", content=b"hello", title="My note", date_str=""):
        return self.client.post(
            reverse("entity_file_upload", kwargs={"pk": self.entity.pk}),
            {
                "title": title,
                "date": date_str,
                "file": SimpleUploadedFile(name, content),
            },
        )

    def test_upload_creates_entity_file(self):
        response = self._upload(title="Contract scan")
        self.assertEqual(response.status_code, 302)
        entity_file = EntityFile.objects.get(entity=self.entity)
        self.assertEqual(entity_file.title, "Contract scan")
        self.assertEqual(as_business_date(entity_file.date), date.today())
        self.assertEqual(entity_file.officer, self.officer)
        self.assertTrue(entity_file.file.name.startswith("entity_files/"))

    def test_upload_uses_posted_date(self):
        self._upload(date_str="2026-05-01")
        self.assertEqual(as_business_date(EntityFile.objects.get().date), date(2026, 5, 1))

    def test_upload_without_title_is_rejected(self):
        response = self._upload(title="")
        self.assertEqual(response.status_code, 302)
        self.assertEqual(EntityFile.objects.count(), 0)

    def test_upload_without_file_is_rejected(self):
        response = self.client.post(
            reverse("entity_file_upload", kwargs={"pk": self.entity.pk}),
            {"title": "x", "date": ""},
        )
        self.assertEqual(response.status_code, 302)
        self.assertEqual(EntityFile.objects.count(), 0)

    def test_upload_rejects_disallowed_extension(self):
        response = self._upload(name="malware.exe", content=b"MZ")
        self.assertEqual(response.status_code, 302)
        self.assertEqual(EntityFile.objects.count(), 0)

    def test_detail_page_lists_files(self):
        self._upload()
        response = self.client.get(
            reverse("entity_detail", kwargs={"pk": self.entity.pk})
        )
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "My note")

    def test_download_serves_file_as_attachment(self):
        self._upload(content=b"file-bytes")
        entity_file = EntityFile.objects.get()
        response = self.client.get(
            reverse("entity_file_download", kwargs={"pk": entity_file.pk})
        )
        self.assertEqual(response.status_code, 200)
        self.assertEqual(b"".join(response.streaming_content), b"file-bytes")
        self.assertIn("inline;", response["Content-Disposition"])

        response = self.client.get(
            reverse("entity_file_download", kwargs={"pk": entity_file.pk}),
            {"download": "1"},
        )
        self.assertIn("attachment;", response["Content-Disposition"])

    def test_image_files_mark_is_image(self):
        self._upload(
            name="pic.png",
            content=BytesIO(b"").read(),
            title="Photo",
        )
        entity_file = EntityFile.objects.get()
        self.assertTrue(entity_file.is_image)
