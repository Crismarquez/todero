"""HTML page routes for the gateway web UI."""
from __future__ import annotations

from fastapi import APIRouter, Request, Form
from fastapi.responses import HTMLResponse, RedirectResponse

from todero import config
from todero.gateway.app import templates
from todero.gateway.auth import create_session, verify_session, _SESSION_COOKIE
from todero.vault.credentials import Vault

router = APIRouter()


def _vault_exists() -> bool:
    return (config.DATA_DIR / "vault_verify.bin").exists()


@router.get("/", response_class=HTMLResponse)
async def index(request: Request):
    if not _vault_exists():
        return RedirectResponse("/setup", status_code=303)
    if not request.app.state.phase_b_done:
        return RedirectResponse("/unlock", status_code=303)
    if not verify_session(request):
        return RedirectResponse("/unlock", status_code=303)
    return RedirectResponse("/dashboard", status_code=303)


@router.get("/setup", response_class=HTMLResponse)
async def setup_page(request: Request):
    if _vault_exists():
        return RedirectResponse("/unlock", status_code=303)
    return templates.TemplateResponse(request, "setup.html", {"error": None})


@router.post("/setup")
async def setup_submit(request: Request, password: str = Form(...), confirm: str = Form(...)):
    if _vault_exists():
        return RedirectResponse("/unlock", status_code=303)
    if password != confirm:
        return templates.TemplateResponse(request, "setup.html", {"error": "Passwords do not match"})
    if len(password) < 8:
        return templates.TemplateResponse(request, "setup.html", {"error": "Password must be at least 8 characters"})

    config.ensure_data_dirs()
    vault = Vault(password)
    vault.verify_password(config.VAULT_SALT_PATH)  # Creates verification token

    # Boot Phase B
    if request.app.state.boot_phase_b:
        await request.app.state.boot_phase_b(password)

    sid = create_session()
    response = RedirectResponse("/dashboard", status_code=303)
    response.set_cookie(_SESSION_COOKIE, sid, httponly=True, samesite="strict")
    return response


@router.get("/unlock", response_class=HTMLResponse)
async def unlock_page(request: Request):
    if not _vault_exists():
        return RedirectResponse("/setup", status_code=303)
    if request.app.state.phase_b_done and verify_session(request):
        return RedirectResponse("/dashboard", status_code=303)
    return templates.TemplateResponse(request, "unlock.html", {"error": None})


@router.post("/unlock")
async def unlock_submit(request: Request, password: str = Form(...)):
    vault = Vault(password)
    if not vault.verify_password(config.VAULT_SALT_PATH):
        return templates.TemplateResponse(request, "unlock.html", {"error": "Incorrect master password"})

    if not request.app.state.phase_b_done:
        if request.app.state.boot_phase_b:
            await request.app.state.boot_phase_b(password)

    sid = create_session()
    response = RedirectResponse("/dashboard", status_code=303)
    response.set_cookie(_SESSION_COOKIE, sid, httponly=True, samesite="strict")
    return response


@router.get("/dashboard", response_class=HTMLResponse)
async def dashboard(request: Request):
    store = request.app.state.store
    if not store:
        return RedirectResponse("/", status_code=303)

    services = await store.get_service_accounts()
    svc_list = [{"type": s["service_type"], "name": s["display_name"], "status": s["status"]} for s in services]

    cm = request.app.state.channel_manager
    channel = cm.get_status() if cm else {"type": "telegram", "status": "not_configured", "bot_username": "", "configured": False}

    tasks = await store.get_scheduled_tasks()
    rules = await store.get_automation_rules()
    audit = await store.query_audit_entries(limit=20)

    return templates.TemplateResponse(request, "dashboard.html", {
        "session_active": True,
        "services": svc_list,
        "channel": channel,
        "tasks": [dict(t) for t in tasks],
        "rules": [dict(r) for r in rules],
        "audit": [dict(e) for e in audit],
        "flash_message": None,
        "flash_type": None,
    })


@router.get("/services/connect/{service_type}", response_class=HTMLResponse)
async def connect_service_page(request: Request, service_type: str):
    return templates.TemplateResponse(request, "connect.html", {
        "session_active": True,
        "service_type": service_type,
        "has_github_oauth": bool(config.GITHUB_CLIENT_ID),
        "has_notion_oauth": bool(config.NOTION_CLIENT_ID),
        "error": None,
        "flash_message": None,
        "flash_type": None,
    })


@router.get("/channels", response_class=HTMLResponse)
async def channels_page(request: Request):
    cm = request.app.state.channel_manager
    channel = cm.get_status() if cm else {"type": "telegram", "status": "not_configured", "bot_username": "", "configured": False}
    return templates.TemplateResponse(request, "channels.html", {
        "session_active": True,
        "channel": channel,
        "flash_message": None,
        "flash_type": None,
    })
