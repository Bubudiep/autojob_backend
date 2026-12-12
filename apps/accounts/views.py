import uuid
from datetime import timedelta

from django.conf import settings
from django.core.cache import cache
from django.contrib.auth import logout as _logout
from django.contrib.auth.views import redirect_to_login
from django.db import transaction
from django.urls import reverse
from django.utils import timezone
from oauth2_provider.models import AccessToken, Application, RefreshToken, set_token_value
from oauth2_provider.settings import oauth2_settings
from oauth2_provider.views import AuthorizationView
from oauthlib.common import generate_token
from rest_framework.exceptions import PermissionDenied, Throttled, ValidationError
from rest_framework.permissions import AllowAny
from rest_framework.response import Response
from rest_framework.throttling import ScopedRateThrottle
from rest_framework.views import APIView

from apps.companies.serializers import MyCompanySerializer

from .clients import PLATFORM, access_grant, client_kind, user_fits
from .forms import CompanyAuthenticationForm, PlatformAuthenticationForm
from .models import CompanyAccessGrant, User
from .serializers import ChangePasswordSerializer, MeSerializer, MeUpdateSerializer

ADMIN_MODE_TOKEN_TTL = timedelta(hours=2)


def _forbid_admin_mode(request):
    if access_grant(request.auth):
        raise PermissionDenied("Đang ở chế độ quản trị nền tảng: không sửa được thông tin tài khoản.")


class MeView(APIView):
    """Không cần X-Company-Key: trả về công ty của user kèm api_key để client dùng cho các API khác."""

    def get(self, request):
        user = request.user.__class__.objects.select_related("company__plan", "profile").get(pk=request.user.pk)
        data = MeSerializer(user, context={"request": request}).data
        grant = access_grant(request.auth)
        data["admin_mode"] = grant is not None
        if grant:
            # chế độ quản trị nền tảng: hiển thị như chủ công ty của công ty được vào
            data["company"] = MyCompanySerializer(grant.company, context={"request": request}).data
            data["role"] = User.Role.OWNER
            data["must_change_password"] = False
            data["worker_id"] = None
        return Response(data)

    def patch(self, request):
        _forbid_admin_mode(request)
        ser = MeUpdateSerializer(request.user, data=request.data, partial=True)
        ser.is_valid(raise_exception=True)
        ser.save()
        return self.get(request)


class ChangePasswordView(APIView):
    def post(self, request):
        _forbid_admin_mode(request)
        ser = ChangePasswordSerializer(data=request.data, context={"request": request})
        ser.is_valid(raise_exception=True)
        user = request.user
        user.set_password(ser.validated_data["new_password"])
        user.must_change_password = False
        user.save(update_fields=["password", "must_change_password"])
        return Response({"ok": True})


# --- OAuth authorize: mỗi app một trang đăng nhập, một loại tài khoản ------------

class SeparatedAuthorizationView(AuthorizationView):
    """`/o/authorize/` chọn trang đăng nhập theo client_id.

    Nếu phiên Django hiện tại là tài khoản của app kia (vd. đang đăng nhập app công ty rồi mở app
    quản trị), đăng xuất phiên đó và bắt đăng nhập lại bằng đúng loại tài khoản — hai app không dùng chung phiên.
    """

    def _kind(self):
        return client_kind(self.request.GET.get("client_id"))

    def get_login_url(self):
        return reverse("platform-login") if self._kind() == PLATFORM else reverse("login")

    def dispatch(self, request, *args, **kwargs):
        kind = self._kind()
        if kind and request.user.is_authenticated and not user_fits(request.user, kind):
            _logout(request)
            return redirect_to_login(request.get_full_path(), self.get_login_url(), self.get_redirect_field_name())
        return super().dispatch(request, *args, **kwargs)


# --- Chế độ quản trị nền tảng: app công ty đổi mã dùng một lần lấy token ---------
class AdminAccessExchangeView(APIView):
    """POST /api/public/admin-access/ {code} → access token (client frontend) chỉ dùng cho công ty của mã.

    Mã do app admin/ xin qua /api/console/companies/<id>/enter/, sống 2 phút, dùng được 1 lần.
    Token không có refresh token: hết hạn thì vào lại từ app admin/.
    """

    permission_classes = [AllowAny]
    authentication_classes = []

    def post(self, request):
        code = str(request.data.get("code") or "")
        with transaction.atomic():
            grant = (
                CompanyAccessGrant.objects.select_for_update()
                .select_related("company", "admin")
                .filter(code=code, exchanged_at__isnull=True, code_expires__gt=timezone.now())
                .first()
                if code
                else None
            )
            if grant is None or not grant.company.is_active or not grant.admin.is_platform_admin:
                raise ValidationError({"code": "Mã vào công ty không hợp lệ hoặc đã hết hạn."})
            app = Application.objects.filter(client_id=settings.FRONTEND_OAUTH_CLIENT_ID).first()
            if app is None:
                raise ValidationError({"code": "Chưa cấu hình OAuth client của app công ty (chạy bootstrap_dev)."})
            token = AccessToken.objects.create(
                user=grant.admin,
                application=app,
                token=generate_token(),
                expires=timezone.now() + ADMIN_MODE_TOKEN_TTL,
                scope="read write",
            )
            grant.access_token = token
            grant.exchanged_at = timezone.now()
            grant.save(update_fields=["access_token", "exchanged_at"])
        return Response(
            {
                "access_token": token.token,
                "token_type": "Bearer",
                "expires_in": int(ADMIN_MODE_TOKEN_TTL.total_seconds()),
                "refresh_token": "",
                "company_key": grant.company.api_key,
            }
        )



def issue_tokens(user, client_id: str) -> dict:
    """Cấp access + refresh token của 1 OAuth client cho user (dùng cho đăng nhập ngay trên trang của app)."""
    app = Application.objects.filter(client_id=client_id).first()
    if app is None:
        raise ValidationError({"detail": f"Chưa cấu hình OAuth client '{client_id}' (chạy bootstrap_dev)."})
    ttl = oauth2_settings.ACCESS_TOKEN_EXPIRE_SECONDS
    scope = " ".join(oauth2_settings.DEFAULT_SCOPES)
    raw_access, raw_refresh = generate_token(), generate_token()
    with transaction.atomic():
        access = AccessToken(user=user, application=app, expires=timezone.now() + timedelta(seconds=ttl), scope=scope)
        set_token_value(access, raw_access)  # theo cấu hình lưu token của DOT (RFC 9700)
        access.save()
        # Như DOT tự cấp lần đầu: refresh token mở một "họ" token mới (chống dùng lại khi xoay vòng)
        refresh = RefreshToken(user=user, application=app, access_token=access, token_family=uuid.uuid4())
        set_token_value(refresh, raw_refresh)
        refresh.save()
    User.objects.filter(pk=user.pk).update(last_login=timezone.now())
    return {"access_token": raw_access, "token_type": "Bearer", "expires_in": ttl, "refresh_token": raw_refresh, "scope": scope}


class LoginFailureGuard:
    """Khoá tạm 1 tài khoản sau nhiều lần nhập SAI liên tiếp, bất kể từ IP nào (chặn dò mật khẩu phân tán).

    Chỉ đếm lần sai; đăng nhập đúng thì xoá bộ đếm. Bổ sung cho throttle theo IP (ScopedRateThrottle).
    Cấu hình: LOGIN_MAX_FAILURES (mặc định 10) lần trong LOGIN_FAILURE_WINDOW giây (mặc định 900).
    Lưu trong Django cache — production nhiều process cần cache dùng chung (Redis).
    """

    def __init__(self, kind: str, company: str, username: str):
        self.key = f"login-fail:{kind}:{company.strip().lower()}:{username.strip().lower()}"
        self.limit = getattr(settings, "LOGIN_MAX_FAILURES", 10)
        self.window = getattr(settings, "LOGIN_FAILURE_WINDOW", 900)

    def check(self):
        if cache.get(self.key, 0) >= self.limit:
            raise Throttled(detail="Tài khoản tạm khoá do nhập sai nhiều lần. Vui lòng thử lại sau ít phút.")

    def failed(self):
        if cache.add(self.key, 1, self.window):
            return
        try:
            cache.incr(self.key)
        except ValueError:  # vừa hết hạn giữa chừng
            cache.set(self.key, 1, self.window)

    def succeeded(self):
        cache.delete(self.key)


class PlatformTokenLoginView(APIView):
    """POST /api/public/platform-login/ {username, password} → token cho app admin/ (client `autojob-admin`).

    Đăng nhập ngay trên trang của app admin (không chuyển sang trang đăng nhập của backend).
    Chỉ nhận tài khoản quản trị nền tảng (không thuộc công ty) — cùng luật với /accounts/admin-login/.
    Không tạo session Django; token gắn với client admin nên không dùng được ở app công ty.
    Giới hạn số lần thử theo IP (scope `platform_login`); khoá tạm tài khoản khi sai nhiều lần (LoginFailureGuard).
    """

    permission_classes = [AllowAny]
    authentication_classes = []
    throttle_classes = [ScopedRateThrottle]
    throttle_scope = "platform_login"

    def post(self, request):
        username = str(request.data.get("username") or "")
        guard = LoginFailureGuard("platform", "", username)
        guard.check()
        form = PlatformAuthenticationForm(
            request._request, data={"username": username, "password": request.data.get("password") or ""}
        )
        if not form.is_valid():
            guard.failed()
            raise ValidationError({"detail": "Sai tên đăng nhập hoặc mật khẩu, hoặc không phải tài khoản quản trị nền tảng."})
        guard.succeeded()
        return Response(issue_tokens(form.get_user(), settings.ADMIN_OAUTH_CLIENT_ID))


class CompanyTokenLoginView(APIView):
    """POST /api/public/company-login/ {company, username, password} → token cho app công ty (client `autojob-frontend`).

    Dùng cho NewFrontend: đăng nhập ngay trên trang /login của app. Cùng luật với trang /accounts/login/
    (CompanyAuthenticationForm): chỉ tài khoản thuộc đúng công ty, công ty và tài khoản đang hoạt động.
    Không tạo session Django (không cookie → không có CSRF). Thông báo lỗi chung, không cho biết sai mã công ty,
    tên hay mật khẩu. Giới hạn số lần thử theo IP (scope `company_login`); khoá tạm tài khoản khi sai nhiều lần (LoginFailureGuard).
    """

    permission_classes = [AllowAny]
    authentication_classes = []
    throttle_classes = [ScopedRateThrottle]
    throttle_scope = "company_login"

    def post(self, request):
        company = str(request.data.get("company") or "").strip().lower()
        username = str(request.data.get("username") or "")
        guard = LoginFailureGuard("company", company, username)
        guard.check()
        form = CompanyAuthenticationForm(
            request._request,
            data={"company": company, "username": username, "password": request.data.get("password") or ""},
        )
        if not form.is_valid():
            expired = [e for e in form.non_field_errors().as_data() if e.code == "plan_expired"]
            if expired:  # đúng mật khẩu nhưng gói hết hạn → báo rõ, không tính là nhập sai
                guard.succeeded()
                raise PermissionDenied(expired[0].messages[0])
            guard.failed()
            raise ValidationError({"detail": "Sai mã công ty, tên đăng nhập hoặc mật khẩu."})
        guard.succeeded()
        return Response(issue_tokens(form.get_user(), settings.FRONTEND_OAUTH_CLIENT_ID))
