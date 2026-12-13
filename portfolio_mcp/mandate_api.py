from datetime import date

from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import JSONResponse
from pydantic import BaseModel, ConfigDict, Field, StrictBool, StrictInt

from portfolio_mcp.database import Database
from portfolio_mcp.mandate_runs import MandateRunner
from portfolio_mcp.mandates import MandateError, MandateService, MandateTerms
from portfolio_mcp.pilot_schedules import PilotScheduleStore
from portfolio_mcp.risk_state import (
    MARKET_TIME_ZONE,
    RiskLimitsError,
    replace_risk_limits,
    risk_limits_dict,
)


class _Strict(BaseModel):
    model_config = ConfigDict(extra="forbid")


class UpdateRiskLimitsRequest(_Strict):
    max_position_weight: str | None
    max_daily_loss_pct: str | None
    max_drawdown_pct: str | None
    version: StrictInt = Field(ge=0)


class MandateTermsRequest(_Strict):
    allowed_symbols: list[str]
    max_position_weight: str
    max_daily_notional_usd: str
    max_daily_orders: StrictInt
    max_daily_loss_pct: str
    max_drawdown_pct: str
    market_hours_only: StrictBool
    enabled: StrictBool

    def terms(self) -> MandateTerms:
        return MandateTerms(
            **self.model_dump(include=set(MandateTerms.__dataclass_fields__))
        )


class CreateMandateRequest(MandateTermsRequest):
    strategy_id: str
    account_id: str
    strategy_revision: StrictInt | None = Field(default=None, ge=1)


class UpdateMandateRequest(MandateTermsRequest):
    version: StrictInt = Field(ge=1)
    strategy_revision: StrictInt | None = Field(default=None, ge=1)


class MandateRunRequest(_Strict):
    run_id: str
    target_weights: dict[str, str]


class PilotScheduleRequest(_Strict):
    strategy_revision: StrictInt
    mandate_id: str
    trading_date: date


def register_mandate_routes(
    app: FastAPI, database: Database, mandates: MandateService, runner: MandateRunner
) -> None:
    """Owner-only routes: none is in the bot-token allowlist."""
    pilots = PilotScheduleStore(database)

    @app.get("/api/risk/limits")
    async def get_risk_limits() -> dict[str, object]:
        return {"limits": risk_limits_dict(database)}

    @app.put("/api/risk/limits")
    async def update_risk_limits(request: UpdateRiskLimitsRequest) -> dict[str, object]:
        replace_risk_limits(database, **request.model_dump())
        return {"limits": risk_limits_dict(database)}

    @app.get("/api/mandates")
    async def list_mandates() -> dict[str, object]:
        return {"mandates": [mandate.to_dict() for mandate in mandates.list()]}

    @app.post("/api/mandates")
    async def create_mandate(request: CreateMandateRequest) -> dict[str, object]:
        mandate = mandates.create(
            request.strategy_id,
            request.account_id,
            request.terms(),
            request.strategy_revision,
        )
        return {"mandate": mandate.to_dict()}

    @app.get("/api/mandates/{mandate_id}")
    async def get_mandate(mandate_id: str) -> dict[str, object]:
        mandate = mandates.get(mandate_id)
        if mandate is None:
            raise HTTPException(status_code=404, detail="Mandate not found")
        return {"mandate": mandate.to_dict()}

    @app.put("/api/mandates/{mandate_id}")
    async def update_mandate(
        mandate_id: str, request: UpdateMandateRequest
    ) -> dict[str, object]:
        mandate = mandates.update(
            mandate_id, request.terms(), request.version, request.strategy_revision
        )
        return {"mandate": mandate.to_dict()}

    @app.post("/api/mandates/{mandate_id}/runs")
    async def run_mandate(
        mandate_id: str, request: MandateRunRequest
    ) -> dict[str, object]:
        return {
            "run": await runner.run(mandate_id, request.run_id, request.target_weights)
        }

    @app.get("/api/pilot-schedules")
    async def list_pilot_schedules() -> dict[str, object]:
        return {"pilot_schedules": [pilot.to_dict() for pilot in pilots.list()]}

    @app.put("/api/pilot-schedules/{strategy_id}")
    async def approve_pilot_schedule(
        strategy_id: str, request: PilotScheduleRequest
    ) -> dict[str, object]:
        pilot = pilots.approve(
            mandates,
            strategy_id,
            request.strategy_revision,
            request.mandate_id,
            request.trading_date,
            database.now().astimezone(MARKET_TIME_ZONE).date(),
        )
        return {"pilot_schedule": pilot.to_dict()}

    @app.exception_handler(MandateError)
    @app.exception_handler(RiskLimitsError)
    async def mandate_error(
        _: Request, error: MandateError | RiskLimitsError
    ) -> JSONResponse:
        status_code = (
            404
            if error.code == "mandate_not_found"
            else 409
            if error.code
            in {
                "mandate_conflict",
                "mandate_exists",
                "pilot_already_attempted",
                "risk_limits_conflict",
            }
            else 422
        )
        return JSONResponse(
            status_code=status_code,
            content={"error": {"code": error.code, "message": str(error)}},
        )
