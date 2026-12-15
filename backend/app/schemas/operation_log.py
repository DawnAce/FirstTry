from pydantic import BaseModel, computed_field
from typing import Optional, Any
from datetime import datetime


# 机器 action key -> 中文「操作内容」标签。读取时派生，不落库（避免回填历史行）。
ACTION_LABELS: dict[str, str] = {
    "postal_mark_gift_kept": "邮局待顶替坑位标记赠阅",
    "postal_replace_delivery": "邮局坑位换人顶替",
    "partner_return_business_change": "调整机构退报款业务开关",
    "channel_return_receipt_create": "登记退报款实收",
    "channel_return_receipt_delete": "删除误录退报款实收",
    "makeup_created": "登记中通库存补发",
    "makeup_shipped": "登记中通库存补发出库",
    "makeup_completed": "完成中通库存补发",
    "makeup_cancelled": "取消中通库存补发",
    "save_channel_demand": "保存机构渠道需求",
    "confirm_channel_demand": "确认机构渠道需求",
    "revise_channel_demand": "创建机构需求更正版本",
    "upload_demand_attachment": "上传机构需求凭证",
    "adopt_channel_demand": "采用机构需求到印数",
    "identity_repair": "修复订单销售来源及重复关联",
    "update_distribution_units": "调整批次投递单位",
    "create": "新增计划明细",
    "update": "修改计划明细",
    "delete": "删除计划明细",
    "ship": "标记已发货",
    "unship": "撤销已发货",
    "batch_copy": "复制上期发货计划",
    "batch_delete_issue": "清空本期发货计划",
    "delete_zero_quantity_placeholder": "清理0份占位明细",
    "create_plan_stop_adjustment": "停发计划自动归因",
    "update_plan_stop_adjustment": "同步停发计划归因",
    "delete_plan_stop_adjustment": "撤销停发计划归因",
    "replace_shipping": "上传 / 替换发货计划",
    "restore_waybills": "恢复历史运单关联",
    "ship_batch": "批量标记已发货",
    "confirm": "确认发货明细",
    "revoke": "作废报数确认",
    "export_report": "导出报数数据",
    "export_shipping": "导出发货明细",
    "export_all": "导出全部数据",
    "create_issue": "新建期数",
    "record_issue_inventory": "登记库存变动",
    "record_circulation": "发行核对",
    "channel_link": "关联渠道发货",
    "channel_dispatch": "渠道排发",
    "channel_deliver": "登记渠道交付",
    "channel_return": "登记渠道退报",
    "zto_weight": "登记单份刊重",
    "zto_upload": "上传中通账单",
    "zto_review": "核实中通费用",
    "zto_refresh": "复算中通月账",
    "zto_confirm": "确认中通月结",
    "link_zto_billing": "关联中通月结",
    "channel_settlement": "核对渠道结算数量",
    "payment_register": "登记结算收付款",
    "payment_void": "作废结算收付款",
    "invoice_register": "登记结算发票",
    "invoice_void": "作废结算发票",
    "order_cash_adjustment": "更正订单收退款",
    "order_cash_void": "作废订单收退款",
    "order_invoice_create": "登记订单发票",
    "order_invoice_update": "修改订单发票",
    "order_invoice_delete": "删除订单发票登记",
    "order_invoice_attachment_upload": "上传订单发票附件",
    "order_invoice_attachment_delete": "删除订单发票附件",
    "link_channel_billing": "关联渠道结算来源",
    "channel_billable_addition": "渠道计费追加",
    "channel_replacement": "渠道补损",
    "channel_reduction": "渠道冲减",
    "channel_supplement": "渠道补发执行",
    "channel_void": "撤销渠道记录",
    "delete_issue": "删除期数",
    "normalize_addresses": "批量规整收件地址",
    "import_history": "导入历史数据",
    "upload_source": "上传报数来源文件",
    "delete_source": "撤销报数来源文件",
    "confirm_source": "确认来源识别与映射",
    "correct_source": "更正来源核对数字",
    "import_waybills": "导入运单",
    "review_waybill": "核对并修改运单信息",
    "repair_waybill_parse": "修复运单解析",
    "add_waybill_row": "补录运单信息",
    "bulk_match_waybills": "批量关联运单与发货明细",
    "add_package": "补录运单",
    "delete_package": "删除运单",
    "set_shipping_requirement": "调整发货要求",
    "delete_order": "删除订单",
    "skip": "跳过本次发货同步",
    "attribute": "关联无需发货记录",
    "bulk_create": "登记合寄明细",
    "generate_fixed": "生成固定发货明细",
    "delete_duplicate": "清理重复固定发货明细",
    "create_consolidated": "完成合寄发货",
    "transfer_quantity": "调整发货计划份数",
    "update_actual_recipient": "调整实际收件信息",
    "reset_actual_recipient": "恢复计划收件信息",
}


class OperationLogOut(BaseModel):
    id: int
    table_name: str
    record_id: int
    record_name: Optional[str] = None
    action: str
    changes: Optional[Any] = None
    user_id: Optional[int] = None
    username: Optional[str] = None
    issue_number: Optional[int] = None
    channel: Optional[str] = None
    status: str = "success"
    created_at: Optional[datetime] = None

    @computed_field
    @property
    def action_label(self) -> str:
        """中文操作内容，从 action 派生（不落库）。"""
        return ACTION_LABELS.get(self.action, self.action)

    model_config = {"from_attributes": True}
