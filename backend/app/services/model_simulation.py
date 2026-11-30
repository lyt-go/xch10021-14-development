"""模型模拟领域服务：夜间运行提交时关联班次签收单并生成运行回执。

提交结果时把采用的班次清单、当时读到的风速输入和缺测时段固化成运行回执；
回执不再改动，观测同步后重开运行详情，审阅人仍能看到当时的输入，
后到补报以「补报动态」单独呈现。
"""
from __future__ import annotations

from datetime import datetime
import json
from typing import Any

from app.services.base import BaseModuleService
from app.services.shift_common import MOMENT_DISPLAY, SIGNED_STATUSES, split_items
from app.store import store

SIGNOFF_MODULE = "met_shift_signoff"
OBS_MODULE = "meteorological_obs"


class ModelSimulationService(BaseModuleService):
    MODULE = "model_simulation"
    ENTITY = "模拟记录"
    OPERATION_TERM = "开始模拟"
    ACTION_HOLD = None
    LIST_FIELDS = ["模拟主题", "模型类型", "输入参数", "采用班次", "模拟结果",
                   "验证状态", "操作人", "模拟日期", "备注说明"]
    REQUIRED_FIELDS = ["模拟主题", "模型类型", "输入参数"]
    STATUS_ORDER = ["待模拟", "模拟中", "已提交", "已验证"]
    ACTION_RULES = {"开始模拟": "模拟中", "提交结果": "已提交", "验证结果": "已验证"}
    NEGATIVE_ACTIONS = []

    def run_action(self, entry_id: int, action: str) -> tuple[dict[str, Any] | None, str]:
        # 提交结果要同事务读班次签收单，保证回执与清单一致。
        with store.edit(self.MODULE, SIGNOFF_MODULE):
            return self._run_action(entry_id, action)

    def _run_action(self, entry_id: int, action: str) -> tuple[dict[str, Any] | None, str]:
        entry = store.find(self.MODULE, entry_id)
        if entry is None:
            return None, f"{self.ENTITY} {entry_id} 不存在或已归档"
        if action == "提交结果":
            return self._submit_run(entry)
        if action == "验证结果":
            if entry.get("status") != "已提交":
                return None, "仅已提交的模拟记录可验证结果"
            entry["status"] = "已验证"
            entry["pending"] = False
            entry["abnormal"] = False
            entry["验证状态"] = "已核验"
            return entry, f"{self.ENTITY}已验证结果"
        return super()._run_action(entry_id, action)

    def _submit_run(self, entry: dict[str, Any]) -> tuple[dict[str, Any] | None, str]:
        adopted = split_items(entry.get("采用班次"))
        if not adopted:
            return None, "提交夜间运行前需在「采用班次」填写采用的班次签收单号"
        sheets = []
        for number in adopted:
            sheet = next(
                (row for row in store.rows(SIGNOFF_MODULE)
                 if str(row.get("签收单号") or "").strip() == number),
                None,
            )
            if sheet is None:
                return None, f"班次签收单 {number} 不存在"
            if sheet.get("status") not in SIGNED_STATUSES:
                return None, f"班次签收单 {number} 尚未签收，不能作为运行输入"
            sheets.append(sheet)
        wind_inputs: list[dict[str, Any]] = []
        missing_slots: list[str] = []
        for sheet in sheets:
            for slot in sheet.get("签收清单", []):
                wind_inputs.append({
                    "签收单号": sheet["签收单号"],
                    "观测站点": slot.get("观测站点") or "",
                    "观测时间": slot.get("观测时间") or "",
                    "风速读数": slot.get("风速读数") or "",
                    "风向数据": slot.get("风向数据") or "",
                    "提交方": slot.get("提交方") or "",
                })
                if not str(slot.get("风速读数") or "").strip():
                    missing_slots.append(f"{slot.get('观测站点')} {slot.get('观测时间')}（缺风速读数）")
            for gap in split_items(sheet.get("缺项时段")):
                missing_slots.append(f"{sheet['签收单号']}：{gap}")
        missing_slots = list(dict.fromkeys(missing_slots))
        receipt = {
            "回执编号": f"RCPT-{int(entry['id']):04d}",
            "生成时间": datetime.now().strftime(MOMENT_DISPLAY),
            "采用班次": [
                {
                    "签收单号": sheet["签收单号"],
                    "班次名称": sheet.get("班次名称") or "",
                    "班段开始": sheet.get("班段开始") or "",
                    "班段结束": sheet.get("班段结束") or "",
                    "签收时间": sheet.get("签收时间") or "",
                    "报文份数": sheet.get("报文份数") or 0,
                }
                for sheet in sheets
            ],
            "风速输入": wind_inputs,
            "缺测时段": missing_slots,
            "复验提示": "缺测时段按缺测进入核验，观测同步后需复验" if missing_slots else "班次清单风速齐备",
        }
        entry["运行回执"] = json.dumps(receipt, ensure_ascii=False, indent=2)
        entry["验证状态"] = "缺测待核验" if missing_slots else "输入齐备"
        entry["status"] = "已提交"
        entry["pending"] = True
        entry["abnormal"] = False
        return entry, f"模拟记录已提交结果：采用班次{len(sheets)}份，缺测时段{len(missing_slots)}个"

    def get_entry(self, entry_id: int) -> dict[str, Any] | None:
        entry = store.find(self.MODULE, entry_id)
        if entry is None:
            return None
        detail = dict(entry)
        # 运行回执是提交时刻的快照，保持原样；后到的补报单独汇总展示。
        late_reports: list[dict[str, Any]] = []
        for number in split_items(entry.get("采用班次")):
            sheet = next(
                (row for row in store.rows(SIGNOFF_MODULE)
                 if str(row.get("签收单号") or "").strip() == number),
                None,
            )
            if sheet is None:
                continue
            for item in sheet.get("补报清单", []):
                current = store.find(OBS_MODULE, item.get("记录id")) if item.get("记录id") else None
                late_reports.append({
                    "签收单号": number,
                    **item,
                    "当前风速读数": (current or {}).get("风速读数", ""),
                    "当前状态": (current or {}).get("status", ""),
                })
        detail["补报动态"] = late_reports
        return detail
