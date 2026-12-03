"""Server-side OpenID Connect sessions for a single Enmesh Studio instance."""

from __future__ import annotations

import secrets
import threading
import time
from http.cookies import SimpleCookie
from importlib import import_module
from pathlib import Path
from urllib.parse import urlsplit

SESSION_COOKIE = "__Host-enmesh-session"
FLOW_COOKIE = "__Host-enmesh-flow"
SESSION_SECONDS = 60 * 60
FLOW_SECONDS = 5 * 60


class AuthenticationError(Exception):
    pass


def _https_url(value: str) -> bool:
    parsed = urlsplit(value)
    return parsed.scheme == "https" and bool(parsed.hostname) and not parsed.username and not parsed.password and not parsed.fragment


def cookie_value(raw: str, name: str) -> str | None:
    if len(raw) > 4096:
        return None
    try:
        cookies = SimpleCookie()
        cookies.load(raw)
        return cookies[name].value if name in cookies else None
    except Exception:
        return None


def set_cookie(name: str, value: str, seconds: int) -> str:
    return f"{name}={value}; Path=/; HttpOnly; Secure; SameSite=Lax; Max-Age={seconds}"


class OIDCAuth:
    def __init__(self, *, issuer: str, client_id: str, client_secret_file: str,
                 viewer_group: str, maker_group: str, origin: str):
        try:
            for module in ("requests", "authlib.integrations.requests_client", "authlib.oidc.core", "joserfc.jwt"):
                import_module(module)
        except ImportError as exc:
            raise ValueError("Install requirements-oidc.txt before enabling OIDC") from exc
        if not _https_url(issuer) or urlsplit(issuer).query or not origin.startswith("https://"):
            raise ValueError("OIDC requires an HTTPS issuer and public origin")
        if not client_id or not viewer_group or not maker_group or viewer_group == maker_group:
            raise ValueError("OIDC requires a client ID and distinct role groups")
        self.issuer = issuer
        self.client_id = client_id
        self.client_secret = Path(client_secret_file).read_text(encoding="utf-8").strip()
        if not self.client_secret:
            raise ValueError("OIDC client secret is empty")
        self.viewer_group = viewer_group
        self.maker_group = maker_group
        self.origin = origin
        self.callback = origin + "/auth/callback"
        self.lock = threading.RLock()
        self.flows: dict[str, tuple[float, str, str, str]] = {}
        self.sessions: dict[str, tuple[float, str, str]] = {}
        self._metadata: dict | None = None

    def _metadata_for_provider(self) -> dict:
        import requests

        if self._metadata is not None:
            return self._metadata
        location = self.issuer.rstrip("/") + "/.well-known/openid-configuration"
        response = requests.get(location, timeout=5)
        response.raise_for_status()
        document = response.json()
        if document.get("issuer") != self.issuer:
            raise AuthenticationError("OIDC issuer does not match")
        for key in ("authorization_endpoint", "token_endpoint", "jwks_uri"):
            if not _https_url(document.get(key, "")):
                raise AuthenticationError("OIDC provider metadata is invalid")
        self._metadata = document
        return document

    def _client(self, *, state: str | None = None):
        from authlib.integrations.requests_client import OAuth2Session

        return OAuth2Session(self.client_id, self.client_secret, scope="openid profile groups",
                             redirect_uri=self.callback, state=state, code_challenge_method="S256")

    def begin(self) -> tuple[str, str]:
        metadata = self._metadata_for_provider()
        verifier = secrets.token_urlsafe(48)
        nonce = secrets.token_urlsafe(32)
        client = self._client()
        url, state = client.create_authorization_url(metadata["authorization_endpoint"],
                                                      code_verifier=verifier, nonce=nonce)
        flow = secrets.token_urlsafe(32)
        now = time.time()
        with self.lock:
            self.flows = {key: value for key, value in self.flows.items() if value[0] > now}
            if len(self.flows) >= 512:
                raise AuthenticationError("Too many sign-in attempts")
            self.flows[flow] = (now + FLOW_SECONDS, state, verifier, nonce)
        return url, flow

    def complete(self, *, flow: str | None, state: str | None, code: str | None) -> str:
        import requests
        from authlib.oidc.core import CodeIDToken
        from joserfc import jwt
        from joserfc.jwk import KeySet

        now = time.time()
        with self.lock:
            transaction = self.flows.pop(flow or "", None)
        if not transaction or transaction[0] <= now or not state or not secrets.compare_digest(transaction[1], state) or not code:
            raise AuthenticationError("Sign-in request expired or does not match")
        _, _, verifier, nonce = transaction
        metadata = self._metadata_for_provider()
        client = self._client(state=state)
        token = client.fetch_token(metadata["token_endpoint"], code=code, code_verifier=verifier,
                                   state=state, timeout=5)
        if not token.get("id_token"):
            raise AuthenticationError("Provider did not return an ID token")
        jwks_response = requests.get(metadata["jwks_uri"], timeout=5)
        jwks_response.raise_for_status()
        decoded = jwt.decode(token["id_token"], key=KeySet.import_key_set(jwks_response.json()),
                             algorithms=["RS256"])
        claims = CodeIDToken(
            decoded.claims, decoded.header,
            {"iss": {"essential": True, "value": self.issuer},
             "aud": {"essential": True, "value": self.client_id}},
            {"nonce": nonce, "client_id": self.client_id,
             "access_token": token.get("access_token")})
        claims.validate()
        groups = claims.get("groups")
        if not isinstance(groups, list) or any(not isinstance(group, str) for group in groups):
            raise AuthenticationError("Provider did not supply valid role groups")
        if self.maker_group in groups:
            role = "maker"
        elif self.viewer_group in groups:
            role = "viewer"
        else:
            raise AuthenticationError("Account has no Enmesh Studio role")
        signed_in_at = time.time()
        if float(claims["exp"]) <= signed_in_at:
            raise AuthenticationError("ID token expired")
        expiry = signed_in_at + SESSION_SECONDS
        session = secrets.token_urlsafe(32)
        with self.lock:
            self.sessions = {key: value for key, value in self.sessions.items() if value[0] > now}
            if len(self.sessions) >= 512:
                raise AuthenticationError("Too many active sessions")
            self.sessions[session] = (expiry, role, claims["sub"])
        return session

    def role(self, session: str | None) -> str | None:
        if not session:
            return None
        with self.lock:
            row = self.sessions.get(session)
            if row and row[0] > time.time():
                return row[1]
            self.sessions.pop(session, None)
        return None

    def subject(self, session: str | None) -> str | None:
        with self.lock:
            row = self.sessions.get(session or "")
            return row[2] if row and row[0] > time.time() else None

    def logout(self, session: str | None) -> None:
        if session:
            with self.lock:
                self.sessions.pop(session, None)
