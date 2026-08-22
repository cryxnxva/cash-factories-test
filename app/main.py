from contextlib import asynccontextmanager

from fastapi import FastAPI
from loguru import logger

from app.api.routes import accuracy, coins, health, news
from app.jobs.scheduler import build_scheduler
from app.logging_config import configure_logging
from app.middleware import RequestContextMiddleware
from app.web.routes import router as web_router

configure_logging()


@asynccontextmanager
async def lifespan(app: FastAPI):
    scheduler = build_scheduler()
    logger.info("starting scheduler: {}", sorted(job.id for job in scheduler.get_jobs()))
    scheduler.start()
    try:
        yield
    finally:
        scheduler.shutdown(wait=False)
        logger.info("scheduler stopped")


app = FastAPI(
    title="Future Oracle",
    description="Cryptocurrency price forecasting service (BTC, ETH, SOL).",
    version="0.1.0",
    lifespan=lifespan,
)
app.add_middleware(RequestContextMiddleware)
app.include_router(health.router)
app.include_router(coins.router)
app.include_router(news.router)
app.include_router(accuracy.router)
app.include_router(web_router)
# NOTE: GET / is served by the web router (dashboard page)
