import os
from datetime import timedelta
from pathlib import Path

import environ
from corsheaders.defaults import default_headers

BASE_DIR = Path(__file__).resolve().parent.parent  # backend/

# Mọi cấu hình của backend chỉ đọc từ backend/.env (mẫu: .env.example). Không phụ thuộc file ngoài thư mục backend.
env = environ.Env()
# overwrite=True: .env luôn thắng biến môi trường kế thừa — runserver tự khởi động lại vẫn đọc đúng .env mới sửa
environ.Env.read_env(BASE_DIR / ".env", overwrite=True)

BACKEND_PORT = env.int("BACKEND_PORT", default=4020)  # cổng mặc định của `manage.py runserver`
# URL các app gọi tới backend (CORS / CSRF / redirect URI OAuth suy ra từ đây)
FRONTEND_URL = env("FRONTEND_URL", default="http://localhost:4022")
ADMIN_URL = env("ADMIN_URL", default="http://localhost:4021")
# NewFrontend/: app công ty viết lại (giao diện theo biến của từng công ty), dùng chung OAuth client với frontend/
NEW_FRONTEND_URL = env("NEW_FRONTEND_URL", default="http://localhost:4023")

SECRET_KEY = env("SECRET_KEY", default="dev-insecure-change-me")
DEBUG = env.bool("DEBUG", default=False)
ALLOWED_HOSTS = env.list("ALLOWED_HOSTS", default=["localhost", "127.0.0.1"])

INSTALLED_APPS = [
    "daphne",  # runserver chạy ASGI (HTTP + WebSocket)
    "django.contrib.admin",
    "django.contrib.auth",
    "django.contrib.contenttypes",
    "django.contrib.sessions",
    "django.contrib.messages",
    "django.contrib.staticfiles",
    "django.contrib.postgres",
    # third-party
    "rest_framework",
    "oauth2_provider",
    "corsheaders",
    "channels",
    # local
    "apps.core",
    "apps.accounts",
    "apps.companies",
    "apps.workforce",
    "apps.payroll",
    "apps.approvals",
    "apps.content",
    "apps.chat",
    "apps.office",
    "apps.audit",
    "apps.realtime",
    "apps.console",
    "apps.modules",
    "apps.backup",
    "apps.trash",
    "apps.ops",
    "apps.api",
]

MIDDLEWARE = [
    "django.middleware.security.SecurityMiddleware",
    "config.security.SecurityHeadersMiddleware",
    "corsheaders.middleware.CorsMiddleware",
    "apps.accounts.session.SplitSessionMiddleware",  # app công ty / app quản trị: cookie phiên riêng
    "django.middleware.common.CommonMiddleware",
    "django.middleware.csrf.CsrfViewMiddleware",
    "django.contrib.auth.middleware.AuthenticationMiddleware",
    "django.contrib.messages.middleware.MessageMiddleware",
    "django.middleware.clickjacking.XFrameOptionsMiddleware",
]

ROOT_URLCONF = "config.urls"
WSGI_APPLICATION = "config.wsgi.application"
ASGI_APPLICATION = "config.asgi.application"

TEMPLATES = [
    {
        "BACKEND": "django.template.backends.django.DjangoTemplates",
        "DIRS": [BASE_DIR / "templates"],
        "APP_DIRS": True,
        "OPTIONS": {
            "context_processors": [
                "django.template.context_processors.request",
                "django.contrib.auth.context_processors.auth",
                "django.contrib.messages.context_processors.messages",
            ],
        },
    },
]

# --- Database -------------------------------------------------------------
DATABASES = {
    "default": env.db(
        "DATABASE_URL",
        default="postgres://autojob:autojob@localhost:5432/autojob",
    )
}
# Pool kết nối psycopg (Django ≥ 5.1). Chạy ASGI, mỗi thread giữ 1 kết nối riêng nếu dùng CONN_MAX_AGE
# → dồn tới max_connections của Postgres (đo được: 95 kết nối idle, request trả 503). Pool giới hạn mỗi
# tiến trình ≤ DB_POOL_MAX_SIZE kết nối và dùng lại; bật pool thì CONN_MAX_AGE phải = 0.
DB_POOL_MAX_SIZE = env.int("DB_POOL_MAX_SIZE", default=10)
if DB_POOL_MAX_SIZE > 0 and DATABASES["default"]["ENGINE"].endswith("postgresql"):
    DATABASES["default"]["CONN_MAX_AGE"] = 0
    DATABASES["default"].setdefault("OPTIONS", {})["pool"] = {
        "min_size": env.int("DB_POOL_MIN_SIZE", default=2),
        "max_size": DB_POOL_MAX_SIZE,
        "timeout": env.int("DB_POOL_TIMEOUT", default=10),
    }
else:
    DATABASES["default"]["CONN_MAX_AGE"] = env.int("DB_CONN_MAX_AGE", default=60)
DEFAULT_AUTO_FIELD = "django.db.models.BigAutoField"

# --- Auth -----------------------------------------------------------------
AUTH_USER_MODEL = "accounts.User"
AUTHENTICATION_BACKENDS = ["apps.accounts.backends.CompanyBackend"]
LOGIN_URL = "/accounts/login/"
LOGIN_REDIRECT_URL = "/admin/"

AUTH_PASSWORD_VALIDATORS = [
    {"NAME": "django.contrib.auth.password_validation.UserAttributeSimilarityValidator"},
    {"NAME": "django.contrib.auth.password_validation.MinimumLengthValidator"},
    {"NAME": "django.contrib.auth.password_validation.CommonPasswordValidator"},
    {"NAME": "django.contrib.auth.password_validation.NumericPasswordValidator"},
]

# Hai app hoàn toàn tách biệt: mỗi app một OAuth client, một trang đăng nhập, một loại tài khoản.
# - frontend/ (client FRONTEND_OAUTH_CLIENT_ID): chỉ tài khoản công ty, chỉ gọi API công ty.
# - admin/    (client ADMIN_OAUTH_CLIENT_ID):    chỉ quản trị nền tảng, chỉ gọi /api/console/.
SESSION_COOKIE_NAME = "autojob_session"  # phiên đăng nhập của app công ty
PLATFORM_SESSION_COOKIE_NAME = "autojob_admin_session"  # phiên của app quản trị + Django admin
FRONTEND_OAUTH_CLIENT_ID = env("FRONTEND_OAUTH_CLIENT_ID", default="autojob-frontend")
ADMIN_OAUTH_CLIENT_ID = env("ADMIN_OAUTH_CLIENT_ID", default="autojob-admin")

OAUTH2_PROVIDER_ACCESS_TOKEN_MODEL = "oauth2_provider.AccessToken"  # cần khi model khác FK tới AccessToken
OAUTH2_PROVIDER = {
    "PKCE_REQUIRED": True,
    "ACCESS_TOKEN_EXPIRE_SECONDS": int(timedelta(hours=1).total_seconds()),
    "REFRESH_TOKEN_EXPIRE_SECONDS": int(timedelta(days=30).total_seconds()),
    "ROTATE_REFRESH_TOKEN": True,
    "SCOPES": {"read": "Đọc dữ liệu", "write": "Ghi dữ liệu"},
    "DEFAULT_SCOPES": ["read", "write"],
}

REST_FRAMEWORK = {
    "DEFAULT_AUTHENTICATION_CLASSES": [
        "oauth2_provider.contrib.rest_framework.OAuth2Authentication",
        "rest_framework.authentication.SessionAuthentication",
    ],
    "DEFAULT_PERMISSION_CLASSES": ["rest_framework.permissions.IsAuthenticated"],
    "DEFAULT_PAGINATION_CLASS": "rest_framework.pagination.PageNumberPagination",
    "PAGE_SIZE": 50,
    # Throttle theo IP lấy REMOTE_ADDR, bỏ qua X-Forwarded-For (giả mạo được → lách giới hạn).
    # Sau proxy: uvicorn --proxy-headers (tin 127.0.0.1) đã đặt REMOTE_ADDR = IP thật.
    "NUM_PROXIES": env.int("NUM_PROXIES", default=0),
    # Chống spam toàn API (xem apps/core/throttles.py); đăng nhập / backup có giới hạn riêng bên dưới.
    "EXCEPTION_HANDLER": "apps.core.exceptions.exception_handler",
    "DEFAULT_THROTTLE_CLASSES": [
        "apps.core.throttles.UserThrottle",
        "apps.core.throttles.AnonThrottle",
        "apps.core.throttles.WriteThrottle",
    ],
    "DEFAULT_THROTTLE_RATES": {
        "user": env("USER_THROTTLE_RATE", default="600/min"),  # 1 tài khoản: ~10 request/giây liên tục
        "anon": env("ANON_THROTTLE_RATE", default="300/min"),  # chưa đăng nhập, theo IP (cả xưởng có thể chung 1 IP)
        "write": env("WRITE_THROTTLE_RATE", default="120/min"),  # thêm / sửa / xoá của 1 tài khoản
        "heavy": env("HEAVY_THROTTLE_RATE", default="20/min"),  # xuất Excel, nhập file
        # Đăng nhập app admin ngay trên trang (POST /api/public/platform-login/): chặn dò mật khẩu theo IP
        "platform_login": env("PLATFORM_LOGIN_RATE", default="10/min"),
        "backup": env("BACKUP_THROTTLE_RATE", default="10/hour"),  # xuất / khôi phục backup (nặng)
        # theo IP — rộng hơn vì cả xưởng có thể chung 1 IP (wifi nhà máy) đăng nhập đầu ca
        "company_login": env("COMPANY_LOGIN_RATE", default="60/min"),
    },
}

# --- CORS / CSRF ----------------------------------------------------------
CORS_ALLOWED_ORIGINS = env.list("CORS_ALLOWED_ORIGINS", default=[FRONTEND_URL, NEW_FRONTEND_URL, ADMIN_URL])
CORS_ALLOW_HEADERS = (*default_headers, "x-company-key")
CORS_EXPOSE_HEADERS = ["Content-Disposition"]  # để app đọc được tên file khi tải (vd backup)
CSRF_TRUSTED_ORIGINS = env.list("CSRF_TRUSTED_ORIGINS", default=[FRONTEND_URL, NEW_FRONTEND_URL, ADMIN_URL])

# --- Channels -------------------------------------------------------------
REDIS_URL = env("REDIS_URL", default="")
if REDIS_URL:
    CHANNEL_LAYERS = {
        "default": {
            "BACKEND": "channels_redis.core.RedisChannelLayer",
            "CONFIG": {"hosts": [REDIS_URL]},
        }
    }
else:
    CHANNEL_LAYERS = {"default": {"BACKEND": "channels.layers.InMemoryChannelLayer"}}

# Cache dùng chung giữa các process (rate limit đăng nhập, khoá tài khoản LoginFailureGuard).
# Production chạy nhiều worker → bắt buộc Redis; dev để mặc định LocMem (không cần Redis đang chạy).
if REDIS_URL and not DEBUG:
    CACHES = {
        "default": {
            "BACKEND": "django.core.cache.backends.redis.RedisCache",
            "LOCATION": REDIS_URL,
            "KEY_PREFIX": "autojob",
        }
    }

# --- I18N -----------------------------------------------------------------
LANGUAGE_CODE = "vi"
TIME_ZONE = "Asia/Ho_Chi_Minh"
USE_I18N = True
USE_TZ = True

# --- Static / Files -------------------------------------------------------
STATIC_URL = "/static/"
STATIC_ROOT = BASE_DIR / "staticfiles"

# Mỗi công ty một thư mục con: FILES_ROOT/<company.code>/...
# Không public MEDIA qua web server; tải file qua API có kiểm tra quyền.
MEDIA_ROOT = Path(env("FILES_ROOT", default=str(BASE_DIR.parent / "files")))
MEDIA_URL = "/media/"
FILE_UPLOAD_MAX_MEMORY_SIZE = 5 * 1024 * 1024
# File tải lên (apps/core/uploads.py): dung lượng tối đa, ảnh tự thu nhỏ + nén JPEG, bỏ metadata
MAX_UPLOAD_MB = env.int("MAX_UPLOAD_MB", default=20)  # file thường (PDF, Excel, Word…)
MAX_IMAGE_UPLOAD_MB = env.int("MAX_IMAGE_UPLOAD_MB", default=15)  # ảnh gốc trước khi nén
IMAGE_MAX_SIDE = env.int("IMAGE_MAX_SIDE", default=2048)  # cạnh dài tối đa sau khi nén (px) — vẫn đọc rõ CCCD
IMAGE_QUALITY = env.int("IMAGE_QUALITY", default=82)  # chất lượng JPEG 1–95
IMAGE_MAX_PIXELS = env.int("IMAGE_MAX_PIXELS", default=50_000_000)  # ảnh lớn hơn (50 MP) bị từ chối
DATA_UPLOAD_MAX_MEMORY_SIZE = 20 * 1024 * 1024

# --- Security (production) -----------------------------------------------
if not DEBUG:
    SESSION_COOKIE_SECURE = True
    CSRF_COOKIE_SECURE = True
    # Nginx terminate HTTPS rồi chuyển vào daphne bằng HTTP → tin header X-Forwarded-Proto của proxy
    SECURE_PROXY_SSL_HEADER = ("HTTP_X_FORWARDED_PROTO", "https")
    USE_X_FORWARDED_HOST = env.bool("USE_X_FORWARDED_HOST", default=True)
    SECURE_HSTS_SECONDS = env.int("SECURE_HSTS_SECONDS", default=0)  # bật (vd 31536000) khi HTTPS đã chạy ổn
    SECURE_HSTS_INCLUDE_SUBDOMAINS = False

# Khoá tạm 1 tài khoản sau N lần đăng nhập sai trong cửa sổ thời gian (mọi IP) — apps/accounts/views.py LoginFailureGuard
LOGIN_MAX_FAILURES = env.int("LOGIN_MAX_FAILURES", default=10)
LOGIN_FAILURE_WINDOW = env.int("LOGIN_FAILURE_WINDOW", default=900)

# --- Vận hành máy chủ trên app quản trị (apps/ops) ---------------------------------
# Chỉ superuser nền tảng. Tắt mặc định ở production cho tới khi đặt OPS_ENABLED=True trong .env.
OPS_ENABLED = env.bool("OPS_ENABLED", default=DEBUG)
# Terminal web = shell trên máy chủ dưới user chạy backend (kể cả sudo của user đó) → chỉ bật khi cần
OPS_TERMINAL_ENABLED = env.bool("OPS_TERMINAL_ENABLED", default=False)
OPS_TERMINAL_CWD = env("OPS_TERMINAL_CWD", default=str(BASE_DIR.parent))
OPS_SUDO = env.bool("OPS_SUDO", default=os.name == "posix")  # lệnh systemctl / journalctl / podman chạy qua sudo -n
OPS_BACKEND_SERVICE = env("OPS_BACKEND_SERVICE", default="autojob-backend")
OPS_SERVICES = env.list("OPS_SERVICES", default=[OPS_BACKEND_SERVICE, "nginx", "postgresql-17"])
OPS_CONTAINERS = env.list("OPS_CONTAINERS", default=["redis"] if REDIS_URL else [])
OPS_JOBS_DIR = env("OPS_JOBS_DIR", default=str(BASE_DIR.parent / "ops-jobs"))
OPS_LOG_FILES = {
    "nginx-error": ("Nginx — lỗi", env("OPS_NGINX_ERROR_LOG", default="/var/log/nginx/error.log")),
    "nginx-access": ("Nginx — truy cập", env("OPS_NGINX_ACCESS_LOG", default="/var/log/nginx/access.log")),
}


def _ops_repos() -> dict:
    # OPS_REPOS="backend=/srv/autojob/backend,admin=/srv/autojob/admin"; mặc định: các thư mục cạnh backend/
    raw = env("OPS_REPOS", default="")
    if raw:
        return dict(item.split("=", 1) for item in raw.split(",") if "=" in item)
    repos = {"backend": str(BASE_DIR)}
    for name in ("newfrontend", "admin", "frontend"):
        for candidate in (BASE_DIR.parent / name, BASE_DIR.parent / {"newfrontend": "NewFrontend"}.get(name, name)):
            if candidate.exists():
                repos[name] = str(candidate)
                break
    return repos


OPS_REPOS = _ops_repos()
