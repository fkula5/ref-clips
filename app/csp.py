"""Content-Security-Policy on every response, so the strict policy is the same in production and in the e2e suite.

The Vue bundle is served from /assets as external files, index.html has no inline script, and the standalone
error and share pages only use an inline `<style>`; scripts are therefore limited to 'self'.
"""
from __future__ import annotations

# 'unsafe-inline' for styles only: Quasar and the video player set style attributes and <style> elements.
# blob:/data: cover local upload previews and bundled small assets. WebSocket (/ws/watch) is same-origin and
# covered by 'self' in CSP3 browsers.
POLICY = "; ".join((
    "default-src 'self'",
    "script-src 'self'",
    "style-src 'self' 'unsafe-inline'",
    "img-src 'self' data: blob:",
    "media-src 'self' blob:",
    "connect-src 'self'",
    "font-src 'self' data:",
    "worker-src 'self' blob:",
    "object-src 'none'",
    "base-uri 'none'",
    "form-action 'self'",
    "frame-ancestors 'self'",
))
# Chromium's PDF viewer (scoresheet preview) is a plugin and does not render under `object-src 'none'`.
PDF_POLICY = POLICY.replace("object-src 'none'", "object-src 'self'")


class ContentSecurityPolicyMiddleware:
    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return

        async def send_with_policy(message):
            if message["type"] == "http.response.start":
                headers = list(message.get("headers", []))
                if not any(k.lower() == b"content-security-policy" for k, _ in headers):
                    is_pdf = any(k.lower() == b"content-type" and v.lower().startswith(b"application/pdf")
                                 for k, v in headers)
                    headers.append((b"content-security-policy", (PDF_POLICY if is_pdf else POLICY).encode("latin-1")))
                message = {**message, "headers": headers}
            await send(message)

        await self.app(scope, receive, send_with_policy)
