"""OIDC signature, role, state, and session checks."""

import tempfile
import time
import unittest
import sys
from importlib.util import find_spec
from pathlib import Path
from unittest.mock import patch

try:
    from joserfc import jwt
    from joserfc.jwk import RSAKey
    from cryptography.hazmat.primitives.asymmetric import rsa
except ImportError:
    RSAKey = jwt = rsa = None

from workbench.auth import AuthenticationError, OIDCAuth, SESSION_SECONDS


@unittest.skipUnless(RSAKey is not None and all(find_spec(name) for name in ("authlib", "requests", "joserfc")),
                     "Install requirements-oidc.txt for OIDC tests")
class OIDCAuthTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        secret = Path(self.temp.name) / "secret"
        secret.write_text("client-secret")
        self.auth = OIDCAuth(issuer="https://identity.example/application/o/studio/",
                             client_id="studio", client_secret_file=str(secret),
                             viewer_group="studio-viewers", maker_group="studio-makers",
                             origin="https://studio.example")
        self.auth._metadata = {
            "issuer": self.auth.issuer,
            "authorization_endpoint": "https://identity.example/authorize",
            "token_endpoint": "https://identity.example/token",
            "jwks_uri": "https://identity.example/jwks",
        }
        self.private_key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
        self.public_jwk = RSAKey.import_key(self.private_key.public_key(), {"kid": "test"}).as_dict()

    def _complete(self, groups, *, issuer=None, audience="studio", nonce=None, signing_key=None):
        url, flow = self.auth.begin()
        self.assertIn("code_challenge_method=S256", url)
        _, state, _, expected_nonce = self.auth.flows[flow]
        claims = {"iss": issuer or self.auth.issuer, "aud": audience, "sub": "person",
                  "iat": int(time.time()), "exp": int(time.time()) + 3600,
                  "nonce": expected_nonce if nonce is None else nonce, "groups": groups}
        key = signing_key or self.private_key
        token = jwt.encode({"alg": "RS256", "kid": "test"}, claims,
                           RSAKey.import_key(key, {"kid": "test"}))
        class Response:
            def raise_for_status(self):
                pass
            def json(self):
                return {"keys": [self.public_jwk]}
        response = Response()
        response.public_jwk = self.public_jwk
        with patch("authlib.integrations.requests_client.OAuth2Session.fetch_token", return_value={"id_token": token}), \
             patch("requests.get", return_value=response):
            return self.auth.complete(flow=flow, state=state, code="code")

    def test_verified_maker_and_viewer_sessions(self):
        maker = self._complete(["studio-makers"])
        viewer = self._complete(["studio-viewers"])
        self.assertEqual(self.auth.role(maker), "maker")
        self.assertEqual(self.auth.role(viewer), "viewer")
        self.assertEqual(self.auth.subject(maker), "person")
        self.auth.logout(maker)
        self.assertIsNone(self.auth.subject(maker))
        self.assertIsNone(self.auth.role(maker))
        self.assertEqual(self.auth.role(viewer), "viewer")

    def test_session_last_one_hour_after_validated_sign_in(self):
        session = self._complete(["studio-makers"])
        expiry, role, subject = self.auth.sessions[session]
        self.assertEqual(role, "maker")
        self.assertAlmostEqual(expiry, time.time() + SESSION_SECONDS, delta=3)
        self.auth.sessions[session] = (time.time() - 1, role, subject)
        self.assertIsNone(self.auth.role(session))
        self.assertNotIn(session, self.auth.sessions)

    def test_denies_unsigned_roles_and_invalid_claims(self):
        for groups in ([], "studio-makers", [42], ["other"]):
            with self.subTest(groups=groups), self.assertRaises(Exception):
                self._complete(groups)
        for values in ({"audience": "other"}, {"issuer": "https://other.example/"},
                       {"nonce": "other"}, {"signing_key": rsa.generate_private_key(public_exponent=65537, key_size=2048)}):
            with self.subTest(values=values), self.assertRaises(Exception):
                self._complete(["studio-makers"], **values)

    def test_flow_is_one_use_and_expires(self):
        _, flow = self.auth.begin()
        _, state, _, _ = self.auth.flows[flow]
        with self.assertRaises(AuthenticationError):
            self.auth.complete(flow=flow, state="wrong", code="code")
        self.assertNotIn(flow, self.auth.flows)
        _, flow = self.auth.begin()
        expires, state, verifier, nonce = self.auth.flows[flow]
        self.auth.flows[flow] = (time.time() - 1, state, verifier, nonce)
        with self.assertRaises(AuthenticationError):
            self.auth.complete(flow=flow, state=state, code="code")

    def test_configured_oidc_requires_dependencies_at_startup(self):
        secret = Path(self.temp.name) / "secret"
        with patch.dict(sys.modules, {"requests": None}), self.assertRaisesRegex(ValueError, "requirements-oidc.txt"):
            OIDCAuth(issuer=self.auth.issuer, client_id="studio", client_secret_file=str(secret),
                     viewer_group="studio-viewers", maker_group="studio-makers",
                     origin="https://studio.example")


if __name__ == "__main__":
    unittest.main()
