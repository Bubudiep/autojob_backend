import io
import json
import shutil
import tempfile
import zipfile
from pathlib import Path

from django.core.cache import cache
from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import TestCase, override_settings
from rest_framework.test import APIClient

from apps.accounts.models import User
from apps.companies.models import Company, CompanyFile
from apps.workforce.models import Factory, Worker

from .crypto import encrypt_file

PASSWORD = "mat-khau-backup-123"


def client_for(user, company):
    c = APIClient()
    c.force_authenticate(user)
    c.credentials(HTTP_X_COMPANY_KEY=company.api_key)
    return c


class BackupRestoreTests(TestCase):
    @classmethod
    def setUpClass(cls):
        cls._tmp = tempfile.mkdtemp()
        cls._override = override_settings(MEDIA_ROOT=Path(cls._tmp))
        cls._override.enable()
        super().setUpClass()

    @classmethod
    def tearDownClass(cls):
        super().tearDownClass()
        cls._override.disable()
        shutil.rmtree(cls._tmp, ignore_errors=True)

    def setUp(self):
        cache.clear()  # rate limit "backup"
        self.company = Company.objects.create(code="bk", name="BK")
        self.other = Company.objects.create(code="bk2", name="BK2")
        self.owner = User.objects.create_user("own", "x-pass-123", company=self.company, role="owner")
        self.admin = User.objects.create_user("ad", "x-pass-123", company=self.company, role="admin")
        self.worker_user = User.objects.create_user("nv", "x-pass-123", company=self.company, role="worker")
        self.factory = Factory.objects.create(company=self.company, name="Nhà máy 1")
        self.worker = Worker.objects.create(company=self.company, user=self.worker_user, full_name="NLĐ 1")
        res = client_for(self.owner, self.company).post(
            "/api/files/", {"file": SimpleUploadedFile("hd.pdf", b"%PDF-noi-dung", "application/pdf")}, format="multipart")
        self.assertEqual(res.status_code, 201, res.data)
        self.file = CompanyFile.objects.get(pk=res.data["id"])
        self.other_factory = Factory.objects.create(company=self.other, name="Của công ty khác")

    def export(self, user=None, company=None, password=PASSWORD):
        return client_for(user or self.owner, company or self.company).post(
            "/api/backup/export/", {"password": password}, format="json")

    def restore(self, blob, password=PASSWORD, dry_run=False, user=None, company=None):
        return client_for(user or self.owner, company or self.company).post(
            "/api/backup/restore/",
            {"file": SimpleUploadedFile("b.ajbak", blob), "password": password, "dry_run": "true" if dry_run else "false"},
            format="multipart")

    def test_export_delete_restore(self):
        res = self.export()
        self.assertEqual(res.status_code, 200)
        blob = b"".join(res.streaming_content)
        self.assertTrue(blob.startswith(b"AUTOJOB-BACKUP-1"))
        self.assertNotIn("NLĐ 1".encode(), blob)  # đã mã hoá, không đọc được nội dung

        # xoá nhầm: nhà máy, NLĐ, file (cả bản ghi lẫn file trên đĩa)
        factory_id, worker_id, file_id = self.factory.pk, self.worker.pk, self.file.pk
        file_path = Path(self.file.file.path)
        self.worker.delete()
        self.factory.delete()
        self.file.file.delete(save=False)
        self.file.delete()
        Factory.objects.create(company=self.company, name="Tạo sau khi backup")  # dữ liệu mới phải còn nguyên

        dry = self.restore(blob, dry_run=True)
        self.assertEqual(dry.status_code, 200, dry.data)
        self.assertEqual(dry.data["created"].get("workforce.Factory"), 1)
        self.assertFalse(Factory.objects.filter(pk=factory_id).exists())  # dry run không ghi gì

        res = self.restore(blob)
        self.assertEqual(res.status_code, 200, res.data)
        self.assertEqual(res.data["created"]["workforce.Factory"], 1)
        self.assertEqual(res.data["created"]["workforce.Worker"], 1)
        self.assertEqual(res.data["created"]["companies.CompanyFile"], 1)
        self.assertEqual(res.data["files_restored"], 1)
        self.assertEqual(Factory.objects.get(pk=factory_id).name, "Nhà máy 1")
        self.assertEqual(Worker.objects.get(pk=worker_id).user_id, self.worker_user.pk)
        self.assertEqual(file_path.read_bytes(), b"%PDF-noi-dung")
        self.assertTrue(Factory.objects.filter(name="Tạo sau khi backup").exists())
        self.assertTrue(Factory.objects.filter(pk=self.other_factory.pk).exists())

        # chạy lại: không còn gì để bù
        again = self.restore(blob)
        self.assertEqual(again.data["created_total"], 0)

    def test_only_owner_and_admin(self):
        self.assertEqual(self.export(user=self.admin).status_code, 200)
        staff = User.objects.create_user("st", "x-pass-123", company=self.company, role="staff")
        self.assertEqual(self.export(user=staff).status_code, 403)
        self.assertEqual(self.export(user=self.worker_user).status_code, 403)
        self.assertEqual(self.export(password="ngan").status_code, 400)

    def test_wrong_password_and_other_company(self):
        blob = b"".join(self.export().streaming_content)
        res = self.restore(blob, password="sai-mat-khau")
        self.assertEqual(res.status_code, 400)
        self.assertIn("Sai mật khẩu", res.data["detail"])
        other_owner = User.objects.create_user("own2", "x-pass-123", company=self.other, role="owner")
        res = self.restore(blob, user=other_owner, company=self.other)
        self.assertEqual(res.status_code, 400)
        self.assertIn("công ty khác", res.data["detail"])

    def _crafted(self, records):
        """Backup tự chế (người có mật khẩu sửa nội dung) để thử các đường tấn công."""
        buf = io.BytesIO()
        with zipfile.ZipFile(buf, "w") as zf:
            zf.writestr("manifest.json", json.dumps({"format": 1, "company": {"id": self.company.id, "code": "bk"}}))
            for label, rows in records.items():
                zf.writestr(f"data/{label}.json", json.dumps(rows))
        buf.seek(0)
        out = io.BytesIO()
        encrypt_file(buf, out, PASSWORD)
        return out.getvalue()

    def test_crafted_backup_cannot_escalate_or_touch_other_company(self):
        # bản ghi gắn công ty khác → từ chối cả file
        blob = self._crafted({"workforce.Factory": [
            {"model": "workforce.factory", "pk": 999_001, "fields": {"company": self.other.id, "name": "x"}}]})
        res = self.restore(blob)
        self.assertEqual(res.status_code, 400)
        self.assertFalse(Factory.objects.filter(pk=999_001).exists())

        # tài khoản tự gắn superuser / staff → được tạo nhưng luôn là tài khoản thường
        blob = self._crafted({"accounts.User": [{"model": "accounts.user", "pk": 999_002, "fields": {
            "company": self.company.id, "username": "hacker", "login_id": "bk:hacker", "password": "!",
            "role": "owner", "is_superuser": True, "is_staff": True, "is_active": True,
            "date_joined": "2026-01-01T00:00:00Z", "groups": [], "user_permissions": []}}]})
        res = self.restore(blob)
        self.assertEqual(res.status_code, 200, res.data)
        u = User.objects.get(pk=999_002)
        self.assertFalse(u.is_superuser or u.is_staff)

        # đường dẫn file trỏ ra ngoài thư mục công ty → không ghi file
        blob = self._crafted({"companies.CompanyFile": [{"model": "companies.companyfile", "pk": 999_003, "fields": {
            "company": self.company.id, "file": "../../evil.txt", "original_name": "e", "category": "documents",
            "size": 1, "content_type": "text/plain", "created_at": "2026-01-01T00:00:00Z",
            "updated_at": "2026-01-01T00:00:00Z"}}]})
        res = self.restore(blob)
        self.assertEqual(res.status_code, 200, res.data)
        self.assertEqual(res.data["files_restored"], 0)
