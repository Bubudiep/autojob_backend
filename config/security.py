"""Header bảo mật bổ sung (AJ-603). Django đã có nosniff, X-Frame-Options, Referrer-Policy, COOP qua SecurityMiddleware."""

API_CSP = "default-src 'none'; frame-ancestors 'none'; base-uri 'none'; form-action 'none'"
PERMISSIONS_POLICY = "camera=(), microphone=(), geolocation=(), payment=(), usb=()"


class SecurityHeadersMiddleware:
    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        response = self.get_response(request)
        response.setdefault("Permissions-Policy", PERMISSIONS_POLICY)
        # API chỉ trả JSON / file → cấm mọi thứ chạy trong trang nếu bị mở trực tiếp trên trình duyệt
        if request.path.startswith("/api/") and "Content-Security-Policy" not in response:
            response["Content-Security-Policy"] = API_CSP
        return response
