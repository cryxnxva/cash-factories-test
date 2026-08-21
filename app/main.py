from fastapi import FastAPI

from app.logging_config import configure_logging
from app.middleware import RequestContextMiddleware

configure_logging()

app = FastAPI(
    title="Future Oracle",
    description="Cryptocurrency price forecasting service (BTC, ETH, SOL).",
    version="0.1.0",
)
app.add_middleware(RequestContextMiddleware)


@app.get("/", summary="Service info")
def root() -> dict[str, str]:
    return {"service": "Future Oracle", "status": "ok"}
