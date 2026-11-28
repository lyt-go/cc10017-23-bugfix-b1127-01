"""勘察报告领域服务：报告按 编写中→待校核→待审定→已发布 流转。

批准发布必须关联本轮正式审查回执：质量审查签署时锁定了被审版次，
只有为当前版次实际办理的有效意见（已通过且签署版次一致）才能放行。
修订版到达用「登记修订」记录新版次，旧版意见不覆盖新稿。
"""
from __future__ import annotations

import re
from typing import Any

from app.services.base import BaseModuleService
from app.store import store


def _split_items(text: Any) -> list[str]:
    parts = re.split(r"[；;、\n]+", str(text or ""))
    return [part.strip() for part in parts if part.strip()]


class SurveyReportService(BaseModuleService):
    MODULE = "survey_report"
    ENTITY = "报告编制"
    LIST_FIELDS = ["报告编号", "所属项目", "报告章节", "编写人", "校核人", "审定人", "报告状态", "备注说明"]
    REQUIRED_FIELDS = ["报告编号", "所属项目", "报告章节"]
    STATUS_ORDER = ["编写中", "待校核", "待审定", "已发布"]
    ACTION_RULES = {"提交校核": "待校核", "审定通过": "待审定", "批准发布": "已发布"}
    ACTION_GUARDS = {
        "提交校核": {"编写中"},
        "审定通过": {"待校核"},
        "批准发布": {"待审定"},
    }
    NEGATIVE_ACTIONS = []
    REVISE_ACTION = "登记修订"
    REVISE_FROM = {"编写中", "待校核", "待审定"}

    def create_entry(self, values: dict[str, Any]) -> tuple[dict[str, Any] | None, list[str]]:
        entry, missing = super().create_entry(values)
        if entry is not None:
            entry["版次"] = 1
            entry["报告状态"] = entry.get("报告状态") or "编写中"
        return entry, missing

    def get_entry(self, entry_id: int) -> dict[str, Any] | None:
        entry = store.find(self.MODULE, entry_id)
        if entry is None:
            return None
        result = dict(entry)
        result["发布资格"] = self.release_eligibility(entry)
        return result

    def run_action(
        self, entry_id: int, action: str, remark: str | None = None
    ) -> tuple[dict[str, Any] | None, str, bool]:
        if action == self.REVISE_ACTION:
            return self._register_revision(entry_id, remark)
        if action == "批准发布":
            return self._approve_release(entry_id)
        entry, message, ok = super().run_action(entry_id, action, remark)
        if ok and entry is not None:
            entry["报告状态"] = entry["status"]
        return entry, message, ok

    # ---- 修订登记 ----

    def _register_revision(
        self, entry_id: int, remark: str | None
    ) -> tuple[dict[str, Any] | None, str, bool]:
        entry = store.find(self.MODULE, entry_id)
        if entry is None:
            return None, f"{self.ENTITY} {entry_id} 不存在或已归档", False
        with self._lock:
            status = entry.get("status")
            if status not in self.REVISE_FROM:
                return entry, f"报告当前状态为「{status}」，不能登记修订", False
            entry["版次"] = int(entry.get("版次") or 1) + 1
            if remark:
                note = f"第{entry['版次']}版修订：{remark}"
                entry["备注说明"] = f"{entry.get('备注说明') or ''}；{note}".strip("；")
            version = entry["版次"]
        return entry, (
            f"报告修订版已登记，当前第{version}版；"
            "此前签署的审查意见不覆盖本版次，需重新受理"
        ), True

    # ---- 批准发布 ----

    def _approve_release(self, entry_id: int) -> tuple[dict[str, Any] | None, str, bool]:
        entry = store.find(self.MODULE, entry_id)
        if entry is None:
            return None, f"{self.ENTITY} {entry_id} 不存在或已归档", False
        with self._lock:
            if entry.get("status") != "待审定":
                return entry, (
                    f"报告当前状态为「{entry.get('status')}」，不能批准发布（需处于：待审定）"
                ), False
            eligibility = self.release_eligibility(entry)
            if not eligibility["可发布"]:
                result = dict(entry)
                result["发布资格"] = eligibility
                message = (
                    f"报告{entry.get('报告编号')}第{eligibility['当前版次']}版"
                    f"{eligibility['原因']}；"
                    f"尚缺章目：{'、'.join(eligibility['尚缺章目'])}；"
                    f"本轮可继续：{'；'.join(eligibility['本轮可继续'])}"
                )
                return result, message, False
            receipt = eligibility["有效回执"]
            entry["status"] = "已发布"
            entry["报告状态"] = "已发布"
            entry["pending"] = False
            entry["abnormal"] = False
            entry["审查回执"] = receipt["id"]
            entry["发布版次"] = eligibility["当前版次"]
            version = eligibility["当前版次"]
        return entry, f"报告编制已批准发布（第{version}版，关联审查回执#{receipt['id']}）", True

    def release_eligibility(self, entry: dict[str, Any]) -> dict[str, Any]:
        """核对本报告各版次的正式审查回执，给出旧稿与更正版各自的发布资格。"""
        current = int(entry.get("版次") or 1)
        number = str(entry.get("报告编号") or "")
        receipts = [
            row for row in store.rows("quality_check")
            if number and number in str(row.get("审查对象") or "")
        ]
        valid = [
            row for row in receipts
            if row.get("status") == "已通过" and row.get("签署版次") == current
        ]
        returned = [
            row for row in receipts
            if row.get("status") == "需整改" and row.get("受理版次") in (None, current)
        ]
        signed_versions = sorted({
            int(row["签署版次"]) for row in receipts
            if row.get("签署版次") is not None
        })
        versions: list[dict[str, Any]] = []
        for version in sorted(set(signed_versions) | {current}):
            version_valid = [
                row for row in receipts
                if row.get("status") == "已通过" and row.get("签署版次") == version
            ]
            if version == current:
                note = (
                    "当前版次已有正式审查意见，可批准发布" if version_valid
                    else "当前版次尚无有效审查意见，需重新受理"
                )
            else:
                note = (
                    f"第{version}版已有正式审查意见，可办该版批准" if version_valid
                    else f"第{version}版无有效审查意见"
                )
            versions.append({
                "版次": version,
                "是否当前版": version == current,
                "有效意见": [row["id"] for row in version_valid],
                "可发布": bool(version_valid),
                "说明": note,
            })
        missing: list[str] = []
        for row in returned:
            missing.extend(_split_items(row.get("不符合项")))
        if not valid and not missing:
            missing = [
                f"第{current}版正式审查回执" if not receipts
                else f"第{current}版有效审查意见"
            ]
        if valid:
            reason, cont = "", []
        elif returned:
            reason = "审查已退回，不能批准发布"
            cont = [
                "按不符合项整改报告章节",
                "登记修订形成新版次",
                "重新受理审查（登记审查记录→开始审查→签署意见）",
            ]
        elif signed_versions:
            old = max(signed_versions)
            reason = f"无有效审查意见（正式意见签署的是第{old}版），不能批准发布"
            cont = [
                f"重新受理第{current}版新稿审查",
                f"或按第{old}版正式意见办理该版批准",
            ]
        else:
            reason = "尚未取得正式审查回执，不能批准发布"
            cont = ["登记质量审查记录", "开始审查完成受理", "签署意见形成正式回执"]
        return {
            "当前版次": current,
            "可发布": bool(valid),
            "有效回执": valid[0] if valid else None,
            "版本核对": versions,
            "尚缺章目": missing,
            "本轮可继续": cont,
            "原因": reason,
        }
