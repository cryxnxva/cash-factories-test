from fastapi import FastAPI

app = FastAPI(
    title="Future Oracle",
    description="Cryptocurrency price forecasting service (BTC, ETH, SOL).",
    version="0.1.0",
)


@app.get("/", summary="Service info")
def root() -> dict[str, str]:
    return {"service": "Future Oracle", "status": "ok"}
