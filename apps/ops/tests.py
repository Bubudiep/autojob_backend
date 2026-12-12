import json
import sys
import tempfile
from pathlib import Path
from unittest import mock

from django.test import TestCase, override_settings
from rest_framework.test import APIClient

from apps.accounts.models import User
from apps.companies.models import Company

from . import runner, services
from .models import OpsAction


def client_for(user):
    c = APIClient()
    c.force_authenticate(user)
    return c


class OpsTests(TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = User.objects.create_superuser("root", "root-pass-123")
        self.staff = User.objects.create_user("ops", "x-pass-123", is_staff=True)
        company = Company.objects.create(code="hl", name="HL")
        self.company_admin = User.objects.create_user("ad", "x", company=company, role="admin")

    def settings_ok(self, **extra):
        return override_settings(OPS_ENABLED=True, OPS_SUDO=False, OPS_SERVICES=["autojob-backend", "nginx"],
                                 OPS_CONTAINERS=["redis"], OPS_BACKEND_SERVICE="autojob-backend",
                                 OPS_JOBS_DIR=self.tmp.name, **extra)

    def test_permissions(self):
        with self.settings_ok():
            self.assertEqual(client_for(self.company_admin).get("/api/console/ops/status/").status_code, 403)
            self.assertEqual(client_for(self.staff).get("/api/console/ops/status/").status_code, 403)  # không phải superuser
        with override_settings(OPS_ENABLED=False):
            self.assertEqual(client_for(self.root).get("/api/console/ops/status/").status_code, 403)

    def test_status_and_service_whitelist(self):
        def fake_run(cmd, timeout=15, sudo=False):
            if cmd[:2] == ["systemctl", "show"]:
                return 0, "ActiveState=active\nSubState=running\nMainPID=42\nMemoryCurrent=1024\nDescription=X"
            if cmd[0] == "podman":
                return 0, json.dumps([{"Names": ["redis"], "State": "running", "Status": "Up 2h", "Image": "redis"}])
            return 0, "ok"

        api = client_for(self.root)
        with self.settings_ok(), mock.patch.object(services, "run", side_effect=fake_run) as run:
            res = api.get("/api/console/ops/status/")
            self.assertEqual(res.status_code, 200, res.data)
            backend = next(s for s in res.data["services"] if s["name"] == "autojob-backend")
            self.assertEqual((backend["state"], backend["pid"], backend["actions"]), ("active", 42, ["restart"]))
            self.assertEqual(next(s for s in res.data["services"] if s["name"] == "redis")["state"], "active")
            self.assertEqual(res.data["checks"][0]["name"], "PostgreSQL")

            self.assertEqual(api.post("/api/console/ops/services/autojob-backend/stop/").status_code, 403)
            self.assertEqual(api.post("/api/console/ops/services/sshd/restart/").status_code, 404)
            res = api.post("/api/console/ops/services/nginx/reload/")
            self.assertEqual(res.status_code, 200, res.data)
            self.assertIn(["nginx", "-t"], [c.args[0] for c in run.call_args_list])  # kiểm tra cấu hình trước
            self.assertTrue(OpsAction.objects.filter(kind="service", target="nginx", action="reload",
                                                     status="success", actor=self.root).exists())

    def test_logs_whitelist(self):
        api = client_for(self.root)
        with self.settings_ok(), mock.patch.object(services, "run", return_value=(0, "a ERROR x\nb ok")) as run:
            self.assertEqual(len(api.get("/api/console/ops/logs/").data["sources"]), 5)
            res = api.get("/api/console/ops/logs/", {"source": "unit:nginx", "lines": 99999, "q": "error"})
            self.assertEqual(res.data["text"], "a ERROR x")
            self.assertEqual(run.call_args.args[0][:5], ["journalctl", "-u", "nginx", "-n", "2000"])
            self.assertEqual(api.get("/api/console/ops/logs/", {"source": "unit:sshd"}).status_code, 400)
            self.assertEqual(api.get("/api/console/ops/logs/", {"source": "file:/etc/shadow"}).status_code, 400)

    def test_runner_and_deploy_job(self):
        base = Path(self.tmp.name)
        (base / "7.json").write_text(json.dumps({"steps": [
            {"title": "một", "cmd": [sys.executable, "-c", "print('xin chao')"]},
            {"title": "hai", "cmd": [sys.executable, "-c", "import sys; sys.exit(3)"]},
            {"title": "ba", "cmd": [sys.executable, "-c", "print('khong chay')"]},
        ]}), encoding="utf-8")
        self.assertEqual(runner.main(str(base), "7"), 3)
        log = (base / "7.log").read_text(encoding="utf-8")
        self.assertIn("xin chao", log)
        self.assertNotIn("khong chay", log)
        self.assertEqual(json.loads((base / "7.result.json").read_text())["failed_step"], "hai")

        repo = base / "repo"
        (repo / ".git").mkdir(parents=True)
        (repo / "package.json").write_text("{}")
        api = client_for(self.root)
        with self.settings_ok(OPS_REPOS={"admin": str(repo)}), mock.patch.object(services, "start_deploy") as start:
            res = api.post("/api/console/ops/repos/admin/deploy/")
            self.assertEqual(res.status_code, 201, res.data)
            self.assertEqual([s["title"] for s in services.deploy_steps("admin", repo)][-1], "Build (npm run build)")
            again = api.post("/api/console/ops/repos/admin/deploy/")
            self.assertEqual(again.status_code, 400)  # đang có lượt chạy
            job = OpsAction.objects.get(pk=res.data["id"])
            (base / f"{job.pk}.result.json").write_text(json.dumps({"exit_code": 0}))
            (base / f"{job.pk}.log").write_text("xong")
            detail = api.get(f"/api/console/ops/actions/{job.pk}/").data
            self.assertEqual((detail["status"], detail["log"]), ("success", "xong"))
            self.assertEqual(start.call_count, 1)
            self.assertEqual(api.post("/api/console/ops/repos/khac/deploy/").status_code, 404)
