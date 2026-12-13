"""API vận hành cho app quản trị nền tảng: /api/console/ops/...

Chỉ superuser nền tảng (token app admin) và chỉ khi máy chủ bật OPS_ENABLED. Mọi thao tác thay đổi
(dịch vụ, cập nhật code) đều ghi vào OpsAction.
"""

from pathlib import Path

from django.conf import settings
from django.utils import timezone
from rest_framework import serializers
from rest_framework.exceptions import NotFound, PermissionDenied, ValidationError
from rest_framework.permissions import BasePermission
from rest_framework.response import Response
from rest_framework.views import APIView

from apps.console.permissions import IsPlatformAdmin

from . import services
from .models import OpsAction


class IsOpsAdmin(BasePermission):
    message = "Chỉ superuser nền tảng dùng được mục Hệ thống (và máy chủ phải bật OPS_ENABLED)."

    def has_permission(self, request, view):
        return bool(settings.OPS_ENABLED and request.user.is_superuser)


PERMS = [IsPlatformAdmin, IsOpsAdmin]


def client_ip(request):
    # X-Forwarded-For do người gửi tự đặt được → không tin. Trên server, uvicorn --proxy-headers lấy IP
    # nginx nối vào cuối X-Forwarded-For (từ CF-Connecting-IP) nên REMOTE_ADDR đã là IP thật.
    return request.META.get("REMOTE_ADDR") or None


class OpsActionSerializer(serializers.ModelSerializer):
    actor_name = serializers.SerializerMethodField()

    class Meta:
        model = OpsAction
        fields = ("id", "kind", "target", "action", "status", "actor", "actor_name", "ip", "detail", "exit_code",
                  "started_at", "finished_at")

    def get_actor_name(self, obj):
        return (obj.actor.full_name or obj.actor.username) if obj.actor else ""


class StatusView(APIView):
    permission_classes = PERMS

    def get(self, request):
        return Response({
            "host": services.host_info(),
            "checks": services.checks(),
            "services": services.services(),
            "terminal_enabled": settings.OPS_TERMINAL_ENABLED,
        })


class ServiceActionView(APIView):
    permission_classes = PERMS

    def post(self, request, name, action):
        if name not in (*settings.OPS_SERVICES, *settings.OPS_CONTAINERS):
            raise NotFound("Không có dịch vụ này trong danh sách quản lý (OPS_SERVICES / OPS_CONTAINERS).")
        if name in settings.OPS_SERVICES and not services.allowed_action(name, action):
            raise PermissionDenied("Không cho phép thao tác này với dịch vụ này.")
        if name in settings.OPS_CONTAINERS and action not in ("restart", "start", "stop"):
            raise PermissionDenied("Không cho phép thao tác này với container.")
        record = OpsAction.objects.create(kind=OpsAction.Kind.SERVICE, target=name, action=action, actor=request.user,
                                          ip=client_ip(request))
        code, text = services.control_service(name, action)
        record.exit_code, record.detail, record.finished_at = code, text[:4000], timezone.now()
        record.status = OpsAction.Status.SUCCESS if code == 0 else OpsAction.Status.FAILED
        record.save()
        return Response({"ok": code == 0, "output": text, "action": OpsActionSerializer(record).data},
                        status=200 if code == 0 else 502)


def _repos() -> dict[str, Path]:
    return {name: Path(path) for name, path in settings.OPS_REPOS.items()}


class ReposView(APIView):
    permission_classes = PERMS

    def get(self, request):
        fetch = request.query_params.get("fetch") in ("1", "true")
        for running in OpsAction.objects.filter(kind=OpsAction.Kind.DEPLOY, status=OpsAction.Status.RUNNING):
            services.sync_job(running)
        return Response([services.repo_info(name, path, fetch) for name, path in _repos().items()])


class DeployView(APIView):
    permission_classes = PERMS

    def post(self, request, name):
        path = _repos().get(name)
        if path is None:
            raise NotFound("Không có repo này trong OPS_REPOS.")
        if not (path / ".git").exists():
            raise ValidationError({"detail": f"{path} không phải thư mục git."})
        for running in OpsAction.objects.filter(kind=OpsAction.Kind.DEPLOY, target=name,
                                                status=OpsAction.Status.RUNNING):
            if services.sync_job(running).status == OpsAction.Status.RUNNING:
                raise ValidationError({"detail": f"Đang có lượt cập nhật {name} chạy (#{running.pk})."})
        record = OpsAction.objects.create(kind=OpsAction.Kind.DEPLOY, target=name, action="deploy",
                                          actor=request.user, ip=client_ip(request))
        try:
            services.start_deploy(record, path)
        except Exception as exc:  # noqa: BLE001 — báo lại cho người bấm
            record.status, record.detail, record.finished_at = OpsAction.Status.FAILED, str(exc), timezone.now()
            record.save()
            raise ValidationError({"detail": f"Không chạy được job: {exc}"}) from exc
        return Response(OpsActionSerializer(record).data, status=201)


class ActionListView(APIView):
    permission_classes = PERMS

    def get(self, request):
        qs = OpsAction.objects.select_related("actor")
        if request.query_params.get("kind"):
            qs = qs.filter(kind=request.query_params["kind"])
        rows = list(qs[:100])
        for row in rows:
            services.sync_job(row)
        return Response(OpsActionSerializer(rows, many=True).data)


class ActionDetailView(APIView):
    permission_classes = PERMS

    def get(self, request, pk):
        action = OpsAction.objects.select_related("actor").filter(pk=pk).first()
        if action is None:
            raise NotFound()
        services.sync_job(action)
        offset = int(request.query_params.get("offset") or 0)
        text, next_offset = services.job_log(action, offset) if action.kind == OpsAction.Kind.DEPLOY else ("", 0)
        return Response({**OpsActionSerializer(action).data, "log": text, "offset": next_offset})


class LogView(APIView):
    permission_classes = PERMS

    def get(self, request):
        source = request.query_params.get("source")
        if not source:
            return Response({"sources": services.log_sources()})
        code, text = services.read_log(source, request.query_params.get("lines") or 200,
                                       request.query_params.get("since") or "")
        if code == 400:
            raise ValidationError({"source": text})
        query = (request.query_params.get("q") or "").strip().lower()
        if query:
            text = "\n".join(line for line in text.splitlines() if query in line.lower())
        return Response({"source": source, "ok": code == 0, "text": text})
