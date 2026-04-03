"""OAuth routes for service connection via the gateway."""
from __future__ import annotations

import secrets
import time
from urllib.parse import urlencode

from fastapi import APIRouter, Request
from fastapi.responses import RedirectResponse

from todero import config

router = APIRouter()

# In-memory OAuth state storage (5-min TTL)
_oauth_states: dict[str, dict] = {}


def _cleanup_states():
    now = time.time()
    expired = [k for k, v in _oauth_states.items() if now - v["created"] > 300]
    for k in expired:
        _oauth_states.pop(k, None)


def _gateway_url(request: Request) -> str:
    return f"http://localhost:{config.GATEWAY_PORT}"


@router.get("/api/oauth/{provider}/start")
async def oauth_start(request: Request, provider: str):
    _cleanup_states()
    state = secrets.token_urlsafe(16)
    base = _gateway_url(request)
    redirect_uri = f"{base}/oauth/{provider}/callback"
    _oauth_states[state] = {"provider": provider, "created": time.time(), "redirect_uri": redirect_uri}

    if provider == "gmail":
        scopes = "https://mail.google.com/ https://www.googleapis.com/auth/gmail.readonly https://www.googleapis.com/auth/gmail.send openid email"
        params = {
            "client_id": config.GOOGLE_CLIENT_ID,
            "redirect_uri": redirect_uri,
            "response_type": "code",
            "scope": scopes,
            "access_type": "offline",
            "prompt": "consent",
            "state": state,
        }
        return RedirectResponse(f"https://accounts.google.com/o/oauth2/v2/auth?{urlencode(params)}")

    elif provider == "github":
        params = {
            "client_id": config.GITHUB_CLIENT_ID,
            "redirect_uri": redirect_uri,
            "scope": "repo read:user",
            "state": state,
        }
        return RedirectResponse(f"https://github.com/login/oauth/authorize?{urlencode(params)}")

    elif provider == "notion":
        params = {
            "client_id": config.NOTION_CLIENT_ID,
            "redirect_uri": redirect_uri,
            "response_type": "code",
            "owner": "user",
            "state": state,
        }
        return RedirectResponse(f"https://api.notion.com/v1/oauth/authorize?{urlencode(params)}")

    return RedirectResponse("/dashboard", status_code=303)


@router.get("/oauth/{provider}/callback")
async def oauth_callback(request: Request, provider: str, code: str = "", state: str = "", error: str = ""):
    if error:
        return RedirectResponse("/dashboard", status_code=303)

    stored = _oauth_states.pop(state, None)
    if not stored or stored["provider"] != provider:
        return RedirectResponse("/dashboard", status_code=303)

    redirect_uri = stored["redirect_uri"]
    store = request.app.state.store
    vault = request.app.state.vault
    if not store or not vault:
        return RedirectResponse("/dashboard", status_code=303)

    import httpx

    try:
        if provider == "gmail":
            async with httpx.AsyncClient() as client:
                resp = await client.post("https://oauth2.googleapis.com/token", data={
                    "code": code, "client_id": config.GOOGLE_CLIENT_ID,
                    "client_secret": config.GOOGLE_CLIENT_SECRET,
                    "redirect_uri": redirect_uri, "grant_type": "authorization_code",
                })
                tokens = resp.json()
                email = ""
                try:
                    info = await client.get("https://www.googleapis.com/oauth2/v3/userinfo",
                                           headers={"Authorization": f"Bearer {tokens['access_token']}"})
                    email = info.json().get("email", "")
                except Exception:
                    pass

            creds = {
                "access_token": tokens["access_token"],
                "refresh_token": tokens.get("refresh_token", ""),
                "client_id": config.GOOGLE_CLIENT_ID,
                "client_secret": config.GOOGLE_CLIENT_SECRET,
                "email": email, "username": email,
                "imap_host": "imap.gmail.com", "imap_port": 993,
                "smtp_host": "smtp.gmail.com", "smtp_port": 587,
            }
            encrypted, salt = vault.encrypt(creds)
            await store.create_service_account("email", email or "Gmail", encrypted, salt)

        elif provider == "github":
            async with httpx.AsyncClient() as client:
                resp = await client.post("https://github.com/login/oauth/access_token",
                                        headers={"Accept": "application/json"},
                                        data={"client_id": config.GITHUB_CLIENT_ID,
                                              "client_secret": config.GITHUB_CLIENT_SECRET,
                                              "code": code, "redirect_uri": redirect_uri})
                data = resp.json()
                token = data.get("access_token", "")
                username = ""
                try:
                    user = await client.get("https://api.github.com/user",
                                           headers={"Authorization": f"Bearer {token}"})
                    username = user.json().get("login", "")
                except Exception:
                    pass

            creds = {"token": token, "username": username}
            encrypted, salt = vault.encrypt(creds)
            await store.create_service_account("github", username or "GitHub", encrypted, salt)

        elif provider == "notion":
            import base64
            cred_b64 = base64.b64encode(f"{config.NOTION_CLIENT_ID}:{config.NOTION_CLIENT_SECRET}".encode()).decode()
            import json
            async with httpx.AsyncClient() as client:
                resp = await client.post("https://api.notion.com/v1/oauth/token",
                                        headers={"Authorization": f"Basic {cred_b64}", "Content-Type": "application/json"},
                                        content=json.dumps({"grant_type": "authorization_code", "code": code, "redirect_uri": redirect_uri}))
                data = resp.json()

            creds = {"api_key": data["access_token"], "workspace_id": data.get("workspace_id", "")}
            encrypted, salt = vault.encrypt(creds)
            await store.create_service_account("notion", data.get("workspace_name", "Notion"), encrypted, salt)

        audit = request.app.state.audit
        if audit:
            await audit.log("credential_change", f"OAuth connected: {provider}", service=provider)

    except Exception:
        pass  # Errors handled gracefully — redirect to dashboard

    return RedirectResponse("/dashboard", status_code=303)
