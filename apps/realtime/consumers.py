from urllib.parse import parse_qs

from channels.db import database_sync_to_async
from channels.generic.websocket import AsyncJsonWebsocketConsumer

from apps.companies.tenancy import resolve_company_role

from .utils import company_group


@database_sync_to_async
def _resolve(user, key: str, token=None):
    company, role = resolve_company_role(user, key, token)
    return (company.id, company.code, role) if company else (None, None, None)


class CompanyConsumer(AsyncJsonWebsocketConsumer):
    """ws/realtime/?token=<access_token>&company_key=<api_key> — nhận sự kiện realtime của 1 công ty."""

    async def connect(self):
        user = self.scope.get("user")
        query = parse_qs(self.scope.get("query_string", b"").decode())
        key = (query.get("company_key") or [""])[0]
        if not user or not user.is_authenticated or not key:
            await self.close(code=4401)
            return
        company_id, code, role = await _resolve(user, key, self.scope.get("access_token"))
        if company_id is None:
            await self.close(code=4403)
            return
        self.group = company_group(company_id)
        await self.channel_layer.group_add(self.group, self.channel_name)
        await self.accept()
        await self.send_json({"event": "connected", "data": {"company": code, "role": role}})

    async def disconnect(self, close_code):
        if hasattr(self, "group"):
            await self.channel_layer.group_discard(self.group, self.channel_name)

    async def receive_json(self, content, **kwargs):
        if content.get("type") == "ping":
            await self.send_json({"event": "pong", "data": {}})

    async def company_event(self, message):
        await self.send_json({"event": message["event"], "data": message["data"]})
