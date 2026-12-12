"""Đọc tình trạng máy chủ, log, điều khiển dịch vụ và chạy job cập nhật code.

Mọi lệnh hệ thống đi qua `run()` với danh sách tham số cố định (không qua shell), tên dịch vụ / repo / nguồn log
chỉ lấy từ danh sách cấu hình (OPS_SERVICES, OPS_CONTAINERS, OPS_REPOS) — client không truyền lệnh tuỳ ý.
"""

import json
import os
import platform
import shutil
import socket
import subprocess
import sys
import time
import uuid
from pathlib import Path

import django
from django.conf import settings
from django.db import connection
from django.utils import timezone

from .models import OpsAction

SERVICE_PROPS = ("ActiveState", "SubState", "MainPID", "ActiveEnterTimestamp", "MemoryCurrent", "Description")
SERVICE_ACTIONS = ("restart", "reload", "start", "stop")
MAX_LOG_LINES = 2000


def run(cmd: list[str], timeout: int = 15, sudo: bool = False) -> tuple[int, str]:
    if sudo and settings.OPS_SUDO:
        cmd = ["sudo", "-n", *cmd]
    try:
        proc = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout, encoding="utf-8",
                              errors="replace", stdin=subprocess.DEVNULL)
    except FileNotFoundError:
        return 127, f"Không có lệnh {cmd[0]} trên máy chủ."
    except subprocess.TimeoutExpired:
        return 124, "Quá thời gian chờ."
    return proc.returncode, (proc.stdout + proc.stderr).strip()


# --- Tình trạng ---------------------------------------------------------------
def _meminfo() -> dict:
    try:
        rows = dict(line.split(":", 1) for line in Path("/proc/meminfo").read_text().splitlines() if ":" in line)
        kb = {k: int(v.strip().split()[0]) * 1024 for k, v in rows.items() if k in ("MemTotal", "MemAvailable",
                                                                               "SwapTotal", "SwapFree")}
        return {"total": kb["MemTotal"], "available": kb["MemAvailable"],
                "swap_total": kb.get("SwapTotal", 0), "swap_free": kb.get("SwapFree", 0)}
    except (OSError, KeyError, ValueError):
        return {}


def _uptime() -> int | None:
    try:
        return int(float(Path("/proc/uptime").read_text().split()[0]))
    except (OSError, ValueError, IndexError):
        return None


def host_info() -> dict:
    disk = shutil.disk_usage(settings.BASE_DIR)
    files = Path(settings.MEDIA_ROOT)
    return {
        "hostname": socket.gethostname(),
        "os": platform.platform(),
        "python": platform.python_version(),
        "django": django.get_version(),
        "cpu_count": os.cpu_count(),
        "load": list(os.getloadavg()) if hasattr(os, "getloadavg") else None,
        "uptime": _uptime(),
        "memory": _meminfo(),
        "disk": {"total": disk.total, "used": disk.used, "free": disk.free, "path": str(settings.BASE_DIR)},
        "files_disk": _disk(files) if files.exists() else None,
        "server_time": timezone.now().isoformat(),
    }


def _disk(path: Path) -> dict:
    d = shutil.disk_usage(path)
    return {"total": d.total, "used": d.used, "free": d.free, "path": str(path)}


def checks() -> list[dict]:
    out = []
    t = time.monotonic()
    try:
        with connection.cursor() as cur:
            cur.execute("SELECT version()")
            version = cur.fetchone()[0].split(",")[0]
        out.append({"name": "PostgreSQL", "ok": True, "detail": version, "ms": round((time.monotonic() - t) * 1000)})
    except Exception as exc:  # noqa: BLE001 — chỉ báo trạng thái
        out.append({"name": "PostgreSQL", "ok": False, "detail": str(exc)})

    if settings.REDIS_URL:
        from django.core.cache import cache

        t = time.monotonic()
        try:
            key = f"ops-probe-{uuid.uuid4().hex}"
            cache.set(key, 1, 10)
            ok = cache.get(key) == 1
            cache.delete(key)
            out.append({"name": "Redis", "ok": ok, "detail": settings.CACHES["default"]["BACKEND"].rsplit(".", 1)[-1],
                        "ms": round((time.monotonic() - t) * 1000)})
        except Exception as exc:  # noqa: BLE001
            out.append({"name": "Redis", "ok": False, "detail": str(exc)})
    else:
        out.append({"name": "Redis", "ok": None, "detail": "Không dùng (REDIS_URL trống) — realtime chạy trong bộ nhớ"})
    out.append({"name": "Realtime", "ok": True,
                "detail": settings.CHANNEL_LAYERS["default"]["BACKEND"].rsplit(".", 1)[-1]})
    return out


def services() -> list[dict]:
    rows = []
    for name in settings.OPS_SERVICES:
        code, text = run(["systemctl", "show", name, "--no-pager", *[f"--property={p}" for p in SERVICE_PROPS]])
        props = dict(line.split("=", 1) for line in text.splitlines() if "=" in line) if code == 0 else {}
        mem = props.get("MemoryCurrent", "")
        rows.append({
            "name": name, "kind": "systemd",
            "description": props.get("Description", ""),
            "state": props.get("ActiveState") or ("unknown" if code else ""),
            "sub_state": props.get("SubState", ""),
            "pid": int(props["MainPID"]) if props.get("MainPID", "").isdigit() else None,
            "since": props.get("ActiveEnterTimestamp", ""),
            "memory": int(mem) if mem.isdigit() else None,
            "error": text if code else "",
            "actions": [a for a in SERVICE_ACTIONS if allowed_action(name, a)],
        })
    if settings.OPS_CONTAINERS:
        code, text = run(["podman", "ps", "-a", "--format", "json"], sudo=True)
        try:
            containers = {(c.get("Names") or [""])[0]: c for c in json.loads(text or "[]")} if code == 0 else {}
        except ValueError:
            containers = {}
        for name in settings.OPS_CONTAINERS:
            c = containers.get(name)
            rows.append({
                "name": name, "kind": "container",
                "description": c.get("Image", "") if c else "",
                "state": ("active" if c.get("State") == "running" else c.get("State", "")) if c else "unknown",
                "sub_state": c.get("Status", "") if c else "",
                "pid": c.get("Pid") if c else None,
                "since": c.get("StartedAt", "") if c else "",
                "memory": None,
                "error": "" if c else (text if code else "Không thấy container."),
                "actions": ["restart", "start", "stop"],
            })
    return rows


def allowed_action(name: str, action: str) -> bool:
    if name == settings.OPS_BACKEND_SERVICE:
        return action == "restart"  # tắt backend thì trang này cũng mất, không bật lại được từ đây
    if action == "reload":
        return name == "nginx"
    return action in SERVICE_ACTIONS


def control_service(name: str, action: str) -> tuple[int, str]:
    if name in settings.OPS_CONTAINERS:
        return run(["podman", action, name], timeout=60, sudo=True)
    if name == "nginx" and action in ("reload", "restart"):
        code, text = run(["nginx", "-t"], sudo=True)
        if code != 0:
            return code, "Cấu hình nginx lỗi, chưa reload:\n" + text
    # --no-block: restart chính backend vẫn trả lời được trước khi tiến trình bị dừng
    return run(["systemctl", action, "--no-block", name], timeout=30, sudo=True)


# --- Repo / cập nhật code -------------------------------------------------------
def repo_info(name: str, path: Path, fetch: bool = False) -> dict:
    info = {"name": name, "path": str(path), "exists": path.exists()}
    if not (path / ".git").exists():
        info["error"] = "Không phải thư mục git."
        return info
    git = ["git", "-C", str(path)]
    if fetch:
        code, text = run([*git, "fetch", "--quiet"], timeout=60)
        if code:
            info["fetch_error"] = text
    _, info["branch"] = run([*git, "rev-parse", "--abbrev-ref", "HEAD"])
    _, head = run([*git, "log", "-1", "--format=%h%x1f%s%x1f%cI%x1f%an"])
    parts = head.split("\x1f")
    if len(parts) == 4:
        info["head"] = {"hash": parts[0], "subject": parts[1], "date": parts[2], "author": parts[3]}
    _, status = run([*git, "status", "--porcelain"])
    info["dirty"] = len([line for line in status.splitlines() if line.strip()])
    code, counts = run([*git, "rev-list", "--left-right", "--count", "HEAD...@{u}"])
    if code == 0 and len(counts.split()) == 2:
        info["ahead"], info["behind"] = (int(x) for x in counts.split())
    if fetch and info.get("behind"):
        _, log = run([*git, "log", "--format=%h%x1f%s%x1f%an%x1f%cI", "HEAD..@{u}", "-n", "30"])
        info["incoming"] = [dict(zip(("hash", "subject", "author", "date"), row.split("\x1f"), strict=False))
                            for row in log.splitlines() if row]
    info["running_job"] = OpsAction.objects.filter(kind=OpsAction.Kind.DEPLOY, target=name,
                                                   status=OpsAction.Status.RUNNING).values_list("pk", flat=True).first()
    return info


def deploy_steps(name: str, path: Path) -> list[dict]:
    steps = [{"title": "Lấy code mới (git pull --rebase)", "cmd": ["git", "-C", str(path), "pull", "--rebase"],
              "timeout": 300}]
    if (path / "manage.py").exists():
        py = sys.executable  # python của venv backend đang chạy
        steps += [
            {"title": "Cài thư viện Python", "cmd": [py, "-m", "pip", "install", "-q", "-r", "requirements.txt"],
             "cwd": str(path)},
            {"title": "Cập nhật database (migrate)", "cmd": [py, "manage.py", "migrate", "--noinput"],
             "cwd": str(path)},
            {"title": "Gom file tĩnh (collectstatic)", "cmd": [py, "manage.py", "collectstatic", "--noinput"],
             "cwd": str(path)},
        ]
        if settings.OPS_SUDO and shutil.which("systemctl"):
            steps.append({"title": f"Khởi động lại {settings.OPS_BACKEND_SERVICE}",
                          "cmd": ["sudo", "-n", "systemctl", "restart", settings.OPS_BACKEND_SERVICE],
                          "timeout": 120})
    elif (path / "package.json").exists():
        npm = shutil.which("npm") or "npm"
        steps += [
            {"title": "Cài thư viện (npm install)", "cmd": [npm, "install", "--no-audit", "--no-fund"],
             "cwd": str(path)},
            {"title": "Build (npm run build)", "cmd": [npm, "run", "build"], "cwd": str(path)},
        ]
    return steps


def jobs_dir() -> Path:
    path = Path(settings.OPS_JOBS_DIR)
    path.mkdir(parents=True, exist_ok=True)
    return path


def start_deploy(action: OpsAction, path: Path) -> None:
    base = jobs_dir()
    job_id = str(action.pk)
    (base / f"{job_id}.json").write_text(json.dumps({"steps": deploy_steps(action.target, path)}), encoding="utf-8")
    (base / f"{job_id}.log").write_text(f"Bắt đầu {timezone.localtime():%d/%m/%Y %H:%M:%S}\n", encoding="utf-8")
    runner = [sys.executable, "-m", "apps.ops.runner", str(base), job_id]
    if settings.OPS_SUDO and shutil.which("systemd-run"):
        # chạy thành unit riêng: restart backend (bước cuối) không giết job này
        cmd = ["sudo", "-n", "systemd-run", f"--unit=autojob-deploy-{job_id}", "--collect", "--quiet",
               f"--uid={os.getuid()}", f"--gid={os.getgid()}", f"--working-directory={settings.BASE_DIR}",
               f"--setenv=PATH={os.environ.get('PATH', '')}", f"--setenv=HOME={os.environ.get('HOME', '')}",
               *runner]
        code, text = run(cmd, timeout=30)
        if code:
            raise RuntimeError(text or "Không chạy được systemd-run.")
    else:
        subprocess.Popen(runner, cwd=settings.BASE_DIR, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                         stderr=subprocess.DEVNULL, start_new_session=True)


def sync_job(action: OpsAction) -> OpsAction:
    """Job chạy ngoài tiến trình web → đọc file kết quả để cập nhật trạng thái."""
    if action.kind != OpsAction.Kind.DEPLOY or action.status != OpsAction.Status.RUNNING:
        return action
    result = jobs_dir() / f"{action.pk}.result.json"
    if result.exists():
        data = json.loads(result.read_text(encoding="utf-8"))
        action.exit_code = data.get("exit_code")
        action.status = OpsAction.Status.SUCCESS if action.exit_code == 0 else OpsAction.Status.FAILED
        action.detail = data.get("failed_step") or ""
        action.finished_at = timezone.now()
        action.save(update_fields=["exit_code", "status", "detail", "finished_at"])
    elif (timezone.now() - action.started_at).total_seconds() > 3600:
        action.status, action.detail, action.finished_at = OpsAction.Status.FAILED, "Mất dấu job (quá 1 giờ)", timezone.now()
        action.save(update_fields=["status", "detail", "finished_at"])
    return action


def job_log(action: OpsAction, offset: int = 0) -> tuple[str, int]:
    path = jobs_dir() / f"{action.pk}.log"
    if not path.exists():
        return "", offset
    with open(path, "rb") as fh:
        fh.seek(max(0, offset))
        data = fh.read(512 * 1024)
    return data.decode("utf-8", errors="replace"), offset + len(data)


# --- Log ------------------------------------------------------------------------
def log_sources() -> list[dict]:
    out = [{"key": f"unit:{s}", "label": f"Dịch vụ {s}"} for s in settings.OPS_SERVICES]
    out += [{"key": f"container:{c}", "label": f"Container {c}"} for c in settings.OPS_CONTAINERS]
    out += [{"key": f"file:{k}", "label": label} for k, (label, _) in settings.OPS_LOG_FILES.items()]
    return out


def read_log(source: str, lines: int = 200, since: str = "") -> tuple[int, str]:
    lines = max(10, min(int(lines or 200), MAX_LOG_LINES))
    kind, _, name = source.partition(":")
    if kind == "unit" and name in settings.OPS_SERVICES:
        cmd = ["journalctl", "-u", name, "-n", str(lines), "--no-pager", "-o", "short-iso"]
        if since in ("10 min ago", "1 hour ago", "today", "yesterday"):
            cmd += ["--since", since]
        return run(cmd, timeout=20, sudo=True)
    if kind == "container" and name in settings.OPS_CONTAINERS:
        return run(["podman", "logs", "--tail", str(lines), name], timeout=20, sudo=True)
    if kind == "file" and name in settings.OPS_LOG_FILES:
        path = settings.OPS_LOG_FILES[name][1]
        if not settings.OPS_SUDO:
            try:
                return 0, "\n".join(Path(path).read_text(encoding="utf-8", errors="replace").splitlines()[-lines:])
            except OSError as exc:
                return 1, str(exc)
        return run(["tail", "-n", str(lines), path], timeout=20, sudo=True)
    return 400, "Nguồn log không hợp lệ."
