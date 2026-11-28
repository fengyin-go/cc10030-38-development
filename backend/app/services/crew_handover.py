"""替班视图领域服务：换班申请、替班办理凭证、证书覆盖核验与交接确认。

规则围绕一次换班演练展开：

* 同一人不能同时确认到两个交叠班次；
* 替班办理凭证必须绑定已核验的船员证书，证书岗位与有效期要覆盖实际交接；
* 撤回尚未交接的替班确认后凭证立即失效，另一班可从原候补继续；
* 原班人员在替班正式确认前仍保有交接资格。
"""
from __future__ import annotations

import threading
from datetime import datetime
from typing import Any

from app.services.base import BaseModuleService
from app.store import store

DRILL_DATE = "2026-11-20"

STATUS_PENDING_CERT = "待核验"
STATUS_READY = "待确认"
STATUS_CONFIRMED = "已确认"
STATUS_HANDED = "已交接"
STATUS_WITHDRAWN = "已撤回"

ACTIVE_STATUSES = (STATUS_CONFIRMED, STATUS_HANDED)
CLOSED_STATUSES = (STATUS_HANDED, STATUS_WITHDRAWN)

# 并发确认必须落在同一把锁上，保证同时到达的交接请求只有一笔生效。
HANDOVER_LOCK = threading.RLock()

_DATETIME_FORMATS = (
    "%Y-%m-%d %H:%M",
    "%Y-%m-%dT%H:%M",
    "%Y-%m-%d %H:%M:%S",
    "%Y-%m-%dT%H:%M:%S",
    "%Y-%m-%d",
)

_POSITION_NAMES = ("大副", "二副", "三副", "船长", "轮机长", "水手长", "水手")


def parse_dt(value: Any, *, end_of_day: bool = False) -> datetime | None:
    """解析业务时间；纯日期作为证书有效期时按当日结束处理。"""
    if isinstance(value, datetime):
        return value
    text = str(value or "").strip()
    if not text:
        return None
    for fmt in _DATETIME_FORMATS:
        try:
            parsed = datetime.strptime(text, fmt)
        except ValueError:
            continue
        if fmt == "%Y-%m-%d" and end_of_day:
            parsed = parsed.replace(hour=23, minute=59, second=59)
        return parsed
    return None


def cert_position(cert: dict[str, Any]) -> str:
    """证书适用岗位：优先显式字段，兼容从证书类型里识别岗位名称。"""
    explicit = str(cert.get("适用岗位") or "").strip()
    if explicit:
        return explicit
    cert_type = str(cert.get("证书类型") or "")
    for name in _POSITION_NAMES:
        if name in cert_type:
            return name
    return ""


def cert_covers_interval(cert: dict[str, Any], start: datetime, end: datetime) -> bool:
    """证书有效期必须完整覆盖交接区间。"""
    expiry = parse_dt(cert.get("有效期至"), end_of_day=True)
    if expiry is None:
        return False
    issued = parse_dt(cert.get("签发日期"), end_of_day=False)
    if issued is not None and issued > start:
        return False
    return expiry >= end


def cert_verified(cert: dict[str, Any]) -> bool:
    """证书核验结果以显式字段为准，兼容状态为「已核验」。"""
    result = str(cert.get("证书核验结果") or "").strip()
    if result:
        return result == "已核验"
    return cert.get("status") == "已核验"


def intervals_overlap(start_a: datetime, end_a: datetime, start_b: datetime, end_b: datetime) -> bool:
    return start_a <= end_b and end_a >= start_b


def _now_text() -> str:
    return datetime.now().strftime("%Y-%m-%d %H:%M:%S")


def _shift_interval(shift: dict[str, Any]) -> tuple[datetime | None, datetime | None]:
    start = parse_dt(shift.get("值班开始"))
    end = parse_dt(shift.get("值班结束"))
    if start is None:
        start = parse_dt(f"{shift.get('上船日期', '')} 07:00")
    if end is None:
        end = parse_dt(f"{shift.get('下船日期', '')} 19:00")
    return start, end


def _application_interval(app: dict[str, Any]) -> tuple[datetime | None, datetime | None]:
    return parse_dt(app.get("交接开始")), parse_dt(app.get("交接结束"))


def _shift_type_of(app: dict[str, Any]) -> str:
    return str(app.get("班次类型") or "").strip()


def _app_label(app: dict[str, Any]) -> str:
    return f"{app.get('班次类型', '')}（申请 {app.get('id')}，{app.get('凭证编号', '')}）"


def find_certificate(crew_name: str, cert_no: str | None = None) -> dict[str, Any] | None:
    """按证书编号查找；未给编号时取该船员最新签发的证书。"""
    candidates = [
        row for row in store.rows("crew_cert")
        if str(row.get("船员姓名", "")) == str(crew_name)
    ]
    if cert_no:
        for row in candidates:
            if str(row.get("证书编号", "")) == str(cert_no):
                return row
        return None
    candidates.sort(key=lambda row: str(row.get("签发日期", "")), reverse=True)
    return candidates[0] if candidates else None


def find_voucher(voucher_no: str | None) -> dict[str, Any] | None:
    if not voucher_no:
        return None
    for row in store.rows("crew_handover_voucher"):
        if str(row.get("凭证编号", "")) == str(voucher_no):
            return row
    return None


def _voucher_for_app(app_id: int) -> dict[str, Any] | None:
    for row in store.rows("crew_handover_voucher"):
        if int(row.get("关联申请", 0) or 0) == int(app_id):
            return row
    return None


class CrewHandoverService(BaseModuleService):
    """换班申请服务：申请、证书补核、确认、撤回与办理交接。"""

    MODULE = "crew_handover"
    ENTITY = "换班申请"
    OPERATION_TERM = "确认替班"
    LIST_FIELDS = [
        "申请来源", "班次类型", "船员姓名", "岗位", "交接开始", "交接结束",
        "所属航次", "原班人员", "凭证编号", "证书编号", "证书核验结果", "申请顺序", "备注说明",
    ]
    REQUIRED_FIELDS = ["申请来源", "班次类型", "船员姓名", "岗位", "交接开始", "交接结束"]
    STATUS_ORDER = [STATUS_PENDING_CERT, STATUS_READY, STATUS_CONFIRMED, STATUS_HANDED, STATUS_WITHDRAWN]
    ACTION_RULES = {
        "核验证书": STATUS_READY,
        "确认替班": STATUS_CONFIRMED,
        "撤回替班": STATUS_WITHDRAWN,
        "办理交接": STATUS_HANDED,
    }
    NEGATIVE_ACTIONS = []

    # ---------- 登记 ----------

    def create_entry(self, values: dict[str, Any]) -> tuple[dict[str, Any] | None, list[str]] | tuple[dict[str, Any] | None, str]:
        entry, missing = super().create_entry(values)
        if entry is None:
            return None, missing

        crew_name = str(values.get("船员姓名", "")).strip()
        position = str(values.get("岗位", "")).strip()
        cert_no = str(values.get("证书编号", "")).strip()
        cert = find_certificate(crew_name, cert_no or None)
        if cert is None:
            store.rows(self.MODULE).remove(entry)
            return None, f"换班申请失败：未找到船员 {crew_name} 的证书"

        cert_no = str(cert.get("证书编号", ""))
        if cert_position(cert) and cert_position(cert) != position:
            store.rows(self.MODULE).remove(entry)
            return None, (
                f"换班申请失败：证书 {cert_no} 适用岗位为「{cert_position(cert)}」，"
                f"与申请岗位「{position}」不符"
            )

        start = parse_dt(values.get("交接开始"))
        end = parse_dt(values.get("交接结束"))
        if start is None or end is None or end <= start:
            store.rows(self.MODULE).remove(entry)
            return None, "换班申请失败：交接开始/结束时间不合法"

        voucher_no = str(values.get("凭证编号") or "").strip()
        bound_voucher: dict[str, Any] | None = None
        if voucher_no:
            bound_voucher = find_voucher(voucher_no)
            if bound_voucher is not None:
                owner = int(bound_voucher.get("关联申请", 0) or 0)
                if owner:
                    store.rows(self.MODULE).remove(entry)
                    return None, f"换班申请失败：替班办理凭证 {voucher_no} 已关联申请 {owner}"
        else:
            voucher_no = self._next_voucher_no(str(values.get("交接开始", ""))[:10])

        verified = cert_verified(cert) and cert_covers_interval(cert, start, end)
        if cert_verified(cert) and not cert_covers_interval(cert, start, end):
            store.rows(self.MODULE).remove(entry)
            return None, (
                f"换班申请失败：证书 {cert_no} 有效期至 {cert.get('有效期至', '')}，"
                f"不覆盖交接区间 {values.get('交接开始', '')} 至 {values.get('交接结束', '')}"
            )
        status = STATUS_READY if verified else STATUS_PENDING_CERT
        entry.update({
            "证书编号": cert_no,
            "证书核验结果": "已核验" if verified else "待核验",
            "凭证编号": voucher_no,
            "状态说明": "证书已覆盖交接区间，可确认替班" if verified else "等待证书核验",
            "申请顺序": self._next_priority(),
            "确认时间": "",
            "交接时间": "",
            "撤回时间": "",
            "提交时间": _now_text(),
        })
        entry["status"] = status
        entry["pending"] = status != STATUS_HANDED

        # 匹配同岗位、同班次的演练排班，便于视图把申请挂到具体班次上。
        shift = self._match_shift(values)
        if shift is not None:
            entry["关联排班"] = shift.get("id")
            if not entry.get("原班人员"):
                entry["原班人员"] = shift.get("船员姓名", "")

        self._write_voucher(entry, cert, status, existing=bound_voucher)
        return entry, []

    def apply_for_substitute(self, values: dict[str, Any]) -> tuple[dict[str, Any] | None, str]:
        """调度员在换班视图里点选「据该凭证提交替班」时走这条入口。"""
        voucher_no = str(values.get("凭证编号") or "").strip()
        voucher = find_voucher(voucher_no)
        if voucher is not None:
            merged = dict(values)
            merged.setdefault("船员姓名", voucher.get("船员姓名", ""))
            merged.setdefault("岗位", voucher.get("岗位", ""))
            merged.setdefault("班次类型", voucher.get("班次类型", ""))
            merged.setdefault("交接开始", voucher.get("交接开始", ""))
            merged.setdefault("交接结束", voucher.get("交接结束", ""))
            merged.setdefault("证书编号", voucher.get("证书编号", ""))
            entry, result = self.create_entry(merged)
            if entry is None:
                return None, result if isinstance(result, str) else f"缺少必填字段：{'、'.join(result)}"
            return entry, f"已据替班办理凭证 {voucher_no} 提交{entry.get('班次类型', '')}替班申请"
        entry, result = self.create_entry(values)
        if entry is None:
            return None, result if isinstance(result, str) else f"缺少必填字段：{'、'.join(result)}"
        return entry, "换班申请已登记"

    @staticmethod
    def _next_priority() -> int:
        return max(
            (int(row.get("申请顺序", 0) or 0) for row in store.rows("crew_handover")),
            default=0,
        ) + 1

    @staticmethod
    def _next_voucher_no(date_text: str) -> str:
        prefix = f"TP-{date_text.replace('-', '') or DRILL_DATE.replace('-', '')}"
        existing = {
            str(row.get("凭证编号", ""))
            for row in store.rows("crew_handover_voucher")
        }
        index = 1
        while f"{prefix}-{index:03d}" in existing:
            index += 1
        return f"{prefix}-{index:03d}"

    @staticmethod
    def _match_shift(values: dict[str, Any]) -> dict[str, Any] | None:
        crew = str(values.get("船员姓名", ""))
        position = str(values.get("岗位", ""))
        shift_type = str(values.get("班次类型", ""))
        start = parse_dt(values.get("交接开始"))
        for shift in store.rows("crew_shift"):
            if str(shift.get("岗位", "")) != position:
                continue
            if shift_type and str(shift.get("班次类型", "")) != shift_type:
                continue
            shift_start, shift_end = _shift_interval(shift)
            if start and shift_start and shift_start.date() == start.date():
                if str(shift.get("船员姓名", "")) == crew:
                    continue
                return shift
        return None

    @staticmethod
    def _write_voucher(
        entry: dict[str, Any],
        cert: dict[str, Any],
        status: str,
        existing: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        voucher = existing if existing is not None else _voucher_for_app(int(entry["id"]))
        values = {
            "凭证编号": entry.get("凭证编号", ""),
            "关联申请": entry["id"],
            "船员姓名": entry.get("船员姓名", ""),
            "岗位": entry.get("岗位", ""),
            "班次类型": entry.get("班次类型", ""),
            "交接开始": entry.get("交接开始", ""),
            "交接结束": entry.get("交接结束", ""),
            "证书编号": cert.get("证书编号", ""),
            "证书核验结果": "已核验" if cert_verified(cert) else "待核验",
            "状态说明": "等待证书核验结果" if status == STATUS_PENDING_CERT else "证书已核验，凭证有效",
        }
        if voucher is None:
            rows = store.rows("crew_handover_voucher")
            voucher = {"id": max((int(row.get("id", 0)) for row in rows), default=0) + 1}
            voucher.update(values)
            if "status" not in voucher:
                voucher["status"] = "待核验" if status == STATUS_PENDING_CERT else "有效"
            voucher["pending"] = voucher.get("status") == "待核验"
            voucher["abnormal"] = False
            voucher["核验时间"] = voucher.get("核验时间", "") or (
                "" if status == STATUS_PENDING_CERT else _now_text()
            )
            voucher["使用时间"] = voucher.get("使用时间", "")
            rows.append(voucher)
        else:
            voucher.update(values)
        return voucher

    # ---------- 证书补核 ----------

    def verify_cert(self, entry_id: int) -> tuple[dict[str, Any] | None, str]:
        """补核证书：同一证书编号下、覆盖各自交接区间的待核验申请一并放行。"""
        with HANDOVER_LOCK:
            app = store.find(self.MODULE, entry_id)
            if app is None:
                return None, f"{self.ENTITY} {entry_id} 不存在或已归档"
            if app.get("status") in (STATUS_HANDED, STATUS_WITHDRAWN):
                return None, f"换班申请已{str(app.get('status', '')).replace('已', '')}，不能再补核证书"
            if app.get("status") == STATUS_CONFIRMED:
                return None, "换班申请已确认替班，不能再补核证书"

            cert = find_certificate(str(app.get("船员姓名", "")), str(app.get("证书编号", "")))
            if cert is None:
                return None, f"未找到证书 {app.get('证书编号', '')}"
            if cert.get("status") == "已到期":
                return None, f"证书 {cert.get('证书编号', '')} 已到期，不能补核通过"
            position = str(app.get("岗位", ""))
            if cert_position(cert) and cert_position(cert) != position:
                return None, (
                    f"证书 {cert.get('证书编号', '')} 适用岗位为「{cert_position(cert)}」，"
                    f"与实际替班岗位「{position}」不符"
                )

            start, end = _application_interval(app)
            if start is None or end is None:
                return None, "换班申请缺少有效交接区间"
            if not cert_covers_interval(cert, start, end):
                return None, (
                    f"证书 {cert.get('证书编号', '')} 有效期至 {cert.get('有效期至', '')}，"
                    f"不覆盖本次交接区间 {app.get('交接开始', '')} 至 {app.get('交接结束', '')}"
                )

            # 证书本身补核通过。
            cert["status"] = "已核验"
            cert["证书核验结果"] = "已核验"
            cert["核验时间"] = _now_text()
            cert["pending"] = False

            released = 0
            released_types: list[str] = []
            for other in store.rows(self.MODULE):
                if str(other.get("船员姓名", "")) != str(app.get("船员姓名", "")):
                    continue
                if str(other.get("证书编号", "")) != str(cert.get("证书编号", "")):
                    continue
                if other.get("status") != STATUS_PENDING_CERT:
                    continue
                other_start, other_end = _application_interval(other)
                if other_start is None or other_end is None:
                    continue
                if not cert_covers_interval(cert, other_start, other_end):
                    continue
                other["status"] = STATUS_READY
                other["pending"] = True
                other["证书核验结果"] = "已核验"
                other["状态说明"] = f"证书 {cert.get('证书编号', '')} 补核通过，覆盖本次交接区间"
                released_types.append(str(other.get("班次类型", "")))
                voucher = _voucher_for_app(int(other["id"]))
                if voucher is not None:
                    voucher["status"] = "有效"
                    voucher["pending"] = False
                    voucher["证书核验结果"] = "已核验"
                    voucher["核验时间"] = cert["核验时间"]
                    voucher["状态说明"] = "已关联船员证书核验结果"
                released += 1

            detail = "、".join(item for item in released_types if item) or str(app.get("班次类型", ""))
            return app, (
                f"证书 {cert.get('证书编号', '')} 核验通过，"
                f"{released} 笔换班申请（{detail}）可继续确认"
            )

    # ---------- 确认替班 ----------

    def _earlier_reservation(self, app: dict[str, Any]) -> dict[str, Any] | None:
        """查找同船员、交叠区间内先提交且已具备确认条件的申请。"""
        start, end = _application_interval(app)
        if start is None or end is None:
            return None
        own_priority = int(app.get("申请顺序", 0) or 0)
        for other in store.rows(self.MODULE):
            if int(other.get("id", 0)) == int(app.get("id", 0)):
                continue
            if str(other.get("船员姓名", "")) != str(app.get("船员姓名", "")):
                continue
            if other.get("status") in CLOSED_STATUSES:
                continue
            other_priority = int(other.get("申请顺序", 0) or 0)
            if other_priority >= own_priority or other_priority <= 0:
                continue
            if other.get("status") not in (STATUS_READY, STATUS_CONFIRMED):
                continue
            other_start, other_end = _application_interval(other)
            if other_start is None or other_end is None:
                continue
            if intervals_overlap(start, end, other_start, other_end):
                return other
        return None

    def _active_conflict(self, app: dict[str, Any]) -> dict[str, Any] | None:
        """同一船员是否已被另一条交叠班次正式确认。"""
        start, end = _application_interval(app)
        if start is None or end is None:
            return None
        for other in store.rows(self.MODULE):
            if int(other.get("id", 0)) == int(app.get("id", 0)):
                continue
            if str(other.get("船员姓名", "")) != str(app.get("船员姓名", "")):
                continue
            if other.get("status") not in ACTIVE_STATUSES:
                continue
            other_start, other_end = _application_interval(other)
            if other_start is None or other_end is None:
                continue
            if intervals_overlap(start, end, other_start, other_end):
                return other
        return None

    def _voucher_ready(self, app: dict[str, Any]) -> tuple[bool, str]:
        voucher = _voucher_for_app(int(app["id"]))
        if voucher is None:
            return False, f"换班申请 {app['id']} 没有替班办理凭证"
        if voucher.get("status") != "有效":
            return False, f"替班办理凭证 {voucher.get('凭证编号', '')} 状态为「{voucher.get('status', '')}」，不能确认"
        if str(voucher.get("证书核验结果", "")) != "已核验":
            return False, f"凭证 {voucher.get('凭证编号', '')} 未关联有效的船员证书核验结果"
        cert = find_certificate(str(app.get("船员姓名", "")), str(app.get("证书编号", "")))
        start, end = _application_interval(app)
        if cert is None or start is None or end is None:
            return False, "换班申请缺少有效证书或交接区间"
        if not cert_covers_interval(cert, start, end):
            return False, f"证书 {cert.get('证书编号', '')} 未覆盖交接区间"
        if cert_position(cert) and cert_position(cert) != str(app.get("岗位", "")):
            return False, "证书岗位与实际替班岗位不符"
        return True, ""

    def confirm(self, entry_id: int) -> tuple[dict[str, Any] | None, str]:
        """确认替班：先前申请优先，交叠班次只能有一笔取得确认。"""
        with HANDOVER_LOCK:
            app = store.find(self.MODULE, entry_id)
            if app is None:
                return None, f"{self.ENTITY} {entry_id} 不存在或已归档"
            status = app.get("status")
            if status in ACTIVE_STATUSES:
                return None, f"{_app_label(app)}已确认，另一笔并发请求未取得确认"
            if status in CLOSED_STATUSES:
                return None, f"{_app_label(app)}状态为「{status}」，不能确认替班"
            if status == STATUS_PENDING_CERT:
                return None, f"证书 {app.get('证书编号', '')} 尚未核验，不能确认替班"

            ready, msg = self._voucher_ready(app)
            if not ready:
                return None, msg

            conflict = self._active_conflict(app)
            if conflict is not None:
                return None, (
                    f"{app.get('船员姓名', '')} 已在交叠班次 {_app_label(conflict)} 取得确认，"
                    "两条交叠班次不能同时确认同一人"
                )

            reservation = self._earlier_reservation(app)
            if reservation is not None:
                return None, (
                    f"{app.get('船员姓名', '')} 按先前申请留给{reservation.get('班次类型', '')}"
                    f"（申请 {reservation.get('id')}，{reservation.get('凭证编号', '')}），"
                    f"{app.get('班次类型', '')}暂不能确认"
                )

            app["status"] = STATUS_CONFIRMED
            app["pending"] = True
            app["确认时间"] = _now_text()
            app["状态说明"] = "替班已确认，等待办理交接"
            return app, (
                f"已确认 {app.get('船员姓名', '')} 担任{app.get('班次类型', '')}"
                f"{app.get('岗位', '')}，交接区间 {app.get('交接开始', '')} 至 {app.get('交接结束', '')}"
            )

    # ---------- 撤回 ----------

    def withdraw(self, entry_id: int) -> tuple[dict[str, Any] | None, str]:
        with HANDOVER_LOCK:
            app = store.find(self.MODULE, entry_id)
            if app is None:
                return None, f"{self.ENTITY} {entry_id} 不存在或已归档"
            if app.get("status") == STATUS_HANDED:
                return None, f"{_app_label(app)}已交接，不能撤回"
            if app.get("status") != STATUS_CONFIRMED:
                return None, f"{_app_label(app)}尚未确认替班，无需撤回"
            app["status"] = STATUS_WITHDRAWN
            app["pending"] = False
            app["撤回时间"] = _now_text()
            app["状态说明"] = "替班确认已撤回，凭证同时失效"
            voucher = _voucher_for_app(int(entry_id))
            if voucher is not None:
                voucher["status"] = "已撤回"
                voucher["pending"] = False
                voucher["撤回时间"] = app["撤回时间"]
                voucher["状态说明"] = "随换班申请撤回而失效，不能用于办理交接"
            other = self._other_candidate(app)
            tail = f"，{other.get('班次类型', '')}可从原候补继续办理" if other else ""
            return app, f"已撤回 {app.get('船员姓名', '')} 的{app.get('班次类型', '')}替班确认{tail}"

    def _other_candidate(self, app: dict[str, Any]) -> dict[str, Any] | None:
        """撤回后仍可继续办理的另一班同船员申请。"""
        start, end = _application_interval(app)
        if start is None or end is None:
            return None
        for other in store.rows(self.MODULE):
            if int(other.get("id", 0)) == int(app.get("id", 0)):
                continue
            if str(other.get("船员姓名", "")) != str(app.get("船员姓名", "")):
                continue
            if other.get("status") in (STATUS_WITHDRAWN, STATUS_HANDED):
                continue
            other_start, other_end = _application_interval(other)
            if other_start is None or other_end is None:
                continue
            if intervals_overlap(start, end, other_start, other_end):
                return other
        return None

    # ---------- 办理交接 ----------

    def handover(self, entry_id: int, voucher_no: str | None = None) -> tuple[dict[str, Any] | None, str]:
        with HANDOVER_LOCK:
            app = store.find(self.MODULE, entry_id)
            if app is None:
                return None, f"{self.ENTITY} {entry_id} 不存在或已归档"
            status = app.get("status")
            if status == STATUS_WITHDRAWN:
                return None, (
                    f"换班申请 {entry_id} 已撤回，凭证 {app.get('凭证编号', '')} 已失效，"
                    "原短班不能据此报交接"
                )
            if status == STATUS_HANDED:
                return None, f"{_app_label(app)}已交接，另一笔请求未取得确认"
            if status != STATUS_CONFIRMED:
                return None, f"{_app_label(app)}尚未确认替班，不能办理交接"

            voucher_no = str(voucher_no or app.get("凭证编号", "")).strip()
            voucher = find_voucher(voucher_no)
            if voucher is None:
                return None, f"替班办理凭证 {voucher_no} 不存在"
            if int(voucher.get("关联申请", 0) or 0) != int(entry_id):
                return None, f"凭证 {voucher_no} 不属于换班申请 {entry_id}，不能报交接"
            if voucher.get("status") == "已撤回":
                return None, f"凭证 {voucher_no} 已撤回，不能办理交接"
            if voucher.get("status") != "有效":
                return None, f"凭证 {voucher_no} 状态为「{voucher.get('status', '')}」，不能办理交接"
            if str(voucher.get("证书核验结果", "")) != "已核验":
                return None, f"凭证 {voucher_no} 未关联有效的船员证书核验结果"

            cert = find_certificate(str(app.get("船员姓名", "")), str(app.get("证书编号", "")))
            start, end = _application_interval(app)
            if cert is None or start is None or end is None:
                return None, "换班申请缺少有效证书或交接区间"
            if not cert_covers_interval(cert, start, end):
                return None, f"证书 {cert.get('证书编号', '')} 未覆盖实际交接区间"
            if cert_position(cert) and cert_position(cert) != str(app.get("岗位", "")):
                return None, "证书岗位与实际替班岗位不符"

            app["status"] = STATUS_HANDED
            app["pending"] = False
            app["交接时间"] = _now_text()
            app["状态说明"] = "替班已按凭证办理交接"
            voucher["status"] = "已使用"
            voucher["pending"] = False
            voucher["使用时间"] = app["交接时间"]
            voucher["状态说明"] = "已用于办理交接"
            return app, f"{app.get('船员姓名', '')} 已按凭证 {voucher_no} 办理{app.get('班次类型', '')}交接"

    def report(self, voucher_no: str, crew: str | None = None) -> tuple[dict[str, Any] | None, str]:
        """凭替班办理凭证报交接：凭证已撤回时拒绝，即使持有原件也不行。"""
        voucher = find_voucher(voucher_no)
        if voucher is None:
            return None, f"替班办理凭证 {voucher_no} 不存在"
        if voucher.get("status") == "已撤回":
            return None, f"凭证 {voucher_no} 已随替班确认撤回而失效，不能报交接"
        app = store.find(self.MODULE, int(voucher.get("关联申请", 0) or 0))
        if app is None:
            return None, f"凭证 {voucher_no} 关联的换班申请不存在"
        if crew and str(app.get("船员姓名", "")) != crew:
            return None, f"凭证 {voucher_no} 属于{app.get('船员姓名', '')}，不能由{crew}报交接"
        return self.handover(int(app["id"]), voucher_no)

    # ---------- 通用动作分派 ----------

    def run_action(self, entry_id: int, action: str) -> tuple[dict[str, Any] | None, str]:
        if action == "核验证书":
            return self.verify_cert(entry_id)
        if action == "确认替班":
            return self.confirm(entry_id)
        if action == "撤回替班":
            return self.withdraw(entry_id)
        if action == "办理交接":
            return self.handover(entry_id)
        if action == "标记退回":
            app = store.find(self.MODULE, entry_id)
            if app is None:
                return None, f"{self.ENTITY} {entry_id} 不存在或已归档"
            app["status"] = STATUS_PENDING_CERT
            app["pending"] = True
            app["状态说明"] = "已退回补充材料"
            return app, "换班申请已退回补充"
        return super().run_action(entry_id, action)

    # ---------- 视图与追溯 ----------

    def view(self, date: str = DRILL_DATE) -> dict[str, Any]:
        """替班视图：按岗位/班次列出可以替班的人与仍待查证的人。"""
        shifts = [
            row for row in store.rows("crew_shift")
            if self._shift_on_date(row, date)
        ]
        positions = sorted({str(row.get("岗位", "")) for row in shifts if row.get("岗位")})
        applications = [
            row for row in store.rows(self.MODULE)
            if self._app_on_date(row, date)
        ]

        position_views: list[dict[str, Any]] = []
        eligible_total = 0
        pending_total = 0
        for position in positions:
            position_shifts = [row for row in shifts if str(row.get("岗位", "")) == position]
            shift_views = [self._shift_view(row, applications) for row in position_shifts]
            eligible, pending = self._candidate_views(position, shift_views, applications)
            eligible_total += len(eligible)
            pending_total += len(pending)
            position_views.append({
                "position": position,
                "shifts": shift_views,
                "eligible": eligible,
                "pending": pending,
            })

        # 同岗位没有排班值时也把申请中的岗位纳入，避免视图漏项。
        for app in applications:
            position = str(app.get("岗位", ""))
            if position in positions:
                continue
            shift_views = [self._application_shift_view(app)] if app.get("关联排班") else []
            eligible, pending = self._candidate_views(position, shift_views, applications)
            eligible_total += len(eligible)
            pending_total += len(pending)
            positions.append(position)
            position_views.append({
                "position": position,
                "shifts": shift_views,
                "eligible": eligible,
                "pending": pending,
            })

        return {
            "date": date,
            "positions": position_views,
            "applications": [self._application_view(row, date) for row in applications],
            "summary": {
                "positions": len(position_views),
                "eligible": eligible_total,
                "pending": pending_total,
                "applications": len(applications),
                "confirmed": sum(1 for row in applications if row.get("status") in ACTIVE_STATUSES),
                "handed": sum(1 for row in applications if row.get("status") == STATUS_HANDED),
                "withdrawn": sum(1 for row in applications if row.get("status") == STATUS_WITHDRAWN),
            },
        }

    @staticmethod
    def _shift_on_date(shift: dict[str, Any], date: str) -> bool:
        start, _ = _shift_interval(shift)
        if start is not None:
            return start.strftime("%Y-%m-%d") == date
        return str(shift.get("上船日期", ""))[:10] == date

    @staticmethod
    def _app_on_date(app: dict[str, Any], date: str) -> bool:
        start = parse_dt(app.get("交接开始"))
        if start is not None:
            return start.strftime("%Y-%m-%d") == date
        return str(app.get("交接开始", ""))[:10] == date

    def _shift_view(self, shift: dict[str, Any], applications: list[dict[str, Any]]) -> dict[str, Any]:
        start, end = _shift_interval(shift)
        shift_type = str(shift.get("班次类型", ""))
        linked = [
            app for app in applications
            if int(app.get("关联排班", 0) or 0) == int(shift.get("id", 0))
        ]
        if not linked and shift_type:
            linked = [
                app for app in applications
                if app.get("班次类型") == shift_type
                and str(app.get("岗位", "")) == str(shift.get("岗位", ""))
                and self._date_of(app) == self._date_of(shift)
            ]
        active = next((app for app in linked if app.get("status") in ACTIVE_STATUSES), None)
        latest = active or (linked[-1] if linked else None)
        return {
            "id": shift.get("id"),
            "position": shift.get("岗位", ""),
            "shift_type": shift_type,
            "start": start.strftime("%Y-%m-%d %H:%M") if start else "",
            "end": end.strftime("%Y-%m-%d %H:%M") if end else "",
            "original": shift.get("船员姓名", ""),
            "voyage": shift.get("所属航次", ""),
            "original_eligible": active is None,
            "original_status": "原班在岗，保有交接资格" if active is None else f"已由{active.get('船员姓名', '')}确认替班",
            "substitute": active.get("船员姓名", "") if active else "",
            "application_id": latest.get("id") if latest else None,
            "application_status": latest.get("status") if latest else "",
            "voucher": latest.get("凭证编号") if latest else "",
        }

    def _application_shift_view(self, app: dict[str, Any]) -> dict[str, Any]:
        start, end = _application_interval(app)
        active = app.get("status") in ACTIVE_STATUSES
        return {
            "id": app.get("关联排班"),
            "position": app.get("岗位", ""),
            "shift_type": app.get("班次类型", ""),
            "start": start.strftime("%Y-%m-%d %H:%M") if start else str(app.get("交接开始", "")),
            "end": end.strftime("%Y-%m-%d %H:%M") if end else str(app.get("交接结束", "")),
            "original": app.get("原班人员", ""),
            "voyage": app.get("所属航次", ""),
            "original_eligible": not active,
            "original_status": "原班在岗，保有交接资格" if not active else f"已由{app.get('船员姓名', '')}确认替班",
            "substitute": app.get("船员姓名", "") if active else "",
            "application_id": app.get("id"),
            "application_status": app.get("status", ""),
            "voucher": app.get("凭证编号", ""),
        }

    @staticmethod
    def _date_of(row: dict[str, Any]) -> str:
        value = row.get("交接开始") or row.get("值班开始") or row.get("上船日期") or ""
        return str(value)[:10]

    def _candidate_views(
        self,
        position: str,
        shifts: list[dict[str, Any]],
        applications: list[dict[str, Any]],
    ) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
        """按「人」聚合候选：同一船员的多个证书合并展示。

        只要有一张已核验证书覆盖某个班次，这个人就落在「可以替班」一侧；
        覆盖不到、证书待核验或岗位不符的原因会写在 pending_shifts 里。
        """
        eligible: list[dict[str, Any]] = []
        pending: list[dict[str, Any]] = []
        candidates: dict[str, dict[str, Any]] = {}

        for cert in store.rows("crew_cert"):
            cert_no = str(cert.get("证书编号", ""))
            if not cert_no:
                continue
            crew = str(cert.get("船员姓名", ""))
            cert_pos = cert_position(cert)
            linked = [
                app for app in applications
                if str(app.get("船员姓名", "")) == crew
                and str(app.get("证书编号", "")) == cert_no
            ]
            if cert_pos != position:
                # 岗位不符：只有确实提出该岗位申请的人才进入待查证，其余不混入名单。
                if cert_pos and shifts and linked:
                    pending.append({
                        "crew": crew,
                        "cert": cert_no,
                        "certs": [cert_no],
                        "cert_position": cert_pos,
                        "cert_status": str(cert.get("status", "")),
                        "cert_result": "已核验" if cert_verified(cert) else "待核验",
                        "covers": [],
                        "scope": "、".join(item.get("shift_type", "") for item in shifts),
                        "application_id": linked[-1].get("id"),
                        "voucher": linked[-1].get("凭证编号", ""),
                        "reason": f"证书适用岗位为{cert_pos}，与实际替班岗位{position}不符",
                    })
                continue
            if any(str(shift.get("original", "")) == crew for shift in shifts):
                # 原班人员本来就在岗，不算替班人选。
                continue

            candidate = candidates.setdefault(crew, {
                "crew": crew,
                "certs": [],
                "covers": [],
                "pending": {},
                "applications": [],
                "vouchers": [],
                "verified": False,
                "expiry": "",
            })
            candidate["certs"].append(cert_no)
            candidate["applications"].extend(item.get("id") for item in linked)
            candidate["vouchers"].extend(item.get("凭证编号", "") for item in linked)
            verified = cert_verified(cert)
            candidate["verified"] = candidate["verified"] or verified
            candidate["expiry"] = str(cert.get("有效期至", ""))

            for shift in shifts:
                shift_type = str(shift.get("shift_type", ""))
                start = parse_dt(shift.get("start"))
                end = parse_dt(shift.get("end"))
                if start is None or end is None:
                    continue
                if not verified:
                    candidate["pending"].setdefault(shift_type, []).append(
                        f"证书 {cert_no} 待核验"
                    )
                    continue
                if not cert_covers_interval(cert, start, end):
                    candidate["pending"].setdefault(shift_type, []).append(
                        f"证书 {cert_no} 有效期至 {cert.get('有效期至', '')}，不覆盖{shift_type}"
                    )
                    continue
                # 同一人已在交叠班次取得确认时，不能再算作这一班的可替班人选。
                clash = self._crew_busy(crew, start, end)
                if clash is not None:
                    candidate["pending"].setdefault(shift_type, []).append(
                        f"交叠班次{clash.get('班次类型', '')}已由该船员取得确认"
                    )
                    continue
                if shift_type not in candidate["covers"]:
                    candidate["covers"].append(shift_type)
                candidate["pending"].pop(shift_type, None)

        for crew, candidate in candidates.items():
            reservation = self._reservation_for(crew, shifts)
            linked = [app for app in applications if str(app.get("船员姓名", "")) == crew]
            latest = linked[-1] if linked else None
            pending_shifts = [
                {"shift": shift_type, "reason": "；".join(dict.fromkeys(reasons))}
                for shift_type, reasons in candidate["pending"].items()
                if shift_type not in candidate["covers"]
            ]
            entry = {
                "crew": crew,
                "cert": "、".join(candidate["certs"]),
                "certs": candidate["certs"],
                "cert_position": position,
                "cert_status": "已核验" if candidate["verified"] else "待核验",
                "cert_result": "已核验" if candidate["verified"] else "待核验",
                "expiry": candidate["expiry"],
                "applications": candidate["applications"],
                "voucher": latest.get("凭证编号", "") if latest else "",
                "application_id": latest.get("id") if latest else None,
                "reserved_for": reservation.get("班次类型", "") if reservation else "",
                "reservation_voucher": reservation.get("凭证编号", "") if reservation else "",
                "pending_shifts": pending_shifts,
            }
            if candidate["covers"]:
                reason = f"可接{'、'.join(candidate['covers'])}"
                if pending_shifts:
                    reason += "；" + "；".join(item["reason"] for item in pending_shifts)
                eligible.append({
                    **entry,
                    "covers": candidate["covers"],
                    "scope": "、".join(candidate["covers"]),
                    "reason": reason,
                })
            else:
                reasons = [item["reason"] for item in pending_shifts]
                if not reasons:
                    reasons = ["缺少可比对的交接区间"]
                pending.append({
                    **entry,
                    "covers": [],
                    "scope": "、".join(item["shift"] for item in pending_shifts)
                    or "、".join(shift.get("shift_type", "") for shift in shifts),
                    "reason": "；".join(dict.fromkeys(reasons)),
                })
        return eligible, pending

    def _reservation_for(self, crew: str, shifts: list[dict[str, Any]]) -> dict[str, Any] | None:
        """找出该船员在同类班次上按申请顺序留下的最早一笔未关闭申请。"""
        if not shifts:
            return None
        windows = [
            (parse_dt(shift.get("start")), parse_dt(shift.get("end")))
            for shift in shifts
        ]
        best: dict[str, Any] | None = None
        for app in store.rows(self.MODULE):
            if str(app.get("船员姓名", "")) != crew:
                continue
            if app.get("status") not in (STATUS_READY, STATUS_CONFIRMED):
                continue
            start, end = _application_interval(app)
            if start is None or end is None:
                continue
            if not any(
                window_start is not None and window_end is not None
                and intervals_overlap(start, end, window_start, window_end)
                for window_start, window_end in windows
            ):
                continue
            if best is None or int(app.get("申请顺序", 0) or 0) < int(best.get("申请顺序", 0) or 0):
                best = app
        return best

    def _crew_busy(self, crew: str, start: datetime, end: datetime) -> dict[str, Any] | None:
        """该船员是否已在交叠班次上确认替班。"""
        for app in store.rows(self.MODULE):
            if str(app.get("船员姓名", "")) != crew:
                continue
            if app.get("status") not in ACTIVE_STATUSES:
                continue
            other_start, other_end = _application_interval(app)
            if other_start is None or other_end is None:
                continue
            if intervals_overlap(start, end, other_start, other_end):
                return app
        return None

    def _application_view(self, app: dict[str, Any], date: str) -> dict[str, Any]:
        return {
            "id": app.get("id"),
            "source": app.get("申请来源", ""),
            "shift_type": app.get("班次类型", ""),
            "crew": app.get("船员姓名", ""),
            "position": app.get("岗位", ""),
            "start": app.get("交接开始", ""),
            "end": app.get("交接结束", ""),
            "original": app.get("原班人员", ""),
            "voucher": app.get("凭证编号", ""),
            "cert": app.get("证书编号", ""),
            "cert_result": app.get("证书核验结果", ""),
            "priority": app.get("申请顺序", 0),
            "status": app.get("status", ""),
            "status_note": app.get("状态说明", ""),
            "confirmed_at": app.get("确认时间", ""),
            "handovered_at": app.get("交接时间", ""),
            "withdrawn_at": app.get("撤回时间", ""),
            "shift_id": app.get("关联排班"),
            "original_eligible": self._original_eligible(app),
            "date": date,
        }

    def _original_eligible(self, app: dict[str, Any]) -> bool:
        """原班人员在替班未确认前保有交接资格。"""
        if not app.get("关联排班"):
            return app.get("status") not in ACTIVE_STATUSES
        return not any(
            other.get("status") in ACTIVE_STATUSES
            and int(other.get("关联排班", 0) or 0) == int(app.get("关联排班", 0) or 0)
            for other in store.rows(self.MODULE)
        )

    def audit(self, crew: str, date: str = DRILL_DATE) -> dict[str, Any]:
        """追溯某船员是按先前申请预留，还是实际交接时由另一班确认。"""
        applications = sorted(
            [
                row for row in store.rows(self.MODULE)
                if str(row.get("船员姓名", "")) == crew and self._app_on_date(row, date)
            ],
            key=lambda row: (int(row.get("申请顺序", 0) or 0), int(row.get("id", 0) or 0)),
        )
        # 「先前申请」指最早提交的那一笔，即使之后被撤回也保留为追溯起点。
        earliest = applications[0] if applications else None
        viable = [row for row in applications if row.get("status") != STATUS_WITHDRAWN]
        reservation = viable[0] if viable else None
        confirmed = next(
            (row for row in applications if row.get("status") == STATUS_HANDED),
            None,
        ) or next(
            (row for row in applications if row.get("status") == STATUS_CONFIRMED),
            None,
        )
        withdrawn = [
            row for row in applications
            if row.get("status") == STATUS_WITHDRAWN and row.get("撤回时间")
        ]
        if confirmed is None:
            resolution = "尚未确认"
        elif (
            earliest is not None
            and int(confirmed.get("id", 0)) == int(earliest.get("id", 0))
            and not withdrawn
        ):
            resolution = f"按先前申请留给{confirmed.get('班次类型', '')}"
        elif withdrawn:
            resolution = (
                f"先前{withdrawn[0].get('班次类型', '')}确认已撤回，"
                f"实际交接时已由{confirmed.get('班次类型', '')}确认"
            )
        else:
            resolution = f"实际交接时已由{confirmed.get('班次类型', '')}确认"

        evidence: list[dict[str, Any]] = []
        for app in applications:
            cert = find_certificate(crew, str(app.get("证书编号", "")))
            start, end = _application_interval(app)
            coverage = bool(
                cert is not None and start is not None and end is not None
                and cert_position(cert) == str(app.get("岗位", ""))
                and cert_covers_interval(cert, start, end)
            )
            shift = store.find("crew_shift", int(app.get("关联排班", 0) or 0)) if app.get("关联排班") else None
            evidence.append({
                "application_id": app.get("id"),
                "shift_type": app.get("班次类型", ""),
                "position": app.get("岗位", ""),
                "start": app.get("交接开始", ""),
                "end": app.get("交接结束", ""),
                "original": app.get("原班人员", ""),
                "cert": app.get("证书编号", ""),
                "cert_result": app.get("证书核验结果", ""),
                "cert_coverage": "覆盖" if coverage else "不覆盖",
                "voucher": app.get("凭证编号", ""),
                "status": app.get("status", ""),
                "original_eligible": bool(shift is not None and not any(
                    other.get("status") in ACTIVE_STATUSES
                    and int(other.get("关联排班", 0) or 0) == int(app.get("关联排班", 0) or 0)
                    for other in store.rows(self.MODULE)
                )),
            })

        return {
            "crew": crew,
            "date": date,
            "reservation": self._application_view(reservation, date) if reservation else None,
            "confirmed": self._application_view(confirmed, date) if confirmed else None,
            "resolution": resolution,
            "evidence": evidence,
            "timeline": [
                {
                    "id": row.get("id"),
                    "shift_type": row.get("班次类型", ""),
                    "status": row.get("status", ""),
                    "confirmed_at": row.get("确认时间", ""),
                    "handovered_at": row.get("交接时间", ""),
                    "withdrawn_at": row.get("撤回时间", ""),
                }
                for row in applications
            ],
        }


class CrewHandoverVoucherService(BaseModuleService):
    """替班办理凭证：与船员证书核验结果绑定，撤回后立即失效。"""

    MODULE = "crew_handover_voucher"
    ENTITY = "替班办理凭证"
    OPERATION_TERM = "核验凭证"
    LIST_FIELDS = [
        "凭证编号", "关联申请", "船员姓名", "岗位", "班次类型",
        "交接开始", "交接结束", "证书编号", "证书核验结果", "状态说明",
    ]
    REQUIRED_FIELDS = ["凭证编号", "关联申请", "船员姓名", "岗位"]
    STATUS_ORDER = ["待核验", "有效", "已使用", "已撤回"]
    ACTION_RULES = {"核验凭证": "有效", "撤回凭证": "已撤回"}
    NEGATIVE_ACTIONS = []

    def create_entry(self, values: dict[str, Any]):
        # 凭证只能由换班申请生成，避免出现没有证书核验结果的孤立凭证。
        return None, "替班办理凭证由换班申请生成，不能单独登记"

    def run_action(self, entry_id: int, action: str) -> tuple[dict[str, Any] | None, str]:
        if action in ("核验凭证", "撤回凭证"):
            return None, "替班办理凭证随换班申请核验或撤回，请到换班申请执行"
        return super().run_action(entry_id, action)
