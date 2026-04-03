"""REST API routes for the gateway."""
from __future__ import annotations

from fastapi import APIRouter, Request, Form
from fastapi.responses import JSONResponse, RedirectResponse

from todero.services.email import EmailService
from todero.services.github import GitHubService
from todero.services.notion import NotionService

router = APIRouter()


def _create_service(service_type: str):
    if service_type == "email": return EmailService()
    if service_type == "github": return GitHubService()
    if service_type == "notion": return NotionService()
    return None


@router.get("/api/status")
async def api_status(request: Request):
    store = request.app.state.store
    if not store:
        return JSONResponse({"state": "locked", "vault_exists": True, "services": [], "channels": [], "scheduled_tasks_count": 0, "automation_rules_count": 0})

    services = await store.get_service_accounts()
    svc_list = [{"id": s["id"], "type": s["service_type"], "name": s["display_name"], "status": s["status"], "last_sync": s.get("last_sync_at")} for s in services]

    cm = request.app.state.channel_manager
    channels = [cm.get_status()] if cm else []

    tasks = await store.get_scheduled_tasks()
    rules = await store.get_automation_rules()

    return JSONResponse({
        "state": "unlocked" if request.app.state.phase_b_done else "locked",
        "vault_exists": True,
        "services": svc_list,
        "channels": channels,
        "scheduled_tasks_count": len(tasks),
        "automation_rules_count": len(rules),
    })


@router.post("/api/services")
async def create_service(request: Request, service_type: str = Form(...), display_name: str = Form(""), **kwargs):
    store = request.app.state.store
    vault = request.app.state.vault
    if not store or not vault:
        return RedirectResponse("/", status_code=303)

    form = await request.form()
    creds = {k: v for k, v in form.items() if k not in ("service_type", "display_name")}
    if not display_name:
        display_name = creds.get("username", creds.get("token", service_type))[:50]

    svc = _create_service(service_type)
    if not svc:
        return RedirectResponse(f"/services/connect/{service_type}?error=Unknown+service+type", status_code=303)

    ok = await svc.connect(creds)
    await svc.disconnect()
    if not ok:
        return RedirectResponse(f"/services/connect/{service_type}?error=Authentication+failed", status_code=303)

    encrypted, salt = vault.encrypt(dict(creds))
    sa_id = await store.create_service_account(service_type, display_name, encrypted, salt)

    audit = request.app.state.audit
    if audit:
        await audit.log("credential_change", f"Connected {service_type}: {display_name}", service=service_type)

    # Trigger initial sync
    pipeline = request.app.state.pipeline
    if pipeline:
        import asyncio
        asyncio.create_task(pipeline.sync_service(sa_id, full_sync=True))

    return RedirectResponse("/dashboard", status_code=303)


@router.post("/api/services/{service_id}/delete")
async def delete_service(request: Request, service_id: str):
    store = request.app.state.store
    if store:
        await store.delete_service_account(service_id)
        audit = request.app.state.audit
        if audit:
            await audit.log("credential_change", f"Disconnected service {service_id}")
    return RedirectResponse("/dashboard", status_code=303)


@router.post("/api/channels/telegram")
async def start_telegram(request: Request, bot_token: str = Form(...)):
    cm = request.app.state.channel_manager
    store = request.app.state.store
    if not cm or not store:
        return RedirectResponse("/channels", status_code=303)

    try:
        bot_username = await cm.start_telegram(bot_token)
        await store.set_config("telegram_bot_token", bot_token, is_sensitive=True)
        await store.set_config("telegram_bot_username", bot_username)

        # Wire channel into message handling
        queue = request.app.state.queue
        agent = request.app.state.agent
        task_scheduler = request.app.state.task_scheduler
        automation = request.app.state.automation

        if cm.telegram_channel and queue:
            cm.telegram_channel.on_message(queue.enqueue)
        if agent and cm.telegram_channel:
            agent.set_send_fn(cm.telegram_channel.send_message)
        if task_scheduler and cm.telegram_channel:
            task_scheduler.set_handler(agent.handle_message if agent else None, cm.telegram_channel.send_message)
        if automation and cm.telegram_channel:
            automation.set_handler(agent.handle_message if agent else None, cm.telegram_channel.send_message)

        audit = request.app.state.audit
        if audit:
            await audit.log("system_event", f"Telegram channel started: @{bot_username}")
    except Exception as e:
        pass  # Status shown on channels page

    return RedirectResponse("/channels", status_code=303)


@router.post("/api/channels/telegram/stop")
async def stop_telegram(request: Request):
    cm = request.app.state.channel_manager
    if cm:
        await cm.stop_telegram()
        audit = request.app.state.audit
        if audit:
            await audit.log("system_event", "Telegram channel stopped")
    return RedirectResponse("/channels", status_code=303)


@router.get("/api/audit")
async def api_audit(request: Request, limit: int = 50, action_type: str | None = None, since: str | None = None):
    store = request.app.state.store
    if not store:
        return JSONResponse({"entries": []})
    entries = await store.query_audit_entries(limit=limit, action_type=action_type, since=since)
    return JSONResponse({"entries": [dict(e) for e in entries]})


@router.get("/api/tasks")
async def api_tasks(request: Request):
    store = request.app.state.store
    if not store:
        return JSONResponse({"tasks": []})
    tasks = await store.get_scheduled_tasks()
    return JSONResponse({"tasks": [dict(t) for t in tasks]})


@router.get("/api/rules")
async def api_rules(request: Request):
    store = request.app.state.store
    if not store:
        return JSONResponse({"rules": []})
    rules = await store.get_automation_rules()
    return JSONResponse({"rules": [dict(r) for r in rules]})
