"""换班演练测试：替班视图、证书覆盖、并发确认、撤回与凭凭证交接。"""
from __future__ import annotations

import threading

import pytest

from app.seed import SEED_ROWS
from app.services import service_for
from app.services.crew_handover import (
    STATUS_CONFIRMED,
    STATUS_HANDED,
    STATUS_PENDING_CERT,
    STATUS_READY,
    STATUS_WITHDRAWN,
)
from app.store import store


@pytest.fixture(autouse=True)
def fresh_store():
    """每个用例都在样例数据副本上跑，避免动作结果互相污染。"""
    store._tables = {name: [dict(row) for row in rows] for name, rows in SEED_ROWS.items()}
    yield


def handover():
    return service_for("crew_handover")


def vouchers():
    return service_for("crew_handover_voucher")


def apply_short(cert="CERT-ZL-NEW", voucher="TP-20261120-001"):
    entry, error = handover().create_entry({
        "申请来源": "内部申请",
        "班次类型": "短班",
        "船员姓名": "张岚",
        "岗位": "大副",
        "交接开始": "2026-11-20 07:00",
        "交接结束": "2026-11-20 11:00",
        "原班人员": "李强",
        "所属航次": "3",
        "证书编号": cert,
        "凭证编号": voucher,
    })
    assert entry is not None, error
    return entry


def apply_long(cert="CERT-ZL-NEW", voucher="TP-20261120-002"):
    entry, error = handover().create_entry({
        "申请来源": "代理申报",
        "班次类型": "长班",
        "船员姓名": "张岚",
        "岗位": "大副",
        "交接开始": "2026-11-20 07:00",
        "交接结束": "2026-11-20 19:00",
        "原班人员": "王海",
        "所属航次": "3",
        "证书编号": cert,
        "凭证编号": voucher,
    })
    assert entry is not None, error
    return entry


def position_view(position: str) -> dict:
    view = handover().view("2026-11-20")
    return next(item for item in view["positions"] if item["position"] == position)


class TestHandoverView:
    def test_view_separates_eligible_and_pending(self):
        view = handover().view("2026-11-20")
        block = next(item for item in view["positions"] if item["position"] == "大副")
        eligible = {item["crew"] for item in block["eligible"]}
        pending = {item["crew"] for item in block["pending"]}

        # 赵敏证书已核验且覆盖整天，是明确可以替班的人。
        assert "赵敏" in eligible
        # 孙悦证书待核验，应留在待查证一侧。
        assert "孙悦" in pending
        assert eligible.isdisjoint(pending)

    def test_partial_certificate_only_covers_short_shift(self):
        block = position_view("大副")
        zhang = next(item for item in block["eligible"] if item["crew"] == "张岚")
        # 旧证只到中午：可接短班，长班列在未覆盖说明里。
        assert zhang["covers"] == ["短班"]
        assert any(item["shift"] == "长班" for item in zhang["pending_shifts"])
        assert "不覆盖长班" in zhang["reason"]

    def test_pending_shift_reason_explains_certificate_gap(self):
        block = position_view("大副")
        zhang = next(item for item in block["eligible"] if item["crew"] == "张岚")
        new_cert_reason = "；".join(item["reason"] for item in zhang["pending_shifts"])
        assert "待核验" in new_cert_reason

    def test_certificate_position_must_match_shift(self):
        # 二副证书只能出现在二副岗，不能算进大副的可替班名单。
        block = position_view("大副")
        everyone = {item["crew"] for item in block["eligible"] + block["pending"]}
        assert "陈涛" not in everyone
        assert "陈涛" in {item["crew"] for item in position_view("二副")["eligible"]}

    def test_view_lists_both_shifts_with_original_crew(self):
        block = position_view("大副")
        shifts = {item["shift_type"]: item for item in block["shifts"]}
        assert shifts["短班"]["original"] == "李强"
        assert shifts["长班"]["original"] == "王海"
        assert shifts["短班"]["original_eligible"] is True
        assert shifts["长班"]["original_eligible"] is True


class TestCertificateCoverage:
    def test_partial_certificate_accepted_for_short_shift(self):
        entry = apply_short(cert="CERT-ZL-OLD")
        # 旧证在 12:00 到期，能覆盖 07:00-11:00 的短班交接。
        assert entry["status"] == STATUS_READY

    def test_verified_certificate_not_covering_interval_rejected(self):
        entry, error = handover().create_entry({
            "申请来源": "代理申报",
            "班次类型": "长班",
            "船员姓名": "张岚",
            "岗位": "大副",
            "交接开始": "2026-11-20 07:00",
            "交接结束": "2026-11-20 19:00",
            "原班人员": "王海",
            "证书编号": "CERT-ZL-OLD",
            "凭证编号": "TP-OLD-LONG",
        })
        assert entry is None
        assert "不覆盖" in error

    def test_new_certificate_released_when_nothing_confirmed(self):
        short = apply_short()
        long = apply_long()
        assert short["status"] == STATUS_PENDING_CERT
        assert long["status"] == STATUS_PENDING_CERT

        entry, message = handover().verify_cert(short["id"])
        assert entry is not None, message
        # 新证覆盖全天，两笔都未确认，因此两笔同时转为待确认。
        assert short["status"] == STATUS_READY
        assert long["status"] == STATUS_READY

        voucher_rows = {row["关联申请"]: row for row in vouchers().list_entries()[0]}
        assert voucher_rows[short["id"]]["status"] == "有效"
        assert voucher_rows[short["id"]]["证书核验结果"] == "已核验"

    def test_certificate_job_mismatch_rejected(self):
        entry, error = handover().create_entry({
            "申请来源": "内部申请",
            "班次类型": "短班",
            "船员姓名": "陈涛",
            "岗位": "大副",
            "交接开始": "2026-11-20 07:00",
            "交接结束": "2026-11-20 11:00",
            "证书编号": "CERT-CT-001",
            "凭证编号": "TP-JOB-MISMATCH",
        })
        assert entry is None
        assert "不符" in error


class TestConfirmOrdering:
    def test_long_confirmed_before_short_is_held_for_reservation(self):
        short = apply_short()
        long = apply_long()
        handover().verify_cert(short["id"])

        entry, message = handover().confirm(long["id"])
        assert entry is None
        assert "按先前申请留给短班" in message

        short_entry, _ = handover().confirm(short["id"])
        assert short_entry is not None
        assert short_entry["status"] == STATUS_CONFIRMED

    def test_audit_reports_reservation_to_short_shift(self):
        short = apply_short()
        apply_long()
        handover().verify_cert(short["id"])
        handover().confirm(short["id"])

        audit = handover().audit("张岚")
        assert audit["resolution"] == "按先前申请留给短班"
        assert audit["reservation"]["id"] == short["id"]
        assert audit["confirmed"]["shift_type"] == "短班"

    def test_audit_switches_to_actual_confirmation_after_withdrawal(self):
        short = apply_short()
        long = apply_long()
        handover().verify_cert(short["id"])
        handover().confirm(short["id"])
        handover().withdraw(short["id"])
        handover().confirm(long["id"])
        handover().handover(long["id"])

        audit = handover().audit("张岚")
        assert "实际交接时已由长班确认" in audit["resolution"]

    def test_overlapping_shifts_cannot_both_confirm_same_crew(self):
        short = apply_short(cert="CERT-ZL-OLD", voucher="V-OLD-SHORT")
        long = apply_long(cert="CERT-ZL-NEW", voucher="V-NEW-LONG")
        handover().verify_cert(long["id"])

        first, _ = handover().confirm(short["id"])
        assert first is not None
        second, message = handover().confirm(long["id"])
        assert second is None
        assert "交叠班次" in message


class TestConcurrency:
    def test_same_application_only_one_confirmation(self):
        short = apply_short(cert="CERT-ZL-OLD")
        results: list[tuple[object, str]] = []

        def worker() -> None:
            results.append(handover().confirm(short["id"]))

        threads = [threading.Thread(target=worker) for _ in range(2)]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join()

        successes = [entry for entry, _ in results if entry is not None]
        assert len(successes) == 1

    def test_two_requests_on_overlapping_shifts_only_one_wins(self):
        short = apply_short(cert="CERT-ZL-OLD", voucher="C-SHORT")
        long = apply_long(cert="CERT-ZL-NEW", voucher="C-LONG")
        handover().verify_cert(long["id"])
        assert long["status"] == STATUS_READY

        results: list[tuple[object, str]] = []

        def worker(entry_id: int) -> None:
            results.append(handover().confirm(entry_id))

        threads = [
            threading.Thread(target=worker, args=(short["id"],)),
            threading.Thread(target=worker, args=(long["id"],)),
        ]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join()

        successes = [entry for entry, _ in results if entry is not None]
        assert len(successes) == 1


class TestWithdrawAndReport:
    def test_withdrawn_voucher_cannot_report_handover(self):
        short = apply_short()
        long = apply_long()
        handover().verify_cert(short["id"])
        handover().confirm(short["id"])
        entry, message = handover().withdraw(short["id"])
        assert entry is not None, message
        assert entry["status"] == STATUS_WITHDRAWN

        rejected, reason = handover().report("TP-20261120-001", "李强")
        assert rejected is None
        assert "已随替班确认撤回而失效" in reason

        long_entry, long_message = handover().confirm(long["id"])
        assert long_entry is not None, long_message
        done, done_message = handover().report("TP-20261120-002", "张岚")
        assert done is not None, done_message
        assert done["status"] == STATUS_HANDED

    def test_original_short_crew_keeps_original_post_after_long_handover(self):
        short = apply_short()
        long = apply_long()
        handover().verify_cert(short["id"])
        handover().confirm(short["id"])
        handover().withdraw(short["id"])
        handover().confirm(long["id"])
        handover().handover(long["id"])

        block = position_view("大副")
        shifts = {item["shift_type"]: item for item in block["shifts"]}
        assert shifts["短班"]["original"] == "李强"
        assert shifts["短班"]["original_eligible"] is True
        assert shifts["长班"]["substitute"] == "张岚"
        assert shifts["长班"]["original_eligible"] is False

    def test_original_crew_keeps_handover_right_before_confirmation(self):
        short = apply_short()
        block = position_view("大副")
        shifts = {item["shift_type"]: item for item in block["shifts"]}
        assert short["status"] == STATUS_PENDING_CERT
        assert shifts["短班"]["original_eligible"] is True
        assert shifts["短班"]["original_status"] == "原班在岗，保有交接资格"

    def test_handed_back_application_cannot_reconfirm(self):
        short = apply_short()
        handover().verify_cert(short["id"])
        handover().confirm(short["id"])
        done, message = handover().handover(short["id"])
        assert done is not None, message

        again, reason = handover().confirm(short["id"])
        assert again is None
        assert "已交接" in reason or "已确认" in reason

    def test_report_with_other_crews_voucher_rejected(self):
        long = apply_long()
        handover().verify_cert(long["id"])
        handover().confirm(long["id"])
        rejected, reason = handover().report("TP-20261120-002", "李强")
        assert rejected is None
        assert "不能由" in reason
