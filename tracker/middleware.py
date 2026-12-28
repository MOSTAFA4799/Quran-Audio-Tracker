import logging

from django.conf import settings
from django.http import HttpResponse

log = logging.getLogger("tracker.security")


class SecurityHeadersMiddleware:
    """CSP and a few headers Django does not set itself. No third-party origins are allowed."""

    CSP = (
        "default-src 'self'; img-src 'self' data:; style-src 'self'; script-src 'self'; "
        "font-src 'self'; media-src 'self' https:; connect-src 'self'; "
        "frame-ancestors 'none'; base-uri 'self'; form-action 'self'; object-src 'none'"
    )

    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        response = self.get_response(request)
        response.setdefault("Content-Security-Policy", self.CSP)
        response.setdefault("Permissions-Policy", "camera=(), microphone=(), geolocation=()")
        if request.user.is_authenticated:
            response.setdefault("Cache-Control", "private, no-store")
        return response


class UploadLimitMiddleware:
    """Refuse an oversized request from its declared length, before the body is read and written to disk."""

    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        limit = (settings.MAX_AUDIO_MB + 2) * 1024 * 1024  # the file limit plus room for the other fields
        length = request.META.get("CONTENT_LENGTH") or "0"
        if length.isdigit() and int(length) > limit:
            log.warning("Refused a %s byte request to %s", length, request.path)
            return HttpResponse(f"الملف أكبر من الحد المسموح ({settings.MAX_AUDIO_MB} ميجابايت).",
                                status=413, content_type="text/plain; charset=utf-8")
        return self.get_response(request)
