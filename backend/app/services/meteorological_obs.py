"""海气观测领域服务：船站报文登记、同槽修订归并、迟到补报识别。

报文按实际观测时刻归班，不看上传发生的日期；同站同观测时刻的后到报文
作为修订递增序号，不重复占格；观测时刻落入已签收班段的报文记为补报，
追加到对应班次签收单的补报清单，不改写已签收的格子。
"""
from __future__ import annotations

from datetime import datetime
from typing import Any

from app.services.base import BaseModuleService
from app.services.shift_common import (
    MOMENT_DISPLAY,
    SIGNED_STATUSES,
    in_segment,
    missing_items,
    parse_moment,
    revision_of,
)
from app.store import store

SIGNOFF_MODULE = "met_shift_signoff"


class MeteorologicalObsService(BaseModuleService):
    MODULE = "meteorological_obs"
    ENTITY = "气象数据"
    OPERATION_TERM = "记录数据"
    ACTION_HOLD = None
    LIST_FIELDS = ["观测站点", "观测时间", "风速读数", "风向数据", "气温读数", "气压读数",
                   "相对湿度", "提交方", "上传时间", "修订序号", "签收单号", "缺项", "备注说明"]
    REQUIRED_FIELDS = ["观测站点", "观测时间", "提交方"]
    STATUS_ORDER = ["待观测", "已记录", "已签收", "补报", "已同步", "恶劣海况"]
    ACTION_RULES = {"记录数据": "已记录", "同步上传": "已同步", "标记恶劣": "恶劣海况"}
    NEGATIVE_ACTIONS = []

    def _run_action(self, entry_id: int, action: str) -> tuple[dict[str, Any] | None, str]:
        entry, message = super()._run_action(entry_id, action)
        if entry is not None and entry.get("status") in ("已签收", "已同步"):
            entry["pending"] = False
        return entry, message

    def create_entry(self, values: dict[str, Any]) -> tuple[dict[str, Any] | None, list[str]]:
        # 补报要同事务写回报文和签收单两个模块。
        with store.edit(self.MODULE, SIGNOFF_MODULE):
            return self._create_entry(values)

    def _create_entry(self, values: dict[str, Any]) -> tuple[dict[str, Any] | None, list[str]]:
        missing = [
            field for field in self.REQUIRED_FIELDS
            if not str(values.get(field) or "").strip()
        ]
        if missing:
            return None, [f"缺少必填字段：{'、'.join(missing)}"]
        moment = parse_moment(values.get("观测时间"))
        if moment is None:
            return None, ["观测时间格式不正确，应为 YYYY-MM-DD HH:MM"]
        normalized = moment.strftime(MOMENT_DISPLAY)
        revision_no, error = self._resolve_revision(values, normalized)
        if error:
            return None, [error]
        rows = store.rows(self.MODULE)
        entry = {"id": max((int(row.get("id", 0)) for row in rows), default=0) + 1}
        entry.update({field: values.get(field) for field in self.LIST_FIELDS})
        entry["观测时间"] = normalized
        entry["修订序号"] = revision_no
        if not str(entry.get("上传时间") or "").strip():
            entry["上传时间"] = datetime.now().strftime(MOMENT_DISPLAY)
        entry["缺项"] = "、".join(missing_items(entry))
        entry["签收单号"] = ""
        entry["补报标记"] = False
        entry["pending"] = True
        entry["abnormal"] = False
        sheet = self._covering_signed_sheet(moment)
        if sheet is not None:
            # 迟到报文：班段已签收，只能进补报清单，不回填已签收的格子。
            entry["status"] = "补报"
            entry["补报标记"] = True
            entry["签收单号"] = sheet["签收单号"]
            rows.append(entry)
            self._append_late_report(sheet, entry)
        else:
            entry["status"] = self.STATUS_ORDER[0]
            rows.append(entry)
        return entry, []

    def _resolve_revision(self, values: dict[str, Any], normalized: str) -> tuple[int, str | None]:
        raw = str(values.get("修订序号") or "").strip()
        if raw:
            try:
                revision_no = int(raw)
            except ValueError:
                return 0, "修订序号应为正整数"
            if revision_no <= 0:
                return 0, "修订序号应为正整数"
            return revision_no, None
        station = str(values.get("观测站点") or "").strip()
        existing = [
            revision_of(row) for row in store.rows(self.MODULE)
            if str(row.get("观测站点") or "").strip() == station
            and str(row.get("观测时间") or "").strip() == normalized
        ]
        return (max(existing) + 1) if existing else 1, None

    @staticmethod
    def _covers(sheet: dict[str, Any], moment: datetime) -> bool:
        start = parse_moment(sheet.get("班段开始"))
        end = parse_moment(sheet.get("班段结束"))
        return bool(start and end and in_segment(moment, start, end))

    def _covering_signed_sheet(self, moment: datetime) -> dict[str, Any] | None:
        covering = [
            sheet for sheet in store.rows(SIGNOFF_MODULE)
            if sheet.get("status") in SIGNED_STATUSES and self._covers(sheet, moment)
        ]
        covering.sort(key=lambda sheet: str(sheet.get("签收时间") or ""), reverse=True)
        return covering[0] if covering else None

    @staticmethod
    def _append_late_report(sheet: dict[str, Any], entry: dict[str, Any]) -> None:
        sheet.setdefault("补报清单", []).append({
            "记录id": entry["id"],
            "观测站点": entry.get("观测站点") or "",
            "观测时间": entry.get("观测时间") or "",
            "风速读数": entry.get("风速读数") or "",
            "风向数据": entry.get("风向数据") or "",
            "提交方": entry.get("提交方") or "",
            "上传时间": entry.get("上传时间") or "",
            "修订序号": entry.get("修订序号") or 1,
        })
        sheet["补报份数"] = len(sheet["补报清单"])
