"""替班视图接口：换班名单、证书补核、确认/撤回替班、凭凭证办理交接。

通用资源路由只能做列表和固定动作；换班演练需要按日期汇总岗位、证书覆盖
和交接区间，所以这里单独提供视图与追溯接口。
"""
from __future__ import annotations

from typing import Any

from fastapi import APIRouter, HTTPException, Query
from pydantic import BaseModel, Field

from app.schemas import ActionResult
from app.services import service_for
from app.services.crew_handover import CrewHandoverService

router = APIRouter(prefix="/api/crew_handover", tags=["替班视图"])


class HandoverPayload(BaseModel):
    voucher: str | None = None


class ReportPayload(BaseModel):
    voucher: str = Field(min_length=1)
    crew: str | None = None


def _service() -> CrewHandoverService:
    service = service_for("crew_handover")
    if not isinstance(service, CrewHandoverService):
        raise HTTPException(status_code=500, detail="替班视图服务未注册")
    return service


def _result(entry: dict[str, Any] | None, message: str) -> ActionResult:
    return ActionResult(ok=entry is not None, message=message, entry=entry)


@router.get("/view")
def handover_view(date: str = Query(default="2026-11-20")) -> dict[str, Any]:
    """演练当天的换班名单：按岗位分开「可以替班」与「仍待查证」。"""
    return _service().view(date)


@router.get("/audit")
def handover_audit(
    crew: str = Query(min_length=1),
    date: str = Query(default="2026-11-20"),
) -> dict[str, Any]:
    """追溯某船员是按先前申请预留，还是实际交接时由另一班确认。"""
    return _service().audit(crew, date)


@router.get("/vouchers")
def handover_vouchers() -> dict[str, Any]:
    """替班办理凭证清单，含其关联的证书核验结果。"""
    service = service_for("crew_handover_voucher")
    if service is None:
        raise HTTPException(status_code=500, detail="替班办理凭证服务未注册")
    items, total = service.list_entries(page=1, size=200)
    return {"items": items, "total": total}


@router.post("/apply", response_model=ActionResult)
def apply_with_voucher(payload: dict[str, Any]) -> ActionResult:
    """调度员在换班视图里据替班办理凭证提交替班申请。"""
    values = payload.get("values") if isinstance(payload.get("values"), dict) else payload
    entry, message = _service().apply_for_substitute(values)
    return _result(entry, message)


@router.post("/report", response_model=ActionResult)
def report_handover(payload: ReportPayload) -> ActionResult:
    """凭替班办理凭证报交接；已撤回的凭证一律拒绝。"""
    entry, message = _service().report(payload.voucher, payload.crew)
    return _result(entry, message)


@router.post("/{entry_id}/certify", response_model=ActionResult)
def certify_certificate(entry_id: int) -> ActionResult:
    """补核该申请关联的船员证书；覆盖同一交接区间的申请一并放行。"""
    entry, message = _service().verify_cert(entry_id)
    return _result(entry, message)


@router.post("/{entry_id}/confirm", response_model=ActionResult)
def confirm_handover(entry_id: int) -> ActionResult:
    """确认替班；交叠班次只能有一笔取得确认。"""
    entry, message = _service().confirm(entry_id)
    return _result(entry, message)


@router.post("/{entry_id}/withdraw", response_model=ActionResult)
def withdraw_handover(entry_id: int) -> ActionResult:
    """撤回尚未交接的替班确认，凭证同时失效。"""
    entry, message = _service().withdraw(entry_id)
    return _result(entry, message)


@router.post("/{entry_id}/handover", response_model=ActionResult)
def complete_handover(entry_id: int, payload: HandoverPayload | None = None) -> ActionResult:
    """按替班办理凭证完成交接。"""
    entry, message = _service().handover(entry_id, payload.voucher if payload else None)
    return _result(entry, message)
