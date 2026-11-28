"""质量审查领域服务：审查记录按 待审查→审查中→已通过/需整改 顺序流转。

签署意见必须先完成受理（开始审查）：受理时快照被审报告的版次与章节，
正式意见由此定位到它实际审过的报告内容，供报告批准发布时核对本次受理。
"""
from __future__ import annotations

from datetime import date
from typing import Any

from app.services.base import BaseModuleService
from app.store import store


class QualityCheckService(BaseModuleService):
    MODULE = "quality_check"
    ENTITY = "审查记录"
    LIST_FIELDS = ["审查对象", "审查类型", "审查标准", "审查结论", "不符合项", "审查人", "审查日期", "备注说明"]
    REQUIRED_FIELDS = ["审查对象", "审查类型", "审查标准"]
    STATUS_ORDER = ["待审查", "审查中", "已通过", "需整改"]
    ACTION_RULES = {"开始审查": "审查中", "签署意见": "已通过", "退回整改": "需整改"}
    ACTION_GUARDS = {
        "开始审查": {"待审查"},
        "签署意见": {"审查中"},
        "退回整改": {"审查中"},
    }
    NEGATIVE_ACTIONS = ["退回整改"]

    def check_guard(self, entry: dict[str, Any], action: str) -> str | None:
        status = entry.get("status")
        allowed = self.ACTION_GUARDS.get(action)
        if allowed is not None and status not in allowed:
            if action == "签署意见" and status == "待审查":
                return (
                    "审查记录尚未受理（当前「待审查」），不能跳级签署意见；"
                    "请先执行「开始审查」完成本次受理"
                )
            if action == "签署意见" and status == "已通过":
                return "本轮审查已签署正式意见，不能重复签署"
            return (
                f"审查记录当前状态为「{status}」，不能执行「{action}」"
                f"（需处于：{'、'.join(sorted(allowed))}）"
            )
        return None

    def apply_side_effects(self, entry: dict[str, Any], action: str, remark: str | None) -> None:
        if action == "开始审查":
            self._accept(entry)
        elif action == "签署意见":
            self._sign(entry, remark)
        elif action == "退回整改":
            if remark:
                entry["不符合项"] = remark
            entry["审查结论"] = entry.get("审查结论") or "存在不符合项，退回整改"
            entry["审查日期"] = date.today().isoformat()

    def run_action(
        self, entry_id: int, action: str, remark: str | None = None
    ) -> tuple[dict[str, Any] | None, str, bool]:
        entry, message, ok = super().run_action(entry_id, action, remark)
        if ok and entry is not None and action == "退回整改":
            # 需整改不是终点：整改期间记录保持待处理
            entry["pending"] = True
        return entry, message, ok

    # ---- 受理与签署 ----

    def _accept(self, entry: dict[str, Any]) -> None:
        """受理本次审查：快照被审报告的版次与章节，正式意见据此定位内容。"""
        entry["受理日期"] = date.today().isoformat()
        report = self._find_report(entry.get("审查对象"))
        if report is not None:
            entry["审查对象编号"] = report.get("报告编号")
            entry["受理版次"] = report.get("版次", 1)
            entry["受理章节"] = report.get("报告章节", "")

    def _sign(self, entry: dict[str, Any], remark: str | None) -> None:
        if entry.get("受理版次") is None:
            # 兼容审查中但未经本流程受理的旧记录：补做受理快照
            self._accept(entry)
        entry["审查结论"] = remark or entry.get("审查结论") or "符合审查标准要求，同意通过"
        entry["审查日期"] = date.today().isoformat()
        if entry.get("受理版次") is not None:
            # 正式意见锁定受理时的版次，修订版到达后也不漂移
            entry["签署版次"] = entry["受理版次"]

    @staticmethod
    def _find_report(review_target: Any) -> dict[str, Any] | None:
        target = str(review_target or "")
        if not target:
            return None
        for report in store.rows("survey_report"):
            number = str(report.get("报告编号") or "")
            if number and number in target:
                return report
        return None
