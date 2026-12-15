import unittest

import httpx
from starlette.testclient import TestClient

import mobile_gateway


class MobileGatewayTests(unittest.TestCase):
    def setUp(self):
        self.seen: list[httpx.Request] = []

        def upstream(request: httpx.Request) -> httpx.Response:
            self.seen.append(request)
            return httpx.Response(201, json={"ok": True}, headers={"Retry-After": "3", "Set-Cookie": "a=b"})

        self.client = TestClient(mobile_gateway.app, base_url="https://10.0.0.5:8443")
        self.client.__enter__()
        self.client.app.state.client = httpx.AsyncClient(
            base_url="http://127.0.0.1:8000", transport=httpx.MockTransport(upstream)
        )

    def tearDown(self):
        self.client.__exit__(None, None, None)

    def test_forwards_mobile_routes_with_auth_body_query_and_https_marker(self):
        response = self.client.post(
            "/auth/token", json={"email": "a@b.edu", "password": "pw"}, headers={"X-Forwarded-Proto": "http"}
        )
        self.assertEqual((response.status_code, response.json()), (201, {"ok": True}))
        self.assertEqual(response.headers["content-type"], "application/json")
        self.assertEqual(response.headers["retry-after"], "3")
        self.assertNotIn("set-cookie", response.headers)
        sent = self.seen[-1]
        self.assertEqual((sent.method, sent.url.path), ("POST", "/auth/token"))
        self.assertEqual(sent.headers["x-forwarded-proto"], "https")
        self.assertEqual(sent.content, b'{"email":"a@b.edu","password":"pw"}')

        self.client.get("/sessions/session%201/analysis/frame?view=side&frame=3", headers={"Authorization": "Bearer t"})
        sent = self.seen[-1]
        self.assertEqual(sent.url.raw_path, b"/sessions/session%201/analysis/frame?view=side&frame=3")
        self.assertEqual(sent.headers["authorization"], "Bearer t")

    def test_rejects_routes_the_mobile_app_does_not_use(self):
        for method, path in [("GET", "/admin/invitations"), ("POST", "/sessions/start"), ("GET", "/cameras"),
                             ("PUT", "/camera-config"), ("POST", "/sessions/x/analyze")]:
            self.assertEqual(self.client.request(method, path).status_code, 404, path)
        self.assertEqual(self.seen, [])


if __name__ == "__main__":
    unittest.main()
