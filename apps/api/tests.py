import shutil
import tempfile
from datetime import date, timedelta
from pathlib import Path
from urllib.parse import urlencode

from django.contrib.auth import authenticate
from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import TestCase, override_settings
from django.utils import timezone
from oauth2_provider.models import AccessToken, Application
from rest_framework.test import APIClient

from apps.accounts.models import User
from apps.companies.models import Company, CompanyFile, CompanySettings, Plan
from apps.payroll.models import Advance
from apps.workforce.models import EmploymentHistory, Factory, RecruitmentEntity, Worker


def image_bytes(fmt="JPEG", size=(8, 8), color=(200, 30, 30)) -> bytes:
    """Ảnh thật (Pillow) — upload ảnh giờ được đọc / nén ở server (apps/core/uploads.py)."""
    import io

    from PIL import Image

    buf = io.BytesIO()
    Image.new("RGB", size, color).save(buf, fmt)
    return buf.getvalue()


class TmpMediaMixin:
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


def client_for(user, company=None):
    c = APIClient()
    c.force_authenticate(user)
    if company is not None:
        c.credentials(HTTP_X_COMPANY_KEY=company.api_key)
    return c


class AccountTests(TmpMediaMixin, TestCase):
    def test_same_username_in_two_companies(self):
        a = Company.objects.create(code="a", name="A")
        b = Company.objects.create(code="b", name="B")
        ua = User.objects.create_user("admin", "pass-A-123", company=a, role="admin")
        ub = User.objects.create_user("admin", "pass-B-123", company=b, role="admin")
        self.assertEqual((ua.login_id, ub.login_id), ("a:admin", "b:admin"))
        self.assertTrue(hasattr(ua, "profile"))  # profile tự tạo

        self.assertEqual(authenticate(None, username="admin", password="pass-A-123", company="a"), ua)
        self.assertEqual(authenticate(None, username="admin", password="pass-B-123", company="b"), ub)
        self.assertIsNone(authenticate(None, username="admin", password="pass-A-123", company="b"))

    def test_inactive_company_cannot_login(self):
        a = Company.objects.create(code="a", name="A", is_active=False)
        User.objects.create_user("u", "pass-123-x", company=a)
        self.assertIsNone(authenticate(None, username="u", password="pass-123-x", company="a"))

    def test_company_folders_created(self):
        Company.objects.create(code="cty", name="C")
        for sub in ("documents", "imports", "branding"):
            self.assertTrue((Path(self._tmp) / "cty" / sub).is_dir())


class TenancyTests(TmpMediaMixin, TestCase):
    def setUp(self):
        self.a = Company.objects.create(code="cong-ty-a", name="A")
        self.b = Company.objects.create(code="cong-ty-b", name="B")
        self.admin_a = User.objects.create_user("admin", "x", company=self.a, role="admin")
        self.admin_b = User.objects.create_user("admin", "x", company=self.b, role="admin")
        self.worker_user = User.objects.create_user("nld1", "x", company=self.a, role="worker")
        self.other_worker_user = User.objects.create_user("nld2", "x", company=self.a, role="worker")
        self.w1 = Worker.objects.create(company=self.a, user=self.worker_user, full_name="NLĐ 1")
        self.w2 = Worker.objects.create(company=self.a, user=self.other_worker_user, full_name="NLĐ 2")
        self.factory_a = Factory.objects.create(company=self.a, name="Nhà máy A")
        self.factory_b = Factory.objects.create(company=self.b, name="Nhà máy B")

    def test_missing_key(self):
        res = client_for(self.admin_a).get("/api/workers/")
        self.assertEqual(res.status_code, 400)

    def test_wrong_company_key_forbidden(self):
        res = client_for(self.admin_a, self.b).get("/api/workers/")
        self.assertEqual(res.status_code, 403)

    def test_list_only_own_company(self):
        res = client_for(self.admin_a, self.a).get("/api/factories/")
        self.assertEqual([f["name"] for f in res.data["results"]], ["Nhà máy A"])

    def test_cannot_reference_other_company_fk(self):
        res = client_for(self.admin_a, self.a).post(
            "/api/employment-histories/",
            {"worker": self.w1.id, "factory": self.factory_b.id, "join_date": "2026-01-01"},
            format="json",
        )
        self.assertEqual(res.status_code, 400)
        self.assertIn("factory", res.data)

    def test_worker_sees_only_own_data(self):
        EmploymentHistory.objects.create(company=self.a, worker=self.w1, factory=self.factory_a, join_date=date(2026, 1, 1))
        EmploymentHistory.objects.create(company=self.a, worker=self.w2, factory=self.factory_a, join_date=date(2026, 1, 1))
        res = client_for(self.worker_user, self.a).get("/api/employment-histories/")
        self.assertEqual([r["worker"] for r in res.data["results"]], [self.w1.id])
        # worker không xem được danh sách tài khoản / nhật ký
        self.assertEqual(client_for(self.worker_user, self.a).get("/api/members/").status_code, 403)
        self.assertEqual(client_for(self.worker_user, self.a).get("/api/action-logs/").status_code, 403)

    def test_worker_create_advance_forced_to_self(self):
        res = client_for(self.worker_user, self.a).post(
            "/api/advances/", {"amount": "500000", "worker": self.w2.id, "reason": "ốm"}, format="json"
        )
        self.assertEqual(res.status_code, 201, res.data)
        self.assertEqual(Advance.objects.get(pk=res.data["id"]).worker, self.w1)
        # nhưng không sửa / xoá được
        res = client_for(self.worker_user, self.a).patch(f"/api/advances/{res.data['id']}/", {"amount": 1}, format="json")
        self.assertEqual(res.status_code, 403)

    def test_staff_cannot_write_admin_resources(self):
        staff = User.objects.create_user("staff", "x", company=self.a, role="staff")
        res = client_for(staff, self.a).post("/api/factories/", {"name": "X"}, format="json")
        self.assertEqual(res.status_code, 403)

    def test_file_upload_isolated_and_quota(self):
        plan = Plan.objects.create(code="tiny", name="Tiny", max_storage_mb=0)
        upload = SimpleUploadedFile("hop dong.pdf", b"%PDF-1.4 test", content_type="application/pdf")
        res = client_for(self.admin_a, self.a).post("/api/files/", {"file": upload}, format="multipart")
        self.assertEqual(res.status_code, 201, res.data)
        obj = CompanyFile.objects.get(pk=res.data["id"])
        self.assertTrue(obj.file.name.startswith("cong-ty-a/documents/"))
        res = client_for(self.admin_b, self.b).get(f"/api/files/{obj.pk}/download/")
        self.assertEqual(res.status_code, 404)

        self.a.plan = plan
        self.a.save()
        upload = SimpleUploadedFile("b.pdf", b"x", content_type="application/pdf")
        res = client_for(self.admin_a, self.a).post("/api/files/", {"file": upload}, format="multipart")
        self.assertEqual(res.status_code, 400)

    def test_plan_limits_workers(self):
        self.a.plan = Plan.objects.create(code="w1", name="W1", max_workers=1)
        self.a.save()
        api = client_for(self.admin_a, self.a)
        Worker.objects.filter(company=self.a).delete()
        self.assertEqual(api.post("/api/workers/", {"full_name": "A"}, format="json").status_code, 201)
        res = api.post("/api/workers/", {"full_name": "B"}, format="json")
        self.assertEqual(res.status_code, 400)
        self.assertIn("giới hạn 1 người lao động", str(res.data))
        self.a.max_workers_override = 5  # ghi đè gói
        self.a.save()
        self.assertEqual(api.post("/api/workers/", {"full_name": "B"}, format="json").status_code, 201)
        row = client_for(User.objects.create_superuser("root", "root-pass-123")).get(f"/api/console/companies/{self.a.id}/").data
        self.assertEqual((row["workers_count"], row["max_workers"]), (2, 5))

    def test_plan_limits_factories_and_partners(self):
        self.a.plan = Plan.objects.create(code="f1", name="F1", max_factories=1, max_partners=0)
        self.a.save()
        api = client_for(self.admin_a, self.a)
        Factory.objects.filter(company=self.a).delete()
        RecruitmentEntity.objects.filter(company=self.a).delete()
        self.assertEqual(api.post("/api/factories/", {"name": "NM1"}, format="json").status_code, 201)
        res = api.post("/api/factories/", {"name": "NM2"}, format="json")
        self.assertEqual(res.status_code, 400)
        self.assertIn("giới hạn 1 nhà máy", str(res.data))
        res = api.post("/api/recruitment-entities/", {"name": "ĐT"}, format="json")
        self.assertIn("giới hạn 0 nhà chính / đối tác", str(res.data))
        self.a.max_partners_override = 2
        self.a.save()
        self.assertEqual(api.post("/api/recruitment-entities/", {"name": "ĐT"}, format="json").status_code, 201)

    def test_me_returns_company_key(self):
        res = client_for(self.admin_a).get("/api/me/")
        self.assertEqual(res.data["company"]["api_key"], self.a.api_key)
        self.assertEqual(res.data["role"], "admin")

    def test_company_admin_creates_member_in_own_company(self):
        res = client_for(self.admin_a, self.a).post(
            "/api/members/",
            {"username": "moi", "password": "Mk-dai-du-8", "role": "staff", "company": self.b.id},
            format="json",
        )
        self.assertEqual(res.status_code, 201, res.data)
        self.assertEqual(User.objects.get(pk=res.data["id"]).company, self.a)  # bỏ qua company client gửi


class ConsoleTests(TmpMediaMixin, TestCase):
    def setUp(self):
        self.root = User.objects.create_superuser("root", "root-pass-123")
        self.company = Company.objects.create(code="hl", name="HL")
        self.company_admin = User.objects.create_user("admin", "x", company=self.company, role="admin")

    def test_only_platform_admin(self):
        self.assertEqual(client_for(self.company_admin).get("/api/console/companies/").status_code, 403)
        self.assertEqual(client_for(self.root).get("/api/console/companies/").status_code, 200)

    def test_create_company_and_account_with_quota(self):
        c = client_for(self.root)
        plan = c.post("/api/console/plans/", {"code": "p1", "name": "P1", "max_users": 1}, format="json").data
        res = c.post("/api/console/companies/", {"code": "moi", "name": "Mới", "plan": plan["id"]}, format="json")
        self.assertEqual(res.status_code, 201, res.data)
        self.assertTrue(res.data["api_key"].startswith("ck_"))
        cid = res.data["id"]
        ok = c.post("/api/console/accounts/", {"company": cid, "username": "a1", "password": "Mk-dai-du-8"}, format="json")
        self.assertEqual(ok.status_code, 201, ok.data)
        full = c.post("/api/console/accounts/", {"company": cid, "username": "a2", "password": "Mk-dai-du-8"}, format="json")
        self.assertEqual(full.status_code, 400)
        # mã công ty không đổi được
        res = c.patch(f"/api/console/companies/{cid}/", {"code": "khac"}, format="json")
        self.assertEqual(res.status_code, 400)

    def test_platform_admin_cannot_enter_company(self):
        # hai app tách biệt: quản trị nền tảng không đọc dữ liệu công ty qua API công ty
        res = client_for(self.root, self.company).get("/api/workers/")
        self.assertEqual(res.status_code, 403)


@override_settings(FRONTEND_OAUTH_CLIENT_ID="t-front", ADMIN_OAUTH_CLIENT_ID="t-admin")
class AppSeparationTests(TmpMediaMixin, TestCase):
    """frontend/ và admin/: token, trang đăng nhập và phiên không dùng lẫn được."""

    def setUp(self):
        self.root = User.objects.create_superuser("root", "root-pass-123")
        self.company = Company.objects.create(code="hl", name="HL")
        self.member = User.objects.create_user("nv01", "nv-pass-123", company=self.company, role="admin")
        self.front = Application.objects.create(
            client_id="t-front", name="F", client_type=Application.CLIENT_PUBLIC,
            authorization_grant_type=Application.GRANT_AUTHORIZATION_CODE,
            redirect_uris="http://localhost:4022/auth/callback", skip_authorization=True,
        )
        self.admin_app = Application.objects.create(
            client_id="t-admin", name="A", client_type=Application.CLIENT_PUBLIC,
            authorization_grant_type=Application.GRANT_AUTHORIZATION_CODE,
            redirect_uris="http://localhost:4021/auth/callback", skip_authorization=True,
        )

    def bearer(self, user, app, company=None):
        tok = AccessToken.objects.create(
            user=user, application=app, token=f"tok-{user.pk}-{app.pk}",
            expires=timezone.now() + timedelta(hours=1), scope="read write",
        )
        c = APIClient()
        c.credentials(HTTP_AUTHORIZATION=f"Bearer {tok.token}",
                      **({"HTTP_X_COMPANY_KEY": company.api_key} if company else {}))
        return c

    def test_tokens_only_work_for_their_app(self):
        self.assertEqual(self.bearer(self.member, self.front, self.company).get("/api/workers/").status_code, 200)
        self.assertEqual(self.bearer(self.member, self.admin_app, self.company).get("/api/workers/").status_code, 403)
        self.assertEqual(self.bearer(self.root, self.admin_app).get("/api/console/companies/").status_code, 200)
        self.assertEqual(self.bearer(self.root, self.front).get("/api/console/companies/").status_code, 403)

    def test_platform_password_login_on_admin_page(self):
        c = APIClient()
        url = "/api/public/platform-login/"
        for creds in ({"username": "nv01", "password": "nv-pass-123"}, {"username": "hl:nv01", "password": "nv-pass-123"},
                      {"username": "root", "password": "sai"}):
            self.assertEqual(c.post(url, creds, format="json").status_code, 400, creds)
        res = c.post(url, {"username": "root", "password": "root-pass-123"}, format="json")
        self.assertEqual(res.status_code, 200, res.content)
        data = res.json()
        self.assertTrue(data["refresh_token"])
        api = APIClient()
        api.credentials(HTTP_AUTHORIZATION=f"Bearer {data['access_token']}")
        self.assertEqual(api.get("/api/console/companies/").status_code, 200)
        api.credentials(HTTP_AUTHORIZATION=f"Bearer {data['access_token']}", HTTP_X_COMPANY_KEY=self.company.api_key)
        self.assertEqual(api.get("/api/workers/").status_code, 403)
        self.assertNotIn("sessionid", res.cookies)
        # refresh token dùng được với /o/token/ như luồng cũ
        r2 = c.post("/o/token/", {"grant_type": "refresh_token", "refresh_token": data["refresh_token"], "client_id": "t-admin"})
        self.assertEqual(r2.status_code, 200, r2.content)

    def authorize_url(self, client_id):
        return "/o/authorize/?" + urlencode({
            "response_type": "code", "client_id": client_id, "redirect_uri": "x",
            "code_challenge": "a" * 43, "code_challenge_method": "S256", "state": "s",
        })

    def test_company_password_login_on_frontend_page(self):
        from django.core.cache import cache

        cache.clear()
        url = "/api/public/company-login/"
        c = APIClient()
        # sai mã công ty / sai mật khẩu / tài khoản nền tảng → cùng 1 thông báo chung
        for body in ({"company": "xx", "username": "nv01", "password": "nv-pass-123"},
                     {"company": "hl", "username": "nv01", "password": "sai"},
                     {"company": "hl", "username": "root", "password": "root-pass-123"}):
            res = c.post(url, body, format="json")
            self.assertEqual(res.status_code, 400)
            self.assertEqual(res.data["detail"], "Sai mã công ty, tên đăng nhập hoặc mật khẩu.")
        res = c.post(url, {"company": "HL", "username": "nv01", "password": "nv-pass-123"}, format="json")
        self.assertEqual(res.status_code, 200, res.data)
        self.assertNotIn("sessionid", res.cookies)
        self.assertFalse(any("session" in k for k in res.cookies))
        tok = APIClient()
        tok.credentials(HTTP_AUTHORIZATION=f"Bearer {res.data['access_token']}", HTTP_X_COMPANY_KEY=self.company.api_key)
        self.assertEqual(tok.get("/api/workers/").status_code, 200)
        self.assertEqual(tok.get("/api/console/companies/").status_code, 403)  # token app công ty không vào console
        ref = c.post("/o/token/", {"grant_type": "refresh_token", "refresh_token": res.data["refresh_token"],
                                   "client_id": "t-front"})
        self.assertEqual(ref.status_code, 200)

    @override_settings(LOGIN_MAX_FAILURES=3)
    def test_login_locks_account_after_repeated_failures(self):
        from django.core.cache import cache

        cache.clear()
        url = "/api/public/company-login/"
        c = APIClient()
        ok = {"company": "hl", "username": "nv01", "password": "nv-pass-123"}
        bad = {**ok, "password": "sai"}
        self.assertEqual(c.post(url, bad, format="json").status_code, 400)
        self.assertEqual(c.post(url, ok, format="json").status_code, 200)  # đúng → xoá bộ đếm
        for _ in range(3):
            self.assertEqual(c.post(url, bad, format="json").status_code, 400)
        # đã sai 3 lần → khoá tạm, kể cả khi nhập đúng
        self.assertEqual(c.post(url, ok, format="json").status_code, 429)
        cache.clear()

    def test_each_app_has_its_own_login_page(self):
        self.assertIn("/accounts/admin-login/", self.client.get(self.authorize_url("t-admin"))["Location"])
        self.assertIn("/accounts/login/", self.client.get(self.authorize_url("t-front"))["Location"])

    def test_sessions_are_separate_and_can_coexist(self):
        # đăng nhập app công ty → app quản trị vẫn bắt đăng nhập riêng
        self.client.post("/accounts/login/", {"company": "hl", "username": "nv01", "password": "nv-pass-123"})
        self.assertIn("/accounts/admin-login/", self.client.get(self.authorize_url("t-admin"))["Location"])
        # đăng nhập thêm app quản trị → cả hai cùng còn phiên, mỗi app cấp code cho đúng tài khoản của nó
        self.client.post("/accounts/admin-login/", {"username": "root", "password": "root-pass-123"})
        self.assertIn("autojob_session", self.client.cookies)
        self.assertIn("autojob_admin_session", self.client.cookies)
        for client_id, redirect in (("t-front", "http://localhost:4022/"), ("t-admin", "http://localhost:4021/")):
            url = self.authorize_url(client_id).replace("redirect_uri=x", "redirect_uri=" + redirect + "auth/callback")
            res = self.client.get(url)
            self.assertEqual(res.status_code, 302)
            self.assertTrue(res["Location"].startswith(redirect + "auth/callback?code="), res["Location"])

    def test_login_pages_accept_only_their_accounts(self):
        bad = self.client.post("/accounts/admin-login/", {"username": "hl:nv01", "password": "nv-pass-123"})
        self.assertEqual(bad.status_code, 200)  # form báo lỗi, không đăng nhập
        bad = self.client.post("/accounts/login/", {"company": "", "username": "root", "password": "root-pass-123"})
        self.assertEqual(bad.status_code, 200)
        ok = self.client.post("/accounts/admin-login/", {"username": "root", "password": "root-pass-123"})
        self.assertEqual(ok.status_code, 302)
        self.client.logout()
        ok = self.client.post("/accounts/login/", {"company": "hl", "username": "nv01", "password": "nv-pass-123"})
        self.assertEqual(ok.status_code, 302)

    def test_platform_admin_enters_company_in_admin_mode(self):
        other = Company.objects.create(code="khac", name="Khác")
        # chỉ token app quản trị mới xin được mã
        self.assertEqual(self.bearer(self.member, self.front).post(f"/api/console/companies/{self.company.id}/enter/").status_code, 403)
        res = self.bearer(self.root, self.admin_app).post(f"/api/console/companies/{self.company.id}/enter/")
        self.assertEqual(res.status_code, 200, res.data)
        self.assertTrue(res.data["url"].startswith("http://localhost:4022/quan-tri-nen-tang#code="))
        code = res.data["url"].split("#code=")[1]

        ex = APIClient().post("/api/public/admin-access/", {"code": code}, format="json")
        self.assertEqual(ex.status_code, 200, ex.data)
        self.assertEqual(ex.data["company_key"], self.company.api_key)
        self.assertEqual(APIClient().post("/api/public/admin-access/", {"code": code}, format="json").status_code, 400)  # dùng 1 lần

        c = APIClient()
        c.credentials(HTTP_AUTHORIZATION=f"Bearer {ex.data['access_token']}", HTTP_X_COMPANY_KEY=self.company.api_key)
        me = c.get("/api/me/").data
        self.assertEqual((me["admin_mode"], me["role"], me["company"]["code"]), (True, "owner", "hl"))
        self.assertEqual(c.get("/api/workers/").status_code, 200)
        self.assertEqual(c.get("/api/members/").status_code, 200)
        self.assertEqual(c.patch("/api/me/", {"full_name": "x"}, format="json").status_code, 403)
        self.assertEqual(c.post("/api/me/change-password/", {}, format="json").status_code, 403)
        self.assertEqual(c.get("/api/console/companies/").status_code, 403)  # vẫn là token app công ty
        # token chỉ dùng cho đúng công ty đã vào
        c.credentials(HTTP_AUTHORIZATION=f"Bearer {ex.data['access_token']}", HTTP_X_COMPANY_KEY=other.api_key)
        self.assertEqual(c.get("/api/workers/").status_code, 403)

    def test_expired_plan_blocks_company_but_not_admin_mode(self):
        """AJ-111: gói hết hạn → tài khoản công ty không đăng nhập / gọi API được; quản trị nền tảng vẫn vào được."""
        from django.core.cache import cache

        cache.clear()
        today = timezone.localdate()
        url = "/api/public/company-login/"
        ok = {"company": "hl", "username": "nv01", "password": "nv-pass-123"}
        api = self.bearer(self.member, self.front, self.company)  # token cấp trước khi hết hạn

        # hết hạn hôm nay = vẫn dùng được hết ngày
        Company.objects.filter(pk=self.company.pk).update(plan_expires_at=today)
        self.assertEqual(APIClient().post(url, ok, format="json").status_code, 200)
        self.assertEqual(api.get("/api/workers/").status_code, 200)

        Company.objects.filter(pk=self.company.pk).update(plan_expires_at=today - timedelta(days=1))
        res = APIClient().post(url, ok, format="json")
        self.assertEqual(res.status_code, 403)
        self.assertIn("hết hạn", res.data["detail"])
        # sai mật khẩu vẫn chỉ nhận thông báo chung (không lộ tình trạng gói)
        res = APIClient().post(url, {**ok, "password": "sai"}, format="json")
        self.assertEqual((res.status_code, res.data["detail"]), (400, "Sai mã công ty, tên đăng nhập hoặc mật khẩu."))
        # token cũ bị chặn ở API công ty, /api/me/ vẫn đọc được để app hiện thông báo
        res = api.get("/api/workers/")
        self.assertEqual(res.status_code, 403)
        self.assertIn("hết hạn", res.data["detail"])
        self.assertTrue(api.get("/api/me/").data["company"]["plan_expired"])
        # trang đăng nhập OAuth cũng chặn
        self.assertEqual(self.client.post("/accounts/login/", ok).status_code, 200)

        # quản trị nền tảng vào chế độ quản trị vẫn làm việc được (để gia hạn / xử lý)
        res = self.bearer(self.root, self.admin_app).post(f"/api/console/companies/{self.company.id}/enter/")
        code = res.data["url"].split("#code=")[1]
        ex = APIClient().post("/api/public/admin-access/", {"code": code}, format="json")
        c = APIClient()
        c.credentials(HTTP_AUTHORIZATION=f"Bearer {ex.data['access_token']}", HTTP_X_COMPANY_KEY=self.company.api_key)
        self.assertEqual(c.get("/api/workers/").status_code, 200)

        # gia hạn → dùng lại bình thường
        Company.objects.filter(pk=self.company.pk).update(plan_expires_at=today + timedelta(days=30))
        self.assertEqual(api.get("/api/workers/").status_code, 200)
        cache.clear()


class ServerFilledFieldTests(TmpMediaMixin, TestCase):
    def setUp(self):
        self.c = Company.objects.create(code="c", name="C")
        self.staff = User.objects.create_user("staff", "x", company=self.c, role="staff")
        self.wu = User.objects.create_user("w", "x", company=self.c, role="worker")
        self.worker = Worker.objects.create(company=self.c, user=self.wu, full_name="W")

    def test_worker_attendance_without_worker_field(self):
        res = client_for(self.wu, self.c).post("/api/attendance-records/", {"date": "2026-12-01", "hc_hours": "8"}, format="json")
        self.assertEqual(res.status_code, 201, res.data)
        self.assertEqual(res.data["worker"], self.worker.id)

    def test_staff_must_choose_worker(self):
        res = client_for(self.staff, self.c).post("/api/attendance-records/", {"date": "2026-12-01"}, format="json")
        self.assertEqual(res.status_code, 400)
        self.assertIn("worker", res.data)

    def test_chat_message_user_is_sender(self):
        from apps.chat.models import ChatRoom

        room = ChatRoom.objects.create(company=self.c, name="R")
        res = client_for(self.wu, self.c).post("/api/chat-messages/", {"room": room.id, "content": "hi", "user": self.staff.id}, format="json")
        self.assertEqual(res.status_code, 201, res.data)
        self.assertEqual(res.data["user"], self.wu.id)


class WorkspaceAppsTests(TmpMediaMixin, TestCase):
    """NewFrontend: app trên sidebar theo công ty + vai trò, theme theo công ty."""

    def setUp(self):
        from apps.modules.models import AppModule

        self.root = User.objects.create_superuser("root", "root-pass-123")
        self.company = Company.objects.create(code="hl", name="HL", primary_color="#ff0000")
        self.other = Company.objects.create(code="kh", name="KH")
        self.admin = User.objects.create_user("ad", "x-pass-123", company=self.company, role="admin")
        self.worker = User.objects.create_user("nv", "x-pass-123", company=self.company, role="worker")
        self.workers_app = AppModule.objects.get(key="workers")
        self.chat_app = AppModule.objects.get(key="chat")
        self.dashboard = AppModule.objects.get(key="dashboard")

    def keys(self, user, company=None):
        res = client_for(user, company or self.company).get("/api/workspace/")
        self.assertEqual(res.status_code, 200, res.data)
        return [a["key"] for a in res.data["apps"]], res.data

    def test_default_catalog_filtered_by_role(self):
        admin_keys, data = self.keys(self.admin)
        self.assertIn("workers", admin_keys)
        self.assertEqual(data["theme"]["primary"], "#ff0000")  # lấy từ primary_color
        worker_keys, _ = self.keys(self.worker)
        self.assertNotIn("workers", worker_keys)
        self.assertIn("chat", worker_keys)
        # nhóm Hệ thống (tài khoản, nhật ký, cài đặt) chỉ cho quản trị công ty
        staff = User.objects.create_user("nvvp", "x-pass-123", company=self.company, role="staff")
        staff_keys, _ = self.keys(staff)
        self.assertIn("workers", staff_keys)
        for key in ("members", "action-logs", "settings"):
            self.assertIn(key, admin_keys)
            self.assertNotIn(key, staff_keys)

    def test_console_configures_company_apps_and_theme(self):
        c = client_for(self.root)
        url = f"/api/console/companies/{self.company.id}/apps/"
        rows = c.get(url).data
        self.assertTrue(any(r["key"] == "workers" and r["enabled"] for r in rows))
        res = c.put(url, {"apps": [
            {"app": self.workers_app.id, "enabled": False},
            {"app": self.chat_app.id, "enabled": True, "order": -1, "label": "Nhắn tin", "group": "Liên lạc"},
            {"app": self.dashboard.id, "enabled": False},  # app lõi: không tắt được
        ]}, format="json")
        self.assertEqual(res.status_code, 200, res.data)
        keys, data = self.keys(self.admin)
        self.assertNotIn("workers", keys)
        self.assertIn("dashboard", keys)
        self.assertEqual(data["apps"][0]["name"], "Nhắn tin")
        self.assertEqual(data["apps"][0]["group"], "Liên lạc")
        # công ty khác không bị ảnh hưởng
        other_admin = User.objects.create_user("ad", "x-pass-123", company=self.other, role="admin")
        self.assertIn("workers", self.keys(other_admin, self.other)[0])

        res = c.patch(f"/api/console/companies/{self.company.id}/",
                      {"theme": {"primary": "#00AA55", "sidebar": "dark"}}, format="json")
        self.assertEqual(res.status_code, 200, res.data)
        self.assertEqual(self.keys(self.admin)[1]["theme"]["sidebar"], "dark")
        self.assertEqual(self.keys(self.admin)[1]["theme"]["primary"], "#00aa55")
        bad = c.patch(f"/api/console/companies/{self.company.id}/", {"theme": {"sidebar": "pink"}}, format="json")
        self.assertEqual(bad.status_code, 400)

    def test_liquid_glass_follows_plan(self):
        """Giao diện Liquid Glass: chỉ gói có tính năng liquid_glass, còn hạn; quản trị chọn lại giao diện thường được."""
        root = client_for(self.root)
        style = lambda: self.keys(self.admin)[1]["theme"]["style"]  # noqa: E731
        self.assertEqual(style(), "classic")
        # gói không có tính năng: lưu glass cũng không áp
        root.patch(f"/api/console/companies/{self.company.id}/", {"theme": {"style": "glass"}}, format="json")
        self.assertEqual(style(), "classic")
        premium = Plan.objects.get(code="premium")  # migration tạo sẵn, ngừng bán
        self.assertEqual((premium.features, premium.is_active), (["liquid_glass"], False))
        self.company.plan = premium
        self.company.save()
        self.assertEqual(style(), "glass")
        self.assertEqual(self.keys(self.admin)[1]["features"], ["liquid_glass"])
        root.patch(f"/api/console/companies/{self.company.id}/", {"theme": {"style": "classic"}}, format="json")
        self.assertEqual(style(), "classic")
        root.patch(f"/api/console/companies/{self.company.id}/", {"theme": {}}, format="json")
        self.assertEqual(style(), "glass")  # để trống = mặc định của gói
        self.company.plan_expires_at = timezone.localdate() - timedelta(days=1)
        self.company.save()  # hết hạn: API công ty bị khoá, theme tính ra cũng về giao diện thường
        from apps.companies.theme import effective_theme

        self.assertEqual(effective_theme(self.company)["style"], "classic")
        bad = root.patch(f"/api/console/companies/{self.company.id}/", {"theme": {"style": "neon"}}, format="json")
        self.assertEqual(bad.status_code, 400)

    def test_plan_feature_checkboxes(self):
        root = client_for(self.root)
        plan = Plan.objects.create(code="x", name="X", features=["Hỗ trợ 24/7"])
        url = f"/api/console/plans/{plan.id}/"
        self.assertFalse(root.get(url).data["feature_liquid_glass"])
        res = root.patch(url, {"feature_liquid_glass": True, "feature_desktop_client": False}, format="json")
        self.assertEqual(res.status_code, 200, res.data)
        plan.refresh_from_db()
        self.assertEqual(plan.features, ["Hỗ trợ 24/7", "liquid_glass"])
        self.assertTrue(res.data["feature_liquid_glass"])
        root.patch(url, {"feature_liquid_glass": False}, format="json")
        plan.refresh_from_db()
        self.assertEqual(plan.features, ["Hỗ trợ 24/7"])

    def test_catalog_crud_only_platform_admin(self):
        self.assertEqual(client_for(self.admin).get("/api/console/apps/").status_code, 403)
        c = client_for(self.root)
        lst = c.get("/api/console/apps/").data
        workers = next(a for a in lst if a["key"] == "workers")
        self.assertEqual(workers["companies_count"], 2)
        res = c.post("/api/console/apps/", {"key": "kpi", "name": "KPI", "roles": ["owner"], "is_default": False}, format="json")
        self.assertEqual(res.status_code, 201, res.data)
        self.assertNotIn("kpi", self.keys(self.admin)[0])
        self.assertEqual(c.delete(f"/api/console/apps/{self.dashboard.id}/").status_code, 409)

    def test_disabled_app_blocks_its_api(self):
        c = client_for(self.root)
        admin = client_for(self.admin, self.company)
        self.assertEqual(admin.get("/api/chat-rooms/").status_code, 200)
        self.assertEqual(admin.get("/api/cccd-versions/").status_code, 200)
        res = c.put(f"/api/console/companies/{self.company.id}/apps/", {"apps": [
            {"app": self.chat_app.id, "enabled": False},
            {"app": self.workers_app.id, "enabled": False},
        ]}, format="json")
        self.assertEqual(res.status_code, 200, res.data)

        self.assertEqual(admin.get("/api/chat-rooms/").status_code, 403)
        self.assertEqual(admin.post("/api/chat-rooms/", {"name": "x"}, format="json").status_code, 403)
        self.assertEqual(admin.get("/api/cccd-versions/").status_code, 403)  # chỉ app Người lao động dùng
        # dữ liệu dùng chung vẫn mở khi còn app khác cần tới (Tạm ứng, Chấm công...)
        self.assertEqual(admin.get("/api/workers/").status_code, 200)
        self.assertEqual(admin.get("/api/me/").status_code, 200)
        self.assertEqual(admin.get("/api/workspace/").status_code, 200)
        # công ty khác không bị ảnh hưởng
        other_admin = User.objects.create_user("ad", "x-pass-123", company=self.other, role="admin")
        self.assertEqual(client_for(other_admin, self.other).get("/api/chat-rooms/").status_code, 200)


class FileAccessTests(TmpMediaMixin, TestCase):
    """NLĐ chỉ xem / tải file của mình (file tự tải lên, ảnh CCCD của mình); chỉ quản trị / người tải lên mới xoá."""

    def setUp(self):
        from apps.workforce.models import CccdVersion

        self.company = Company.objects.create(code="fl", name="FL")
        self.admin = User.objects.create_user("ad", "x-pass-123", company=self.company, role="admin")
        self.staff = User.objects.create_user("st", "x-pass-123", company=self.company, role="staff")
        self.w1 = User.objects.create_user("w1", "x-pass-123", company=self.company, role="worker")
        self.w2 = User.objects.create_user("w2", "x-pass-123", company=self.company, role="worker")

        def upload(user, name):
            res = client_for(user, self.company).post(
                "/api/files/", {"file": SimpleUploadedFile(name, b"data", "image/png")}, format="multipart")
            self.assertEqual(res.status_code, 201, res.data)
            return res.data["id"]

        self.admin_doc = upload(self.admin, "hop-dong.png")
        self.w1_own = upload(self.w1, "w1.png")
        self.w2_own = upload(self.w2, "w2.png")
        self.cccd_w1 = upload(self.staff, "cccd-w1.png")
        worker = Worker.objects.create(company=self.company, user=self.w1, full_name="W1")
        CccdVersion.objects.create(company=self.company, worker=worker, front_image_id=self.cccd_w1)

    def ids(self, user):
        return {f["id"] for f in client_for(user, self.company).get("/api/files/?page_size=100").data["results"]}

    def test_worker_sees_only_own_files(self):
        self.assertEqual(self.ids(self.w1), {self.w1_own, self.cccd_w1})
        self.assertEqual(self.ids(self.w2), {self.w2_own})
        self.assertEqual(self.ids(self.admin), {self.admin_doc, self.w1_own, self.w2_own, self.cccd_w1})
        c = client_for(self.w2, self.company)
        self.assertEqual(c.get(f"/api/files/{self.cccd_w1}/download/").status_code, 404)
        self.assertEqual(c.get(f"/api/files/{self.admin_doc}/").status_code, 404)

    def test_only_admin_or_uploader_can_delete(self):
        self.assertEqual(client_for(self.w2, self.company).delete(f"/api/files/{self.w1_own}/").status_code, 404)
        self.assertEqual(client_for(self.staff, self.company).delete(f"/api/files/{self.admin_doc}/").status_code, 403)
        self.assertEqual(client_for(self.w1, self.company).delete(f"/api/files/{self.w1_own}/").status_code, 204)
        self.assertEqual(client_for(self.admin, self.company).delete(f"/api/files/{self.w2_own}/").status_code, 204)


class StaffScopeTests(TmpMediaMixin, TestCase):
    """AJ-205: staff chỉ thấy / ghi dữ liệu người lao động thuộc nhà máy mình quản lý hoặc người mình tuyển."""

    def setUp(self):
        from apps.workforce.models import FactoryManager

        self.c = Company.objects.create(code="sc", name="SC")
        self.admin = User.objects.create_user("ad", "x", company=self.c, role="admin")
        self.staff = User.objects.create_user("st", "x", company=self.c, role="staff")
        self.other_staff = User.objects.create_user("st2", "x", company=self.c, role="staff")
        self.f_mine = Factory.objects.create(company=self.c, name="NM của tôi")
        self.f_other = Factory.objects.create(company=self.c, name="NM khác")
        FactoryManager.objects.create(company=self.c, factory=self.f_mine, staff=self.staff)
        today = timezone.localdate()
        self.today = today

        def worker(name, *histories):
            w = Worker.objects.create(company=self.c, full_name=name)
            for factory, join, leave, recruiter in histories:
                EmploymentHistory.objects.create(
                    company=self.c, worker=w, factory=factory, join_date=join, leave_date=leave,
                    status="left" if leave else "working", recruiter_staff=recruiter,
                )
            return w

        d = lambda n: today - timedelta(days=n)  # noqa: E731
        # QLNM: đang làm ở nhà máy tôi quản lý
        self.w_working = worker("Đang làm", (self.f_mine, d(30), None, None))
        # QLNM: nghỉ 100 ngày trước (< 180) → còn thấy
        self.w_left_recent = worker("Nghỉ gần", (self.f_mine, d(400), d(100), None))
        # QLNM: nghỉ 200 ngày trước → hết phạm vi
        self.w_left_old = worker("Nghỉ lâu", (self.f_mine, d(400), d(200), None))
        # NVTD: tôi tuyển, đang ở nhà máy khác
        self.w_recruited = worker("Tôi tuyển", (self.f_other, d(10), None, self.staff))
        # Từng do tôi tuyển, sau đó 3 lần đi làm do người khác tuyển ở nhà máy tôi không quản lý.
        # Bản gốc chỉ xét lịch sử staff tải được (của mình + nhà máy mình) → vẫn tính là NVTD.
        self.w_old_recruit = worker(
            "Tuyển xưa",
            (self.f_other, d(500), d(400), self.staff),
            (self.f_other, d(390), d(300), self.other_staff),
            (self.f_other, d(290), d(200), self.other_staff),
            (self.f_other, d(190), None, self.other_staff),
        )
        # Không liên quan
        self.w_none = worker("Người khác", (self.f_other, d(30), None, self.other_staff))
        # Chưa có lịch sử → chỉ admin thấy
        self.w_new = worker("Mới")

    def names(self, client, url):
        return sorted(r.get("full_name") or r.get("worker_name_snapshot") or str(r["worker"])
                      for r in client.get(url, {"page_size": 100}).data["results"])

    def test_staff_sees_only_scope(self):
        api = client_for(self.staff, self.c)
        self.assertEqual(self.names(api, "/api/workers/"), sorted(["Đang làm", "Nghỉ gần", "Tôi tuyển", "Tuyển xưa"]))
        self.assertEqual(client_for(self.admin, self.c).get("/api/workers/").data["count"], 7)
        # lịch sử xem được: 3 gần nhất do mình tuyển, hoặc nhà máy mình quản lý còn làm / nghỉ ≤ 90 ngày
        rows = api.get("/api/employment-histories/").data["results"]
        self.assertEqual({r["worker"] for r in rows}, {self.w_working.id, self.w_recruited.id, self.w_old_recruit.id})
        self.assertTrue(all(r["recruiter_staff"] in (None, self.staff.id) for r in rows))  # không lộ lịch sử người khác tuyển
        # chi tiết ngoài phạm vi → 404
        self.assertEqual(api.get(f"/api/workers/{self.w_none.id}/").status_code, 404)
        self.assertEqual(api.get(f"/api/workers/{self.w_new.id}/").status_code, 404)

    def test_settings_toggle_staff_visibility(self):
        api = client_for(self.staff, self.c)
        CompanySettings.objects.update_or_create(company=self.c, defaults={"staff_see_managed_factories": False})
        self.assertEqual(self.names(api, "/api/workers/"), ["Tuyển xưa", "Tôi tuyển"])
        # lưu qua save() như màn Cài đặt → signal làm mới cache phạm vi staff ngay
        CompanySettings.objects.update_or_create(
            company=self.c, defaults={"staff_see_managed_factories": True, "staff_see_recruited": False})
        self.assertEqual(self.names(api, "/api/workers/"), sorted(["Đang làm", "Nghỉ gần"]))
        CompanySettings.objects.update_or_create(company=self.c, defaults={"staff_see_managed_factories": False})
        self.assertEqual(self.names(api, "/api/workers/"), [])

    def test_expired_factory_assignment_not_counted(self):
        from apps.workforce.models import FactoryManager

        FactoryManager.objects.filter(staff=self.staff).update(active_to=self.today - timedelta(days=1))
        api = client_for(self.staff, self.c)
        self.assertEqual(self.names(api, "/api/workers/"), ["Tuyển xưa", "Tôi tuyển"])

    def test_payroll_only_90_days(self):
        from apps.payroll.models import AttendanceRecord

        for w in (self.w_working, self.w_left_recent, self.w_recruited):
            AttendanceRecord.objects.create(company=self.c, worker=w, date=self.today)
        api = client_for(self.staff, self.c)
        seen = {r["worker"] for r in api.get("/api/attendance-records/").data["results"]}
        # "Nghỉ gần" (nghỉ 100 ngày) vẫn trong danh sách NLĐ nhưng quá 90 ngày → không xem chấm công / lương
        self.assertEqual(seen, {self.w_working.id, self.w_recruited.id})

    def test_staff_write_rules(self):
        api = client_for(self.staff, self.c)
        # ghi chấm công cho người ngoài phạm vi → 403
        res = api.post("/api/attendance-records/", {"worker": self.w_none.id, "date": str(self.today)}, format="json")
        self.assertEqual(res.status_code, 403)
        res = api.post("/api/attendance-records/", {"worker": self.w_working.id, "date": str(self.today)}, format="json")
        self.assertEqual(res.status_code, 201, res.data)
        # báo đi làm: chỉ ở nhà máy mình quản lý (kể cả khi tự ghi mình là người tuyển)
        body = {"worker": self.w_new.id, "factory": self.f_other.id, "join_date": str(self.today),
                "recruiter_staff": self.staff.id}
        self.assertEqual(api.post("/api/employment-histories/", body, format="json").status_code, 403)
        res = api.post("/api/employment-histories/", {**body, "factory": self.f_mine.id}, format="json")
        self.assertEqual(res.status_code, 201, res.data)
        self.assertIn(self.w_new.id, {r["id"] for r in api.get("/api/workers/").data["results"]})
        # staff không xoá hồ sơ / lịch sử
        self.assertEqual(api.delete(f"/api/workers/{self.w_working.id}/").status_code, 403)
        self.assertEqual(api.delete(f"/api/employment-histories/{res.data['id']}/").status_code, 403)

    def test_factory_scope_all_setting(self):
        from apps.companies.models import CompanySettings

        CompanySettings.objects.create(company=self.c, staff_employment_factory_scope="all")
        res = client_for(self.staff, self.c).post(
            "/api/employment-histories/",
            {"worker": self.w_new.id, "factory": self.f_other.id, "join_date": str(self.today)}, format="json")
        self.assertEqual(res.status_code, 201, res.data)

    def test_advances_only_own_and_withdraw_rule(self):
        Advance.objects.create(company=self.c, worker=self.w_working, amount=100_000, recruiter=self.other_staff)
        mine = Advance.objects.create(company=self.c, worker=self.w_none, amount=200_000, recruiter=self.staff)
        api = client_for(self.staff, self.c)
        self.assertEqual([r["id"] for r in api.get("/api/advances/").data["results"]], [mine.id])
        # tạm ứng staff tạo hộ: requested_by luôn là chính mình
        res = api.post("/api/advances/", {"worker": self.w_working.id, "amount": 50_000,
                                          "requested_by": self.other_staff.id}, format="json")
        self.assertEqual(res.status_code, 201, res.data)
        self.assertEqual(Advance.objects.get(pk=res.data["id"]).requested_by, self.staff)
        # rút đơn: chỉ khi "Người tuyển đã duyệt"
        self.assertEqual(api.delete(f"/api/advances/{mine.id}/").status_code, 403)
        Advance.objects.filter(pk=mine.pk).update(status="recruiter_approved")
        self.assertEqual(api.delete(f"/api/advances/{mine.id}/").status_code, 204)

    def test_salary_hold_rules(self):
        from apps.payroll.models import SalaryHold

        api = client_for(self.staff, self.c)
        def body(worker):
            h = worker.employment_histories.order_by("-join_date").first()
            return {"worker": worker.id, "employment_history": h.id, "factory": h.factory_id, "worker_name": worker.full_name,
                    "company_name": "SC", "staff_bank_name": "VCB", "staff_bank_account_number": "1",
                    "staff_bank_account_name": "ST", "amount": 500_000, "content": "giữ lương"}
        # người không do mình tuyển → 403
        self.assertEqual(api.post("/api/salary-holds/", body(self.w_working), format="json").status_code, 403)
        self.assertEqual(api.post("/api/salary-holds/", {**body(self.w_recruited), "status": "approved"},
                                  format="json").status_code, 403)
        res = api.post("/api/salary-holds/", body(self.w_recruited), format="json")
        self.assertEqual(res.status_code, 201, res.data)
        hid = res.data["id"]
        self.assertEqual(SalaryHold.objects.get(pk=hid).staff, self.staff)
        # staff chỉ được huỷ khi còn "Đã nhận"; không tự duyệt, không xoá
        self.assertEqual(api.patch(f"/api/salary-holds/{hid}/", {"status": "approved"}, format="json").status_code, 403)
        self.assertEqual(api.delete(f"/api/salary-holds/{hid}/").status_code, 403)
        res = api.patch(f"/api/salary-holds/{hid}/", {"status": "cancelled"}, format="json")
        self.assertEqual(res.status_code, 200, res.data)
        self.assertIsNotNone(SalaryHold.objects.get(pk=hid).cancelled_at)
        self.assertEqual(api.patch(f"/api/salary-holds/{hid}/", {"status": "received"}, format="json").status_code, 403)

    def test_worker_create_managers_only(self):
        body = {"full_name": "NLĐ mới"}
        # mặc định: staff nào cũng thêm được
        self.assertEqual(client_for(self.other_staff, self.c).post("/api/workers/", body, format="json").status_code, 201)
        CompanySettings.objects.update_or_create(company=self.c, defaults={"worker_create_managers_only": True})
        res = client_for(self.other_staff, self.c).post("/api/workers/", body, format="json")
        self.assertEqual(res.status_code, 403)
        self.assertIn("quản lý nhà máy", str(res.data))
        # staff đang quản lý nhà máy và quản trị vẫn thêm được
        self.assertEqual(client_for(self.staff, self.c).post("/api/workers/", body, format="json").status_code, 201)
        self.assertEqual(client_for(self.admin, self.c).post("/api/workers/", body, format="json").status_code, 201)

    def test_dashboard_scoped(self):
        data = client_for(self.staff, self.c).get("/api/dashboard/stats/").data
        self.assertEqual((data["workers_total"], data["working_total"], data["managed_factories"]), (4, 2, 1))


class AuditLogTests(TmpMediaMixin, TestCase):
    """AJ-109: owner / admin / staff ghi dữ liệu → tự có nhật ký thao tác; NLĐ tự ghi thì không."""

    def setUp(self):
        self.c = Company.objects.create(code="au", name="AU")
        self.admin = User.objects.create_user("ad", "x", company=self.c, role="admin")
        self.wuser = User.objects.create_user("nld", "x", company=self.c, role="worker")
        self.worker = Worker.objects.create(company=self.c, user=self.wuser, full_name="NLĐ", phone="0900")

    def logs(self):
        from apps.audit.models import StaffActionLog

        return list(StaffActionLog.objects.filter(company=self.c).order_by("id"))

    def test_create_update_delete_logged(self):
        api = client_for(self.admin, self.c)
        res = api.post("/api/factories/", {"name": "NM 1"}, format="json")
        fid = res.data["id"]
        api.patch(f"/api/factories/{fid}/", {"name": "NM 2"}, format="json")
        api.patch(f"/api/factories/{fid}/", {"name": "NM 2"}, format="json")  # không đổi gì → không ghi
        api.delete(f"/api/factories/{fid}/")
        logs = self.logs()
        self.assertEqual([(l.action, l.target_collection, l.target_record) for l in logs],
                         [("create", "factories", str(fid)), ("update", "factories", str(fid)), ("delete", "factories", str(fid))])
        self.assertEqual(logs[0].after["name"], "NM 1")
        self.assertEqual((logs[1].before, logs[1].after), ({"name": "NM 1"}, {"name": "NM 2"}))
        self.assertEqual(logs[2].before["name"], "NM 2")
        self.assertEqual((logs[0].actor, logs[0].actor_role_snapshot), (self.admin, "admin"))

    def test_target_user_and_worker_actions(self):
        client_for(self.admin, self.c).patch(f"/api/workers/{self.worker.id}/", {"phone": "0911 222 333"}, format="json")
        log = self.logs()[-1]
        self.assertEqual((log.target_user, log.before, log.after), (self.wuser, {"phone": "0900"}, {"phone": "0911222333"}))
        # NLĐ tự gửi khiếu nại / tạm ứng → không ghi nhật ký thao tác staff
        n = len(self.logs())
        res = client_for(self.wuser, self.c).post("/api/advances/", {"amount": 100_000}, format="json")
        self.assertEqual(res.status_code, 201, res.data)
        self.assertEqual(len(self.logs()), n)

    def test_member_changes_logged(self):
        member = User.objects.create_user("nv", "x-pass-123", company=self.c, role="staff")
        api = client_for(self.admin, self.c)
        api.patch(f"/api/members/{member.id}/", {"role": "admin"}, format="json")
        api.delete(f"/api/members/{member.id}/")
        logs = self.logs()[-2:]
        self.assertEqual([(l.target_collection, l.target_user_id) for l in logs], [("members", member.id)] * 2)
        self.assertEqual((logs[0].before, logs[0].after), ({"role": "staff"}, {"role": "admin"}))
        self.assertEqual(logs[1].after, {"is_active": False})


class TrashTests(TmpMediaMixin, TestCase):
    """Xoá → vào mục "Đã xoá" (chỉ owner / admin thấy), khôi phục được cả dữ liệu xoá theo, xoá vĩnh viễn mới mất file."""

    def setUp(self):
        self.c = Company.objects.create(code="tr", name="TR")
        self.admin = User.objects.create_user("ad", "x", company=self.c, role="admin")
        self.staff = User.objects.create_user("st", "x", company=self.c, role="staff")
        self.factory = Factory.objects.create(company=self.c, name="NM 1")
        self.worker = Worker.objects.create(company=self.c, full_name="Nguyễn Văn A")
        self.history = EmploymentHistory.objects.create(
            company=self.c, worker=self.worker, factory=self.factory, join_date=timezone.localdate(),
            recruiter_staff=self.staff)
        self.advance = Advance.objects.create(company=self.c, worker=self.worker, amount=100_000)

    def test_delete_restore_with_cascade(self):
        api = client_for(self.admin, self.c)
        self.assertEqual(api.delete(f"/api/workers/{self.worker.id}/").status_code, 204)
        self.assertFalse(Worker.objects.filter(pk=self.worker.pk).exists())
        self.assertFalse(EmploymentHistory.objects.filter(pk=self.history.pk).exists())  # CASCADE
        self.assertIsNone(Advance.objects.get(pk=self.advance.pk).worker_id)  # SET_NULL
        rows = api.get("/api/trash/").data["results"]
        self.assertEqual(len(rows), 1)
        self.assertEqual((rows[0]["collection"], rows[0]["object_pk"]), ("workers", str(self.worker.id)))
        self.assertEqual(rows[0]["related_count"], 1)  # lịch sử đi làm xoá kèm
        detail = api.get(f"/api/trash/{rows[0]['id']}/").data
        self.assertTrue(any(o["model"] == "workforce.worker" for o in detail["snapshot"]))
        res = api.post(f"/api/trash/{rows[0]['id']}/restore/")
        self.assertEqual(res.status_code, 200, res.data)
        self.assertEqual(Worker.objects.get(pk=self.worker.pk).full_name, "Nguyễn Văn A")
        self.assertEqual(Advance.objects.get(pk=self.advance.pk).worker_id, self.worker.id)
        self.assertEqual(EmploymentHistory.objects.get(pk=self.history.pk).recruiter_staff, self.staff)
        # khôi phục lần 2 → 400; danh sách lọc "chưa khôi phục" trống
        self.assertEqual(api.post(f"/api/trash/{rows[0]['id']}/restore/").status_code, 400)
        self.assertEqual(api.get("/api/trash/?restored=0").data["count"], 0)

    def test_staff_and_worker_cannot_see_trash(self):
        client_for(self.admin, self.c).delete(f"/api/advances/{self.advance.id}/")
        self.assertEqual(client_for(self.staff, self.c).get("/api/trash/").status_code, 403)
        wuser = User.objects.create_user("w", "x", company=self.c, role="worker")
        self.assertEqual(client_for(wuser, self.c).get("/api/trash/").status_code, 403)
        # công ty khác không thấy
        other = Company.objects.create(code="o2", name="O2")
        oadmin = User.objects.create_user("oa", "x", company=other, role="admin")
        self.assertEqual(client_for(oadmin, other).get("/api/trash/").data["count"], 0)

    def test_protected_returns_400(self):
        res = client_for(self.admin, self.c).delete(f"/api/factories/{self.factory.id}/")
        self.assertEqual(res.status_code, 400)
        self.assertIn("Không xoá được", str(res.data))
        self.assertTrue(Factory.objects.filter(pk=self.factory.pk).exists())

    def test_set_null_restored(self):
        from apps.trash.models import DeletedRecord
        from apps.workforce.models import CccdVersion

        api = client_for(self.admin, self.c)
        res = api.post("/api/files/", {"file": SimpleUploadedFile("c.png", b"img", "image/png")}, format="multipart")
        cccd = CccdVersion.objects.create(company=self.c, worker=self.worker, front_image_id=res.data["id"])
        self.assertEqual(api.delete(f"/api/files/{res.data['id']}/").status_code, 204)
        cccd.refresh_from_db()
        self.assertIsNone(cccd.front_image_id)
        rec = DeletedRecord.objects.get(company=self.c, collection="files")
        self.assertEqual(api.post(f"/api/trash/{rec.id}/restore/").status_code, 200)
        cccd.refresh_from_db()
        self.assertEqual(cccd.front_image_id, res.data["id"])

    def test_file_kept_until_purge(self):
        api = client_for(self.admin, self.c)
        res = api.post("/api/files/", {"file": SimpleUploadedFile("a.png", b"data", "image/png")}, format="multipart")
        f = CompanyFile.objects.get(pk=res.data["id"])
        path = Path(f.file.path)
        self.assertEqual(api.delete(f"/api/files/{f.id}/").status_code, 204)
        self.assertTrue(path.exists())
        from apps.trash.models import DeletedRecord

        rec = DeletedRecord.objects.get(company=self.c, collection="files")
        self.assertEqual(client_for(self.staff, self.c).delete(f"/api/trash/{rec.id}/").status_code, 403)
        self.assertEqual(api.delete(f"/api/trash/{rec.id}/").status_code, 204)
        self.assertFalse(path.exists())
        self.assertFalse(DeletedRecord.objects.filter(pk=rec.pk).exists())
        from apps.audit.models import StaffActionLog

        self.assertTrue(StaffActionLog.objects.filter(company=self.c, action="purge").exists())


class StrictRuleTests(TmpMediaMixin, TestCase):
    """Field của quản trị không cho NLĐ / staff tự đặt; luồng trạng thái tạm ứng / khiếu nại / giữ lương."""

    def setUp(self):
        from apps.workforce.models import FactoryManager

        self.c = Company.objects.create(code="sr", name="SR")
        self.admin = User.objects.create_user("ad", "x", company=self.c, role="admin")
        self.staff = User.objects.create_user("st", "x", company=self.c, role="staff")
        self.staff2 = User.objects.create_user("st2", "x", company=self.c, role="staff")
        self.wuser = User.objects.create_user("nld", "x", company=self.c, role="worker")
        self.factory = Factory.objects.create(company=self.c, name="NM")
        FactoryManager.objects.create(company=self.c, factory=self.factory, staff=self.staff)
        self.worker = Worker.objects.create(company=self.c, user=self.wuser, full_name="NLĐ")
        self.history = EmploymentHistory.objects.create(
            company=self.c, worker=self.worker, factory=self.factory, join_date=timezone.localdate(),
            recruiter_staff=self.staff)

    def test_worker_cannot_set_admin_fields(self):
        api = client_for(self.wuser, self.c)
        res = api.post("/api/advances/", {"amount": 100_000, "status": "accepted", "disbursed": True,
                                          "admin_note": "ok"}, format="json")
        self.assertEqual(res.status_code, 201, res.data)
        a = Advance.objects.get(pk=res.data["id"])
        self.assertEqual((a.status, a.disbursed, a.admin_note), ("pending", False, ""))
        res = api.post("/api/complaints/", {"content": "x", "status": "accepted"}, format="json")
        self.assertEqual(res.status_code, 201, res.data)
        self.assertEqual(res.data["status"], "pending")

    def test_staff_worker_profile_locked_fields(self):
        api = client_for(self.staff, self.c)
        res = api.patch(f"/api/workers/{self.worker.id}/", {"status": "disabled"}, format="json")
        self.assertEqual(res.status_code, 403)
        # form gửi lại nguyên giá trị cũ → vẫn lưu được
        res = api.patch(f"/api/workers/{self.worker.id}/", {"status": "active", "phone": "0988777666"}, format="json")
        self.assertEqual(res.status_code, 200, res.data)
        self.assertEqual(api.patch(f"/api/workers/{self.worker.id}/", {"chat_blocked": True}, format="json").status_code, 403)
        # SĐT 10 số, CCCD 12 số (như form gốc)
        bad = api.patch(f"/api/workers/{self.worker.id}/", {"phone": "0988", "cccd": "123"}, format="json")
        self.assertEqual((bad.status_code, sorted(bad.data)), (400, ["cccd", "phone"]))
        ok = api.patch(f"/api/workers/{self.worker.id}/", {"cccd": "001 099 012 345"}, format="json")
        self.assertEqual(ok.data["cccd"], "001099012345")
        res = client_for(self.admin, self.c).patch(f"/api/workers/{self.worker.id}/", {"status": "disabled"}, format="json")
        self.assertEqual(res.status_code, 200)

    def test_staff_advance_flow(self):
        api = client_for(self.staff, self.c)
        # tạo hộ: không tự "Đã duyệt"
        bad = api.post("/api/advances/", {"worker": self.worker.id, "amount": 1, "status": "accepted"}, format="json")
        self.assertEqual(bad.status_code, 403)
        res = api.post("/api/advances/", {"worker": self.worker.id, "amount": 1, "disbursed": True}, format="json")
        self.assertEqual(res.status_code, 201, res.data)
        aid = res.data["id"]
        self.assertFalse(Advance.objects.get(pk=aid).disbursed)
        # người tuyển duyệt bước 1 → tự ghi mình là người tuyển
        res = api.patch(f"/api/advances/{aid}/", {"status": "recruiter_approved"}, format="json")
        self.assertEqual(res.status_code, 200, res.data)
        self.assertEqual(Advance.objects.get(pk=aid).recruiter, self.staff)
        # không vượt quyền admin
        self.assertEqual(api.patch(f"/api/advances/{aid}/", {"status": "accepted"}, format="json").status_code, 403)
        self.assertEqual(api.patch(f"/api/advances/{aid}/", {"admin_note": "x"}, format="json").status_code, 403)
        # đơn người khác là người tuyển → không sửa được
        other = Advance.objects.create(company=self.c, worker=self.worker, amount=1, recruiter=self.staff2,
                                       requested_by=self.staff)
        self.assertEqual(api.patch(f"/api/advances/{other.id}/", {"amount": 2}, format="json").status_code, 403)
        # admin đã xử lý → khoá
        Advance.objects.filter(pk=aid).update(status="accepted")
        self.assertEqual(api.patch(f"/api/advances/{aid}/", {"reason": "x"}, format="json").status_code, 403)

    def test_complaint_only_admin_resolves(self):
        api = client_for(self.staff, self.c)
        res = api.post("/api/complaints/", {"worker": self.worker.id, "content": "x", "status": "accepted"}, format="json")
        self.assertEqual(res.status_code, 201, res.data)
        self.assertEqual(res.data["status"], "pending")
        self.assertEqual(api.patch(f"/api/complaints/{res.data['id']}/", {"status": "accepted"}, format="json").status_code, 403)
        res = client_for(self.admin, self.c).patch(f"/api/complaints/{res.data['id']}/", {"status": "accepted"}, format="json")
        self.assertEqual(res.status_code, 200)

    def test_admin_salary_hold_flow(self):
        from apps.payroll.models import SalaryHold

        hold = SalaryHold.objects.create(
            company=self.c, worker=self.worker, employment_history=self.history, staff=self.staff, factory=self.factory,
            worker_name="NLĐ", company_name="SR", staff_bank_name="VCB", staff_bank_account_number="1",
            staff_bank_account_name="ST", content="giữ")
        api = client_for(self.admin, self.c)
        url = f"/api/salary-holds/{hold.id}/"
        self.assertEqual(api.patch(url, {"status": "disbursed"}, format="json").status_code, 400)  # chưa duyệt
        self.assertEqual(api.patch(url, {"status": "rejected"}, format="json").status_code, 400)  # thiếu lý do
        res = api.patch(url, {"status": "approved", "approved_by": self.staff.id}, format="json")
        self.assertEqual(res.status_code, 200, res.data)
        hold.refresh_from_db()
        self.assertEqual(hold.approved_by, self.admin)  # server tự ghi người duyệt
        self.assertIsNotNone(hold.approved_at)
        self.assertEqual(api.patch(url, {"status": "disbursed"}, format="json").status_code, 200)
        hold.refresh_from_db()
        self.assertEqual((hold.status, hold.disbursed_by), ("disbursed", self.admin))


class SeedDemoTests(TmpMediaMixin, TestCase):
    def test_seed_idempotent_and_clear(self):
        from django.core.management import call_command

        from apps.trash.models import DeletedRecord

        c = Company.objects.create(code="sd", name="SD")
        User.objects.create_user("ad", "x", company=c, role="admin")
        call_command("seed_demo", company="sd", password="demo-pass-1")
        n = Worker.objects.filter(company=c).count()
        call_command("seed_demo", company="sd", password="demo-pass-1")
        self.assertEqual(Worker.objects.filter(company=c).count(), n)
        self.assertEqual(DeletedRecord.objects.filter(company=c).count(), 3)
        qlnm = User.objects.get(company=c, username="demo.qlnm")
        names = {w["full_name"] for w in client_for(qlnm, c).get("/api/workers/?page_size=100").data["results"]}
        self.assertTrue(names)
        self.assertLess(len(names), n)  # staff chỉ thấy một phần
        call_command("seed_demo", company="sd", clear=True)
        self.assertEqual(Worker.objects.filter(company=c).count(), 0)
        self.assertEqual(DeletedRecord.objects.filter(company=c).count(), 0)
        self.assertFalse(User.objects.filter(company=c, username__startswith="demo.").exists())


def xlsx_upload(name, header, rows):
    import io

    from openpyxl import Workbook

    wb = Workbook()
    wb.active.append(header)
    for r in rows:
        wb.active.append(r)
    buf = io.BytesIO()
    wb.save(buf)
    return SimpleUploadedFile(name, buf.getvalue(),
                              "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet")


class PayrollImportTests(TmpMediaMixin, TestCase):
    """AJ-301 / AJ-303: nhập Excel check công / lương ở server, khớp UID hoặc mã NV + nhà máy, ngày serial Excel."""

    def setUp(self):
        self.c = Company.objects.create(code="pi", name="PI")
        self.admin = User.objects.create_user("ad", "x", company=self.c, role="admin")
        self.staff = User.objects.create_user("st", "x", company=self.c, role="staff")
        self.f = Factory.objects.create(company=self.c, name="Compal")
        self.w1 = Worker.objects.create(company=self.c, full_name="A", uid="HL000001")
        self.w2 = Worker.objects.create(company=self.c, full_name="B")
        EmploymentHistory.objects.create(company=self.c, worker=self.w2, factory=self.f, join_date=date(2026, 1, 1),
                                         employee_code="VA123")

    def test_attendance_import(self):
        from apps.payroll.models import AttendanceBatch, AttendanceItem

        header = ["Mã tài khoản (UID)", "Mã nhân viên", "Nhà máy", "Họ tên", "Ngày", "Ca", "Lễ", "Giờ hành chính",
                  "Giờ tăng ca", "100%", "130%"]
        rows = [
            ["hl000001", "", "", "A", date(2026, 6, 2), "Đêm", "", 8, 1, None, None],
            ["HL000001", "", "", "A", "01/06/2026", "Ngày", "x", 8, 2, 10, 6],
            ["", "va123", "COMPAL", "B", 46174, "Ngày", "", 8, "1,5", None, None],  # serial 46174 = 2026-06-01
            ["", "XX9", "Compal", "C", "03/06/2026", "Ngày", "", 8, 0, None, None],  # không khớp
        ]
        api = client_for(self.admin, self.c)
        res = api.post("/api/imports/attendance/", {"file": xlsx_upload("cong.xlsx", header, rows), "month": "2026-06"},
                       format="multipart")
        self.assertEqual(res.status_code, 201, res.data)
        self.assertEqual((res.data["round_no"], res.data["matched_workers"], res.data["total_rows"]), (1, 2, 4))
        self.assertEqual([u["employee_code"] for u in res.data["unmatched"]], ["XX9"])
        a = AttendanceItem.objects.get(worker=self.w1)
        self.assertEqual([r["date"] for r in a.rows], ["2026-06-01", "2026-06-02"])
        self.assertEqual((a.rows[0]["is_holiday"], a.rows[1]["shift"]), (True, "night"))
        self.assertEqual((a.summary["r100"], a.summary["r130"]), (10, 6))
        b = AttendanceItem.objects.get(worker=self.w2)
        self.assertEqual((b.rows[0]["date"], b.rows[0]["ot_hours"]), ("2026-06-01", 1.5))
        batch = AttendanceBatch.objects.get(pk=res.data["batch"])
        self.assertIsNotNone(batch.source_file)
        # lần 2 → đợt 2
        res = api.post("/api/imports/attendance/", {"file": xlsx_upload("cong.xlsx", header, rows[:1]), "month": "2026-06"},
                       format="multipart")
        self.assertEqual(res.data["round_no"], 2)

    def test_salary_import_amounts(self):
        from apps.payroll.models import SalaryItem

        header = ["Mã nhân viên", "Nhà máy", "Lương cơ bản", "Số công HC", "Ngày vào làm", "HC_100%", "HC_130%", "HC_1.5",
                  "PC_Đời sống", "KT_BHXH"]
        rows = [["VA123", "Compal", "5.000.000", 26, "02/07/2026", 208, 12, 10, 300000, 525000]]
        res = client_for(self.admin, self.c).post(
            "/api/imports/salary/", {"file": xlsx_upload("luong.xlsx", header, rows), "month": "2026-07"}, format="multipart")
        self.assertEqual(res.status_code, 201, res.data)
        s = SalaryItem.objects.get(worker=self.w2)
        self.assertEqual([(l["rate"], l["amount"]) for l in s.wage_lines],
                         [("100%", 5_000_000), ("130%", 375_000), ("150%", 360_577)])  # khớp bản gốc
        self.assertEqual(s.allowance_lines, [{"label": "Đời sống", "amount": 300000}])
        self.assertEqual(s.totals["net"], 5_735_577 + 300_000 - 525_000)
        self.assertEqual(s.personal["start_date"], "2026-07-02")

    def test_permissions_and_errors(self):
        header, rows = ["UID", "Ngày"], [["HL000001", "01/06/2026"]]
        res = client_for(self.staff, self.c).post(
            "/api/imports/attendance/", {"file": xlsx_upload("c.xlsx", header, rows), "month": "2026-06"}, format="multipart")
        self.assertEqual(res.status_code, 403)
        api = client_for(self.admin, self.c)
        res = api.post("/api/imports/attendance/", {"file": xlsx_upload("c.xlsx", header, rows), "month": "6/2026"},
                       format="multipart")
        self.assertEqual(res.status_code, 400)
        res = api.post("/api/imports/attendance/", {"file": SimpleUploadedFile("c.csv", b"a,b"), "month": "2026-06"},
                       format="multipart")
        self.assertEqual(res.status_code, 400)
        res = api.get("/api/imports/salary/template/?month=2026-06")
        self.assertEqual(res.status_code, 200)
        self.assertTrue(res["Content-Disposition"].endswith('mau_check_luong_2026-06.xlsx"'))
        self.assertEqual(api.get("/api/imports/nope/template/").status_code, 404)


class AdvanceFlowTests(TmpMediaMixin, TestCase):
    """AJ-304: luồng tạm ứng ở server cho quản trị."""

    def setUp(self):
        self.c = Company.objects.create(code="af", name="AF")
        self.admin = User.objects.create_user("ad", "x", company=self.c, role="admin")
        self.worker = Worker.objects.create(company=self.c, full_name="W")
        self.api = client_for(self.admin, self.c)

    def adv(self, **kw):
        return Advance.objects.create(company=self.c, worker=self.worker, amount=100_000, **kw)

    def patch(self, a, body):
        return self.api.patch(f"/api/advances/{a.id}/", body, format="json")

    def test_accept_disburse_recover(self):
        a = self.adv()
        self.assertEqual(self.patch(a, {"disbursed": True}).status_code, 400)  # chưa duyệt
        self.assertEqual(self.patch(a, {"status": "accepted"}).status_code, 200)
        a.refresh_from_db()
        self.assertIsNotNone(a.resolved_at)
        self.assertEqual(self.patch(a, {"recovery_status": "recovered"}).status_code, 400)  # chưa chi
        self.assertEqual(self.patch(a, {"disbursed": True}).status_code, 200)
        a.refresh_from_db()
        self.assertIsNotNone(a.disbursed_at)
        self.assertEqual(self.patch(a, {"recovery_status": "recovered"}).status_code, 200)
        a.refresh_from_db()
        self.assertIsNotNone(a.recovered_at)
        self.assertEqual(self.patch(a, {"disbursed": False}).status_code, 400)  # đã thu hồi
        self.assertEqual(self.patch(a, {"status": "pending"}).status_code, 400)  # đã chốt

    def test_reject_needs_reason(self):
        a = self.adv(status="recruiter_approved")
        self.assertEqual(self.patch(a, {"status": "rejected"}).status_code, 400)
        self.assertEqual(self.patch(a, {"status": "rejected", "admin_note": "Thiếu công"}).status_code, 200)
        self.assertEqual(self.patch(a, {"status": "accepted"}).status_code, 400)


class UidTests(TmpMediaMixin, TestCase):
    """AJ-106: tự cấp UID NLĐ (<prefix>000001) và lịch sử đi làm (<prefix><YYMM>0001), không trùng mã nhập tay."""

    def test_auto_uid(self):
        from apps.companies.models import CompanySettings

        c = Company.objects.create(code="ud", name="UD")
        CompanySettings.objects.create(company=c, account_code_prefix="hl")
        admin = User.objects.create_user("ad", "x", company=c, role="admin")
        Worker.objects.create(company=c, full_name="Cũ", uid="HL000041")  # mã có sẵn (import / nhập tay)
        f = Factory.objects.create(company=c, name="F")
        api = client_for(admin, c)
        r1 = api.post("/api/workers/", {"full_name": "A"}, format="json")
        r2 = api.post("/api/workers/", {"full_name": "B"}, format="json")
        r3 = api.post("/api/workers/", {"full_name": "C", "uid": "X1"}, format="json")
        self.assertEqual((r1.data["uid"], r2.data["uid"], r3.data["uid"]), ("HL000042", "HL000043", "X1"))
        body = {"worker": r1.data["id"], "factory": f.id, "join_date": "2026-08-15"}
        h1 = api.post("/api/employment-histories/", body, format="json")
        h2 = api.post("/api/employment-histories/", {**body, "worker": r2.data["id"], "join_date": "2026-08-20"}, format="json")
        h3 = api.post("/api/employment-histories/", {**body, "worker": r3.data["id"], "join_date": "2026-09-01"}, format="json")
        self.assertEqual([h.status_code for h in (h1, h2, h3)], [201] * 3, (h1.data, h2.data, h3.data))
        self.assertEqual([h["uid"] for h in (h1.data, h2.data, h3.data)], ["HL26080001", "HL26080002", "HL26090001"])

    def test_public_company_slogan_and_about(self):
        from apps.companies.models import CompanySettings

        c = Company.objects.create(code="br", name="BR", description="Mô tả nền tảng")
        url = "/api/public/companies/br/"
        data = APIClient().get(url).data  # chưa có dòng cài đặt
        self.assertEqual((data["slogan"], data["about"]), ("", "Mô tả nền tảng"))
        CompanySettings.objects.create(company=c, slogan="Vững tâm", about="Tự giới thiệu")
        data = APIClient().get(url).data
        self.assertEqual((data["slogan"], data["about"]), ("Vững tâm", "Tự giới thiệu"))
        self.assertNotIn("api_key", data)

    def test_change_prefix_for_existing_workers(self):
        from apps.audit.models import StaffActionLog
        from apps.companies.models import CompanySettings

        c = Company.objects.create(code="hl", name="HL")
        other = Company.objects.create(code="hl2", name="HL2")
        CompanySettings.objects.create(company=c, account_code_prefix="HLP")
        admin = User.objects.create_user("ad", "x", company=c, role="admin")
        staff = User.objects.create_user("st", "x", company=c, role="staff")
        # HL = mã công ty (tiền tố mặc định trước đây), HLP = đang dùng, AB000001 đã có sẵn, DM/X nhập tay
        ids = {u: Worker.objects.create(company=c, full_name=u, uid=u, employee_code="NV1").pk
               for u in ("HL000001", "HL000002", "HLP000002", "HLP000003", "AB000001", "DM001", "X000009")}
        outside = Worker.objects.create(company=other, full_name="N", uid="HL000001")
        uid = lambda key: Worker.objects.get(pk=ids[key]).uid  # noqa: E731
        api, url = client_for(admin, c), "/api/settings/"

        self.assertEqual(client_for(staff, c).get(f"{url}prefix-preview/", {"prefix": "AB"}).status_code, 403)
        p = api.get(f"{url}prefix-preview/", {"prefix": "ab"}).data
        self.assertEqual((p["prefix"], p["count"], p["renumbered"]), ("AB", 4, 2))
        self.assertEqual(uid("HL000001"), "HL000001")  # xem trước không ghi

        # Không chọn áp dụng → chỉ đổi cài đặt
        self.assertEqual(api.patch(url, {"account_code_prefix": "ZZ"}, format="json").status_code, 200)
        self.assertEqual(uid("HLP000003"), "HLP000003")
        api.patch(url, {"account_code_prefix": "HLP"}, format="json")

        r = api.patch(url, {"account_code_prefix": "ab", "apply_prefix_to_workers": True}, format="json")
        self.assertEqual((r.status_code, r.data["account_code_prefix"]), (200, "ab"))
        self.assertEqual([uid(k) for k in ids],
                         ["AB000004", "AB000002", "AB000005", "AB000003", "AB000001", "DM001", "X000009"])
        outside.refresh_from_db()
        self.assertEqual(outside.uid, "HL000001")
        self.assertEqual(Worker.objects.filter(company=c, employee_code="NV1").count(), 7)
        self.assertEqual(StaffActionLog.objects.get(company=c, target_collection="workers").after["workers"], 4)
        self.assertEqual(api.post("/api/workers/", {"full_name": "Mới"}, format="json").data["uid"], "AB000006")


class PermissionMatrixTests(TmpMediaMixin, TestCase):
    """AJ-603: rà quyền của MỌI resource theo khai báo trong resources.py."""

    def setUp(self):
        self.c = Company.objects.create(code="pm", name="PM")
        self.other = Company.objects.create(code="po", name="PO")
        self.admin = User.objects.create_user("ad", "x", company=self.c, role="admin")
        self.staff = User.objects.create_user("st", "x", company=self.c, role="staff")
        self.worker = User.objects.create_user("wk", "x", company=self.c, role="worker")
        self.outsider = User.objects.create_user("oa", "x", company=self.other, role="admin")

    def test_every_resource(self):
        from apps.api.resources import RESOURCES

        anon = APIClient()
        for res in RESOURCES:
            url = f"/api/{res.key}/"
            with self.subTest(res.key):
                self.assertEqual(anon.get(url).status_code, 401)
                # admin công ty khác mang key của công ty này → bị chặn
                self.assertEqual(client_for(self.outsider, self.c).get(url).status_code, 403)
                worker_get = client_for(self.worker, self.c).get(url).status_code
                if res.admin_only or not (res.public or res.worker_path):
                    self.assertEqual(worker_get, 403)
                staff = client_for(self.staff, self.c)
                if res.admin_only:
                    self.assertEqual(staff.get(url).status_code, 403)
                if res.admin_only or res.admin_write:
                    self.assertEqual(staff.post(url, {}, format="json").status_code, 403)
                if not res.worker_writable:
                    self.assertEqual(client_for(self.worker, self.c).post(url, {}, format="json").status_code, 403)
        for url in ("/api/trash/", "/api/members/", "/api/imports/attendance/template/"):
            with self.subTest(url):
                self.assertEqual(client_for(self.worker, self.c).get(url).status_code, 403)

    def test_security_headers_and_lockout(self):
        res = client_for(self.admin, self.c).get("/api/workers/")
        self.assertIn("default-src 'none'", res["Content-Security-Policy"])
        self.assertIn("camera=()", res["Permissions-Policy"])
        self.assertEqual(res["X-Content-Type-Options"], "nosniff")
        # trang đăng nhập session cũng khoá sau N lần sai
        from django.core.cache import cache

        cache.clear()
        with self.settings(LOGIN_MAX_FAILURES=3):
            for _ in range(3):
                self.client.post("/accounts/login/", {"company": "pm", "username": "ad", "password": "sai"})
            res = self.client.post("/accounts/login/", {"company": "pm", "username": "ad", "password": "x"})
            self.assertContains(res, "tạm khoá")
        cache.clear()

    def test_uploaded_html_never_inline(self):
        api = client_for(self.admin, self.c)
        res = api.post("/api/files/", {"file": SimpleUploadedFile("x.html", b"<script>alert(1)</script>", "text/html")},
                       format="multipart")
        self.assertEqual(res.status_code, 400)  # đuôi nguy hiểm bị chặn ngay khi tải lên
        # file html cũ (tải lên trước khi chặn đuôi) vẫn không bao giờ mở inline
        from django.core.files.base import ContentFile

        legacy = CompanyFile.objects.create(company=self.c, original_name="x.html",
                                            file=ContentFile(b"<script>alert(1)</script>", name="x.html"))
        res = api.get(f"/api/files/{legacy.pk}/download/?inline=1")
        self.assertTrue(res["Content-Disposition"].startswith("attachment"))
        pid = api.post("/api/files/", {"file": SimpleUploadedFile("a.png", b"png", "image/png")}, format="multipart").data["id"]
        self.assertTrue(api.get(f"/api/files/{pid}/download/?inline=1")["Content-Disposition"].startswith("inline"))


class RankingTests(TmpMediaMixin, TestCase):
    """AJ-303 / AJ-502: nhập giờ công tháng (xem trước / ghi), xếp hạng giờ công và thâm niên."""

    def setUp(self):
        self.c = Company.objects.create(code="rk", name="RK")
        self.admin = User.objects.create_user("ad", "x", company=self.c, role="admin")
        self.staff = User.objects.create_user("st", "x", company=self.c, role="staff")
        self.f = Factory.objects.create(company=self.c, name="Compal")
        today = timezone.localdate()
        self.wa = Worker.objects.create(company=self.c, full_name="An")
        self.wb = Worker.objects.create(company=self.c, full_name="Bình")
        self.ha = EmploymentHistory.objects.create(company=self.c, worker=self.wa, factory=self.f, uid="RK26010001",
                                                   employee_code="NV1", worker_name_snapshot="An",
                                                   join_date=today - timedelta(days=100), accumulated_seniority_days=50)
        self.hb = EmploymentHistory.objects.create(company=self.c, worker=self.wb, factory=self.f, uid="RK26010002",
                                                   employee_code="NV2", worker_name_snapshot="Bình",
                                                   join_date=today - timedelta(days=120))
        self.api = client_for(self.admin, self.c)

    def upload(self, rows, action):
        header = ["UID lịch sử", "Mã NV", "Họ tên", "Tháng", "Số giờ HC", "Số giờ TC"]
        return self.api.post("/api/rankings/import/", {"file": xlsx_upload("h.xlsx", header, rows), "action": action},
                             format="multipart")

    def test_import_and_rank(self):
        from apps.payroll.models import EmployeeMonthlyHours

        rows = [
            ["RK26010001", "nv1", "An", "2026-01", 200, 30],
            ["RK26010002", "NV2", "Bình", "01/2026", "180,5", 60],
            ["RK26010002", "NV2", "Bình", date(2026, 2, 1), 100, 0],
            ["RK26010002", "NV9", "Bình", "2026-03", 10, 0],   # sai mã NV
            ["RK99", "NV2", "", "2026-03", 10, 0],             # không có UID
            ["RK26010001", "NV1", "An", "2026-04", 0, 0],      # cả hai = 0
        ]
        res = self.upload(rows, "preview")
        self.assertEqual((res.data["created"], len(res.data["errors"]), res.data["committed"]), (3, 3, False))
        self.assertEqual(EmployeeMonthlyHours.objects.count(), 0)
        res = self.upload(rows, "commit")
        self.assertTrue(res.data["committed"])
        # nhập lại tháng 1 của An → cập nhật, có số cũ
        res = self.upload([["RK26010001", "NV1", "An", "2026-01", 210, 30]], "preview")
        self.assertEqual(res.data["rows"][0]["action"], "update")
        self.assertEqual(res.data["rows"][0]["previous"], {"regular_hours": 200.0, "overtime_hours": 30.0})

        data = self.api.get("/api/rankings/", {"month_from": "2026-01", "month_to": "2026-02"}).data
        self.assertEqual([(r["worker_name"], r["total_hours"], r["rank"]) for r in data["rows"]],
                         [("Bình", 340.5, 1), ("An", 230.0, 2)])
        data = self.api.get("/api/rankings/", {"month_from": "2026-01", "month_to": "2026-02", "metric": "tc"}).data
        self.assertEqual(data["rows"][0]["worker_name"], "Bình")
        data = self.api.get("/api/rankings/", {"month_from": "2026-01", "month_to": "2026-01", "employee_code": "nv1"}).data
        self.assertEqual([r["worker_name"] for r in data["rows"]], ["An"])

    def test_seniority_and_permissions(self):
        rows = self.api.get("/api/rankings/", {"view": "seniority"}).data["rows"]
        self.assertEqual([(r["worker_name"], r["seniority_days"]) for r in rows], [("An", 150), ("Bình", 120)])
        self.assertEqual(client_for(self.staff, self.c).get("/api/rankings/", {"view": "seniority"}).status_code, 403)
        self.assertEqual(self.api.get("/api/rankings/", {"month_from": "2026-05", "month_to": "2026-01"}).status_code, 400)
        self.assertEqual(self.api.get("/api/rankings/template/").status_code, 200)


class HourStatsTests(TmpMediaMixin, TestCase):
    """AJ-502: giờ công tháng theo người tuyển; staff chỉ thấy người mình tuyển."""

    def test_hour_stats(self):
        from apps.payroll.models import AttendanceItem, SalaryItem

        c = Company.objects.create(code="hs", name="HS")
        admin = User.objects.create_user("ad", "x", company=c, role="admin")
        st = User.objects.create_user("st", "x", company=c, role="staff", full_name="Lan")
        f = Factory.objects.create(company=c, name="Compal")
        w1 = Worker.objects.create(company=c, full_name="A")
        w2 = Worker.objects.create(company=c, full_name="B")
        EmploymentHistory.objects.create(company=c, worker=w1, factory=f, join_date=date(2026, 1, 1), recruiter_staff=st)
        EmploymentHistory.objects.create(company=c, worker=w2, factory=f, join_date=date(2026, 1, 1))
        AttendanceItem.objects.create(company=c, worker=w1, month="2026-06", round_no=1, summary={"r100": 10})
        AttendanceItem.objects.create(company=c, worker=w1, month="2026-06", round_no=2, summary={"r100": 100, "r150": 20})
        AttendanceItem.objects.create(company=c, worker=w2, month="2026-06", round_no=1, summary={},
                                      rows=[{"hc_hours": 8, "ot_hours": 2}, {"hc_hours": 8, "ot_hours": 0}])
        SalaryItem.objects.create(company=c, worker=w2, month="2026-07", round_no=1,
                                  wage_lines=[{"rate": "100%", "hours": 200}, {"rate": "50%", "hours": 9}])
        data = client_for(admin, c).get("/api/hour-stats/?month=2026-06").data
        self.assertEqual(data["total_hours"], 138)
        self.assertEqual([(g["recruiter_name"], g["hours"]) for g in data["groups"]], [("Lan", 120), ("Chưa gắn người tuyển", 18)])
        mine = client_for(st, c).get("/api/hour-stats/?month=2026-06").data
        self.assertEqual([r["full_name"] for r in mine["rows"]], ["A"])
        jul = client_for(admin, c).get("/api/hour-stats/?month=2026-07").data
        self.assertEqual((jul["rows"][0]["source"], jul["rows"][0]["hours"]), ("salary", 200))
        wuser = User.objects.create_user("w", "x", company=c, role="worker")
        self.assertEqual(client_for(wuser, c).get("/api/hour-stats/").status_code, 403)


class ToolsTests(TmpMediaMixin, TestCase):
    """AJ-207: công cụ ngày công cuối, danh sách lao động đã tuyển."""

    def setUp(self):
        self.c = Company.objects.create(code="tl", name="TL")
        self.staff = User.objects.create_user("st", "x", company=self.c, role="staff")
        self.api = client_for(self.staff, self.c)

    def post(self, header, rows, **data):
        return self.api.post("/api/tools/last-working-day/", {"file": xlsx_upload("cong.xlsx", header, rows), **data},
                             format="multipart")

    def test_vertical_and_horizontal(self):
        rows = [["NV1", "A", date(2026, 6, 1), 8], ["NV1", "A", "03/06/2026", "8,5"], ["NV1", "A", 46177, 0],
                ["NV2", "B", date(2026, 6, 2), 0]]
        res = self.post(["Mã NV", "Họ tên", "Ngày", "Giờ"], rows, action="inspect")
        self.assertEqual((res.data["sheets"], len(res.data["preview"])), (["Sheet"], 5))
        mapping = {"sheet": "Sheet", "header_row": 0, "employee_code_column": 0, "employee_name_column": 1}
        res = self.post(["Mã NV", "Họ tên", "Ngày", "Giờ"], rows, action="process", layout="vertical",
                        date_column=2, hours_column=3, **mapping)
        self.assertEqual(res.status_code, 200, res.data)
        self.assertEqual([(r["employee_code"], r["last_working_day"]) for r in res.data["results"]],
                         [("NV1", "2026-06-03"), ("NV2", None)])
        self.assertEqual((res.data["found"], res.data["empty"]), (1, 1))
        # ngang, 1 người nhiều dòng
        header = ["Mã NV", "Họ tên", date(2026, 6, 1), date(2026, 6, 2), date(2026, 6, 3)]
        hrows = [["NV1", "A", 8, 8, None], [None, None, None, None, 4], ["NV2", "B", 8, None, None]]
        res = self.post(header, hrows, action="export", layout="horizontal-multi", date_start_column=2,
                        date_end_column=4, **mapping)
        self.assertEqual(res.status_code, 200)
        self.assertTrue(res["Content-Disposition"].endswith('Ngay_cong_cuoi_cong.xlsx"'))
        res = self.post(header, hrows, action="process", layout="horizontal-multi", date_start_column=2,
                        date_end_column=4, **mapping)
        self.assertEqual([r["last_working_day"] for r in res.data["results"]], ["2026-06-03", "2026-06-01"])

    def test_recruited_filter(self):
        f = Factory.objects.create(company=self.c, name="F")
        mine = Worker.objects.create(company=self.c, full_name="Mine")
        other = Worker.objects.create(company=self.c, full_name="Other")
        EmploymentHistory.objects.create(company=self.c, worker=mine, factory=f, join_date=date(2026, 1, 1),
                                         recruiter_staff=self.staff)
        EmploymentHistory.objects.create(company=self.c, worker=other, factory=f, join_date=date(2026, 1, 1))
        admin = User.objects.create_user("ad", "x", company=self.c, role="admin")
        rows = client_for(admin, self.c).get("/api/workers/?recruited_by_me=1").data["results"]
        self.assertEqual(rows, [])
        rows = self.api.get("/api/workers/?recruited_by_me=1").data["results"]
        self.assertEqual([r["full_name"] for r in rows], ["Mine"])


class PersonalDataTests(TmpMediaMixin, TestCase):
    """AJ-604: nhật ký xem CCCD / hồ sơ, xoá dữ liệu cá nhân."""

    def setUp(self):
        from apps.audit.models import StaffActionLog

        self.Log = StaffActionLog
        self.c = Company.objects.create(code="pd", name="PD")
        self.admin = User.objects.create_user("ad", "x", company=self.c, role="admin")
        self.api = client_for(self.admin, self.c)
        self.wuser = User.objects.create_user("w1", "x", company=self.c, role="worker", full_name="Nguyễn A")
        self.worker = Worker.objects.create(company=self.c, user=self.wuser, full_name="Nguyễn A", phone="0912345678",
                                            cccd="001234567890", uid="PD000001")
        f = Factory.objects.create(company=self.c, name="F")
        EmploymentHistory.objects.create(company=self.c, worker=self.worker, factory=f, join_date=date(2026, 1, 1),
                                         worker_name_snapshot="Nguyễn A", worker_cccd_snapshot="001234567890")

    def views(self):
        return self.Log.objects.filter(action="view_personal").count()

    def test_access_log(self):
        from apps.workforce.models import CccdVersion

        self.api.get(f"/api/workers/{self.worker.pk}/")
        self.api.get(f"/api/workers/{self.worker.pk}/")  # trong 10 phút → không ghi thêm
        self.assertEqual(self.views(), 1)
        fid = self.api.post("/api/files/", {"file": SimpleUploadedFile("mt.png", b"png", "image/png"),
                                            "category": "documents"}, format="multipart").data["id"]
        CccdVersion.objects.create(company=self.c, worker=self.worker, cccd_number="001234567890", front_image_id=fid)
        self.api.get(f"/api/cccd-versions/?worker={self.worker.pk}")
        self.api.get(f"/api/files/{fid}/download/")
        self.assertEqual(self.views(), 3)
        log = self.Log.objects.filter(note="Xem ảnh CCCD").get()
        self.assertEqual((log.target_user_id, log.target_record), (self.wuser.pk, str(self.worker.pk)))
        # NLĐ tự xem của mình: không ghi
        client_for(self.wuser, self.c).get(f"/api/workers/{self.worker.pk}/")
        self.assertEqual(self.views(), 3)

    def test_erase(self):
        from apps.workforce.models import CccdVersion

        fid = self.api.post("/api/files/", {"file": SimpleUploadedFile("mt.png", b"png", "image/png"),
                                            "category": "documents"}, format="multipart").data["id"]
        path = CompanyFile.objects.get(pk=fid).file.path
        CccdVersion.objects.create(company=self.c, worker=self.worker, cccd_number="001234567890", front_image_id=fid)
        url = f"/api/workers/{self.worker.pk}/erase-personal-data/"
        staff = User.objects.create_user("st", "x", company=self.c, role="staff")
        self.assertEqual(client_for(staff, self.c).post(url, {"confirm": "Nguyễn A", "reason": "r"}).status_code, 403)
        self.assertEqual(self.api.post(url, {"confirm": "sai", "reason": "r"}).status_code, 400)
        self.assertEqual(self.api.post(url, {"confirm": "Nguyễn A"}).status_code, 400)
        with self.captureOnCommitCallbacks(execute=True):
            res = self.api.post(url, {"confirm": "Nguyễn A", "reason": "NLĐ yêu cầu"})
        self.assertEqual(res.status_code, 200, res.data)
        self.assertEqual((res.data["cccd_versions"], res.data["images"], res.data["histories"]), (1, 1, 1))
        self.worker.refresh_from_db()
        self.wuser.refresh_from_db()
        self.assertEqual((self.worker.cccd, self.worker.phone, self.worker.uid), ("", "", "PD000001"))
        self.assertFalse(self.wuser.is_active)
        self.assertFalse(CompanyFile.objects.filter(pk=fid).exists())
        self.assertFalse(Path(path).exists())
        h = self.worker.employment_histories.get()
        self.assertEqual(h.worker_cccd_snapshot, "")
        self.assertTrue(self.Log.objects.filter(action="erase_personal", note="NLĐ yêu cầu").exists())
        self.assertEqual(self.api.post(url, {"confirm": self.worker.full_name, "reason": "r"}).status_code, 400)


class SalaryEstimateTests(TestCase):
    """AJ-306: chia giờ theo hệ số + lương ước tính, khớp lib/salary.ts bản gốc."""

    def test_distribute_and_period(self):
        from apps.payroll import salary

        b = salary.empty_buckets()
        salary.distribute_day(date(2026, 6, 1), "night", False, 10, 3, b)  # thứ 2, ca đêm
        self.assertEqual((b[100], b[130], b[200], b[150]), (4, 6, 1, 2))
        b = salary.empty_buckets()
        salary.distribute_day(date(2026, 6, 7), "night", False, 8, 4, b)  # CN đêm
        self.assertEqual((b[200], b[270]), (5, 7))
        b = salary.empty_buckets()
        salary.distribute_day(date(2026, 6, 2), "day", True, 8, 2, b)  # lễ ngày
        salary.distribute_day(date(2026, 6, 3), "night", True, 8, 3, b)  # lễ đêm: 11h → 300: 2+2, 390: 7
        self.assertEqual((b[300], b[390]), (14, 7))
        p = salary.payroll_period(2026, 1, 25)
        self.assertEqual((p.start, p.end, p.title), (date(2025, 12, 26), date(2026, 1, 25), "Kỳ công 26/12 - 25/01"))
        p = salary.payroll_period(2026, 3, 31)
        self.assertEqual((p.start, p.end), (date(2026, 3, 1), date(2026, 3, 31)))
        self.assertEqual(salary.payroll_period(2026, 2).title, "Tháng 02/2026")

    def test_estimate_endpoint(self):
        from apps.payroll import salary
        from apps.payroll.models import AttendanceRecord

        c = Company.objects.create(code="se", name="SE")
        wuser = User.objects.create_user("w", "x", company=c, role="worker")
        w = Worker.objects.create(company=c, user=wuser, full_name="W", lcb=5_200_000, chuyen_can=500_000,
                                  doi_song=520_000)
        for d in range(1, 7):  # thứ 2 → thứ 7
            AttendanceRecord.objects.create(company=c, worker=w, date=date(2026, 6, d), hc_hours=8, ot_hours=0)
        data = salary.estimate(w, 2026, 6, today=date(2026, 6, 6))
        self.assertEqual((data["wage"], data["doi_song"], data["chuyen_can"], data["total"]),
                         (1_200_000, 120_000, 500_000, 1_820_000))
        res = client_for(wuser, c).get("/api/salary-estimate/?month=2026-06")
        self.assertEqual(res.status_code, 200, res.data)
        self.assertEqual((res.data["chuyen_can"], res.data["days"]), (0, 6))  # tới cuối kỳ thiếu công
        other = Worker.objects.create(company=c, full_name="O")
        staff = User.objects.create_user("st", "x", company=c, role="staff")
        self.assertEqual(client_for(staff, c).get(f"/api/salary-estimate/?month=2026-06&worker={other.pk}").status_code, 404)
        admin = User.objects.create_user("ad", "x", company=c, role="admin")
        res = client_for(admin, c).get(f"/api/salary-estimate/?month=2026-06&worker={w.pk}")
        self.assertEqual(res.data["wage"], 1_200_000)


class QuickWorkerCreateTests(TmpMediaMixin, TestCase):
    """AJ-208: tạo nhanh hồ sơ + ảnh CCCD + lịch sử đi làm trong 1 lần, lỗi thì huỷ hết."""

    def setUp(self):
        self.c = Company.objects.create(code="qc", name="QC")
        self.f = Factory.objects.create(company=self.c, name="F")
        self.admin = User.objects.create_user("ad", "x", company=self.c, role="admin")

    def payload(self, **extra):
        return {"full_name": "Nguyễn Văn A", "phone": "0912 345 678", "cccd": "001234567890",
                "date_of_birth": "2000-01-02", "cccd_issue_date": "2021-05-06", "address": "Bắc Giang",
                "gender": "Nam", "factory": self.f.pk, "join_date": "2026-12-01", "employee_code": "NV-01", **extra}

    def test_create_all(self):
        from apps.workforce.models import CccdVersion

        api = client_for(self.admin, self.c)
        res = api.post("/api/workers/quick-create/", self.payload(
            front_image=SimpleUploadedFile("t.jpg", image_bytes(), "image/jpeg"),
            back_image=SimpleUploadedFile("s.jpg", image_bytes(), "image/jpeg")), format="multipart")
        self.assertEqual(res.status_code, 201, res.data)
        w = Worker.objects.get(pk=res.data["worker"])
        self.assertEqual((w.phone, w.uid), ("0912345678", res.data["uid"]))
        self.assertTrue(w.uid.startswith("QC"))
        v = CccdVersion.objects.get(pk=res.data["cccd_version"])
        self.assertTrue(v.front_image_id and v.back_image_id and v.is_current)
        h = EmploymentHistory.objects.get(pk=res.data["employment_history"])
        self.assertEqual((h.employee_code, h.worker_cccd_snapshot, h.cccd_version_id, h.status),
                         ("NV01", "001234567890", v.pk, "working"))
        res = api.post("/api/workers/quick-create/", self.payload(), format="multipart")
        self.assertEqual(res.status_code, 400)
        self.assertIn("cccd", res.data)
        res = api.post("/api/workers/quick-create/", {"full_name": "B"}, format="multipart")
        self.assertIn("factory", res.data)

    def test_staff_out_of_scope_rolls_back(self):
        staff = User.objects.create_user("st", "x", company=self.c, role="staff")
        before = CompanyFile.objects.count()
        res = client_for(staff, self.c).post("/api/workers/quick-create/", self.payload(
            front_image=SimpleUploadedFile("t.jpg", image_bytes(), "image/jpeg")), format="multipart")
        self.assertEqual(res.status_code, 403, res.data)
        self.assertFalse(Worker.objects.filter(company=self.c).exists())
        self.assertEqual(CompanyFile.objects.count(), before)
        res = client_for(User.objects.create_user("w", "x", company=self.c, role="worker"), self.c).post(
            "/api/workers/quick-create/", self.payload(), format="multipart")
        self.assertEqual(res.status_code, 403)


class WorkerCccdImageTests(TmpMediaMixin, TestCase):
    """AJ-203: thêm / đổi / gỡ ảnh CCCD theo số CCCD hiện tại của hồ sơ (ensureCccdVersion bản gốc)."""

    def test_upload_replace_delete_and_new_number(self):
        from apps.workforce.models import CccdVersion

        c = Company.objects.create(code="ci", name="CI")
        admin = User.objects.create_user("ad", "x", company=c, role="admin")
        w = Worker.objects.create(company=c, full_name="A", cccd="001234567890")
        api = client_for(admin, c)
        url = f"/api/workers/{w.pk}/cccd-image/"

        def img(name="a.jpg"):
            return SimpleUploadedFile(name, image_bytes(), "image/jpeg")

        res = api.post(url, {"side": "front", "file": img()}, format="multipart")
        self.assertEqual(res.status_code, 200, res.data)
        v = CccdVersion.objects.get(worker=w)
        self.assertTrue(v.is_current and v.front_image_id and not v.back_image_id)
        first = v.front_image_id
        with self.captureOnCommitCallbacks(execute=True):
            api.post(url, {"side": "front", "file": img("b.jpg")}, format="multipart")
        v.refresh_from_db()
        self.assertNotEqual(v.front_image_id, first)
        self.assertFalse(CompanyFile.objects.filter(pk=first).exists())  # ảnh cũ bị xoá hẳn
        bad = api.post(url, {"side": "back", "file": SimpleUploadedFile("x.txt", b"t", "text/plain")},
                       format="multipart")
        self.assertEqual(bad.status_code, 400)

        self.assertEqual(api.delete(f"{url}?side=front").status_code, 204)
        v.refresh_from_db()
        self.assertIsNone(v.front_image_id)

        w.cccd = "009876543210"  # đổi số CCCD → phiên bản mới thành đang dùng
        w.save()
        api.post(url, {"side": "back", "file": img()}, format="multipart")
        self.assertEqual(CccdVersion.objects.filter(worker=w).count(), 2)
        self.assertEqual(list(CccdVersion.objects.filter(worker=w, is_current=True)
                              .values_list("cccd_number", flat=True)), ["009876543210"])

        w.cccd = ""
        w.save()
        self.assertEqual(api.post(url, {"side": "front", "file": img()}, format="multipart").status_code, 400)

    def test_scope(self):
        c = Company.objects.create(code="cj", name="CJ")
        w = Worker.objects.create(company=c, full_name="A", cccd="001234567890")
        staff = User.objects.create_user("st", "x", company=c, role="staff")
        res = client_for(staff, c).post(f"/api/workers/{w.pk}/cccd-image/",
                                        {"side": "front", "file": SimpleUploadedFile("a.jpg", image_bytes(), "image/jpeg")},
                                        format="multipart")
        self.assertEqual(res.status_code, 404)  # ngoài phạm vi staff
        wuser = User.objects.create_user("w", "x", company=c, role="worker")
        self.assertEqual(client_for(wuser, c).delete(f"/api/workers/{w.pk}/cccd-image/?side=front").status_code, 403)


class EmploymentHistoryRulesTests(TestCase):
    """AJ-204: snapshot từ hồ sơ, trạng thái theo ngày nghỉ, 1 lần Đang làm, thâm niên, phiên bản CCCD."""

    def test_rules(self):
        from apps.workforce.models import CccdVersion

        c = Company.objects.create(code="eh", name="EH")
        f1, f2 = Factory.objects.create(company=c, name="F1"), Factory.objects.create(company=c, name="F2")
        admin = client_for(User.objects.create_user("ad", "x", company=c, role="admin"), c)
        w = Worker.objects.create(company=c, full_name="Lê Văn B", cccd="001234567890", address="Hà Nội",
                                  date_of_birth=date(2000, 1, 1))
        today = timezone.localdate()

        res = admin.post("/api/employment-histories/", {"worker": w.pk, "factory": f1.pk, "status": "working",
                                                         "join_date": str(today - timedelta(days=40)),
                                                         "leave_date": str(today - timedelta(days=10))}, format="json")
        self.assertEqual(res.status_code, 201, res.data)
        h1 = EmploymentHistory.objects.get(pk=res.data["id"])
        self.assertEqual((h1.status, h1.worker_name_snapshot, h1.worker_cccd_snapshot, h1.worker_address_snapshot),
                         ("left", "Lê Văn B", "001234567890", "Hà Nội"))  # nghỉ rồi dù client gửi working
        v = CccdVersion.objects.get(worker=w)
        self.assertEqual((h1.cccd_version_id, v.is_current), (v.pk, True))

        res = admin.post("/api/employment-histories/", {"worker": w.pk, "factory": f2.pk, "status": "left",
                                                         "join_date": str(today - timedelta(days=5))}, format="json")
        self.assertEqual(res.status_code, 201, res.data)
        h2 = EmploymentHistory.objects.get(pk=res.data["id"])
        self.assertEqual((h2.status, h2.accumulated_seniority_days, h2.cccd_version_id), ("working", 30, v.pk))

        res = admin.post("/api/employment-histories/", {"worker": w.pk, "factory": f1.pk, "status": "working",
                                                         "join_date": str(today)}, format="json")
        self.assertEqual(res.status_code, 400)
        self.assertIn("F2", str(res.data), res.data)  # đang làm ở F2

        res = admin.patch(f"/api/employment-histories/{h2.pk}/", {"leave_date": str(today - timedelta(days=6))},
                          format="json")
        self.assertIn("leave_date", res.data)  # nghỉ trước ngày vào
        res = admin.patch(f"/api/employment-histories/{h2.pk}/", {"worker_cccd_snapshot": "123"}, format="json")
        self.assertIn("worker_cccd_snapshot", res.data)
        res = admin.patch(f"/api/employment-histories/{h2.pk}/", {"worker_cccd_snapshot": "009 876 543 210"},
                          format="json")
        self.assertEqual(res.status_code, 200, res.data)
        h2.refresh_from_db()
        self.assertEqual((h2.worker_cccd_snapshot, h2.cccd_version.cccd_number), ("009876543210", "009876543210"))
        res = admin.patch(f"/api/employment-histories/{h2.pk}/", {"cccd_version": v.pk}, format="json")
        self.assertIn("cccd_version", res.data)  # phiên bản của số khác
        res = admin.patch(f"/api/employment-histories/{h2.pk}/", {"leave_date": str(today)}, format="json")
        h2.refresh_from_db()
        self.assertEqual(h2.status, "left")


class WorkforceChecksTests(TestCase):
    """AJ-501: CCCD làm nhiều nhà máy, ảnh CCCD 7 ngày, mã NV trùng."""

    def test_checks(self):
        from apps.workforce import checks
        from apps.workforce.models import CccdVersion

        c = Company.objects.create(code="wc", name="WC")
        f1, f2 = Factory.objects.create(company=c, name="F1"), Factory.objects.create(company=c, name="F2")
        today = date(2026, 12, 12)
        w1, w2 = Worker.objects.create(company=c, full_name="A"), Worker.objects.create(company=c, full_name="B")

        def h(worker, factory, join, cccd="", code="", leave=None, **kw):
            return EmploymentHistory.objects.create(company=c, worker=worker, factory=factory, join_date=join,
                                                    leave_date=leave, status="left" if leave else "working",
                                                    worker_name_snapshot=worker.full_name, worker_cccd_snapshot=cccd,
                                                    employee_code=code, **kw)

        h(w1, f1, date(2026, 11, 1), "001234567890", "NV1", leave=date(2026, 12, 3))
        f_img = CompanyFile.objects.create(company=c, file="x.png", original_name="x.png")
        v = CccdVersion.objects.create(company=c, worker=w1, cccd_number="001234567890", front_image=f_img,
                                       back_image=f_img)
        h(w1, f2, date(2026, 12, 10), "001234567890", "NV1", cccd_version=v)
        h(w2, f1, date(2026, 12, 11), "009999999999", "NV2")
        data = checks.build(EmploymentHistory.objects.filter(company=c), today)
        self.assertEqual([(g["cccd"], g["factory_count"]) for g in data["cccd_duplicates"]], [("001234567890", 2)])
        self.assertEqual([(g["employee_code"], g["count"]) for g in data["employee_code_duplicates"]], [("NV1", 2)])
        days = {str(d["date"]): (d["completed"], d["total"]) for d in data["cccd_completion"]}
        self.assertEqual((days["2026-12-10"], days["2026-12-11"], len(days)), ((1, 1), (0, 1), 7))
        # tháng trước (11/2026): chỉ 1 nhà máy → không trùng
        self.assertEqual(checks.build(EmploymentHistory.objects.filter(company=c), today, -1)["cccd_duplicates"], [])
        admin = User.objects.create_user("ad", "x", company=c, role="admin")
        self.assertEqual(client_for(admin, c).get("/api/dashboard/workforce/").status_code, 200)
        worker = User.objects.create_user("w", "x", company=c, role="worker")
        self.assertEqual(client_for(worker, c).get("/api/dashboard/workforce/").status_code, 403)


class RecruiterReportTests(TestCase):
    """Báo cáo tháng này của người tuyển: đang làm / mới / chuyển công ty / đi làm lại."""

    URL = "/api/dashboard/my-report/"

    def setUp(self):
        self.c = Company.objects.create(code="rr", name="RR")
        self.staff = User.objects.create_user("st", "x", company=self.c, role="staff")
        self.other = User.objects.create_user("st2", "x", company=self.c, role="staff")
        self.f1 = Factory.objects.create(company=self.c, name="F1")
        self.f2 = Factory.objects.create(company=self.c, name="F2")

    def worker(self, name, *histories):
        w = Worker.objects.create(company=self.c, full_name=name)
        for factory, join, leave, recruiter in histories:
            EmploymentHistory.objects.create(company=self.c, worker=w, factory=factory, join_date=join, leave_date=leave,
                                             status="left" if leave else "working", recruiter_staff=recruiter)
        return w

    def names(self, today):
        from apps.workforce import recruiter_report

        return {k: sorted(r["full_name"] for r in v)
                for k, v in recruiter_report.build(self.c, self.staff, today).items()}

    def test_kinds(self):
        me, other, f1, f2 = self.staff, self.other, self.f1, self.f2
        old, left = date(2026, 5, 1), date(2026, 8, 1)
        self.worker("Cũ đang làm", (f1, old, None, me))
        self.worker("Mới", (f1, date(2026, 12, 1), None, me))
        self.worker("Mới đã nghỉ", (f1, date(2026, 12, 2), date(2026, 12, 5), me))
        # lần trước do người khác tuyển vẫn tính là người cũ
        self.worker("Chuyển", (f1, old, left, other), (f2, date(2026, 12, 3), None, me))
        self.worker("Đi làm lại", (f1, old, left, me), (f1, date(2026, 12, 4), None, me))
        # F1 → F2 → F1: quay lại nhà máy từng làm
        self.worker("Vòng về", (f1, old, left, me), (f2, date(2026, 9, 1), date(2026, 10, 1), me),
                    (f1, date(2026, 12, 4), None, me))
        # trong cùng tháng: vào mới F1 rồi chuyển F2 → có ở cả hai, đang làm chỉ 1 lần
        self.worker("Mới rồi chuyển", (f1, date(2026, 12, 1), date(2026, 12, 6), me), (f2, date(2026, 12, 7), None, me))
        self.worker("Người khác tuyển", (f1, date(2026, 12, 1), None, other))
        self.worker("Tháng trước", (f1, date(2026, 11, 30), date(2026, 12, 1), me))
        self.worker("Chưa tới ngày", (f1, date(2026, 12, 20), None, me))
        self.assertEqual(self.names(date(2026, 12, 14)), {
            "working": sorted(["Cũ đang làm", "Mới", "Chuyển", "Đi làm lại", "Vòng về", "Mới rồi chuyển"]),
            "new": sorted(["Mới", "Mới đã nghỉ", "Mới rồi chuyển"]),
            "transferred": sorted(["Chuyển", "Mới rồi chuyển"]),
            "returned": sorted(["Đi làm lại", "Vòng về"]),
        })

    def test_api(self):
        api = client_for(self.staff, self.c)
        self.assertEqual(api.get(self.URL).data, {"is_recruiter": False})
        self.worker("Mới", (self.f1, timezone.localdate(), None, self.staff))
        data = api.get(self.URL).data
        self.assertEqual(data["counts"], {"working": 1, "new": 1, "transferred": 0, "returned": 0})
        self.assertEqual(data["rows"]["new"][0]["full_name"], "Mới")
        # công ty không cho staff xem người mình tuyển → chỉ còn con số
        CompanySettings.objects.update_or_create(company=self.c, defaults={"staff_see_recruited": False})
        data = api.get(self.URL).data
        self.assertEqual((data["counts"]["new"], data["rows"]), (1, None))
        self.assertEqual(client_for(self.other, self.c).get(self.URL).data, {"is_recruiter": False})
        worker = User.objects.create_user("w", "x", company=self.c, role="worker")
        self.assertEqual(client_for(worker, self.c).get(self.URL).status_code, 403)


class EmploymentExportTests(TmpMediaMixin, TestCase):
    """AJ-503: xuất Excel lịch sử đi làm, lọc + phạm vi staff như bản gốc."""

    def test_export(self):
        import io

        from openpyxl import load_workbook

        c = Company.objects.create(code="ex", name="EX")
        f1, f2 = Factory.objects.create(company=c, name="F1"), Factory.objects.create(company=c, name="F2")
        admin = User.objects.create_user("ad", "x", company=c, role="admin")
        staff = User.objects.create_user("st", "x", company=c, role="staff", full_name="Staff A")
        a, b, old = (Worker.objects.create(company=c, full_name=n, uid=f"EX{i}") for i, n in enumerate("ABO"))
        EmploymentHistory.objects.create(company=c, worker=a, factory=f1, join_date=date(2026, 10, 1),
                                         worker_name_snapshot="A", recruiter_staff=staff, uid="H1")
        EmploymentHistory.objects.create(company=c, worker=b, factory=f2, join_date=date(2026, 9, 1),
                                         worker_name_snapshot="B", uid="H2")
        EmploymentHistory.objects.create(company=c, worker=old, factory=f1, join_date=date(2025, 1, 1),
                                         leave_date=date(2025, 3, 1), status="left", worker_name_snapshot="O")
        body = {"factories": [f1.pk, f2.pk], "status": "all", "history_from": "2026-01-01", "mode": "full"}
        res = client_for(admin, c).post("/api/exports/employment/", body, format="json")
        self.assertEqual(res.status_code, 200)
        self.assertEqual(res["X-Export-Row-Count"], "2")  # O nghỉ trước history_from → bỏ
        ws = load_workbook(io.BytesIO(res.content)).active
        header = [x.value for x in ws[1]]
        self.assertEqual(header[:3], ["STT", "Mã tài khoản (UID)", "Mã lịch sử"])
        self.assertEqual([ws.cell(r, 3).value for r in (2, 3)], ["H1", "H2"])  # vào làm mới nhất trước
        self.assertTrue(CompanyFile.objects.filter(company=c, category="exports").exists())
        # staff: không quản lý nhà máy nào → chỉ lịch sử mình tuyển
        res = client_for(staff, c).post("/api/exports/employment/", {**body, "mode": "basic"}, format="json")
        self.assertEqual(res["X-Export-Row-Count"], "1")
        res = client_for(admin, c).post("/api/exports/employment/", {**body, "status": "left"}, format="json")
        self.assertEqual(res.status_code, 404)
        self.assertEqual(client_for(admin, c).post("/api/exports/employment/", {}, format="json").status_code, 400)


class AvatarTests(TmpMediaMixin, TestCase):
    """AJ-105: ảnh đại diện qua /api/me/avatar/, không gán được file bất kỳ qua PATCH /api/me/."""

    def test_avatar(self):
        c = Company.objects.create(code="av", name="AV")
        other = Company.objects.create(code="ot", name="OT")
        foreign = CompanyFile.objects.create(company=other, file="x.png", original_name="x.png")
        u = User.objects.create_user("w", "x", company=c, role="worker")
        api = client_for(u, c)
        api.patch("/api/me/", {"profile": {"avatar": foreign.pk, "hometown": "HN"}}, format="json")
        u.profile.refresh_from_db()
        self.assertEqual((u.profile.avatar_id, u.profile.hometown), (None, "HN"))
        self.assertEqual(api.post("/api/me/avatar/", {"file": SimpleUploadedFile("a.html", b"<x>")},
                                  format="multipart").status_code, 400)
        self.assertEqual(api.post("/api/me/avatar/", {"file": SimpleUploadedFile("a.png", b"png1", "image/png")},
                                  format="multipart").status_code, 400)  # không phải ảnh thật
        png1 = image_bytes("PNG")
        res = api.post("/api/me/avatar/", {"file": SimpleUploadedFile("a.png", png1, "image/png")}, format="multipart")
        self.assertEqual(res.status_code, 200, res.data)
        first = res.data["profile"]["avatar"]
        self.assertEqual(b"".join(api.get("/api/me/avatar/").streaming_content), png1)  # ảnh nhỏ giữ nguyên
        res = api.post("/api/me/avatar/", {"file": SimpleUploadedFile("b.jpg", image_bytes(size=(1500, 900)),
                                                                      "image/jpeg")}, format="multipart")
        from PIL import Image

        new = CompanyFile.objects.get(pk=res.data["profile"]["avatar"])
        with Image.open(new.file.path) as im:
            self.assertEqual(im.size, (512, 307))  # ảnh đại diện thu về 512 px
        self.assertFalse(CompanyFile.objects.filter(pk=first).exists())  # ảnh cũ đã xoá
        self.assertEqual(api.delete("/api/me/avatar/").status_code, 204)
        self.assertEqual(api.get("/api/me/avatar/").status_code, 404)
        self.assertEqual(CompanyFile.objects.filter(company=c).count(), 0)


class ThrottleTests(TestCase):
    """Chống spam: giới hạn request / thao tác ghi theo tài khoản, trả 429 tiếng Việt."""

    def setUp(self):
        from django.core.cache import cache

        cache.clear()

    def test_write_and_user_throttle(self):
        from unittest import mock

        from apps.core.throttles import UserThrottle, WriteThrottle

        c = Company.objects.create(code="thr", name="Thr")
        admin = client_for(User.objects.create_user("ad", "x", company=c, role="admin"), c)
        with mock.patch.object(WriteThrottle, "THROTTLE_RATES", {"write": "2/min"}):
            codes = [admin.post("/api/factories/", {"name": f"F{i}"}, format="json").status_code for i in range(3)]
            self.assertEqual(codes, [201, 201, 429])
            self.assertEqual(admin.get("/api/factories/").status_code, 200)  # đọc không bị giới hạn ghi
            res = admin.post("/api/factories/", {"name": "F9"}, format="json")
            self.assertIn("thao tác quá nhanh", res.data["detail"])
        with mock.patch.object(UserThrottle, "THROTTLE_RATES", {"user": "3/min"}):
            codes = [admin.get("/api/factories/").status_code for _ in range(5)]
            self.assertEqual(codes[-1], 429)


class UploadLimitTests(TmpMediaMixin, TestCase):
    """Giới hạn dung lượng / đuôi file, nén + thu nhỏ ảnh, bỏ metadata (apps/core/uploads.py)."""

    def setUp(self):
        self.c = Company.objects.create(code="up", name="UP")
        self.api = client_for(User.objects.create_user("ad", "x", company=self.c, role="admin"), self.c)

    def post(self, name, data, ctype):
        return self.api.post("/api/files/", {"file": SimpleUploadedFile(name, data, ctype)}, format="multipart")

    def test_image_resized_and_compressed(self):
        import io

        from PIL import Image

        buf = io.BytesIO()
        exif = Image.Exif()
        exif[0x010F] = "MayChup"  # Make
        Image.new("RGB", (4000, 3000), (10, 120, 200)).save(buf, "PNG", exif=exif)
        res = self.post("big.png", buf.getvalue(), "image/png")
        self.assertEqual(res.status_code, 201, res.data)
        f = CompanyFile.objects.get(pk=res.data["id"])
        self.assertEqual((f.content_type, f.original_name), ("image/jpeg", "big.jpg"))
        self.assertLess(f.size, len(buf.getvalue()))
        with Image.open(f.file.path) as im:
            self.assertEqual((im.size, im.format, len(im.getexif())), ((2048, 1536), "JPEG", 0))

    def test_transparent_png_stays_png(self):
        import io

        from PIL import Image

        buf = io.BytesIO()
        Image.new("RGBA", (3000, 1000), (0, 0, 0, 0)).save(buf, "PNG")
        f = CompanyFile.objects.get(pk=self.post("logo.png", buf.getvalue(), "image/png").data["id"])
        with Image.open(f.file.path) as im:
            self.assertEqual((im.size, im.format), ((2048, 683), "PNG"))

    def test_limits(self):
        self.assertEqual(self.post("a.svg", b"<svg/>", "image/svg+xml").status_code, 400)
        self.assertEqual(self.post("run.exe", b"MZ", "application/octet-stream").status_code, 400)
        with override_settings(MAX_UPLOAD_MB=1):
            res = self.post("big.pdf", b"0" * (1024 * 1024 + 1), "application/pdf")
            self.assertEqual(res.status_code, 400)
            self.assertIn("1 MB", str(res.data))
        with override_settings(IMAGE_MAX_PIXELS=1000):
            res = self.post("wide.jpg", image_bytes(size=(100, 100)), "image/jpeg")
            self.assertEqual(res.status_code, 400)
            self.assertIn("megapixel", str(res.data))
        # file đuôi ảnh nhưng không đọc được: tài liệu thường vẫn lưu nguyên (ảnh CCCD / đại diện thì báo lỗi)
        self.assertEqual(self.post("scan.png", b"not-an-image", "image/png").status_code, 201)


class CompanyPlanTests(TestCase):
    """Tab Gói dịch vụ trong Cài đặt công ty: gói, hạn dùng, mức dùng (có ghi đè riêng), các gói đang bán."""

    def test_plan_info(self):
        from apps.companies.models import Plan

        basic = Plan.objects.create(code="b", name="Cơ bản", max_workers=100, max_factories=5, max_storage_mb=10,
                                    price_per_month=990000, features=["Chấm công"])
        Plan.objects.create(code="p", name="Pro", order=1)
        Plan.objects.create(code="old", name="Cũ", is_active=False)
        c = Company.objects.create(code="pl", name="PL", plan=basic, max_factories_override=8,
                                   plan_expires_at=date.today() + timedelta(days=10))
        Factory.objects.create(company=c, name="F1")
        Worker.objects.create(company=c, full_name="A")
        admin = User.objects.create_user("ad", "x", company=c, role="admin")
        res = client_for(admin, c).get("/api/settings/plan/")
        self.assertEqual(res.status_code, 200, res.data)
        self.assertEqual((res.data["plan"]["name"], res.data["days_left"], res.data["plan_expired"]), ("Cơ bản", 10, False))
        usage = {u["key"]: (u["used"], u["limit"]) for u in res.data["usage"]}
        self.assertEqual(usage["workers"], (1, 100))
        self.assertEqual(usage["factories"], (1, 8))  # ghi đè của công ty thắng gói
        self.assertEqual(usage["storage"][1], 10 * 1024 * 1024)
        self.assertEqual([p["name"] for p in res.data["plans"]], ["Cơ bản", "Pro"])  # gói ngừng bán bị ẩn
        staff = User.objects.create_user("st", "x", company=c, role="staff")
        self.assertEqual(client_for(staff, c).get("/api/settings/plan/").status_code, 403)
