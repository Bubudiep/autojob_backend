import time
from urllib.parse import parse_qs

from channels.db import database_sync_to_async
from channels.generic.websocket import AsyncJsonWebsocketConsumer
from django.utils import timezone

from apps.companies.tenancy import resolve_company_role

from .auth import SUBPROTOCOL, load_access
from .utils import company_group

REVALIDATE_SECONDS = 60  # kiểm tra lại token / tài khoản / vai trò / app đang bật tối đa mỗi 60 giây


@database_sync_to_async
def _resolve(user, key: str, access):
    """(company_id, code, role, app đang bật) hoặc None nếu user không còn quyền vào công ty."""
    from apps.modules.services import company_app_rows

    company, role = resolve_company_role(user, key, access)
    if company is None:
        return None
    apps = {r["app"].key for r in company_app_rows(company) if r["enabled"]}
    return company.id, company.code, role, apps


class CompanyConsumer(AsyncJsonWebsocketConsumer):
    """ws/realtime/?company_key=<api_key> + subprotocol ["autojob.v1", "bearer.<token>"].

    Chỉ nhận sự kiện của đúng 1 công ty; mỗi sự kiện còn được lọc theo vai trò, chủ bản ghi và app đang bật
    (xem `audience` trong apps/realtime/utils.notify_company). Client không gửi được gì ngoài ping.
    """

    async def connect(self):
        user = self.scope.get("user")
        access = self.scope.get("access_token")
        key = (parse_qs(self.scope.get("query_string", b"").decode()).get("company_key") or [""])[0]
        if access is None or not user or not user.is_authenticated or not key:
            await self.close(code=4401)
            return
        resolved = await _resolve(user, key, access)
        if resolved is None:
            await self.close(code=4403)
            return
        company_id, code, self.role, self.apps = resolved
        self.user_id, self.company_key, self.access_id = user.pk, key, access.pk
        self.expires = access.expires
        self.checked_at = time.monotonic()
        self.group = company_group(company_id)
        await self.channel_layer.group_add(self.group, self.channel_name)
        await self.accept(subprotocol=SUBPROTOCOL)
        await self.send_json({"event": "connected", "data": {"company": code, "role": self.role}})

    async def disconnect(self, close_code):
        if hasattr(self, "group"):
            await self.channel_layer.group_discard(self.group, self.channel_name)

    async def _still_allowed(self) -> bool:
        """Token hết hạn / bị thu hồi, tài khoản bị khoá, rời công ty, công ty bị tắt → đóng socket."""
        if timezone.now() >= self.expires:
            return False
        if time.monotonic() - self.checked_at < REVALIDATE_SECONDS:
            return True
        access = await load_access(pk=self.access_id)
        if access is None:
            return False
        resolved = await _resolve(access.user, self.company_key, access)
        if resolved is None:
            return False
        _, _, self.role, self.apps = resolved
        self.expires = access.expires
        self.checked_at = time.monotonic()
        return True

    async def receive_json(self, content, **kwargs):
        if content.get("type") != "ping":
            return
        if not await self._still_allowed():
            await self.close(code=4401)
            return
        await self.send_json({"event": "pong", "data": {}})

    def _can_receive(self, audience: dict) -> bool:
        apps = audience.get("apps")
        if apps and not (self.apps & set(apps)):
            return False
        roles = audience.get("roles")
        if roles is None or self.role in roles:
            return True
        owner = audience.get("owner")
        return owner is not None and owner == self.user_id

    async def company_event(self, message):
        if not await self._still_allowed():
            await self.close(code=4401)
            return
        if not self._can_receive(message.get("audience") or {"roles": ["owner", "admin"]}):
            return
        await self.send_json({"event": message["event"], "data": message["data"]})
