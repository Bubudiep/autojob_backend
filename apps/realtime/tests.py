"""Realtime không được lộ thông tin: tách biệt công ty, lọc theo vai trò / chủ bản ghi / app đang bật,
token không nằm trên URL, socket đóng khi token hết hạn."""

from datetime import timedelta

from asgiref.sync import sync_to_async
from channels.testing import WebsocketCommunicator
from django.test import TransactionTestCase, override_settings
from django.utils import timezone
from oauth2_provider.models import AccessToken, Application

from apps.accounts.models import User
from apps.companies.models import Company
from apps.modules.models import AppModule, CompanyApp
from apps.office.models import NotebookCategory
from apps.payroll.models import Advance
from apps.workforce.models import Factory, Worker
from config.asgi import application

LAYERS = {"default": {"BACKEND": "channels.layers.InMemoryChannelLayer"}}
ORIGIN = [(b"origin", b"http://localhost:4023")]  # nằm trong CORS_ALLOWED_ORIGINS


@override_settings(
    CHANNEL_LAYERS=LAYERS,
    FRONTEND_OAUTH_CLIENT_ID="t-front",
    ADMIN_OAUTH_CLIENT_ID="t-admin",
    CORS_ALLOWED_ORIGINS=["http://localhost:4023"],
)
class RealtimeIsolationTests(TransactionTestCase):
    serialized_rollback = True  # giữ dữ liệu seed (danh mục app) cho các test khác

    def setUp(self):
        self.a = Company.objects.create(code="rta", name="A")
        self.b = Company.objects.create(code="rtb", name="B")
        self.admin_a = User.objects.create_user("ua", "x-pass-123", company=self.a, role="admin")
        self.worker_a = User.objects.create_user("wa", "x-pass-123", company=self.a, role="worker")
        self.worker_a2 = User.objects.create_user("wa2", "x-pass-123", company=self.a, role="worker")
        self.admin_b = User.objects.create_user("ub", "x-pass-123", company=self.b, role="admin")
        self.front = Application.objects.create(
            client_id="t-front", name="F", client_type=Application.CLIENT_PUBLIC,
            authorization_grant_type=Application.GRANT_AUTHORIZATION_CODE, redirect_uris="http://localhost/cb",
        )
        self.admin_app = Application.objects.create(
            client_id="t-admin", name="A", client_type=Application.CLIENT_PUBLIC,
            authorization_grant_type=Application.GRANT_AUTHORIZATION_CODE, redirect_uris="http://localhost/cb",
        )
        self.w1 = Worker.objects.create(company=self.a, user=self.worker_a, full_name="NLĐ 1")
        self.w2 = Worker.objects.create(company=self.a, user=self.worker_a2, full_name="NLĐ 2")

    def token(self, user, app=None, hours=1):
        return AccessToken.objects.create(
            user=user, application=app or self.front, token=f"rt-{user.pk}-{(app or self.front).pk}-{hours}",
            expires=timezone.now() + timedelta(hours=hours),
        ).token

    async def open(self, user, company, app=None, origin=ORIGIN, hours=1):
        tok = await sync_to_async(self.token)(user, app, hours)
        ws = WebsocketCommunicator(
            application, f"/ws/realtime/?company_key={company.api_key}",
            headers=origin, subprotocols=["autojob.v1", f"bearer.{tok}"],
        )
        connected, code = await ws.connect()
        if connected:
            self.assertEqual((await ws.receive_json_from())["event"], "connected")
        return ws, connected, code

    async def test_events_stay_inside_company(self):
        ws_a, ok_a, _ = await self.open(self.admin_a, self.a)
        ws_b, ok_b, _ = await self.open(self.admin_b, self.b)
        self.assertTrue(ok_a and ok_b)
        await sync_to_async(Factory.objects.create)(company=self.a, name="Nhà máy A")
        msg = await ws_a.receive_json_from(timeout=2)
        self.assertEqual(msg["event"], "factories.created")
        self.assertEqual(set(msg["data"]), {"resource", "action", "id"})  # chỉ ID, không có nội dung bản ghi
        self.assertTrue(await ws_b.receive_nothing(timeout=0.5))
        # client không tự bắn sự kiện được (chỉ có ping)
        await ws_a.send_json_to({"type": "company.event", "event": "factories.deleted", "data": {}})
        self.assertTrue(await ws_a.receive_nothing(timeout=0.3))
        self.assertTrue(await ws_b.receive_nothing(timeout=0.3))
        await ws_a.disconnect()
        await ws_b.disconnect()

    async def test_worker_only_gets_what_rest_allows(self):
        ws_admin, _, _ = await self.open(self.admin_a, self.a)
        ws_w1, _, _ = await self.open(self.worker_a, self.a)
        ws_w2, _, _ = await self.open(self.worker_a2, self.a)

        # tạm ứng của NLĐ 1 → admin + NLĐ 1 nhận, NLĐ 2 không
        await sync_to_async(Advance.objects.create)(company=self.a, worker=self.w1, amount=100_000)
        self.assertEqual((await ws_admin.receive_json_from(timeout=2))["event"], "advances.created")
        self.assertEqual((await ws_w1.receive_json_from(timeout=2))["event"], "advances.created")
        self.assertTrue(await ws_w2.receive_nothing(timeout=0.5))

        # resource admin_only (sổ tay) → NLĐ không nhận
        await sync_to_async(NotebookCategory.objects.create)(company=self.a, name="Riêng")
        self.assertEqual((await ws_admin.receive_json_from(timeout=2))["event"], "notebook-categories.created")
        self.assertTrue(await ws_w1.receive_nothing(timeout=0.3))
        self.assertTrue(await ws_w2.receive_nothing(timeout=0.3))

        # resource public (nhà máy) → mọi người trong công ty nhận
        await sync_to_async(Factory.objects.create)(company=self.a, name="NM")
        for ws in (ws_admin, ws_w1, ws_w2):
            self.assertEqual((await ws.receive_json_from(timeout=2))["event"], "factories.created")
        for ws in (ws_admin, ws_w1, ws_w2):
            await ws.disconnect()

    async def test_disabled_app_events_are_not_sent(self):
        def disable_factories():
            for key in ("factories", "employment", "salary-holds"):
                CompanyApp.objects.create(company=self.a, app=AppModule.objects.get(key=key), is_enabled=False)

        await sync_to_async(disable_factories)()
        ws, _, _ = await self.open(self.admin_a, self.a)
        await sync_to_async(Factory.objects.create)(company=self.a, name="NM")
        self.assertTrue(await ws.receive_nothing(timeout=0.5))
        await ws.disconnect()

    async def test_cannot_join_other_company_or_without_token(self):
        ws, connected, code = await self.open(self.admin_b, self.a)  # token B + key A
        self.assertEqual((connected, code), (False, 4403))
        ws, connected, code = await self.open(self.admin_b, self.b, app=self.admin_app)  # token app quản trị
        self.assertEqual((connected, code), (False, 4401))
        # token đặt trên URL như cách cũ → không còn được chấp nhận
        tok = await sync_to_async(self.token)(self.admin_a, None, 2)
        ws = WebsocketCommunicator(application, f"/ws/realtime/?token={tok}&company_key={self.a.api_key}", headers=ORIGIN)
        connected, code = await ws.connect()
        self.assertEqual((connected, code), (False, 4401))

    async def test_revoked_token_closes_socket(self):
        from unittest import mock

        from apps.realtime import consumers

        ws, connected, _ = await self.open(self.admin_a, self.a)
        self.assertTrue(connected)
        # đăng xuất / thu hồi token (hoặc hết hạn) → lần kiểm tra lại kế tiếp đóng socket, không gửi thêm gì
        await sync_to_async(AccessToken.objects.filter(user=self.admin_a).delete)()
        with mock.patch.object(consumers, "REVALIDATE_SECONDS", 0):
            await sync_to_async(Factory.objects.create)(company=self.a, name="NM")
            out = await ws.receive_output(timeout=2)
        self.assertEqual((out["type"], out.get("code")), ("websocket.close", 4401))

    async def test_rejects_unknown_origin(self):
        ws, connected, _ = await self.open(self.admin_a, self.a, origin=[(b"origin", b"https://evil.example")])
        self.assertFalse(connected)
