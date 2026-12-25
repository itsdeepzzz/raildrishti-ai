from __future__ import annotations

from datetime import datetime, timezone
import json
import os
from pathlib import Path
from typing import Any

from fastapi import FastAPI, Header, HTTPException, WebSocket, WebSocketDisconnect
from fastapi.middleware.cors import CORSMiddleware
from pydantic import BaseModel, Field

app = FastAPI(title="RAILDRISHTI AI API", version="1.0.0")
app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_methods=["*"],
    allow_headers=["*"],
)

DATA_PATH = Path(__file__).parent / "data" / "corridors.json"
INGEST_API_KEY = os.getenv("INGEST_API_KEY", "dev-ingest-key")
clients: set[WebSocket] = set()


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def load_corridors() -> list[dict[str, Any]]:
    if not DATA_PATH.exists():
        return []
    raw = json.loads(DATA_PATH.read_text(encoding="utf-8"))
    return raw.get("corridors", []) if isinstance(raw, dict) else raw


def save_corridors(corridors: list[dict[str, Any]]) -> None:
    DATA_PATH.parent.mkdir(parents=True, exist_ok=True)
    DATA_PATH.write_text(
        json.dumps({"corridors": corridors}, indent=2),
        encoding="utf-8",
    )


def build_brief(c: dict[str, Any]) -> dict[str, Any]:
    """Read-only tool payload for AI maintenance assistant (zero hallucinated values)."""
    diagnosis = c.get("diagnosis", "SENSOR_MALFUNCTION")
    return {
        "corridor": c["name"],
        "zone": c["zone"],
        "km_post": c["km_post"],
        "diagnosis": diagnosis,
        "risk_score": c.get("risk_score"),
        "uncertainty": c.get("uncertainty", "high"),
        "recommended_action": (
            "Immediate geotechnical site visit + speed-restriction review."
            if diagnosis == "INFRASTRUCTURE_ANOMALY"
            else "Replace/check moisture probe cabling."
            if diagnosis == "SENSOR_MALFUNCTION"
            else "Continue automated monitoring; no manual dispatch needed."
        ),
        "evidence": c.get("telemetry", {}),
    }


class TelemetryIngest(BaseModel):
    corridor_id: str = Field(..., min_length=2, max_length=32)
    device_id: str = Field(default="esp32-wokwi-01", max_length=64)
    rainfall_mm_hr: float | None = Field(default=None, ge=0, le=500)
    soil_moisture_pct: float | None = Field(default=None, ge=0, le=100)
    tilt_deg: float | None = Field(default=None, ge=-45, le=45)
    drainage_health_pct: float | None = Field(default=85.0, ge=0, le=100)


@app.get("/")
def root() -> dict[str, str]:
    return {"service": "RAILDRISHTI AI", "status": "running"}


@app.get("/health")
def health() -> dict[str, Any]:
    return {"ok": True, "corridors": len(load_corridors()), "time": _now_iso()}


@app.get("/api/corridors")
def get_corridors() -> dict[str, Any]:
    return {"corridors": load_corridors()}


@app.get("/api/corridors/{corridor_id}/brief")
def get_inspector_brief(corridor_id: str) -> dict[str, Any]:
    for c in load_corridors():
        if c["id"] == corridor_id:
            return build_brief(c)
    return {"error": "Corridor not found"}


@app.post("/api/ingest")
async def ingest_telemetry(
    payload: TelemetryIngest,
    x_api_key: str | None = Header(default=None),
) -> dict[str, Any]:
    if INGEST_API_KEY and x_api_key != INGEST_API_KEY:
        raise HTTPException(status_code=401, detail="Invalid or missing X-API-Key")

    corridors = load_corridors()
    cid = payload.corridor_id.upper()

    if payload.soil_moisture_pct is None or payload.tilt_deg is None:
        status = "SENSOR_FAULT"
        diagnosis = "SENSOR_MALFUNCTION"
        risk_score: int | None = None
        uncertainty = "fault-isolated"
    else:
        rain = payload.rainfall_mm_hr or 0.0
        moist = payload.soil_moisture_pct
        tilt = abs(payload.tilt_deg)
        drain = payload.drainage_health_pct if payload.drainage_health_pct is not None else 85.0
        corroborated = (tilt >= 1.2 and moist >= 75.0) or (tilt >= 2.0) or (moist >= 90.0 and drain < 45.0)
        raw_risk = int(round(0.35 * min(100.0, tilt * 45.0) + 0.30 * moist + 0.20 * (100.0 - drain) + 0.15 * min(100.0, rain)))
        risk_score = max(4, min(99, raw_risk))
        if not corroborated and risk_score >= 75:
            risk_score = 68
        status = "CRITICAL_WATCH" if risk_score >= 38 else "NORMAL_RAIN"
        diagnosis = "INFRASTRUCTURE_ANOMALY" if risk_score >= 38 else "ENVIRONMENTAL_CHANGE"
        uncertainty = "corroborated" if corroborated else "single-axis"

    target = next((c for c in corridors if str(c.get("id", "")).upper() == cid), None)
    record = {
        **(target or {"id": cid, "zone": "NFR", "name": cid, "km_post": "KM 00.0"}),
        "id": cid,
        "device_id": payload.device_id,
        "status": status,
        "diagnosis": diagnosis,
        "risk_score": risk_score,
        "uncertainty": uncertainty,
        "telemetry": {
            "rainfall_mm_hr": payload.rainfall_mm_hr,
            "soil_moisture_pct": payload.soil_moisture_pct,
            "tilt_deg": payload.tilt_deg,
            "drainage_health_pct": payload.drainage_health_pct,
        },
        "updated_at": _now_iso(),
    }

    if target is None:
        corridors.append(record)
    else:
        corridors = [record if str(c.get("id", "")).upper() == cid else c for c in corridors]

    save_corridors(corridors)
    brief = build_brief(record)

    stale: list[WebSocket] = []
    for ws in clients:
        try:
            await ws.send_json({"type": "telemetry_update", "corridor": record, "brief": brief})
        except Exception:
            stale.append(ws)
    for ws in stale:
        clients.discard(ws)

    return {"ok": True, "corridor": record, "brief": brief}


@app.websocket("/ws/telemetry")
async def ws_telemetry(ws: WebSocket) -> None:
    await ws.accept()
    clients.add(ws)
    try:
        await ws.send_json({"type": "snapshot", "corridors": load_corridors()})
        while True:
            await ws.receive_text()
    except WebSocketDisconnect:
        clients.discard(ws)