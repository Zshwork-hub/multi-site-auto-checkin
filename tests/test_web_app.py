from __future__ import annotations

import unittest
import importlib.util
from pathlib import Path
from unittest.mock import Mock

if importlib.util.find_spec("fastapi"):
    from backend.web.app import create_app
else:
    create_app = None


class WebAppTests(unittest.TestCase):
    @unittest.skipUnless(create_app is not None, "fastapi 未安装，CI 安装 requirements 后执行")
    def test_app_exposes_qr_routes_with_injected_service(self) -> None:
        service = Mock()
        service.start.return_value = Mock(
            session_id="session-1",
            status="Created",
            message="二维码已生成",
            qr_png_base64="cG5n",
        )
        app = create_app({"mihoyo": service})
        paths = {route.path for route in app.routes}
        self.assertIn("/health", paths)
        self.assertIn("/api/modules/{module_id}/qr/start", paths)
        self.assertIn("/api/modules/{module_id}/qr/{session_id}", paths)
        self.assertIn("/api/modules/{module_id}/qr/{session_id}/cancel", paths)
        self.assertIn("/api/modules/mihoyo/web-login", paths)
        self.assertIn("/api/modules/mihoyo/web-login/{session_id}", paths)
        self.assertIn("/api/modules", paths)
        self.assertIn("/api/tasks/{task_id:path}/run", paths)
        self.assertIn("/api/accounts", paths)
        self.assertIn("/api/runs", paths)
        self.assertIn("/api/runs/{run_id}", paths)

    def test_geetest_frame_policy_allows_vendor_popup_in_iframe_only(self) -> None:
        app = create_app(qr_services={})
        route = next(route for route in app.routes if route.path == "/mihoyo-verification")
        response = route.endpoint()
        policy = response.headers["content-security-policy"]
        frame = (Path(__file__).parent.parent / "backend/web/static/mihoyo-verification.html").read_text(encoding="utf-8")
        self.assertIn("frame-ancestors 'self'", policy)
        self.assertNotIn("sandbox", policy)
        self.assertIn('sandbox="allow-scripts allow-popups"', frame)
        self.assertNotIn("allow-same-origin", frame)


if __name__ == "__main__":
    unittest.main()
