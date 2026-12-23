from contextlib import asynccontextmanager
import logging
from pathlib import Path

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware
from fastapi.staticfiles import StaticFiles

from app.config import settings
from app.demo.child import PREFIX as DEMO_PREFIX, is_demo_child, uploads_dir
from app.database import connect_db, close_db, create_indexes

logger = logging.getLogger(__name__)

# ── Sentry (no-op when SENTRY_DSN is empty) ───────────────────────────────────
if settings.sentry_dsn:
    import sentry_sdk
    from sentry_sdk.integrations.fastapi import FastApiIntegration
    from sentry_sdk.integrations.starlette import StarletteIntegration

    sentry_sdk.init(
        dsn=settings.sentry_dsn,
        environment=settings.app_env,
        traces_sample_rate=0.2,
        integrations=[StarletteIntegration(), FastApiIntegration()],
        send_default_pii=False,
    )
    logger.info("Sentry initialised (env=%s)", settings.app_env)
from app.routers import auth as auth_router
from app.routers import portal as portal_router
from app.routers import connectors as connectors_router
from app.routers import sync as sync_router
from app.routers import reports as reports_router
from app.routers import ai as ai_router
from app.routers import notifications as notifications_router
from app.routers import push as push_router
from app.routers import verify as verify_router
from app.routers import performance as performance_router
from app.routers import projects as projects_router
from app.routers import roles as roles_router
from app.routers import users as users_router
from app.routers import chat as chat_router
from app.routers import social as social_router
from app.routers import webhook as webhook_router
from app.routers import media as media_router
from app.routers import campaigns_write as campaigns_write_router
from app.routers import budget as budget_router
from app.routers import schedule as schedule_router
from app.routers import rules as rules_router
from app.routers import email_reports as email_reports_router
from app.routers import export as export_router
from app.routers import billing as billing_router
from app.routers import clients as clients_router
from app.routers import whitelabel as whitelabel_router
from app.routers import audit_logs as audit_logs_router
from app.routers import kpi_targets as kpi_targets_router
from app.routers import api_keys as api_keys_router
from app.routers import analytics as analytics_router
from app.routers import custom_metrics as custom_metrics_router
from app.routers import fx as fx_router
from app.routers import teams as teams_router
from app.routers import board_statuses as board_statuses_router
from app.routers import pipelines as pipelines_router
from app.routers import email_settings as email_settings_router
from app.routers import notification_prefs as notification_prefs_router
from app.routers import media_schedule as media_schedule_router
from app.routers import whatsapp as whatsapp_router
from app.routers import email_logs as email_logs_router
from app.routers import fund_requests as fund_requests_router
from app.routers import ad_reports as ad_reports_router
from app.routers import ad_flags as ad_flags_router
from app.routers import task_presets as task_presets_router
from app.routers import task_projects as task_projects_router
from app.routers import auto_approve as auto_approve_router
from app.routers import standin as standin_router
from app.routers import meta_accounts as meta_accounts_router
from app.routers import wallet as wallet_router
from app.middleware.rate_limit import RateLimitMiddleware
from app.utils.response import success_response


@asynccontextmanager
async def lifespan(app: FastAPI):
    await connect_db()
    await create_indexes()
    if is_demo_child():                 # made-up data, and none of the schedulers below
        from app.database import get_db as _demo_db
        from app.demo.seed import seed
        await seed(_demo_db())
        yield
        return
    # Task projects (the optional "Project" picker): add any seeded one missing.
    from app.database import get_db as _get_db
    from app.services.task_project_service import ensure_seed
    try:
        await ensure_seed(_get_db())
    except Exception as exc:          # never block startup on the picker list
        logger.warning("Task projects seed skipped: %s", exc)
    # Post scheduling daemon thread
    import threading
    from app.services.schedule_service import start_scheduler
    threading.Thread(target=start_scheduler, daemon=True, name="post-scheduler").start()
    logger.info("Post scheduler started")

    # Rules evaluation daemon thread (every 5 min)
    from app.services.rules_service import start_rules_evaluator
    threading.Thread(target=start_rules_evaluator, daemon=True, name="rules-evaluator").start()
    logger.info("Rules evaluator started")

    # Email report scheduler daemon thread (every 1 min)
    from app.services.email_report_service import start_email_scheduler
    threading.Thread(target=start_email_scheduler, daemon=True, name="email-scheduler").start()
    logger.info("Email scheduler started")

    # Media schedule activation daemon thread (every 60 s)
    from app.services.media_schedule_service import start_media_scheduler
    threading.Thread(target=start_media_scheduler, daemon=True, name="media-scheduler").start()
    logger.info("Media schedule scheduler started")

    # Team group daily-report daemon thread (posts at 21:00 IST)
    from app.services.group_chat_service import start_group_report_scheduler
    threading.Thread(target=start_group_report_scheduler, daemon=True, name="group-report-scheduler").start()
    logger.info("Group daily-report scheduler started")

    # Repeating tasks — creates each day's / week's / month's copies (every 60 s).
    # Safe with several workers: copies are created idempotently and the series
    # is advanced with compare-and-set (see services/recurrence.py).
    from app.services.recurrence import start_recurring_scheduler
    threading.Thread(target=start_recurring_scheduler, daemon=True, name="recurring-task-scheduler").start()
    logger.info("Recurring-task scheduler started")

    # Leaders' auto-approve: approves due submissions every 30 s. A task in THIS
    # event loop (not a thread): it approves through the request handler, whose
    # live-socket notifications belong to this loop.
    import asyncio as _asyncio
    from app.services.auto_approve_service import run_forever as _auto_run_forever
    auto_approve_task = _asyncio.create_task(_auto_run_forever(_get_db()))
    try:
        from app.services.standin_service import ensure_indexes as _standin_indexes
        await _standin_indexes(_get_db())
    except Exception as exc:
        print(f"[standin] index: {exc!r}", flush=True)

    # Fund requests: hand pending ones to finance, collect decisions (every 60 s)
    from app.services.fund_request_service import start_fund_request_worker
    threading.Thread(target=start_fund_request_worker, daemon=True, name="fund-request-worker").start()
    logger.info("Fund request worker started")

    # Ad Reports — reminds people about missing daily numbers (every 60 s).
    # Each reminder is claimed through a unique index first, so several workers
    # never send it twice (see services/ad_report_service.py).
    from app.services.ad_report_service import start_ad_report_scheduler
    threading.Thread(target=start_ad_report_scheduler, daemon=True, name="ad-report-scheduler").start()
    logger.info("Ad report reminder scheduler started")

    # Meta ad accounts — re-read from Meta every META_SYNC_MINUTES. Does nothing
    # until a Super Admin has connected Meta. Each sync is claimed atomically, so
    # several workers never call Meta twice (see services/meta_accounts_service.py).
    from app.services.meta_accounts_service import start_meta_accounts_scheduler
    threading.Thread(target=start_meta_accounts_scheduler, daemon=True, name="meta-accounts-scheduler").start()
    logger.info("Meta ad account scheduler started")
    yield
    auto_approve_task.cancel()
    await close_db()


app = FastAPI(
    title="mediaERP API",
    version="1.0.0",
    docs_url="/docs" if settings.debug else None,
    redoc_url="/redoc" if settings.debug else None,
    lifespan=lifespan,
)

app.add_middleware(
    CORSMiddleware,
    allow_origins=[o.strip() for o in settings.allowed_origins.split(",")],
    # In dev, accept any localhost / 127.0.0.1 port so the frontend works no
    # matter which port Next picks (3000/3001/…) or whether it's served from
    # localhost vs 127.0.0.1. Production origins still come from ALLOWED_ORIGINS.
    allow_origin_regex=r"https?://(localhost|127\.0\.0\.1)(:\d+)?",
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)
if is_demo_child():
    from app.demo.session import DemoGuard
    app.add_middleware(DemoGuard)
else:
    app.add_middleware(RateLimitMiddleware)
    # The demo Root's demo opens here: everything under this address goes to its own copy of this server.
    from app.demo.inside import DemoDoor
    app.mount(DEMO_PREFIX, DemoDoor())


app.include_router(auth_router.router)
# Server-to-server, from the Root portal. A shared secret, not a session.
app.include_router(portal_router.router)
app.include_router(connectors_router.router)
app.include_router(sync_router.router)
app.include_router(reports_router.router)
app.include_router(ai_router.router)
app.include_router(notifications_router.router)
app.include_router(push_router.router)
app.include_router(verify_router.router)
app.include_router(performance_router.router)
app.include_router(projects_router.router)
app.include_router(roles_router.router)
app.include_router(users_router.router)
app.include_router(chat_router.router)
app.include_router(social_router.router)
app.include_router(webhook_router.router)
app.include_router(media_router.router)
app.include_router(campaigns_write_router.router)
app.include_router(budget_router.router)
app.include_router(schedule_router.router)
app.include_router(rules_router.router)
app.include_router(email_reports_router.router)
app.include_router(export_router.router)
app.include_router(billing_router.router)
app.include_router(clients_router.router)
app.include_router(whitelabel_router.router)
app.include_router(audit_logs_router.router)
app.include_router(kpi_targets_router.router)
app.include_router(api_keys_router.router)
app.include_router(analytics_router.router)
app.include_router(custom_metrics_router.router)
app.include_router(fx_router.router)
app.include_router(teams_router.router)
app.include_router(board_statuses_router.router)
app.include_router(pipelines_router.router)
app.include_router(email_settings_router.router)
app.include_router(notification_prefs_router.router)
app.include_router(media_schedule_router.router)
app.include_router(whatsapp_router.router)
app.include_router(email_logs_router.router)
app.include_router(fund_requests_router.router)
app.include_router(ad_reports_router.router)
app.include_router(ad_flags_router.router)
app.include_router(task_presets_router.router)
app.include_router(task_projects_router.router)
app.include_router(auto_approve_router.router)
app.include_router(standin_router.router)
app.include_router(meta_accounts_router.router)
# My Wallet, from the HRMS (2026-11-04) — everyone's own.
app.include_router(wallet_router.router)

# Serve uploaded files at /uploads/<filename>
# These are publicly reachable via ngrok so Instagram can fetch images.
_UPLOADS_DIR = uploads_dir()
app.mount("/uploads", StaticFiles(directory=str(_UPLOADS_DIR)), name="uploads")


@app.get("/api/v1/health", tags=["health"])
async def health():
    return success_response(
        data={"env": settings.app_env, "version": "1.0.0"},
        message="API is healthy",
    )
