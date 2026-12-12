"""Terminal trên web cho superuser nền tảng: ws/ops/terminal/ (chỉ Linux, chỉ khi OPS_TERMINAL_ENABLED).

Mở bằng subprotocol ["autojob.v1", "bearer.<token app admin>"]. Shell chạy dưới user của backend (cùng quyền sudo
của user đó) — tương đương SSH vào máy chủ, nên mặc định tắt. Mỗi phiên ghi vào OpsAction (ai, IP, bao lâu).
Client gửi JSON: {"type": "input", "data": "..."} | {"type": "resize", "cols": n, "rows": n}; server gửi text thô.
"""

import asyncio
import json
import os
import signal
import struct

from channels.db import database_sync_to_async
from channels.generic.websocket import AsyncWebsocketConsumer
from django.conf import settings
from django.utils import timezone
from oauth2_provider.models import AccessToken

from apps.accounts.clients import PLATFORM, client_kind
from apps.realtime.auth import SUBPROTOCOL, token_from_scope

from .models import OpsAction


@database_sync_to_async
def _load_superuser(token: str):
    access = AccessToken.objects.select_related("user", "application").filter(token=token).first()
    if access is None or not access.is_valid() or not access.user.is_active:
        return None
    if client_kind(access.application.client_id if access.application_id else None) != PLATFORM:
        return None
    if not (access.user.is_superuser and access.user.is_platform_admin):
        return None
    return access


@database_sync_to_async
def _log_start(user, ip):
    return OpsAction.objects.create(kind=OpsAction.Kind.TERMINAL, target="bash", action="open", actor=user, ip=ip)


@database_sync_to_async
def _log_end(action_id, detail):
    OpsAction.objects.filter(pk=action_id).update(status=OpsAction.Status.SUCCESS, finished_at=timezone.now(),
                                                   detail=detail)


class TerminalConsumer(AsyncWebsocketConsumer):
    pid = None
    fd = None
    record_id = None

    async def connect(self):
        if not (settings.OPS_ENABLED and settings.OPS_TERMINAL_ENABLED) or os.name != "posix":
            await self.close(code=4404)
            return
        access = await _load_superuser(token_from_scope(self.scope))
        if access is None:
            await self.close(code=4403)
            return
        self.expires = access.expires
        await self.accept(subprotocol=SUBPROTOCOL)
        headers = dict(self.scope.get("headers") or [])
        ip = (headers.get(b"x-real-ip") or b"").decode() or (self.scope.get("client") or [None])[0]
        self.record_id = (await _log_start(access.user, ip or None)).pk
        self.started = timezone.now()
        self._spawn()

    def _spawn(self):
        import pty

        pid, fd = pty.fork()
        if pid == 0:  # tiến trình con
            os.chdir(settings.OPS_TERMINAL_CWD)
            env = {**os.environ, "TERM": "xterm-256color", "AUTOJOB_WEB_TERMINAL": "1"}
            os.execvpe("bash", ["bash", "-l"], env)
        self.pid, self.fd = pid, fd
        loop = asyncio.get_running_loop()
        loop.add_reader(fd, self._on_output)
        self.watchdog = loop.create_task(self._expire())

    def _on_output(self):
        try:
            data = os.read(self.fd, 65536)
        except OSError:
            data = b""
        if not data:
            asyncio.get_running_loop().remove_reader(self.fd)
            asyncio.ensure_future(self.close(code=4000))
            return
        asyncio.ensure_future(self.send(text_data=data.decode("utf-8", errors="replace")))

    async def _expire(self):
        # token hết hạn → đóng phiên (đăng nhập lại mới mở tiếp được)
        delay = max(5, (self.expires - timezone.now()).total_seconds())
        await asyncio.sleep(delay)
        await self.send(text_data="\r\n[Phiên đăng nhập hết hạn — đóng terminal]\r\n")
        await self.close(code=4401)

    async def receive(self, text_data=None, bytes_data=None):
        if self.fd is None or not text_data:
            return
        try:
            msg = json.loads(text_data)
        except ValueError:
            return
        if msg.get("type") == "input" and isinstance(msg.get("data"), str):
            os.write(self.fd, msg["data"].encode())
        elif msg.get("type") == "resize":
            import fcntl
            import termios

            cols, rows = int(msg.get("cols") or 80), int(msg.get("rows") or 24)
            fcntl.ioctl(self.fd, termios.TIOCSWINSZ, struct.pack("HHHH", max(rows, 2), max(cols, 10), 0, 0))

    async def disconnect(self, code):
        if getattr(self, "watchdog", None):
            self.watchdog.cancel()
        if self.fd is not None:
            try:
                asyncio.get_running_loop().remove_reader(self.fd)
            except (ValueError, OSError):
                pass
            try:
                os.close(self.fd)
            except OSError:
                pass
        if self.pid:
            try:
                os.kill(self.pid, signal.SIGHUP)
                await asyncio.sleep(0.2)
                os.kill(self.pid, signal.SIGKILL)
            except ProcessLookupError:
                pass
            try:
                os.waitpid(self.pid, os.WNOHANG)
            except ChildProcessError:
                pass
        if self.record_id:
            minutes = (timezone.now() - self.started).total_seconds() / 60
            await _log_end(self.record_id, f"Phiên {minutes:.1f} phút")
