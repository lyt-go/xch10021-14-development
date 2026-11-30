"""气象班次签收单场景测试。

运行方式：cd backend && .venv/bin/python -m unittest discover -s tests -v

覆盖需求要点：
- 班次跨零点按实际观测时刻归并，不按上传日期归组；
- 迟到报文进补报清单，不改写已签收的格子；
- 同站同观测时刻的修订只占一格；
- 不同日期同一钟点（23:50）的报文不混入彼此夜班；
- 运行回执记清采用的班次与仍需复验的时段，快照不随后到补报改变；
- 未签收记录明确提交方和当前缺项。
"""
from __future__ import annotations

import json
import os
import sys
import tempfile
import unittest

BASE_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, BASE_DIR)
os.environ["WORKBENCH_DB"] = os.path.join(
    tempfile.mkdtemp(prefix="workbench-test-"), "test.sqlite3"
)

from app.services import service_for  # noqa: E402

OBS = service_for("meteorological_obs")
SIGN = service_for("met_shift_signoff")
SIM = service_for("model_simulation")


def make_sheet(number: str, start: str, end: str, clocks: str = "", keeper: str = "值班员测试"):
    entry, problems = SIGN.create_entry({
        "签收单号": number,
        "班次名称": "夜班",
        "班段开始": start,
        "班段结束": end,
        "值班员": keeper,
        "规定时次": clocks,
    })
    assert not problems, problems
    return entry


def make_obs(station: str, moment: str, wind: str = "6.5", upload: str = "",
             submitter: str = "船站测试", **extra):
    values = {
        "观测站点": station,
        "观测时间": moment,
        "风速读数": wind,
        "风向数据": "偏北风3级",
        "提交方": submitter,
        "上传时间": upload,
    }
    values.update(extra)
    entry, problems = OBS.create_entry(values)
    assert not problems, problems
    return entry


def make_sim(adopted: str = ""):
    entry, problems = SIM.create_entry({
        "模拟主题": "测试夜间运行",
        "模型类型": "风场驱动模型",
        "输入参数": "网格0.1°，步长600s",
        "采用班次": adopted,
        "操作人": "模型员测试",
    })
    assert not problems, problems
    return entry


class ShiftGroupingTest(unittest.TestCase):
    """班次归并：按观测时刻落入班段，与上传日期无关。"""

    def test_late_upload_before_signoff_joins_previous_night_shift(self):
        # 23:50 观测、次日 00:02 上传，但在签收前到达：仍归前一夜班。
        sheet = make_sheet("T1-20261210-N", "2026-12-10 20:00", "2026-12-11 08:00")
        report = make_obs("测试船A", "2026-12-10 23:50", wind="7.7",
                          upload="2026-12-11 00:02")
        signed, message = SIGN.run_action(sheet["id"], "整批签收")
        self.assertIsNotNone(signed, message)
        self.assertEqual(signed["报文份数"], 1)
        self.assertEqual(signed["签收清单"][0]["观测时间"], "2026-12-10 23:50")
        stored = OBS.get_entry(report["id"])
        self.assertEqual(stored["status"], "已签收")
        self.assertEqual(stored["签收单号"], "T1-20261210-N")

    def test_late_report_after_signoff_becomes_supplement(self):
        # 值班员先批量交班，23:50 报文 00:02 才到：记为补报，不改已签收清单。
        sheet = make_sheet("T2-20261220-N", "2026-12-20 20:00", "2026-12-21 08:00",
                           clocks="20:00,23:50")
        make_obs("测试船B", "2026-12-20 20:00", wind="6.0", upload="2026-12-20 20:03")
        signed, message = SIGN.run_action(sheet["id"], "整批签收")
        self.assertIsNotNone(signed, message)
        self.assertEqual(signed["报文份数"], 1)
        self.assertIn("2026-12-20 23:50（无报文）", signed["缺项时段"])

        late = make_obs("测试船B", "2026-12-20 23:50", wind="8.2",
                        upload="2026-12-21 00:02")
        self.assertEqual(late["status"], "补报")
        self.assertTrue(late["补报标记"])
        self.assertEqual(late["签收单号"], "T2-20261220-N")

        after = SIGN.get_entry(sheet["id"])
        self.assertEqual(after["补报份数"], 1)
        self.assertEqual(after["补报清单"][0]["观测时间"], "2026-12-20 23:50")
        # 已签收的格子和缺项记录保持原样。
        self.assertEqual(len(after["签收清单"]), 1)
        self.assertEqual(after["签收清单"][0]["观测时间"], "2026-12-20 20:00")
        self.assertIn("2026-12-20 23:50（无报文）", after["缺项时段"])

    def test_same_clock_time_on_two_nights_not_mixed(self):
        # 两个夜晚同一钟点 23:50 的来报各归各的夜班，第二晚不混入第一夜。
        sheet1 = make_sheet("T4-20270201-N", "2027-02-01 20:00", "2027-02-02 08:00")
        sheet2 = make_sheet("T4-20270202-N", "2027-02-02 20:00", "2027-02-03 08:00")
        night1 = make_obs("测试船D", "2027-02-01 23:50", wind="7.0")
        night2 = make_obs("测试船D", "2027-02-02 23:50", wind="7.5")

        signed1, message = SIGN.run_action(sheet1["id"], "整批签收")
        self.assertIsNotNone(signed1, message)
        self.assertEqual([slot["观测时间"] for slot in signed1["签收清单"]],
                         ["2027-02-01 23:50"])

        # 第一夜签收后，第二晚 23:50 的修订到达：不进第一夜的单子。
        revision = make_obs("测试船D", "2027-02-02 23:50", wind="9.9")
        self.assertEqual(revision["修订序号"], 2)
        self.assertEqual(revision["status"], "待观测")
        after1 = SIGN.get_entry(sheet1["id"])
        self.assertEqual(after1["补报份数"], 0)
        self.assertEqual(len(after1["签收清单"]), 1)

        signed2, message = SIGN.run_action(sheet2["id"], "整批签收")
        self.assertIsNotNone(signed2, message)
        self.assertEqual(len(signed2["签收清单"]), 1)
        self.assertEqual(signed2["签收清单"][0]["观测时间"], "2027-02-02 23:50")
        self.assertEqual(signed2["签收清单"][0]["风速读数"], "9.9")
        self.assertEqual(OBS.get_entry(night1["id"])["签收单号"], "T4-20270201-N")
        self.assertEqual(OBS.get_entry(night2["id"])["签收单号"], "T4-20270202-N")
        self.assertEqual(OBS.get_entry(revision["id"])["签收单号"], "T4-20270202-N")


class RevisionSlotTest(unittest.TestCase):
    """同站同观测时刻的修订不得重复占格。"""

    def test_revisions_share_one_slot_with_latest_value(self):
        sheet = make_sheet("T3-20270105-N", "2027-01-05 20:00", "2027-01-06 08:00")
        first = make_obs("测试船C", "2027-01-05 23:50", wind="8.0")
        second = make_obs("测试船C", "2027-01-05 23:50", wind="8.6")
        self.assertEqual(first["修订序号"], 1)
        self.assertEqual(second["修订序号"], 2)

        signed, message = SIGN.run_action(sheet["id"], "整批签收")
        self.assertIsNotNone(signed, message)
        self.assertEqual(signed["报文份数"], 1)
        self.assertEqual(len(signed["签收清单"]), 1)
        self.assertEqual(signed["签收清单"][0]["风速读数"], "8.6")
        self.assertEqual(signed["签收清单"][0]["修订序号"], 2)
        # 两版报文都归属本班次，但清单只占一格。
        self.assertEqual(OBS.get_entry(first["id"])["签收单号"], "T3-20270105-N")
        self.assertEqual(OBS.get_entry(second["id"])["签收单号"], "T3-20270105-N")


class UnsignedRecordTest(unittest.TestCase):
    """未被签收的记录明确提交方和当前缺项。"""

    def test_unsigned_records_show_submitter_and_missing_items(self):
        sheet = make_sheet("T6-20270401-N", "2027-04-01 20:00", "2027-04-02 08:00")
        report = make_obs("测试船F", "2027-04-01 21:00", wind="",
                          submitter="船站测试F")
        self.assertEqual(report["缺项"], "风速读数")

        detail = SIGN.get_entry(sheet["id"])
        unsigned = [item for item in detail["未签收记录"]
                    if item["记录id"] == report["id"]]
        self.assertEqual(len(unsigned), 1)
        self.assertEqual(unsigned[0]["提交方"], "船站测试F")
        self.assertEqual(unsigned[0]["缺项"], "风速读数")


class ModelRunReceiptTest(unittest.TestCase):
    """运行回执：记清采用的班次与仍需复验的时段，快照不随后续同步改变。"""

    def test_receipt_snapshot_and_late_supplement_visible_to_reviewer(self):
        sheet = make_sheet("T5-20270301-N", "2027-03-01 20:00", "2027-03-02 08:00",
                           clocks="20:00,23:50")
        make_obs("测试船E", "2027-03-01 20:00", wind="6.5", upload="2027-03-01 20:02")
        signed, message = SIGN.run_action(sheet["id"], "整批签收")
        self.assertIsNotNone(signed, message)
        handed, message = SIGN.run_action(sheet["id"], "交模型使用")
        self.assertIsNotNone(handed, message)

        sim = make_sim(adopted="T5-20270301-N")
        started, message = SIM.run_action(sim["id"], "开始模拟")
        self.assertIsNotNone(started, message)
        submitted, message = SIM.run_action(sim["id"], "提交结果")
        self.assertIsNotNone(submitted, message)
        self.assertEqual(submitted["验证状态"], "缺测待核验")

        receipt = json.loads(submitted["运行回执"])
        self.assertEqual([item["签收单号"] for item in receipt["采用班次"]],
                         ["T5-20270301-N"])
        self.assertEqual(len(receipt["风速输入"]), 1)
        self.assertEqual(receipt["风速输入"][0]["观测时间"], "2027-03-01 20:00")
        self.assertTrue(any("2027-03-01 23:50" in slot for slot in receipt["缺测时段"]))

        # 迟到报文到达并完成同步。
        late = make_obs("测试船E", "2027-03-01 23:50", wind="8.2",
                        upload="2027-03-02 00:02")
        self.assertEqual(late["status"], "补报")
        synced, message = OBS.run_action(late["id"], "同步上传")
        self.assertIsNotNone(synced, message)
        self.assertEqual(synced["status"], "已同步")

        # 重新打开原运行详情：当时的风速输入快照不变，后到的补报可查。
        detail = SIM.get_entry(sim["id"])
        reopened = json.loads(detail["运行回执"])
        self.assertEqual(reopened, receipt)
        self.assertEqual(len(detail["补报动态"]), 1)
        supplement = detail["补报动态"][0]
        self.assertEqual(supplement["观测时间"], "2027-03-01 23:50")
        self.assertEqual(supplement["当前风速读数"], "8.2")
        self.assertEqual(supplement["当前状态"], "已同步")

    def test_blank_wind_slot_enters_verification_as_missing(self):
        # 清单里缺风速的时段按缺测进入核验。
        sheet = make_sheet("T8-20270501-N", "2027-05-01 20:00", "2027-05-02 08:00")
        make_obs("测试船G", "2027-05-01 21:00", wind="")
        signed, message = SIGN.run_action(sheet["id"], "整批签收")
        self.assertIsNotNone(signed, message)
        self.assertIn("缺风速读数", signed["缺项时段"])

        sim = make_sim(adopted="T8-20270501-N")
        SIM.run_action(sim["id"], "开始模拟")
        submitted, message = SIM.run_action(sim["id"], "提交结果")
        self.assertIsNotNone(submitted, message)
        self.assertEqual(submitted["验证状态"], "缺测待核验")
        receipt = json.loads(submitted["运行回执"])
        self.assertTrue(any("缺风速读数" in slot for slot in receipt["缺测时段"]))

    def test_submit_requires_adopted_signed_sheet(self):
        sim = make_sim(adopted="")
        SIM.run_action(sim["id"], "开始模拟")
        rejected, message = SIM.run_action(sim["id"], "提交结果")
        self.assertIsNone(rejected)
        self.assertIn("采用班次", message)

        pending_sheet = make_sheet("T7-20270601-N", "2027-06-01 20:00", "2027-06-02 08:00")
        sim2 = make_sim(adopted="T7-20270601-N")
        SIM.run_action(sim2["id"], "开始模拟")
        rejected, message = SIM.run_action(sim2["id"], "提交结果")
        self.assertIsNone(rejected)
        self.assertIn("尚未签收", message)

        sim3 = make_sim(adopted="T7-NO-SUCH")
        SIM.run_action(sim3["id"], "开始模拟")
        rejected, message = SIM.run_action(sim3["id"], "提交结果")
        self.assertIsNone(rejected)
        self.assertIn("不存在", message)


if __name__ == "__main__":
    unittest.main()
