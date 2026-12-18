from __future__ import annotations

import logging

from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from starlette.exceptions import HTTPException

from app.contracts import ToolRequest, tool_definitions
from app.data_store import ActionPersistenceError, store
from app.errors import ToolError
from app.tools import execute_tool

logger = logging.getLogger(__name__)
app = FastAPI(title="Alcovia Assistant Tool Layer", version="1.0.0")


def _error_response(code: str, message: str, status_code: int = 200) -> JSONResponse:
    return JSONResponse(
        status_code=status_code,
        content={"ok": False, "error": {"code": code, "message": message}},
    )


@app.exception_handler(RequestValidationError)
async def request_validation_error(
    _request: Request, _exc: RequestValidationError
) -> JSONResponse:
    return _error_response(
        "invalid_request",
        "The request body is malformed or missing required fields.",
    )


@app.exception_handler(ToolError)
async def tool_error(_request: Request, exc: ToolError) -> JSONResponse:
    return _error_response(exc.code, exc.message)


@app.exception_handler(HTTPException)
async def http_error(_request: Request, exc: HTTPException) -> JSONResponse:
    code = "not_found" if exc.status_code == 404 else "invalid_request"
    return _error_response(code, "The HTTP request could not be processed.", exc.status_code)


@app.exception_handler(ActionPersistenceError)
async def action_persistence_error(
    _request: Request, exc: ActionPersistenceError
) -> JSONResponse:
    logger.error("%s", exc)
    return _error_response(
        "invalid_request",
        "The action could not be recorded; no state change was made.",
        status_code=500,
    )


@app.post("/tools/{tool_name}")
def call_tool(tool_name: str, request: ToolRequest) -> dict[str, object]:
    return execute_tool(
        store,
        tool_name,
        request.caller_id,
        request.role,
        request.args,
    )


@app.get("/tools")
def get_tools() -> list[dict[str, object]]:
    return tool_definitions()


@app.post("/reset")
def reset() -> dict[str, object]:
    store.reset()
    return {"ok": True, "data": {"reset": True}}
