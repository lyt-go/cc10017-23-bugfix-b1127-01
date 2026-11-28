"""质量审查签署顺序与报告批准发布回执核对测试。

场景覆盖：
1. 待审查记录跳级签署 → 拒绝，审查列表不得错误显示已通过，
   报告也不能使用这份回执批准发布；
2. 正常开始审查后，修订版在签署期间到达 → 旧稿与更正版各自的发布资格；
3. 签署被退回 → 报告入口返回尚缺章目与本轮可继续办理的部分；
4. 两位审查人并发签署同一轮 → 只生效一个正式结果；
5. 获准发布的报告版次必须关联为它实际办理的有效意见。
"""
from __future__ import annotations

import threading

from fastapi.testclient import TestClient

from app.main import app
from app.services import service_for
from app.store import store

client = TestClient(app)

_counter = 0


def _new_report_ready() -> tuple[int, str]:
    """登记一份报告并走完 提交校核→审定通过，进入待审定。"""
    global _counter
    _counter += 1
    number = f"BG-REVIEW-{_counter:04d}"
    resp = client.post("/api/survey_report", json={"values": {
        "报告编号": number, "所属项目": "PROJ-0002",
        "报告章节": "第3章 场地工程地质条件", "编写人": "李工",
        "校核人": "张工", "审定人": "总工办", "报告状态": "编写中",
        "备注说明": "签署顺序测试",
    }})
    assert resp.json()["ok"] is True
    report_id = resp.json()["entry"]["id"]
    for action in ("提交校核", "审定通过"):
        resp = client.post(f"/api/survey_report/{report_id}/actions",
                           json={"action": action})
        assert resp.json()["ok"] is True, resp.json()["message"]
    return report_id, number


def _new_check(number: str) -> int:
    """登记一条针对指定报告的质量审查记录（待审查）。"""
    resp = client.post("/api/quality_check", json={"values": {
        "审查对象": f"{number}勘察报告", "审查类型": "报告审查",
        "审查标准": "《岩土工程勘察规范》GB50021",
        "审查结论": "", "不符合项": "", "审查人": "质检部",
        "审查日期": "", "备注说明": "",
    }})
    assert resp.json()["ok"] is True
    return resp.json()["entry"]["id"]


def _act(module: str, entry_id: int, action: str, remark: str | None = None) -> dict:
    payload: dict = {"action": action}
    if remark is not None:
        payload["remark"] = remark
    return client.post(f"/api/{module}/{entry_id}/actions", json=payload).json()


class TestSignOrder:
    """签署顺序：未受理不得跳级签署"""

    def test_sign_before_acceptance_rejected(self):
        report_id, number = _new_report_ready()
        check_id = _new_check(number)

        result = _act("quality_check", check_id, "签署意见")
        assert result["ok"] is False
        assert "尚未受理" in result["message"]

        # 状态保持待审查，审查列表不得错误显示已通过
        entry = client.get(f"/api/quality_check/{check_id}").json()
        assert entry["status"] == "待审查"
        passed = client.get("/api/quality_check", params={"status": "已通过"}).json()["items"]
        assert check_id not in [item["id"] for item in passed]

        # 这份记录形不成正式回执，报告不能据此批准发布
        result = _act("survey_report", report_id, "批准发布")
        assert result["ok"] is False
        assert "尚未取得正式审查回执" in result["message"]
        assert client.get(f"/api/survey_report/{report_id}").json()["status"] == "待审定"

    def test_return_before_acceptance_rejected(self):
        _, number = _new_report_ready()
        check_id = _new_check(number)
        result = _act("quality_check", check_id, "退回整改")
        assert result["ok"] is False
        assert client.get(f"/api/quality_check/{check_id}").json()["status"] == "待审查"

    def test_double_sign_rejected(self):
        _, number = _new_report_ready()
        check_id = _new_check(number)
        assert _act("quality_check", check_id, "开始审查")["ok"] is True
        assert _act("quality_check", check_id, "签署意见")["ok"] is True
        result = _act("quality_check", check_id, "签署意见")
        assert result["ok"] is False
        assert "不能重复签署" in result["message"]


class TestReleaseWithReceipt:
    """批准发布必须关联为当前版次实际办理的正式审查回执"""

    def test_full_round_release_links_receipt(self):
        report_id, number = _new_report_ready()
        check_id = _new_check(number)

        assert _act("quality_check", check_id, "开始审查")["ok"] is True
        check = client.get(f"/api/quality_check/{check_id}").json()
        assert check["受理版次"] == 1
        assert check["审查对象编号"] == number

        assert _act("quality_check", check_id, "签署意见")["ok"] is True
        check = client.get(f"/api/quality_check/{check_id}").json()
        assert check["status"] == "已通过"
        assert check["签署版次"] == 1  # 正式意见定位到它审过的版次

        result = _act("survey_report", report_id, "批准发布")
        assert result["ok"] is True, result["message"]
        report = result["entry"]
        assert report["status"] == "已发布"
        assert report["审查回执"] == check_id
        assert report["发布版次"] == 1

    def test_release_without_any_receipt_rejected(self):
        report_id, _ = _new_report_ready()
        result = _act("survey_report", report_id, "批准发布")
        assert result["ok"] is False
        assert "尚未取得正式审查回执" in result["message"]
        eligibility = result["entry"]["发布资格"]
        assert eligibility["可发布"] is False
        assert eligibility["尚缺章目"] == ["第1版正式审查回执"]
        assert eligibility["本轮可继续"]

    def test_release_guard_on_status(self):
        resp = client.post("/api/survey_report", json={"values": {
            "报告编号": "BG-REVIEW-DRAFT", "所属项目": "PROJ-0002",
            "报告章节": "第1章 前言", "编写人": "李工",
        }})
        report_id = resp.json()["entry"]["id"]
        result = _act("survey_report", report_id, "批准发布")
        assert result["ok"] is False
        assert "待审定" in result["message"]


class TestRevisionDuringSigning:
    """修订版在签署期间到达：旧稿与更正版各自的发布资格"""

    def test_old_opinion_cannot_release_new_revision(self):
        report_id, number = _new_report_ready()
        check_id = _new_check(number)

        # 受理第1版（初稿已被审阅）
        assert _act("quality_check", check_id, "开始审查")["ok"] is True

        # 修订版在签署还未返回时到达
        result = _act("survey_report", report_id, "登记修订",
                      remark="补充第5章承载力验算")
        assert result["ok"] is True
        assert result["entry"]["版次"] == 2

        # 签署返回：正式意见仍锁定受理时的第1版
        assert _act("quality_check", check_id, "签署意见")["ok"] is True
        check = client.get(f"/api/quality_check/{check_id}").json()
        assert check["签署版次"] == 1

        # 更正版（第2版）不能被第1版意见放行
        result = _act("survey_report", report_id, "批准发布")
        assert result["ok"] is False
        assert "第2版" in result["message"]
        assert "重新受理" in result["message"]

        # 报告人员可辨认：旧稿第1版有有效意见，更正版第2版需重新受理
        eligibility = result["entry"]["发布资格"]
        assert eligibility["当前版次"] == 2
        assert eligibility["可发布"] is False
        versions = {item["版次"]: item for item in eligibility["版本核对"]}
        assert versions[1]["可发布"] is True
        assert versions[1]["有效意见"] == [check_id]
        assert versions[2]["可发布"] is False
        assert "重新受理" in versions[2]["说明"]

        # 报告详情入口同样返回发布资格
        detail = client.get(f"/api/survey_report/{report_id}").json()
        assert detail["发布资格"]["可发布"] is False

        # 重新受理新稿：新一轮审查签署第2版后可批准发布
        check2_id = _new_check(number)
        assert _act("quality_check", check2_id, "开始审查")["ok"] is True
        assert client.get(f"/api/quality_check/{check2_id}").json()["受理版次"] == 2
        assert _act("quality_check", check2_id, "签署意见")["ok"] is True
        result = _act("survey_report", report_id, "批准发布")
        assert result["ok"] is True, result["message"]
        assert result["entry"]["审查回执"] == check2_id
        assert result["entry"]["发布版次"] == 2


class TestReturnedSigning:
    """签署被退回：报告入口返回尚缺章目与本轮可继续办理的部分"""

    def test_returned_receipt_blocks_release_with_details(self):
        report_id, number = _new_report_ready()
        check_id = _new_check(number)
        assert _act("quality_check", check_id, "开始审查")["ok"] is True
        result = _act("quality_check", check_id, "退回整改",
                      remark="第3章地层划分依据不足；第5章缺承载力验算")
        assert result["ok"] is True
        assert result["entry"]["status"] == "需整改"
        assert result["entry"]["不符合项"] == "第3章地层划分依据不足；第5章缺承载力验算"

        result = _act("survey_report", report_id, "批准发布")
        assert result["ok"] is False
        assert "尚缺章目" in result["message"]
        assert "本轮可继续" in result["message"]
        eligibility = result["entry"]["发布资格"]
        assert eligibility["尚缺章目"] == ["第3章地层划分依据不足", "第5章缺承载力验算"]
        assert any("重新受理" in item for item in eligibility["本轮可继续"])
        assert client.get(f"/api/survey_report/{report_id}").json()["status"] == "待审定"


class TestConcurrentSigning:
    """两位审查人并发签署同一轮：只生效一个正式结果"""

    def test_concurrent_sign_single_result(self):
        _, number = _new_report_ready()
        check_id = _new_check(number)
        assert _act("quality_check", check_id, "开始审查")["ok"] is True

        service = service_for("quality_check")
        barrier = threading.Barrier(2)
        results: list[tuple] = []

        def sign():
            barrier.wait()
            results.append(service.run_action(check_id, "签署意见"))

        threads = [threading.Thread(target=sign) for _ in range(2)]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join()

        assert sum(1 for _, _, ok in results if ok) == 1
        assert sum(1 for _, _, ok in results if not ok) == 1
        entry = store.find("quality_check", check_id)
        assert entry["status"] == "已通过"
        # 同一轮只产生一份正式意见
        signed = [
            row for row in store.rows("quality_check")
            if row.get("审查对象编号") == number and row.get("status") == "已通过"
        ]
        assert len(signed) == 1
