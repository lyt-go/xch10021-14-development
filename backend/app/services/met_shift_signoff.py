"""气象班次签收单：同班船站报文整批签收、缺项登记并交模型使用。

归并规则：以报文的实际观测时刻是否落入班段为准，不按上传发生的日期归组；
同站同观测时刻的修订只占一格（取修订序号最大者）；签收时把缺风速的时段
和规定时次内无报文的时段记入缺项，供模型运行回执复核。
"""
from __future__ import annotations

from datetime import datetime
from typing import Any

from app.services.base import BaseModuleService
from app.services.shift_common import (
    MOMENT_DISPLAY,
    expected_moments,
    in_segment,
    latest_revision_rows,
    missing_items,
    normalize_moment,
    parse_moment,
    split_items,
)
from app.store import store

OBS_MODULE = "meteorological_obs"


class MetShiftSignoffService(BaseModuleService):
    MODULE = "met_shift_signoff"
    ENTITY = "班次签收单"
    OPERATION_TERM = "整批签收"
    ACTION_HOLD = None
    LIST_FIELDS = ["签收单号", "班次名称", "班段开始", "班段结束", "值班员", "规定时次",
                   "签收时间", "报文份数", "缺项时段", "补报份数", "备注说明"]
    REQUIRED_FIELDS = ["签收单号", "班次名称", "班段开始", "班段结束", "值班员"]
    STATUS_ORDER = ["待签收", "已签收", "已交模型"]
    ACTION_RULES = {"整批签收": "已签收", "交模型使用": "已交模型"}
    NEGATIVE_ACTIONS = []

    def _create_entry(self, values: dict[str, Any]) -> tuple[dict[str, Any] | None, list[str]]:
        missing = [
            field for field in self.REQUIRED_FIELDS
            if not str(values.get(field) or "").strip()
        ]
        if missing:
            return None, [f"缺少必填字段：{'、'.join(missing)}"]
        start = parse_moment(values.get("班段开始"))
        end = parse_moment(values.get("班段结束"))
        if start is None or end is None:
            return None, ["班段开始/班段结束格式不正确，应为 YYYY-MM-DD HH:MM"]
        if not start < end:
            return None, ["班段结束必须晚于班段开始"]
        number = str(values.get("签收单号") or "").strip()
        for row in store.rows(self.MODULE):
            if str(row.get("签收单号") or "").strip() == number:
                return None, [f"签收单号 {number} 已存在"]
            other_start = parse_moment(row.get("班段开始"))
            other_end = parse_moment(row.get("班段结束"))
            if other_start and other_end and start < other_end and other_start < end:
                return None, [f"班段与签收单 {row.get('签收单号')} 重叠，一份报文只能归一份班次"]
        rows = store.rows(self.MODULE)
        entry = {"id": max((int(row.get("id", 0)) for row in rows), default=0) + 1}
        entry.update({field: values.get(field) for field in self.LIST_FIELDS})
        entry["班段开始"] = start.strftime(MOMENT_DISPLAY)
        entry["班段结束"] = end.strftime(MOMENT_DISPLAY)
        entry["签收时间"] = ""
        entry["报文份数"] = 0
        entry["缺项时段"] = ""
        entry["补报份数"] = 0
        entry["签收清单"] = []
        entry["补报清单"] = []
        entry["status"] = self.STATUS_ORDER[0]
        entry["pending"] = True
        entry["abnormal"] = False
        rows.append(entry)
        return entry, []

    def run_action(self, entry_id: int, action: str) -> tuple[dict[str, Any] | None, str]:
        # 整批签收要同事务读报文、写签收单。
        with store.edit(self.MODULE, OBS_MODULE):
            return self._run_action(entry_id, action)

    def _run_action(self, entry_id: int, action: str) -> tuple[dict[str, Any] | None, str]:
        entry = store.find(self.MODULE, entry_id)
        if entry is None:
            return None, f"{self.ENTITY} {entry_id} 不存在或已归档"
        if action == "整批签收":
            return self._sign_off(entry)
        if action == "交模型使用":
            if entry.get("status") != "已签收":
                return None, "仅已签收的班次签收单可交模型使用"
            entry["status"] = "已交模型"
            entry["pending"] = False
            entry["abnormal"] = False
            return entry, f"{self.ENTITY}已交模型使用"
        return None, f"动作「{action}」不属于{self.MODULE}可执行范围"

    def _sign_off(self, entry: dict[str, Any]) -> tuple[dict[str, Any] | None, str]:
        if entry.get("status") != "待签收":
            return None, "仅待签收的班次签收单可整批签收"
        start = parse_moment(entry["班段开始"])
        end = parse_moment(entry["班段结束"])
        # 按实际观测时刻归并班段内报文，与上传日期无关。
        reports = [
            row for row in store.rows(OBS_MODULE)
            if (moment := parse_moment(row.get("观测时间"))) is not None
            and in_segment(moment, start, end)
        ]
        slots = latest_revision_rows(reports)
        manifest = [
            {
                "记录id": row["id"],
                "观测站点": row.get("观测站点") or "",
                "观测时间": row.get("观测时间") or "",
                "风速读数": row.get("风速读数") or "",
                "风向数据": row.get("风向数据") or "",
                "提交方": row.get("提交方") or "",
                "修订序号": row.get("修订序号") or 1,
            }
            for row in sorted(
                slots.values(),
                key=lambda item: (str(item.get("观测时间") or ""), str(item.get("观测站点") or "")),
            )
        ]
        # 归并进清单的报文（含同槽位的历史修订）一并归属本班次。
        signed_ids = {row["id"] for row in reports}
        for row in store.rows(OBS_MODULE):
            if row["id"] in signed_ids:
                row["签收单号"] = entry["签收单号"]
                if row.get("status") in ("待观测", "已记录"):
                    row["status"] = "已签收"
                    row["pending"] = False
        gaps = [
            f"{slot['观测站点']} {slot['观测时间']}（缺{'、'.join(missing_items(slot))}）"
            for slot in manifest
            if missing_items(slot)
        ]
        covered_times = {slot["观测时间"] for slot in manifest}
        for moment in expected_moments(start, end, split_items(entry.get("规定时次"))):
            label = moment.strftime(MOMENT_DISPLAY)
            if label not in covered_times:
                gaps.append(f"{label}（无报文）")
        entry["签收清单"] = manifest
        entry["签收时间"] = datetime.now().strftime(MOMENT_DISPLAY)
        entry["报文份数"] = len(manifest)
        entry["缺项时段"] = "、".join(gaps)
        entry["status"] = "已签收"
        entry["pending"] = True
        entry["abnormal"] = False
        return entry, f"班次签收单已整批签收：报文{len(manifest)}份，缺项{len(gaps)}个时段"

    def get_entry(self, entry_id: int) -> dict[str, Any] | None:
        entry = store.find(self.MODULE, entry_id)
        if entry is None:
            return None
        detail = dict(entry)
        # 班段内仍未签收的记录：明确提交方和当前缺项，便于值班员催报。
        start = parse_moment(entry.get("班段开始"))
        end = parse_moment(entry.get("班段结束"))
        unsigned = []
        if start and end:
            for row in store.rows(OBS_MODULE):
                moment = parse_moment(row.get("观测时间"))
                if moment is None or not in_segment(moment, start, end):
                    continue
                if str(row.get("签收单号") or "").strip():
                    continue
                unsigned.append({
                    "记录id": row["id"],
                    "观测站点": row.get("观测站点") or "",
                    "观测时间": row.get("观测时间") or "",
                    "提交方": row.get("提交方") or "",
                    "缺项": row.get("缺项") or "",
                    "当前状态": row.get("status") or "",
                })
        detail["未签收记录"] = unsigned
        return detail
