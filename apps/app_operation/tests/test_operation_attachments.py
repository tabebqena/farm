"""Operation attachment upload / download views and model.

Documents and images attach to any operation (purchase, sale, expense, …),
are listed on the operation detail page and can be viewed inline or
downloaded.
"""

from datetime import date
from decimal import Decimal

from django.contrib.auth import get_user_model
from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import Client, TestCase
from django.urls import reverse

from apps.app_entity.models import Entity, EntityType
from apps.app_operation.models.attachments import OperationAttachment
from apps.app_operation.models.operation_type import OperationType
from apps.app_operation.models.proxies import CorrectionOperation
from apps.app_base.dates import as_business_date

User = get_user_model()


class OperationAttachmentTests(TestCase):
    def setUp(self):
        self.client = Client()
        self.officer = User.objects.create_user(
            username="officer_att", password="testpass", is_staff=True
        )
        self.system = Entity.create(EntityType.SYSTEM)
        self.project = Entity.create(EntityType.PROJECT, name="Att Project")
        self.operation = CorrectionOperation(
            source=self.system,
            destination=self.project,
            amount=Decimal("10.00"),
            operation_type=OperationType.CORRECTION_CREDIT,
            date=date.today(),
            description="correction",
            officer=self.officer,
        )
        self.operation.save()
        self.client.login(username="officer_att", password="testpass")

    def _upload(self, name="receipt.txt", content=b"receipt", title=""):
        return self.client.post(
            reverse(
                "operation_attachment_upload", kwargs={"pk": self.operation.pk}
            ),
            {
                "title": title,
                "date": "2026-06-01",
                "file": SimpleUploadedFile(name, content),
            },
        )

    def test_upload_creates_attachment(self):
        response = self._upload(title="Invoice scan")
        self.assertEqual(response.status_code, 302)
        attachment = OperationAttachment.objects.get(operation=self.operation)
        self.assertEqual(attachment.title, "Invoice scan")
        self.assertEqual(as_business_date(attachment.date), date(2026, 6, 1))
        self.assertEqual(attachment.officer, self.officer)
        self.assertTrue(attachment.file.name.startswith("operation_files/"))

    def test_upload_without_file_is_rejected(self):
        response = self.client.post(
            reverse(
                "operation_attachment_upload", kwargs={"pk": self.operation.pk}
            ),
            {"title": "x", "date": ""},
        )
        self.assertEqual(response.status_code, 302)
        self.assertEqual(OperationAttachment.objects.count(), 0)

    def test_upload_rejects_disallowed_extension(self):
        response = self._upload(name="bad.exe", content=b"MZ")
        self.assertEqual(response.status_code, 302)
        self.assertEqual(OperationAttachment.objects.count(), 0)

    def test_detail_page_lists_attachments(self):
        self._upload(title="Scan")
        response = self.client.get(
            reverse("operation_detail_view", kwargs={"pk": self.operation.pk})
        )
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "Scan")

    def test_download_serves_file(self):
        self._upload(content=b"file-bytes", title="Doc")
        attachment = OperationAttachment.objects.get()
        response = self.client.get(
            reverse(
                "operation_attachment_download", kwargs={"pk": attachment.pk}
            ),
            {"download": "1"},
        )
        self.assertEqual(response.status_code, 200)
        self.assertEqual(b"".join(response.streaming_content), b"file-bytes")
        self.assertIn("attachment;", response["Content-Disposition"])

    def test_image_attachment_marks_is_image(self):
        self._upload(name="photo.jpg", content=b"", title="Photo")
        self.assertTrue(OperationAttachment.objects.get().is_image)
