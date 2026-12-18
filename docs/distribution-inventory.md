# 发行系统功能总表

[新对话入口与讨论进度](distribution-handoff.md) · 下表为 12 月 17 日盘点，实施安排以当前讨论阶段为准。

2026-12-17 · FirstTry b43a69d · [统一命名](distribution-terms.md) · [业务联动](distribution-links.md) · [并入与验收](distribution-rollout.md)

在现有发行系统中并入《商学院》，两刊共用页面和流程可以一起调整。用户选定[两刊并排的业务首页](preview/distribution-workbench.html)，[我的待办](preview/distribution-workbench.html#tasks)设为独立导航页。下列为现状和接入计划，网页为独立交互草稿。

本表依据仓库代码、[业务总纲](business-rules-canonical.md)、[操作手册](user-guide.md)和[导入进度](order-import-progress.md)。现状指代码覆盖范围，生产配置和实际操作结果待现场验证。表中 .py 默认位于 backend/app/services/。

| 入口或业务 | 《中国经营报》现状 | 《商学院》现状与接入动作 | 核查入口 |
|---|---|---|---|
| 首页与全局搜索 | 最近确认期、异常、到期和财务待办 | 改造。各卡片明确刊物范围，详情继承筛选 | overview_service.py、search_service.py |
| 商品 | 纸刊、订期、商品别名 | 复用。月刊、订阅及套餐组件按明细识别 | product_resolver_service.py |
| 客户与收件人 | 客户、地址、履约对象 | 复用客户资料，改址预览按订单和接收对象限定范围 | customer_service.py、address_service.py |
| 订单录入与来源 | 手工、导入、原始交易追溯 | 扩展有赞双店、对公团体和零星 | order_source_identity.py |
| 电商导入 | 小程序、淘宝解析及预览 | 已识别月刊和合刊，补期次沿用预览。有赞双店文件需另验 | cbj_order_import_service.py、taobao_order_import_parser.py |
| 刊期表 | 正式刊期表、休刊、出版日 | 已有 bs_issues 月份范围，补正式日期和统一选期 | models/bs_issue.py、issue_label.py |
| 订阅与活动统计 | 按期号和订期统计 | 已有单期加覆盖订阅，合刊去重。用作需求，另核渠道和赠阅 | expected_issues_calculator.py、order_analytics_service.py |
| 到期与续订 | 30、60 天提醒及邮局续投 | 已有月刊续订判断，跨年和合刊需回归 | subscription_reminders.py |
| 渠道需求与凭证 | 邮发、报零、广州日报、成都杂志铺及历史来源 | 扩展商学院机构、分项及采纳关系，保留原凭证 | channel_demand_service.py、report_source_service.py |
| 报数与历史 | 建期、草稿、确认、作废重开、历史导入 | 改造数字期号约束，新增月刊模板和历史分组映射 | issue_service.py、history_import_service.py |
| 印厂交付 | 按目的地导出 | 新增杂志版式，直送与交中通各计一次 | report_destination_service.py、excel_service.py |
| 订单排发 | 单笔和批量按经营报纸刊筛选 | 两处均须改造，按月刊覆盖期和有效履约目标生成 | order_shipping_sync_service.py、order_shipping_batch_service.py |
| 固定名单与赠阅 | 常发明细、手工及文件计划 | 扩展名单有效期、赠阅原因和来源去重 | recurring_shipping_detail_service.py、shipping_plan_import_service.py |
| 快递计划与核销 | 单期有效计划、停发、运单回填 | 明细依赖整数期号，补刊物期次关联、合寄包裹和漏发追踪 | shipping_plan.py、shipping_waybill_service.py |
| 邮局 | 投递、续投、转投、投诉工单 | 可先登记渠道总数。转投入口限定经营报，月刊换人和退订规则待核 | order_source_delivery_service.py、postal_ticket_service.py |
| 库存和补发 | 两地库存按期记账。现有投诉补发建单时区分中通和非中通责任 | 依赖 issues.id，需支持月刊分库、历史库存出库及[渠道补送与库房同步核责](distribution-rollout.md#渠道少送的库存补送与运费)，运费按最终责任核对 | issue_inventory_service.py、postal_complaint_makeup_service.py |
| 本期发行工作台 | 核需求、实印、交付、退报、结算 | 增加月刊选择和分类映射，高铁展示按刊区分 | circulation_service.py、circulation_classification.py |
| 合同、主体、收付款与发票 | 合同、流水、票款及更正 | 复用主体和流水，混合订单按明细追溯，核分摊 | finance_service.py、financial_entity_service.py |
| 渠道结算 | 交付、退报、结算台账 | 补机构实际供货、结算依据及周期 | channel_billing_service.py、settlement_ledger_service.py |
| 中通月结 | 按实发月核费、应付、开票 | 已识别两刊和混寄。月刊实寄期次仍需凭证明细匹配 | zto_bill_parser.py、zto_freight_service.py |
| 经营分析 | 发行、成本、收入、退报 | 补月刊实交及印刷成本来源，区分本、份和金额 | operating_circulation.py、operating_cost.py |
| 权限、导出与审计 | 角色、操作日志、订单事件 | 沿用权限，补刊物范围、期次、来源版本和导出范围 | operation_log_service.py、order_event_logger.py |

## 先处理的三个依赖

1. [期数](../backend/app/models/issue.py)要求全局唯一整数期号及出版日。[月刊](../backend/app/models/bs_issue.py)按年月范围识别。建议用统一业务期次关联两种刊历，保留原始标识。
2. [发货明细](../backend/app/models/shipping_detail.py)用整数期号，[库存](../backend/app/models/issue_inventory.py)用期数 ID。只放开订单筛选会使后续核销、库存和导出缺少对应期次。
3. [前端销售来源](../frontend/src/api/salesSourceCatalog.json)和[后端归一规则](../backend/app/services/order_source_identity.py)都要支持一个平台多家店。单改下拉选项仍会触发后端校验。
