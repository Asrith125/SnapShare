"""Supabase Auth REST + JWKS JWT claims verification client."""

from __future__ import annotations

import time
from typing import Any

import jwt
import requests


class SupabaseAuthError(RuntimeError):
    """Raised when Supabase Auth rejects a sign-in, sign-up, or token operation."""

    def __init__(self, message: str, status_code: int = 400) -> None:
        super().__init__(message)
        self.message = message
        self.status_code = status_code


class TokenExpiredError(Exception):
    """Raised when an access token is expired and may be refreshed."""


def _extract_error_message(resp: requests.Response, fallback: str) -> str:
    try:
        data = resp.json()
        for key in ("msg", "error_description", "message", "error"):
            val = data.get(key)
            if isinstance(val, str) and val.strip():
                return val.strip()
    except Exception:
        pass
    return fallback


class SupabaseAuthClient:
    """Server-side client for Supabase Auth + local JWKS JWT verification (get_claims)."""

    def __init__(
        self,
        supabase_url: str,
        publishable_key: str,
        service_role_key: str = "",
        timeout: int = 15,
    ) -> None:
        self.base_url = supabase_url.rstrip("/")
        self.publishable_key = publishable_key.strip()
        self.service_role_key = service_role_key.strip()
        self.timeout = timeout
        self.issuer = f"{self.base_url}/auth/v1"
        self.jwks_url = f"{self.issuer}/.well-known/jwks.json"
        self._jwk_client = jwt.PyJWKClient(
            self.jwks_url,
            cache_keys=True,
            lifespan=300,
            timeout=timeout,
        )

    def _headers(self, bearer: str | None = None, use_service: bool = False) -> dict[str, str]:
        key = self.service_role_key if use_service and self.service_role_key else self.publishable_key
        headers = {
            "apikey": key,
            "Content-Type": "application/json",
        }
        if bearer:
            headers["Authorization"] = f"Bearer {bearer}"
        elif use_service and self.service_role_key:
            headers["Authorization"] = f"Bearer {self.service_role_key}"
        return headers

    def get_claims(self, access_token: str) -> dict[str, Any] | None:
        """Verify JWT via JWKS (or /auth/v1/user for legacy HS256) and return verified claims.

        Raises TokenExpiredError if the token signature was valid/known but expired.
        """
        if not access_token or "." not in access_token:
            return None
        try:
            header = jwt.get_unverified_header(access_token)
        except jwt.InvalidTokenError:
            return None

        alg = str(header.get("alg") or "")
        if alg.startswith("HS"):
            # Symmetric HS256 fallback: validate via Auth server /auth/v1/user
            try:
                unverified = jwt.decode(
                    access_token,
                    options={"verify_signature": False, "verify_exp": False},
                )
                exp = unverified.get("exp")
                if exp is not None and float(exp) <= time.time():
                    raise TokenExpiredError()
            except TokenExpiredError:
                raise
            except Exception:
                pass
            user = self.get_user(access_token)
            if not user:
                return None
            return {
                "sub": user.get("id", ""),
                "email": user.get("email", ""),
                "role": user.get("role", "authenticated"),
                "app_metadata": user.get("app_metadata") or {},
            }

        try:
            signing_key = self._jwk_client.get_signing_key_from_jwt(access_token)
            claims = jwt.decode(
                access_token,
                signing_key.key,
                algorithms=["ES256", "RS256", "EdDSA"],
                audience="authenticated",
                issuer=self.issuer,
                options={"require": ["exp", "sub"]},
            )
            return dict(claims)
        except jwt.ExpiredSignatureError as exc:
            raise TokenExpiredError() from exc
        except (jwt.InvalidTokenError, jwt.PyJWKClientError, Exception):
            return None

    def sign_in_with_password(self, email: str, password: str) -> dict[str, Any]:
        resp = requests.post(
            f"{self.issuer}/token",
            params={"grant_type": "password"},
            headers=self._headers(),
            json={"email": email.strip().lower(), "password": password},
            timeout=self.timeout,
        )
        if resp.status_code != 200:
            raise SupabaseAuthError(
                _extract_error_message(resp, "Invalid email or password."),
                status_code=401 if resp.status_code in (400, 401) else resp.status_code,
            )
        return resp.json()

    def sign_up(
        self,
        email: str,
        password: str,
        name: str = "",
        email_redirect_to: str = "",
    ) -> dict[str, Any]:
        payload: dict[str, Any] = {
            "email": email.strip().lower(),
            "password": password,
            "data": {"name": name.strip() or "Studio Photographer"},
        }
        params = {"redirect_to": email_redirect_to} if email_redirect_to else None
        resp = requests.post(
            f"{self.issuer}/signup",
            params=params,
            headers=self._headers(),
            json=payload,
            timeout=self.timeout,
        )
        if resp.status_code not in (200, 201):
            raise SupabaseAuthError(
                _extract_error_message(resp, "Could not create Supabase account."),
                status_code=resp.status_code,
            )
        return resp.json()

    def admin_create_user(self, email: str, password: str, name: str = "") -> dict[str, Any]:
        """Create a pre-confirmed Supabase Auth user using service_role_key."""
        if not self.service_role_key:
            raise SupabaseAuthError("Service role key is not configured.", status_code=500)
        resp = requests.post(
            f"{self.issuer}/admin/users",
            headers=self._headers(use_service=True),
            json={
                "email": email.strip().lower(),
                "password": password,
                "email_confirm": True,
                "user_metadata": {"name": name.strip() or "Studio Photographer"},
            },
            timeout=self.timeout,
        )
        if resp.status_code not in (200, 201):
            raise SupabaseAuthError(
                _extract_error_message(resp, "Could not provision Supabase Auth user."),
                status_code=resp.status_code,
            )
        return resp.json()

    def refresh_session(self, refresh_token: str) -> dict[str, Any] | None:
        if not refresh_token:
            return None
        try:
            resp = requests.post(
                f"{self.issuer}/token",
                params={"grant_type": "refresh_token"},
                headers=self._headers(),
                json={"refresh_token": refresh_token},
                timeout=self.timeout,
            )
            if resp.status_code != 200:
                return None
            return resp.json()
        except Exception:
            return None

    def get_user(self, access_token: str) -> dict[str, Any] | None:
        if not access_token:
            return None
        try:
            resp = requests.get(
                f"{self.issuer}/user",
                headers=self._headers(bearer=access_token),
                timeout=self.timeout,
            )
            if resp.status_code != 200:
                return None
            return resp.json()
        except Exception:
            return None

    def exchange_pkce_code(self, auth_code: str, code_verifier: str = "") -> dict[str, Any]:
        body: dict[str, Any] = {"auth_code": auth_code}
        if code_verifier:
            body["code_verifier"] = code_verifier
        resp = requests.post(
            f"{self.issuer}/token",
            params={"grant_type": "pkce"},
            headers=self._headers(),
            json=body,
            timeout=self.timeout,
        )
        if resp.status_code != 200:
            raise SupabaseAuthError(
                _extract_error_message(resp, "Could not verify Supabase login code."),
                status_code=resp.status_code,
            )
        return resp.json()

    def send_password_recovery(self, email: str, redirect_to: str = "") -> None:
        params = {"redirect_to": redirect_to} if redirect_to else None
        resp = requests.post(
            f"{self.issuer}/recover",
            params=params,
            headers=self._headers(),
            json={"email": email.strip().lower()},
            timeout=self.timeout,
        )
        if resp.status_code not in (200, 204):
            raise SupabaseAuthError(
                _extract_error_message(resp, "Could not send password recovery email."),
                status_code=resp.status_code,
            )

    def update_password(self, access_token: str, new_password: str) -> dict[str, Any]:
        resp = requests.put(
            f"{self.issuer}/user",
            headers=self._headers(bearer=access_token),
            json={"password": new_password},
            timeout=self.timeout,
        )
        if resp.status_code != 200:
            raise SupabaseAuthError(
                _extract_error_message(resp, "Could not update Supabase password."),
                status_code=resp.status_code,
            )
        return resp.json()

    def sign_out(self, access_token: str) -> None:
        if not access_token:
            return
        try:
            requests.post(
                f"{self.issuer}/logout",
                headers=self._headers(bearer=access_token),
                timeout=self.timeout,
            )
        except Exception:
            pass
