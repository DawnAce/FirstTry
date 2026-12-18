# 技术文档

## 个人待办（2026-12-17）

迁移 `f691e5ac2801` 接续 `e58f3c4d5a01`，新增 `personal_tasks`。所有接口按登录用户限定 owner_id，通用写权限由 require_mutation_permission 校验。GET `/api/tasks` 分页，GET `/api/tasks/summary` 提供上海日期、未完成数和是否需补建。POST `/api/tasks` 按账号与请求 UUID 去重，PUT `/api/tasks/{id}` 和 `/state` 子路径用行锁与版本校验。操作日志记录动作及记录号，省略个人事项正文。

前端打开系统时和每分钟读取摘要。发现周期事项逾期后，管理员客户端调用 POST `/api/tasks/refresh`，每批最多补建 100 条，重复规则随事务转移至最新一条。完成周期事项时立即生成下次。前端缓存按用户名隔离，业务提醒复用订单总览、订阅提醒和物流工作台的查询及刷新机制。

迁移 `a173c0b68f42` 接续 `f691e5ac2801`，允许 `due` 为空。创建和修改时，只有 `frequency=once` 可显式传 `due=null`。摘要和刷新接口的 `pending` 包括全部未完成事项，`undated` 是其中免提醒的数量，铃铛扣除这一项。列表按逾期、加急和普通排序，各组空日期排在有日期之后。

在隔离的空 MySQL 上验证全量升级到 `a173c0b68f42`，逐步降级到 `e58f3c4d5a01` 后再次升级。存在无截止日事项时降级到 `f691e5ac2801` 会阻断，须先核实日期。继续降级会删除个人待办表及其数据。回退前先备份并核对应用版本。

## 1. 项目架构

本项目采用前后端分离架构，使用 FastAPI + React 构建单页应用（SPA）。前端图表使用 ECharts（通过 echarts-for-react 封装），支持折线图、柱状图等多种图表类型。

### 开发模式
- 前端：Vite 开发服务器运行在 `http://localhost:5173`
- 后端：FastAPI 服务运行在 `http://localhost:8000`
- 前端通过 CORS 跨域请求后端 API
- 一键启动脚本：`dev.ps1`（Windows PowerShell）、`dev.bat`（Windows CMD）、`dev.sh`（macOS / Linux）

### 生产模式
- 前端构建为静态文件（`frontend/dist`）
- FastAPI 直接提供静态文件服务
- 所有请求由单一 FastAPI 进程处理
- API 路由优先，其他路由返回 `index.html` 支持客户端路由

## 2. 目录结构

```
FirstTry/
├── backend/
│   ├── alembic/                # 数据库迁移脚本
│   │   └── versions/
│   ├── app/
│   │   ├── api/                # API 路由
│   │   │   ├── auth.py         # 用户认证
│   │   │   ├── exports.py      # 导出 Excel
│   │   │   ├── history_import.py # 往期导入（模板下载、预览、提交）
│   │   │   ├── issues.py       # 期数管理
│   │   │   ├── recipients.py   # 物流管理
│   │   │   ├── reports.py      # 报数数据
│   │   │   ├── report_sources.py # 报数原始来源、OCR确认、补发执行
│   │   │   ├── schedule.py     # 刊期查询、年度刊期 PDF 上传预览与提交
│   │   │   ├── shipping.py     # 发货管理
│   │   │   ├── shipping_details.py # ZTO-MF CRUD + 单期明细重传接口
│   │   │   ├── shipping_waybills.py # 运单预览、确认与逐包裹核销
│   │   │   ├── operation_logs.py  # 操作日志查询
│   │   │   └── templates.py    # 模板管理
│   │   ├── models/             # SQLAlchemy 模型
│   │   │   ├── issue.py
│   │   │   ├── publication_schedule.py
│   │   │   ├── publication_schedule_upload.py
│   │   │   ├── recipient.py
│   │   │   ├── report_entry.py
│   │   │   ├── report_item_template.py
│   │   │   ├── report_revision.py  # 作废记录
│   │   │   ├── report_source.py    # 来源文档及跨刊期映射 / 调整
│   │   │   ├── shipping_record.py
│   │   │   ├── shipping_detail.py  # ZTO-MF
│   │   │   ├── shipping_waybill.py # 运单导入批次、行与包裹
│   │   │   ├── operation_log.py   # 操作日志
│   │   │   ├── subscription.py
│   │   │   ├── temp_print_detail.py # 临时加印归属明细
│   │   │   └── user.py         # 用户模型
│   │   ├── schemas/            # Pydantic 模式
│   │   │   ├── auth.py         # 认证模式
│   │   │   ├── publication_schedule_upload.py # 刊期上传预览/提交模式
│   │   │   └── report_source.py # 来源识别、确认、汇总模式
│   │   ├── seeds/              # 种子数据
│   │   │   ├── publication_schedule_2026.py
│   │   │   ├── report_templates.py
│   │   │   └── shipping_details_2649.py  # 2649期中通发货初始种子数据
│   │   ├── services/           # 业务逻辑
│   │   │   ├── address_service.py  # 地址解析与规范化（cpca）
│   │   │   ├── history_import_service.py       # 往期导入：解析、校验、提交
│   │   │   ├── history_import_template_service.py # 往期导入模板生成
│   │   │   ├── publication_schedule_parser.py  # 刊期 PDF 文本解析与校验
│   │   │   ├── publication_schedule_upload_service.py # 刊期上传存储与提交
│   │   │   ├── raw_report_import_service.py    # 原始印数多工作表解析
│   │   │   ├── workbook_loader.py              # 普通 / Office 加密 OOXML 内存解密与加载
│   │   │   ├── original_zto_shipping_import_service.py # 原始中通多工作表解析
│   │   │   ├── shipping_plan_import_service.py # 已存在期次的中通计划预览与原子替换
│   │   │   ├── shipping_waybill_service.py # 运单解析、匹配与发货核销
│   │   │   ├── report_source_ocr.py        # 渠道模板 OCR 与保守校验
│   │   │   └── report_source_service.py    # 归档、映射、结算与补发台账
│   │   ├── templates/          # Excel 模板
│   │   ├── auth.py             # JWT 认证工具
│   │   ├── config.py           # 配置管理
│   │   ├── cache.py            # Dashboard 内存缓存
│   │   ├── database.py         # 数据库连接
│   │   └── main.py             # FastAPI 应用入口
│   ├── alembic.ini
│   └── requirements.txt
├── frontend/
│   ├── .storybook/
│   │   └── preview.tsx        # Storybook 全局装饰器与主题/密度/圆角工具栏
│   ├── src/
│   │   ├── api/                # API 客户端
│   │   │   ├── auth.ts         # 认证 API
│   │   │   └── reportSources.ts # 原始来源与调整 API
│   │   ├── components/         # 通用组件
│   │   │   └── AppLayout.tsx  # 全局布局：顶部导航栏（搜索、通知、帮助、用户）+ 当前业务中心的 Emoji 上下文导航
│   │   │   └── UiPrimitives.tsx # 页面标题、指标卡和状态标签等共享 UI 模式
│   │   ├── contexts/
│   │   │   └── AuthContext.tsx  # 认证上下文
│   │   ├── businessPortalConfig.ts  # 五大业务中心、模块及路由归属配置
│   │   ├── permissions.ts      # admin/operator/viewer 能力映射
│   │   ├── pages/              # 页面组件
│   │   │   ├── BusinessPortal.tsx # 业务首页及五大业务中心门户
│   │   │   ├── DashboardPage.tsx  # 印数管理仪表盘（/print）— 统计卡片、一键创建/补录、报数流程、近期印数表、趋势图（ECharts）、待处理/快捷入口侧栏
│   │   │   ├── History.tsx        # 历史期数页（/history，从印数管理页进入）
│   │   │   ├── HistoryImport.tsx  # 往期导入页（/history-import，从历史印数期数页右上角「导入往期」按钮进入）
│   │   │   ├── Login.tsx       # 登录页面（全屏品牌区 + 登录表单）
│   │   │   ├── Login.css       # 登录页桌面/移动端响应式样式
│   │   │   ├── ScheduleView.tsx              # 期刊表页面（/schedule）
│   │   │   ├── ScheduleImport.tsx            # 导入期刊表页面（/schedule/import）
│   │   │   ├── Recipients.tsx     # 物流管理子菜单（/recipients「ZTO-MF」、/recipients?tab=recipients「收件人」两标签）
│   │   │   ├── PostDelivery.tsx    # 邮局管理页（/post-delivery）— 投递明细 / 邮局工单；订报转投在 /post-delivery/subscription
│   │   │   ├── ProductCatalog.tsx  # 商品管理页（/products，营销与交易门户入口）
│   │   │   ├── ReportEditor.tsx  # 报数编辑页：分区表单、来源归档/OCR、补发结算及状态操作
│   │   │   ├── ReportEditor.css  # 报数编辑页与来源核对抽屉的响应式样式
│   │   │   ├── ReportEditor.stories.tsx # 报数编辑页完整草稿态 Story
│   │   │   ├── ShippingPreview.tsx
│   │   │   └── Templates.tsx    # 报数模板页（/templates，从印数管理页进入）
│   │   ├── App.tsx
│   │   ├── theme.tsx           # Ant Design token 与 CSS variables 的统一主题入口
│   │   └── main.tsx
│   ├── package.json
│   └── vite.config.ts
├── docs/
│   ├── technical.md            # 本文档
│   ├── requirements.md         # 需求文档
│   └── user-guide.md           # 操作手册
├── .env                        # 环境变量
├── .gitignore
└── README.md
```

## 3. 数据库模型

系统数据表按模块分组如下（核心印数/物流 §3.1–3.14 + 订单管理 §3.15 + 商品库 §3.16 + 邮局投递 §3.17，另含合同/财务等）：

### 3.1 publication_schedule（刊期表）
存储每年的出版计划。

| 字段 | 类型 | 说明 |
|------|------|------|
| id | INT | 主键 |
| year | INT | 年份 |
| issue_number | INT | 期号 |
| publish_date | DATE | 出版日期 |
| is_suspended | BOOLEAN | 是否休刊 |

**示例数据（2026年）**：
- 52 周，49 期出版，3 期休刊（2/16, 2/23, 10/5）
- 期号范围：2635 - 2683

### 3.2 publication_schedule_uploads（刊期上传记录）
记录管理员上传的年度刊期 PDF、解析结果和提交状态，用于审计和排查。

| 字段 | 类型 | 说明 |
|------|------|------|
| id | INT | 主键 |
| year | INT | 刊期年份 |
| original_filename | VARCHAR(255) | 原始 PDF 文件名 |
| stored_path | VARCHAR(500) | 服务端保存路径 |
| status | ENUM | 状态：previewed/committed/failed |
| summary_json | JSON | 解析摘要，如总行数、出版期数、休刊期数、期号范围、版数（page_count） |
| rows_json | JSON | 预览时解析出的刊期行（日期使用 ISO 字符串），提交时以此为准 |
| error_json | JSON | 解析或提交错误列表 |
| uploaded_by | VARCHAR(50) | 上传用户名 |
| raw_text | TEXT | PDF 抽取出的原始文本 |
| created_at | DATETIME | 上传时间 |
| committed_at | DATETIME | 提交写入时间 |

上传文件保存到 `backend/app/uploads/publication_schedules/<year>/`。只有文字版 PDF 可解析；扫描件需要先 OCR；单个 PDF 最大 10 MB。提交时使用服务端保存的 `rows_json`，不接受浏览器重新提交的行数据；提交前会先拒绝已有解析错误的上传，再校验期号连续、日期不重复、日期年份匹配，并保护已创建期数：已创建的期号不能被移除，也不能被改到其他出版日期。

### 3.3 issues（期数）
记录每期的创建和状态。

| 字段 | 类型 | 说明 |
|------|------|------|
| id | INT | 主键 |
| issue_number | INT | 期号（唯一） |
| publish_date | DATE | 出版日期 |
| status | ENUM | 状态：draft/confirmed/exported |
| page_count | INT | 版数（默认 24，步长 4）。创建期次时自动从期刊表获取计划版数作为初始值 |
| notes | TEXT | 备注 |
| created_at | DATETIME | 创建时间 |
| updated_at | DATETIME | 更新时间 |

**关系**：
- 一对多 `report_entries`（报数数据）
- 一对多 `shipping_records`（发货记录）

**年内期次**：`issues` 表不单独存储年内第几期。接口返回时根据 `publication_schedule` 实时计算：同一年、未休刊、出版日期不晚于当前期的计划条数。例如 2026-04-20 的总第 2648 期为当年第 14 期，接口返回 `year_issue_index: 14`、`year_issue_label: "十四"`。

**期刊表联动**：接口返回的 `IssueOut` 包含 `planned_page_count` 字段（来自 `publication_schedule` 的计划版数），前端同时显示"计划 XX 版"和"实际 XX 版"。当两者不一致时显示警告提示，用户可手动修改实际版数。

### 3.4 report_item_templates（报数模板配置）
定义报数表的所有项目及其属性。

| 字段 | 类型 | 说明 |
|------|------|------|
| id | INT | 主键 |
| category | VARCHAR | 主类别 |
| sub_category | VARCHAR | 子类别 |
| destination | VARCHAR(50) | 发货目的地 |
| default_value | INT | 默认值 |
| is_variable | BOOLEAN | 是否为变动项 |
| excel_sheet | VARCHAR | Excel sheet 名称 |
| excel_cell | VARCHAR | Excel 单元格位置 |
| display_order | INT | 显示顺序 |

**示例**：
```sql
('邮发', '北京邮发（外埠）', '北京市报刊发行局', 0, TRUE, '邮发、报零、订户', 'B4', 1)
('邮发', '北京邮发（本市）', '北京市报刊发行局', 0, TRUE, '邮发、报零、订户', 'B5', 2)
('订户', '杂志铺', '中通物流公司', 12, FALSE, '邮发、报零、订户', 'B24', 3)
```

**固定项 vs 变动项**：
- **固定项**（`is_variable=FALSE`）：每期数值相同，如"杂志铺"、"国图贸"、"合订本"等
- **变动项**（`is_variable=TRUE`）：每期需要手工输入，如"北京邮发"、"北京报零"、"广州日报"等

**已移除的项目**：营报传媒加印、财经中心加印、中经未来、产经中心加印（原 social_use 类别下的冗余项）已移除，其功能由 `temp_print_details` 明细表替代。

**合订本显示**：合订本（binding 类别）不再作为独立类别显示，其条目合并计入社用报小计。

**社用报前端显示顺序**：报数编辑页仅对当前可见的社用报普通条目按原始印数表顺序排序；隐藏或复合管理的条目（如印厂留存、报社订阅自投/展示）不会因此新增到页面。

### 3.5 report_entries（报数数据）
存储每期的具体报数值。

| 字段 | 类型 | 说明 |
|------|------|------|
| id | INT | 主键 |
| issue_id | INT | 外键 → issues.id |
| category | VARCHAR | 主类别 |
| sub_category | VARCHAR | 子类别 |
| destination | VARCHAR(50) | 发货目的地 |
| value | INT | 数值 |
| is_variable | BOOLEAN | 是否为变动项 |

**创建逻辑**：
1. 创建新期时，优先从上一期 `report_entries` 复制条目和值
2. 如果没有上一期，则从 `report_item_templates` 初始化条目
3. 同步复制已有 `destination`；缺失时按固定去向规则兜底
4. 固定项和变动项使用复制值或模板 `default_value`，等待用户输入本期变动

**去向规则**：
- 北京邮发（`postal`）→ 北京市报刊发行局
- 北京报零（`retail`）→ 北京市报刊零售公司
- 合订本（`binding`）→ 印厂
- 其他类别 → 中通物流公司

### 3.5A report_source_documents（报数原始来源文档）

保存不可变的 PDF / 图片凭证。文件通过通用附件服务写入 `uploads/report_sources/`，数据库只保存相对路径；同一渠道内以 SHA-256 去重。

| 字段 | 类型 | 说明 |
|------|------|------|
| id | INT | 主键 |
| channel | VARCHAR(50) | `postal` / `retail` / `guangzhou` / `chengdu` |
| document_type | VARCHAR(30) | `weekly` / `monthly` / `adjustment` |
| original_filename | VARCHAR(255) | 用户上传时的文件名 |
| display_name | VARCHAR(255) | 系统生成的规范显示名 |
| stored_path | VARCHAR(500) | 原文件相对存储路径 |
| mime_type / size / sha256 | VARCHAR / INT | 文件元数据与去重摘要 |
| source_date | DATE | 从文件名或内容识别的来源日期 |
| upload_issue_number | INT | 上传操作所在期号；即使 OCR 无明细也用于把文件稳定展示在本期 |
| extraction_status | VARCHAR(30) | `pending_review` / `reviewed` / `confirmed` |
| extraction_json | JSON | OCR 原文、置信度、警告和建议映射 |
| uploaded_by | INT | 上传用户 |

OCR 使用 `pypdfium2` 将 PDF 页面以 3 倍比例渲染，再交给本地 `rapidocr_onnxruntime`（ONNX Runtime），不调用本地 LLM 或外部 AI API。单个 PDF 最多 12 页。解析器按稳定渠道模板执行算术校验；异常或低可信结果返回 `pending_review`，上传归档本身仍成功，OCR 不会直接写入报数。`upload_issue_number` 保证零识别行文件仍可从上传刊期继续核对，并在完成前参与报数确认阻断。月度来源显示名使用明确的 `YYYY年MM月_渠道_月度报数.扩展名`；优先读取原文件名中的中文年月，再使用 OCR 刊期或来源日期。迁移 `f5c7e9a1b3d6` 会回填已有月度歧义名称；迁移 `c3e5f7a9b1d4` 新增上传刊期锚点并按历史明细最早期号回填。

### 3.5B report_source_items（来源刊期映射与调整）

将一份原始凭证关联到一个或多个期号。`issue_number` 有意不设外键：成都月度文件可以在未来 `issues` 行创建前，先关联刊期表中的期号；删除并重建期次也不会破坏凭证。

| 字段 | 类型 | 说明 |
|------|------|------|
| document_id / issue_number | INT | 来源文档与业务期号 |
| item_kind | VARCHAR(20) | `base` 基础报数或 `adjustment` 后续调整 |
| category / sub_category | VARCHAR | 对应报数渠道和项目 |
| source_quantity | INT | 原文件中的数量 |
| applied_quantity | INT | 人工确认后拟写入基础报数的数量 |
| source_status | VARCHAR(30) | `pending_review` / `channel_pending` / `confirmed` |
| source_action | VARCHAR(30) | `base` / `prepress_addition` / `postpress_addition` / `damage_reshipment` / `reduction` / `archive_only` |
| applied_phase | VARCHAR(30) | `pre_confirmation` / `post_confirmation` |
| print_delta | INT | 当前来源对草稿印数的独立贡献 |
| effect_status | VARCHAR(20) | `active` 或 `replaced` |
| supersedes_item_id | INT | 定向替换的旧来源明细，自关联 |
| adjustment_kind | VARCHAR(30) | `billable_addition` / `replacement` / `reduction` |
| settlement_delta | INT | 结算增减；补损重发为 0 |
| shipping_delta / shipped_quantity | INT | 应补发与已补发数量 |
| tracking_no / shipped_at | VARCHAR / DATETIME | 补发执行信息 |

写入规则：

1. 只有人工确认、目标期仍为草稿且 `source_action` 为 `base` / `prepress_addition` 的有效条目参与印数；`report_entries` 写入所有有效 `print_delta` 的合计。
2. 创建新期时，`apply_confirmed_source_bases_to_issue()` 聚合有效基础与印前追加贡献；待确认或已替换值不会带入。
3. `confirm_document()` 在同一事务内逐期锁定 `issues`。基础 / 印前追加行遇到 `confirmed` 或 `exported` 期时，服务端将该行转换为 `item_kind=adjustment`、`source_action=archive_only`、`adjustment_kind=archive_only`，并清空拟写入数、保持印数 / 结算 / 补发增量为 0；同一文件中的草稿期行仍正常写入。显式追加、补损或冲减仍必须由用户选择调整类型。
4. 成都汇总为 `settlement_total = base_quantity + settlement_delta`，`pending_shipping = max(0, shipping_delta - shipped_quantity)`。
5. 定向重传将旧明细置为 `replaced`，新明细通过 `supersedes_item_id` 追溯旧项并继承其基础 / 追加角色。迁移 `a8c1e4f7b2d5` 回填历史贡献，并重算未确认期的来源合计。
6. 人工核对数字更正不直接修改已确认文档，也不绕过同文件普通上传去重。`correct_source_document()` 校验原附件存在且 SHA-256 未变化，复制原附件建立新文档版本，在 `extraction_json.correction_of_document_id` 记录上一个版本；新明细必须覆盖原文档全部仍可编辑的有效印前项，并通过 `supersedes_item_id` 替换。附件复制、新文档、印数重算以及 `correct_source` / `confirm_source` 日志在同一事务边界内完成，失败时回滚数据库并删除新附件。
7. `report_source_documents` 删除时级联删除映射；删除原文件仅管理员可执行，并同步清理附件。

### 3.6 recipients（收件人）
管理所有收件人信息。

| 字段 | 类型 | 说明 |
|------|------|------|
| id | INT | 主键 |
| name | VARCHAR | 姓名 |
| phone | VARCHAR | 电话 |
| address | TEXT | 地址 |
| type | ENUM | 类型：business/reader/sample |
| frequency | ENUM | 频率：weekly/biweekly/monthly |
| status | ENUM | 状态：active/inactive |
| created_at | DATETIME | 创建时间 |
| updated_at | DATETIME | 更新时间 |

**类型说明**：
- **business**（对公）：企业单位
- **reader**（读者）：个人订阅
- **sample**（样报）：媒体、合作方等

**频率说明**：
- **weekly**（周）：每期都发
- **biweekly**（半月）：半月发一次
- **monthly**（月底）：月最后一期发

### 3.7 subscriptions（订阅记录）
记录收件人的订阅历史。

| 字段 | 类型 | 说明 |
|------|------|------|
| id | INT | 主键 |
| recipient_id | INT | 外键 → recipients.id |
| type | ENUM | 类型：new/renewal |
| start_date | DATE | 起始日期 |
| end_date | DATE | 截止日期 |
| quantity | INT | 每期份数 |
| created_at | DATETIME | 创建时间 |

**设计要点**：
- 新订和续订分别记录，便于统计分析
- 支持计算续订次数、续订率等指标
- `end_date` 用于判断订阅是否有效

### 3.8 users（用户）
管理系统用户和权限。

| 字段 | 类型 | 说明 |
|------|------|------|
| id | INT | 主键 |
| username | VARCHAR | 用户名（唯一） |
| password_hash | VARCHAR | bcrypt 密码哈希 |
| role | ENUM | 角色：admin/operator/viewer |
| created_at | DATETIME | 创建时间 |

系统不内置默认密码。管理员账户通过 `python -m scripts.set_admin_password [用户名]` 创建或重置；其它角色通过 `python -m scripts.set_user_password <用户名> --role operator|viewer` 创建或轮换密码。

业务角色按以下范围授权。

| 角色 | 业务浏览和报数表下载 | 订单录入、编辑、导入、确认 | 其他业务写入和敏感原件下载 |
|------|-----------|------------|----------------|
| admin | 允许 | 允许 | 允许 |
| operator | 允许 | 允许 | 禁止 |
| viewer | 允许 | 禁止 | 禁止 |

前端通过 `permissions.ts` 和 `AuthContext` 分发能力。`canEditOrders` 控制订单编辑、导入和确认，`canMutate` 控制通用写操作，`canExportSensitive` 控制订单导出、发货明细及打包、邮局订报产物、报数来源及渠道需求原件。订单操作员和演示访客下载单独的报数表时，服务端只返回文件。管理员导出报数表、发货明细及打包文件时，服务端同时写操作日志和审计快照。

### 3.9 report_revisions（作废记录）
记录报数确认和作废的修订历史。

| 字段 | 类型 | 说明 |
|------|------|------|
| id | INT | 主键 |
| issue_id | INT | 外键 → issues.id |
| revision_number | INT | 修订序号 |
| operator_id | INT | 外键 → users.id |
| reason | TEXT | 作废原因（可选） |
| changes_json | JSON | 数据快照 |
| confirmed_at | DATETIME | 确认时间 |
| revoked_at | DATETIME | 作废时间（可选） |

**作废流程**：管理员作废已确认的报数后，`issue.status` 重置为 `draft`，同时创建一条 `revoked_at` 不为空的修订记录。

### 3.10 temp_print_details（临时加印归属明细）
记录临时加印的部门归属分配。

| 字段 | 类型 | 说明 |
|------|------|------|
| id | INT | 主键 |
| issue_id | INT | 外键 → issues.id |
| department | VARCHAR | 部门：营报传媒/财经中心/中经未来/产经中心/其他 |
| custom_name | VARCHAR | 自定义名称（department=其他 时使用） |
| quantity | INT | 加印数量 |
| self_quantity | INT | 自留分发数量 |

**计算规则**：
- 快递数 = quantity - self_quantity（自动计算）
- 所有明细行的 quantity 之和 = 临时加印总数
- 所有明细行的 self_quantity 之和 = 自留分发
- 所有明细行的快递数之和 = 北京快递

**说明**：原先独立的 营报传媒加印、财经中心加印、中经未来、产经中心加印 等 `report_entry` 项目已移除，所有部门级别的临时加印现在统一通过此明细表管理。

**前端保存机制**：归属明细的编辑采用防抖保存（1.5 秒无操作后通过 ref 读取最新值保存），避免快速输入时多个并发请求导致数据被旧响应覆盖。

### 3.11 shipping_records（发货记录）
每期为每个收件人生成的发货明细。

| 字段 | 类型 | 说明 |
|------|------|------|
| id | INT | 主键 |
| issue_id | INT | 外键 → issues.id |
| recipient_id | INT | 外键 → recipients.id |
| quantity | INT | 发货数量 |
| status | ENUM | 状态：pending/confirmed/shipped |
| created_at | DATETIME | 创建时间 |
| updated_at | DATETIME | 更新时间 |

### 3.12 shipping_details（ZTO-MF）
存储中通快递发货明细数据，从 Excel 发货表导入，支持完整 CRUD。数据按 `issue_number` 管理；前端通过期号选择器查看、编辑指定期的明细，不再将业务操作固定到 2649 期。`shipping_details_2649.py` 仅作为初始化种子数据。

| 字段 | 类型 | 说明 |
|------|------|------|
| id | INT | 主键 |
| issue_number | INT | 期号（如 2649） |
| sheet_name | VARCHAR(50) | 来源 sheet 名（溯源用） |
| channel | VARCHAR(255) | 渠道类型（中通原始文件中可能为较长的描述文本，如"样报缴送，中经报1月每期各4份+样报缴送清单"） |
| sub_channel | VARCHAR(255) | 子渠道（如赠阅下的"监管"/"政府"） |
| transport | VARCHAR(50) | 运输方式 |
| frequency | VARCHAR(50) | 发送频率 |
| status | VARCHAR(50) | 状态：正常/停发；停发由服务层同步无需发货归因 |
| name | VARCHAR(100) | 收件人/联系人 |
| address | TEXT | 收件地址 |
| phone | VARCHAR(50) | 联系电话（支持多号码） |
| quantity | INT | 份数，非空且必须大于0（`ck_shipping_details_quantity_positive`） |
| deadline | VARCHAR(50) | 截止日期（支持"长期"等文本） |
| notes | TEXT | 备注 |
| extra_info | TEXT | 附加信息 |
| station_name | VARCHAR(100) | 站名（高铁展示用） |
| station_hall | VARCHAR(200) | 站厅名称（高铁展示用） |
| contact_person | VARCHAR(100) | 联系人（高铁展示用） |
| seq_number | INT | 序号（高铁展示用） |
| period_count | INT | 期数（月用） |
| confirmation | VARCHAR(50) | 信息确认（高铁展示用） |
| company | VARCHAR(100) | 签约公司（如：北京悦途出行、广州日报） |
| shipped_at | DATETIME | 发货时间（可选，手动填写） |
| shipped_quantity | INT | 兼容旧接口的实发份数；有逐包裹记录时等于包裹份数合计 |
| tracking_no | VARCHAR(64) | 兼容旧接口的单个运单号；一条明细对应多包裹时为空 |
| shipping_requirement | VARCHAR(32) | `tracking_required` / `no_tracking_required`，与数据质量 `status` 独立 |
| order_id | INT | 订单发货同步来源订单；手工行为空 |
| order_item_id | INT | 订单发货同步来源明细；手工行为空 |
| fulfillment_target_id | INT | 订单发货同步来源履约目标；手工行为空 |
| source_type | ENUM | 来源：manual/order_generated/historical_import/recurring_generated（另含 complaint_makeup 等既有业务来源） |
| sync_status | ENUM | 同步状态：synced/manually_modified/orphaned |
| created_at | DATETIME | 创建时间 |
| updated_at | DATETIME | 更新时间 |

订单发货同步行通过唯一索引 `uq_shipping_detail_order_target_issue`
约束 `(issue_number, order_id, order_item_id, fulfillment_target_id)`，避免同一期同一订单履约目标在并发同步时生成重复发货明细；历史手工行的关联字段为 `NULL`，仍允许多行共存。

#### 2026 年「上犹」政府单位固定明细

- 规则仅限 2026 年非休刊期，固定生成上犹县政府办 10 份、上犹县人大办 11 份、上犹县政协办 9 份，每期 3 条、共 30 份；`source_type=recurring_generated`，前端显示「固定生成」。
- `recurring_shipping_detail_service.py` 按姓名复用并原位校正已有记录，缺失时才新增；重复姓名会中止，避免静默制造多条。迁移 `a2c4e6f8b0d3` 为来源枚举增加 `recurring_generated`。回填命令为 `cd backend && python -m scripts.backfill_shangyou_government_2026`（默认回滚预演），确认后加 `--apply` 提交。
- 双文件往期导入和单期上传/替换计划共用同一排除规则：仅当目标刊期出版年份为 2026，才按这 3 个固定姓名从上传内容中排除重复项。完整命中 3 条、30 份时，预览提示“现有系统里已有2026年「上犹」的3个政府单位，导入数据会忽略该30份明细。”；部分命中则提示实际忽略的条数、份数和姓名。其他年份不执行此特例。
- 往期导入的中通对账使用 `导入后计划 = 已过滤上传行 + 数据库既有 recurring_generated 行`；预览分别返回本次导入条数、固定条数/份数和导入后总条数/总份数。人工归类后的再次校验与正式提交同样使用该口径。预览缓存保存固定行签名，提交时锁定后复核；签名变化、缓存仍含固定姓名或写入后固定收件人重复时以 409 中止。
- 计划替换只处理手工/历史导入行；整期清空、批量删除和单条删除均保护固定生成行。跨期复制既不会把来源期的固定生成行复制到目标期，也不会因目标期只有固定生成行而误判为已有普通计划。
- 上犹原始工作表的解析继续沿用既有版式和列位，没有增加 G/H 列新版解析；本次修正由固定明细服务完成，不改变其他上犹行的解析行为。

#### 2026-08-14 已上传数据专项核查

- 发货计划：2026 年 49 个非休刊期均有上述 3 条固定明细，共 147 条、1470 份，无缺失、无重复；原有 7 期记录 ID 保留，属于原位校正，没有删除重建。
- 实际发货 2638 期（2026-01-26）：3 条均正确匹配并已确认，共 30 份、3 个运单，历史实发数据完整保留。
- 实际发货 2652 期（2026-05-18）：3 条、30 份识别正确，批次状态仍为 `previewed`，尚未确认。
- 实际发货 2635 期（2026-01-05）：原表采用旧版紧凑列位，地址、姓名、份数位于 F/G/H；系统现与后续带空白 F 列的 G/H/I 版式同时兼容。批次 11 的 3 行已依据保存的原始单元格快照原位修复为正确姓名、地址及 9/10/11 份，并重新关联固定计划明细，共 30 份；批次仍为 `previewed`，没有擅自确认导入。可用 `cd backend && python -m scripts.repair_2635_shangyou_waybill_preview` 预演，加 `--apply` 提交修复。

#### 2026-08-20 重复导入清理

- 历史双文件导入此前未调用固定行排除规则，造成 2645、2646、2647、2657、2658、2660—2665 共 11 期各重复 3 条、30 份。安全审计确认 33 条导入副本均无运单、实发、核销、延期、包裹分配或订单履约关联后删除；保留每期 3 条 `recurring_generated` 基准行。
- 清理后 2026 年 49 个非休刊期固定明细为 147 条、1470 份，来源全部为 `recurring_generated`，固定姓名重复数为 0；上述 11 期发货计划合计均与报数中通合计一致，2645 期为 1569 份。
- `python -m scripts.cleanup_duplicate_shangyou_shipping_2026` 默认仅预演；`--apply --expected-count N` 会先复核候选、只锁定受影响期、生成 `backups/` 本地 JSON 备份，再原子删除并写入 `delete_duplicate` 操作日志。身份字段不完全一致或存在任何履约关联的行一律跳过。

### 3.12A 运单导入、延期合寄与逐包裹核销（7 张表）

| 表 | 说明 |
|----|------|
| `shipping_waybill_import_batches` | 一次 Excel 预览/确认批次，保存文件哈希、确认印数、解析/匹配/待补/超额份数与告警统计；同一期同一文件哈希唯一 |
| `shipping_waybill_import_rows` | 文件中的逐行解析结果，保留来源 sheet/行号、原始单元格 JSON、承运商、运单号、收件信息、份数、人工核对标记、匹配状态与对应 `shipping_detail_id`；月底候选另存待合寄 ID、覆盖期号和实物包裹总份数 |
| `shipping_waybill_import_documents` | 运单工作簿内的随件凭证；保存凭证类型、来源 sheet、关联导入行/确认后包裹、结构化提取值、校验错误、解析版本与 `missing / pending_review / verified / mismatch` 状态 |
| `shipping_packages` | 已确认或人工补录的实际包裹；一条发货明细可对应多个包裹，`(carrier, tracking_no)` 全局唯一 |
| `shipping_fulfillment_adjustments` | 期级非运单核销项；`no_shipment_required` 保存停刊、取消寄送等最终不发货原因，`warehouse_stock_in` 保存马飞库房留存的库存入库；`source=manual/plan_status` 区分人工登记与计划停发自动联动，不得用于月底延期合寄 |
| `shipping_deferrals` | 合寄待办，区分 `twice_monthly_consolidation` / `month_end_consolidation`，保存来源刊期、目标刊期/日期/批次、具体发货明细、份数、收件信息快照、说明及 pending/fulfilled 状态 |
| `shipping_package_allocations` | 一个物理包裹对多个历史刊期发货明细的份数分摊；同一待合寄记录只能核销一次 |

发货核销以最新 `confirm` 类型 `issue_audit_snapshots.report_total` 为不可变基准；没有确认快照时才回退到当期非投诉补发的发货明细计划合计。`actual_shipped = tracked + no_tracking`，`handled = actual_shipped + no_shipment_required + warehouse_stock_in`；库存入库单列统计且不计入实际寄出，也不进入“已归因停发”。计划状态切换由 `shipping_suspension_service` 原子同步 `source=plan_status` 的无需发货记录，并保存收件快照；重复保存幂等，份数或收件信息变化时同步更新，恢复正常或删除计划时只清理自动记录。停发状态优先于“无需运单”，联动时会将该标记恢复为需核销，避免同一份同时计入实际寄出和无需发货。当前计划对账从计划总数中扣除仍保留在明细里的停发核销，再按“确认报数 = 当前计划 + 已归因停发”计算；已删除停发行、仅留下历史归因的旧期次不会重复扣减。两种合寄在真正关联包裹前均不计入实际发出或 handled，只从 `pending_quantity` 中合计为 `deferred_quantity`，并分别返回 `twice_monthly_deferred_quantity` / `month_end_deferred_quantity`；`unexplained_pending_quantity = max(pending_quantity - deferred_quantity, 0)`。每月两次合寄按自然月刊期表确定前两期批次和剩余期次的月底批次，月底合寄则统一指向最后一期。工作台按 `shipping_detail_id` 比较计划份数与最新来源文件匹配份数，展示逐明细差额；前端的“计划缺口待归因”直接求和 `gap_details[].remaining_quantity`，不得再从文件差额重复扣除调整或合寄数量。“马飞—库房留存”由前后端固定为 `warehouse_stock_in`，接口同时拒绝其普通运单、无需运单、无需发货和合寄操作。计划纠错以净额转移完成，转出和转入同一事务提交，因此确认总计划不漂移。合寄包裹通过 allocation 分摊到多个历史明细，物理发货份数按 allocation 计入对应刊期。最后一期的月底运单预览会按目标刊期、批次和标准化收件信息关联待合寄记录，确认前重新锁定并核验状态、份数和覆盖期号；一张物理运单只建一个 `shipping_packages`，本期和历史份数均通过 allocation 记入各期。随件清单校验使用 `publication_schedule`、导入行和待合寄分摊计算当月覆盖期次与总份数，不信任月底表中的手填期数列。

重新上传发货计划提交后会检查已确认批次中因历史清空操作而失去 `shipping_detail_id`/包裹的匹配行：先按收件人、电话、地址唯一匹配并重建 `shipping_packages`；剩余拆分包裹仅在标准化姓名唯一且行合计份数等于计划剩余份数时恢复。恢复过程沿用原批次确认时间，并重新计算批次与期级核销统计；无法唯一判断的行不猜测，保留为待人工关联。明细的单删、批量删除和整期清空在检测到运单、实发、核销、延期或分摊历史时返回 `409`，防止级联删除实际包裹。

运单核销相关迁移包括 `f8c0e2a4b6d9`（期级无需发货核销）→ `f9d1e3a5c7b9`（无需发货归属与快照）→ `a0c2e4f6b8d1`（合寄与跨刊期包裹分摊）→ `b2d4f6a8c0e3`（“马飞—库房留存”已有核销初次分类为 `warehouse_stock_in`）→ `c3e5a7b9d1f4`（两种合寄类型与目标批次）→ `d5f7a9c1e3b6`（幂等补齐马飞库房完整计划数量、清理旧无需运单导入归因并重算批次差异）→ `e6a8c0d2f4b7`（清理无履约关联的0份占位、增加正数约束、回填停发自动归因及来源字段）→ `e7b9c1d3f5a8`（月底合寄预览字段与随件凭证表）。

### 3.13 issue_audit_snapshots（确认/导出快照）
记录当期报数与ZTO-MF之间的关键校验快照，用于追溯确认时和导出时采用的数量状态。

| 字段 | 类型 | 说明 |
|------|------|------|
| id | INT | 主键 |
| issue_id | INT | 对应 `issues.id` |
| snapshot_type | VARCHAR(20) | 快照类型：`confirm` / `report_export` / `shipping_export` |
| report_total | INT | 快照时的报数中通合计 |
| shipping_total | INT | 快照时的 `shipping_details.quantity` 合计 |
| delta | INT | `report_total - shipping_total` |
| is_match | BOOLEAN | 是否一致 |
| created_by | VARCHAR(50) | 触发人（确认时记录用户名；导出快照当前可为空） |
| created_at | DATETIME | 创建时间 |

### 3.14 operation_logs（操作日志）
记录所有写操作的审计日志，支持按表名和记录ID查询。当前用于ZTO-MF，设计上可扩展到其他表。

| 字段 | 类型 | 说明 |
|------|------|------|
| id | INT | 主键 |
| table_name | VARCHAR(100) | 操作的表名（如 shipping_details） |
| record_id | INT | 被操作记录的 ID |
| record_name | VARCHAR(200) | 被操作记录名称（冗余，便于展示） |
| action | VARCHAR(50) | 供程序识别的操作类型，如 `create`、`review_waybill`、`delete_zero_quantity_placeholder` |
| changes | JSON | 变更详情（新增：完整数据，编辑：字段差异，删除：被删数据） |
| user_id | INT | 操作人 ID |
| username | VARCHAR(50) | 操作人用户名（冗余） |
| created_at | DATETIME | 操作时间 |

**渠道类型**（8种基础渠道）：

| 渠道 | 说明 |
|------|------|
| 渠道订阅 | 分销商/代理商（如广州日报、杂志铺、国图贸） |
| 对公订阅 | 机构直接订阅（如北京悦途出行/高铁展示） |
| 个人订阅 | 自有网点个人订单 |
| 记者站 | 外地记者站内部分发 |
| 赠阅 | 免费赠送（含监管、政府、客情维护三个子渠道） |
| 自用 | 报社内部使用（含业务、会议两个子渠道） |
| 库房留存 | 中通库房备用报 |
| 报社留存 | 中通包车运输到报社 |

**运输方式**（4种）：中通物流、邮政物流、包车运输、库房留存

**频率**：周、半月、月

### 3.15 订单管理 V1.2（5 张表）

订单管理子模块与刊期 / 印数 / 物流子系统正交；V1.1 完成手工建单和确认作废，V1.2 已补齐 active 状态明细编辑、多版本履约方案与订阅期限/套餐价：

| 表 | 说明 |
|----|------|
| `orders` | 订单主体（订单编码、付款主体、来源、状态、金额）。状态机：`draft → active → void`（`pending_confirmation` 为保留状态，目前不会自动跳入）|
| `order_items` | 订单明细（一笔履约：订阅 / 单期 / 赠阅 / 补寄 / 续订 / 换订），含 `expected_issues_at_creation` 期数快照、`total_quantity`（每期份数）、`unit_price`（订阅 = 单订户覆盖期总价 / 单期 = 每份零售价）、`subtotal`（= total_quantity × unit_price），以及订阅定价元数据 `subscription_term`（`half_year` / `one_year` / `custom`）、`delivery_method`（`post_office` / `zto_mf`）、`term_start_month`（`YYYY-MM`）、`issue_label`（单期归一化期次，见下） |
| `fulfillment_allocations` | 分配方案版本（V1.2 起支持 active 订单明细编辑时按生效期号切出 v2+） |
| `fulfillment_targets` | 履约目标（收件人 / 电话 / 地址 / 邮编 / 份数 = 每期份数），`shipping_channel` V1.1 默认 `zto_outsource` |
| `order_events` | 订单自身事件流（created / confirmed / modified / voided / allocation_updated / target_* / item_added / item_removed / item_modified / synced_to_shipping / shipping_sync_conflict）；订单详情事件接口还会在读取时合并关联的 `postal_tickets` / `postal_ticket_events`，不复制审计数据 |

关键约束：

- `order_code` 在 `active` 后由 `OrderCodeGenerator` 生成，格式 `ORD-YYYY-NNNNNN`（年内 6 位零填充序号，如 `ORD-2026-000003`），创建草稿时为 `NULL`
- `order_items.allocation_id` 是 NOT NULL FK，因此**草稿创建时即写入 v1 allocation**（避免 confirm 时改 schema）
- **份数 / 单价语义**：`order_items.total_quantity` 与 `fulfillment_targets.quantity` 均指**每期**份数（与覆盖期长度无关）；`order_items.unit_price` 在订阅场景下是单订户在整个覆盖期内的订阅费，单期/零售场景下是每份零售价；`subtotal = total_quantity × unit_price`，公式与期数无关。每期实际印数 = total_quantity × `expected_issues_at_creation`（在详情页进度卡里展示）
- **订阅定价字段（V1.2A）**：`order_items` 现持久化 `subscription_term`（`half_year` / `one_year` / `custom`）、`delivery_method`（`post_office` / `zto_mf`）与 `term_start_month`（`YYYY-MM`）。这些字段用于保存订阅报价与起订月元数据；覆盖范围的履约权威字段仍然是 `coverage_start_date / coverage_end_date`，因此 2 年等非标周期依旧通过实际日期区间表达。
- **单期期次标识 `order_items.issue_label`（迁移 `b8e3a1c5d7f0`，`String(32)`、加索引）**：为没有「期号」的刊物（主要是商学院月刊）记录归一化的单期身份，格式 `YYYY-MM` / `YYYY-MM~MM`（合刊）。年月归属于「期」这一层（即本字段），**不写进任何商品名**。中国经营报单期继续使用 `issue_number`（期号），商学院月刊使用 `issue_label`。归一化辅助函数：`app/services/issue_label.py` 的 `normalize_business_school_issue_label()`。本字段也是 §4.15「按期统计」的聚合维度。
- **原价列 `orders.original_amount`（迁移 `c4f1a9e2b6d3`，`Numeric(10,2)`、可空）**：CBJ 导出的「原价」（折前标价）列原先解析后被丢弃（导入器只写 `total_amount=实付`），现予以持久化；`total_amount` 仍追踪实付。该列支撑 §4.15「按活动统计」的折扣计算：`原价合计 = SUM(COALESCE(original_amount, paid_amount))`，`折扣额 = 原价合计 − 退款前付款合计`（未捕获原价的订单按「无折扣」计）。
- 所有金额字段使用 `DECIMAL(10, 2)`（最大 9999 9999.99 元）；前端 TS 用 `string` 传输，避免 JS 浮点损失
- `OrderEditor.tsx` 在 `validateFields()` 失败时通过 `extractFormValidation()` 保留 Ant Design 返回的字段路径和具体错误；单项错误直接 toast，多项错误沿用汇总弹窗，并滚动 / 聚焦第一处错误。`items` 是列表字段，使用 `#order-items-section` 定位到订单明细卡片。
- `OrderDetail.tsx` 的下方信息区统一为 7 个标签页：订单内容、履约方案、履约档案、收款记录、关联快递、关联邮局、事件流。标签使用图标和数量徽标；订单内容中的履约目标只展示当前有效投递信息与服务记录数量摘要，不再重复放置变更查看/修改入口；履约档案集中展示当前投递快照、地址变更前后对比、投诉记录和唯一的收件信息修改入口。履约方案继续使用版本工单卡片，投递方式与目标份数使用响应式横向配置条，其中展示口径使用服务端实际投递段：未确认转投的邮局商品按邮局，显式转投后的目标按渠道和生效边界展示；原 `order_items.delivery_method` 留作商业产品属性。收款、邮局关联和事件流分别使用摘要流水卡、投递工单卡与纵向时间线。事件流通过字段映射输出中文业务摘要，不向业务页面暴露 `payload_json` 原始 JSON，并合并订单事件、邮局工单及工单处理事件。实际投递段包含中通的订单可进入快递同步；纯邮局仍展示“不适用”空状态。
- 在 active 状态下，`PUT /api/orders/{id}` 仍只允许 `order_service.ACTIVE_EDITABLE_FIELDS` 白名单内的 13 个非结构字段被修改；明细 / 履约目标的结构改动改走 `PUT /api/orders/{id}/items`，并按 `effective_from_issue` 关闭旧 allocation、创建新版本或取消缺失明细
- **当前业务范围限定**：仍主要覆盖"个人客户预付 + 同事赠阅"两种场景。`paid_amount` 字段虽已建表，但**没有任何业务逻辑读它**（不算欠款、不阻塞 confirm、不做对账、列表不能按"未付清"过滤）。"渠道订单（先履约后付款 / 赊账）"留待后续版本的财务对账引入「收款流水子表 + 欠款追踪 + 未付清筛选 + Dashboard 欠款卡片」时再激活该字段的业务价值
- **`source_type` 字段的录入方式收敛**：原 5 个枚举值（`ecommerce` / `corporate_transfer` / `vip_gift` / `manual` / `mail_annual`）实际混杂了 4 个维度的概念（销售渠道 / 付款方式 / 业务性质 / 录入方式），与已有的 `source_platform`（销售渠道）/ `payment_method`（付款方式）/ `billing_type`（业务性质）字段重复。**PR-A 已将 UX 解耦为"录入方式"** —— 前端表单完全隐藏该字段，列表筛选器移除，详情页用 Tag「📥 手工录入」展示；后端 `OrderCreate.source_type` 默认 `manual`、`OrderUpdate` 完全移除该字段（provenance 元数据任何状态下都不可改）。数据迁移 `d8a1f4e7b9c2` 已把全部历史数据规范化为 `manual`。后续版本电商批量导入 / API 同步启用前，建议继续推进 DB schema rename `source_type` → `entry_method`，枚举值收敛为 `manual / excel_import / api_sync`
- **录入方式与销售渠道的区分**：用户填的"渠道信息"（微信小程序 / 淘宝 / 有赞 + 店铺名）走 `source_platform` / `source_store`，不走 `source_type`；详情页 Descriptions 区有专门展示。这与"录入方式"是两个正交维度（例：吴娟那张订单是"销售渠道 = 微信小程序，录入方式 = 手工录入"）

迁移：

- `alembic/versions/c7e3a9b1d2f4_add_order_management_v1_1.py`：建表 + 索引
- `alembic/versions/d8a1f4e7b9c2_normalize_order_source_type_to_manual.py`：PR-A 数据规范化（全部 `source_type` 写为 `manual`）
- `alembic/versions/e9b3c5d7f1a4_add_invoice_tax_no_and_email.py`：把"发票抬头"单字段拆出 `invoice_tax_no`（纳税人识别号 VARCHAR(64)）、`invoice_recipient_email`（电子发票送达邮箱 VARCHAR(128)）两个新列，便于后续生成 / 推送电子发票
- `alembic/versions/c0e2f4a6b8d1_add_invoice_attachments.py`：为 `invoices` 增加可空的 `attachment_filename` / `attachment_path`，每条分次开票记录可独立归档一份电子发票；文件落 `backend/uploads/invoices/`，仅经鉴权接口读取
- `alembic/versions/f4a8c2d9e6b1_add_order_item_subscription_pricing_fields.py`：为 `order_items` 新增 `subscription_term`、`delivery_method`、`term_start_month` 三个订阅定价字段

### 3.16 商品库（products）+ 电商订单导入（CBJ 小程序）

**12 月起订的跨年投递（2026-12-17）**

- `build_import_preview` 在确认商品、报款及最终订期后调用 `_split_december`。符合条件的《中国经营报》纸质邮局订阅保留原明细索引，从次年 1 月 1 日开始投递。另在末尾追加 12 月中通周寄明细。两段使用自定义期限，分别设置目标渠道，保留收件人和每期份数。预览行的 `december_splits` 返回从零开始的 `postal_index`、`zto_index` 和拆分前报款 `subtotal`。
- 12 月每份金额按原报款除以份数和付费月数，四舍五入到分，再乘份数。邮局段承接余额。批次赠期仅延长覆盖范围，邮局备注保留正式付费月数和赠期依据供发行分类使用。金额核对沿用原商品，人工指定整订期投递后重新计算。禁止单独编辑派生中通段。
- 导入预览内补订期时，完整人工日期存入 `corrections.coverage`。涉及跨年重算时，批量复核商品签名、来源状态及同单期号，递增草稿版本。`POST /api/order-coverage/apply` 返回 `refresh_import=true`，页面重新读取草稿后才允许提交。已入库订单沿用日期补录流程。
- 确认导入时在同一事务保存 `split` 事件，`operation=december_delivery`，记录两条明细 ID、订期、份数及分摊。订单列表、导出和续订提醒共用 `december_delivery_pairs`，仅将有拆分事件、日期衔接且份数相等的两段视为同一份订阅。刊期同步和邮局待续投仍按各段实际覆盖日期计算。

**导入草稿核对与运费归属（2026-09-11）**：会话同时保留原解析对象、原始来源快照、业务草稿、展示行和递增 `version`。`GET /api/order-import/sessions/{id}` 刷新本人草稿；`POST /sessions/{id}/review` 接收版本、单号、核对类型及依据，重算本单并保留修改前后审计。投递、未知状态、分摊和投递变更后的人工订期待核对事项通过 `reviews` 返回；最终提交再次阻断未核对项。修改商品清除依赖旧明细结构的确认；修改投递保留人工补订期并要求重新确认。期号沿用原有刊期表校验。已用商品配置签名变化要求重新预览。

`GET /sessions/{id}/fee-candidates` 合并已有与同批订阅候选并重新判定唯一性；`POST /sessions/{id}/fee-links` 保存精确到收件目标的分配草稿，本批目标使用 `单号#明细序号`。确认导入时再次校验金额、草稿和目标版本，创建订单后解析实际 ID，再复用来源关联服务保存，任何一步失败均回滚订单、来源、关联和审计，保留会话重试。关联不改变投递；提交响应 `fee_sources` 支持后续逐笔入口。所有写接口要求管理员与会话归属一致，响应有明确 schema。沿用现有缓存和审计 JSON，无新迁移。来源去重比较原始快照的规范化指纹，排除派生商业状态并兼容旧指纹，规则更新不制造虚假来源版本。

**不确定期号核对（2026-09-11）**：翻期临界、缺付款时间或刊期范围不足的最新一期明细，在 `items[].issue_review` 返回建议期号、建议出版日期和原因；批次 `issue_review_options` 提供刊期表中唯一、非休刊的期号及日期。分类仍为 `import`，`warnings` 保持兼容，前端提供辅助筛选并按未核对明细数禁用整批确认。

- **期次、订期与状态展示（2026-10-27）**：预览、草稿刷新及核对重算的 `items[].issue_publish_date` 返回最新一期解析器对应的出版日期，仅为展示元数据。列表、详情和期号核对区复用 `OrderImportPeriod` 的信息条；商学院的 `issue_label` 以单月刊／合刊名称显示，不推测出版日。逐明细 `issueOverrides`／`labelOverrides` 作为展示参数即时回显「人工补录」，详情仍用原始明细判断是否提供补录输入，避免补填后入口消失；实际提交结构不变。期号核对区使用选中刊期的日期，确认后标绿「已核对」，改选仍撤销确认。订阅独立显示起止日期及缺失状态，不推断订期来源；无日期的普通赠品不提示待补订期。`OrderImportStatus` 共用于列表和交易详情，退款标红、部分退款及未知状态标橙。旧预览缺日期不冒充自动判期；无 API、订单模型或数据库迁移变更。
- `POST /api/order-import/commit` 新增 `confirmed_issue_numbers: {来源单号#明细序号: 正整数期号}`。`order_import_issue_review_service` 根据服务端缓存要求逐明细确认，禁止额外明细或用旧 `issue_overrides` 绕过；后者仍只补空白往期期号。确认时锁定所选刊期记录，复核期号唯一、非休刊、出版日期与预览一致。遗漏/未知明细或刊期变化返回 409，无效期号返回 422。
- 核对作用于会话副本，所有订单和来源原子提交后才删除缓存，失败可重试。复用 `item_modified` 审计事件，`operation=import_issue_review` 记录建议与确认期号、出版日期、原因、明细 ID 及操作人，不改原始来源快照。无 schema 变更。新预览清除旧核对，分页/筛选保留，修改选择后必须再次确认。

**批量补订期（2026-09-10）**：`order_coverage_service` + `api/order_coverage` + `schemas/order_coverage` 提供独立日期写入通道，前端两个入口复用 `OrderCoverageDrawer`。复用 `order_items` 日期字段和 `item_modified` 审计事件，无 schema 变更。

- `GET /api/order-coverage/candidates`：管理员和订单操作员按刊物、投递、平台、下单日期及所选订单筛选；DB 侧计数和分页（最多 100 条/页），统计不同订单数。候选仅为生效订单的有效订阅/续订明细；缺任一日期视为待补，退款等行保留提示并禁止批量填入。传 `import_session_id` 则读取本人导入预览中的待建明细。
- `POST /api/order-coverage/preview`：最多 500 条 `key + expected_version + coverage_start_date + coverage_end_date`、补录原因和可选导入会话 ID。严格拒绝额外写入字段、重复明细和倒置日期；既有非空日期不得覆盖。返回逐行差异/错误，全部通过后签发 30 分钟预览 ID。
- `POST /api/order-coverage/apply` 绑定预览操作人，按订单/明细 ID 顺序加锁，使用锁定读复核状态和内容指纹，整批通过才提交日期及审计。重复确认返回已完成结果。已入库订单只更新覆盖起止和对应 `term_start_month`，保留创建时期数快照，不调用套餐定价、收件人版本更新、发货同步或投递台账修改。
- 导入会话修改先作用于副本，整批校验后替换缓存；最终建单时一并写入补录审计。导入确认和补录共用锁，避免同一草稿同时确认/修改。缓存与原导入流程一致，仅支持单 worker，重启失效；HTTP 创建的导入会话绑定操作人。
- 合同起止按自然月或实际日期明确填写；自定义期限不从付款时间推算。`OrderEditor` 对 `excel_import` 订单禁用标准定价回填，补月份仍按自然月重算覆盖期，保护促销与双刊分摊价格。

把电商平台（首个：CBJ 小程序）的订单尽量自动、完整地导入订单管理。采用「商品中心」模式——**借成熟电商的数据模型，不引入重型平台**：商品库是真源 + 映射层，订单行（`order_items`）继续快照属性，所以改商品库永不篡改历史订单。

**商品库 `products` 表（数据驱动的映射表，同款促销追加别名，履约规则不同再新增商品）**

| 列 | 说明 |
|----|------|
| `code`（唯一）/ `display_name` / `aliases`（JSON） | 编码用于定位商品；导入去除空白后按名称精确 → 别名精确 → 别名包含 → 非套餐名称包含匹配 |
| `publication`（可空，套餐为 NULL）/ `publication_format` / `fulfillment_type` / `subscription_term` / `delivery_method` / `billing_type` | 与 `order_items` 快照字段一一对应，解析时直接拷贝 |
| `coverage_rule`（`term_from_month` / `latest_issue` / `explicit` / `custom`）/ `coverage_start_date` / `coverage_end_date` | 覆盖期算法；起投时间由导入批次提供，不写死在商品上。**注**：后端枚举保留 `explicit`（固定日期），但因其无日期输入、导入端从不读取、选中会 422，**PR#43 已从商品表单「覆盖期算法」下拉移除该选项**（仅 UI 不可选，枚举与逻辑不动） |
| `list_price` | 仅参考/差异提示——实际记录订单行的**实付价** |
| `is_bundle` / `components`（JSON） | 套餐每个固定价组件取 `fixed_price × quantity`，一个 `remainder` 组件取实付余额。可用 `delivery_method` 逐刊设投递，缺省回落套餐顶层 `delivery_method`。|
| `active` / `notes` / 时间戳 | |

商品别名追加接口 `POST /api/products/{id}/aliases` 接收 `{alias}`，由 `product_catalog_service.append_product_alias` 处理。沿用商品管理写权限；按 ID 顺序锁定启用商品及目标商品，流式检查与识别器一致的去空白名称/别名冲突，再追加到最新别名数组。重复请求幂等，目标停用或跨商品精确名称冲突返回 409；不接受价格等额外字段，不修改订单或新增商品。前端 `LinkProductAliasModal` 展示目标履约属性与参考价，确认后刷新商品缓存及导入预览；商品价格仍由现有导入器按实付记录。无 schema 变更。

**`orders` 表新增列**

| 列 | 说明 |
|----|------|
| `entry_method`（由 `source_type` 改名，枚举 `manual / excel_import / api_sync`）| 录入方式 provenance；手工入口固定写 `manual`，导入入口写 `excel_import` |
| `commercial_status`（`OrderCommercialStatus`：`pending_payment / paid / shipped / refunded / partial_refund / cancelled`，已发货含已完成）| 我们自己的干净商业状态枚举；手工订单为 NULL |
| `source_status_raw` | 原始平台状态串（参考存档，永不依赖）|
| `is_historical_archive` | 历史归档标记；归档单**默认不自动同步**（不被硬拦——补齐覆盖期/期号后仍可手动同步）、列表可单独筛 |
| `campaign`（索引）| 营销活动标签（如 `2026-618`），电商导入按批次写入，用于追溯 + 按活动统计；手工单为 NULL |

**导入管线（服务）**：`cbj_order_import_parser.parse_cbj_orders`（解析 Excel：多行产品拆分、X0 丢弃、运费/转中通标记、地址拆姓名/电话/地址/邮编）→ `product_resolver_service.resolve_product`（商品匹配 + 属性拷贝 + 套餐拆分 + 价=实付）→ `order_import_status_service.map_commercial_status`（状态映射 + 收/跳/退款标记策略）→ `cbj_order_import_service.build_import_preview`（覆盖期按批次 `BatchSettings`：邮局/中通起投月 + 截止日，历史模式留空；**活动标签 `campaign` + 赠品 `bonus_months`/`gift_publication`/`gift_note`**；去重 `external_order_no`；逐单决策 import / skip_status / duplicate / unresolved）→ 缓存（`order_import_cache`，uuid 会话 30 分钟 TTL，单 worker）→ `commit_import`（按年块分配 `order_code`，逐单 `order_service.create_imported_order`，单事务原子提交）。

**活动 + 赠品（按批次落到订单，商品库不按年拆）**：每年 618 等活动的「价格差异」走实付、「基础履约」(618=全年/邮局) 稳定 → 商品库一行兜住、不为每年的活动建行；活动差异写到订单：`campaign` 标签（追溯 + `GET /api/orders?campaign=…` 统计）；`bonus_months` 顺延订阅覆盖期末（如送 1 月 → 13 个月）；`gift_publication`/`gift_note` 生成一条**免费赠品明细**（`fulfillment_type=gift` / `billing_type=free_gift`，收件人同主单 → `compute_expected_issues` 返回 None，不计期数偏差、不进自动同步）。延长与赠品**只作用于含订阅的订单**，单期单跳过。

**商品库种子（`app/seeds/products.py`）要点**：
- 新增商品「《中国经营报》全年订阅（中通 月送）」`code = CBJ-SUB-1Y-ZTO-M`、¥240，与「中通 周送」¥390 区分开（发送频率落在商品名/价格上，**不进** `DeliveryMethod` 枚举）。
- 促销商品改名为活动中性的「《中国经营报》全年订阅（促销价）」；「618促销活动」/「双十一订阅优惠」/旧全名保留为 `aliases`。理由：具体活动（618 / 双十一 / 年份）属于 `order.campaign`（携带年份、可聚合），不属于商品名。
- 运费补拍仍按运费信号处理，**不是**目录商品（保持不变）。

**关键不变量与业务规则**：
- 定价取**实付金额**（促销价如 199/576/10），`list_price` 只用于差异提示。
- 双刊套餐默认中国经营报每套 240 元，商学院取该商品行实付余额。余额为负或分摊合计不符时生成金额核对事项，修正为合法分摊后才能导入。两刊分别按组件配置投递（如中国经营报走邮局、商学院走中通）。
- CBJ 先排除论坛门票等忽略商品和运费行，再判断是否仅购买了电子刊。付费电子刊可同单包含赠刊，原件保留整单实付和所有原始行。此类交易使用 `decision=retain` 和 `order_sources.kind=digital`，按原有来源键去重和版本校验。补录日期、状态时将核对记录存入来源审计，原件保留上传值。来源查询的 `pending=true` 排除电子刊，独立运费统计仅计 `shipping_fee`。纸电混购只对纸刊建明细，独立付费电子刊金额计入 `money.excluded`，赠品只记备注。
- 导入预览和草稿的 `rows[].dual_subscription_splits` 返回每组套餐的 `cbj_index`、`business_school_index`（`items` 零基索引）及 `quantity`。仅同一商品行命中上述全年纸质付费套餐、每套实付 576 元且明细总额可核清时提供。前端按套数填入 240＋336 或 192＋384，使用原 `kind=amount` 核对接口提交金额、依据和草稿版本。`free_gift` 的标价保留在来源原件，订单明细的单价和小计为零。金额列表按明细顺序跳过赠品，兼容旧列表中的零元占位，非零占位返回 422。活动追加赠品在核对金额后生成。
- 运费补拍行只计入订单总额、不建明细；商品原文或同单运费与投递配置冲突时生成逐明细 `delivery` review；确认最终方式后重算订期，原生中通不误报。
- 起投时间**人为按批设定**（非写死 15 号）：付款晚于截止日 → 顺延一个月；每单可在预览/订单页改。
- 状态映射：认得的映到干净枚举，认不得的保留 `None`，由草稿状态核对阻断提交；退款单「收但标记」，绝不静默丢。
- 未识别商品 → 「待确认」队列：预览页按商品名聚合成「待确认商品汇总」，优先关联已有商品并追加别名；履约规则不同再预填快速新增（智能默认 + `ProductForm` 共享组件）。保存后重新预览，已有补订期修改时先提示清除影响，由用户选择是否继续。
- **商学院月刊自动识别（取代旧的「手动快速新增月刊为商品」思路）**：导入时，未匹配行若标题形如「2026年X月刊《…》」/「2026年2~3月合刊《…》」，自动识别为商学院单期（`publication=business_school`、`single_issue`），并填好 `issue_label`；它**不**创建以年份命名的商品库行、也**不**进「待确认」。守卫：必须含「月刊/合刊」标记 **且** 标题不含「中国经营报」（带日期的中国经营报行仍照常排队）；真正未知商品（如「2026年1月新春礼包」）仍 → 「待确认」。该单期的 `delivery_method` 保持为空（不被订单级 zto 覆盖盖成「中通」）。中国经营报单期走 `issue_number`（期号），商学院单期走 `issue_label`。
- **「最新一期」自动判期号**：导入时 `coverage_rule=latest_issue` 的单期行，按"付款时间 + `publication_schedule` + 周五约 22 点翻期"算出 `issue_number`（中国经营报周一出刊；某期在其出刊周一前的周五 22:00 起售，订单期号 = 付款时间落入的起售窗口对应的期）。`app/services/latest_issue_resolver.py`（`FLIP_WEEKDAY/FLIP_HOUR/BORDERLINE_HOURS` 可配）。翻期点 ±4h 内的临界单加 warning 并要求逐明细确认期号（见本节期号核对规则）；覆盖期仍留空（单期不走 term_from_month）。
- `order_code` 发号由 `order_code_service` 的 `MAX(suffix)+1` + 批量块分配（替代旧的无锁 `COUNT(*)+1`，避免批量撞号），单 worker 假设。

**新增接口**：`GET/POST/PUT /api/products`、`DELETE /api/products/{id}`（硬删除，返回 204）、`POST /api/products/{id}/deactivate`（软停用）（商品库 CRUD；硬删除安全——`order_items` 是属性快照、不外键引用 `products`）；`POST /api/order-import/preview`（上传 Excel + 批次设置：起投月/截止日 + 活动标签/延长月/赠品刊物+说明）、`POST /api/order-import/commit`（session_id）；`GET /api/orders?campaign=…`（按活动筛）。前端页：`/products`（商品管理，从「营销与交易」门户进入）、`/orders/import`（电商导入，近期 / 历史归档两种模式，含待确认汇总快速新增 + 活动赠品设置）。

**导入分类判定**：`decision` 与 `commercial_status` 分离。`build_import_preview` 先按状态、同平台/店铺范围业务订单、日期和商品得到建单中间结果；`preview_import` 再优先比较已有来源（`source_update`/`duplicate`），将纯运费、旧业务订单补原件和 CBJ 单独购买的电子刊归为 `retain`，新退款/部分退款订单的商品或日期校验失败保持 `unresolved`，保留原始失败原因和 `unresolved_product`。API 保持六种互斥动作和现有返回结构，页面将 `import` / `retain` 的计数与记录合并为“可导入”，只显示五类结果；`skip_status` 包含状态排除和整单忽略商品，但来源阶段可改变它。警告不自动转 `unresolved`。确认原子写入订单和来源，来源更新须显式确认；`skipped_duplicates` 仅统计确认阶段新增发现的业务订单重复，不含预览重复，`retained_sources` 也不包含来源更新。完整边界见 [order-import-decision-rules.md](order-import-decision-rules.md)。待确认不提前写入来源，补齐后再次上传可正常建单；本次修改分类分支与页面展示，不改变数据库或已有来源记录。

迁移（均已应用到生产）：
- `b4d6f8a1c3e5`：补 `ordereventtype` 枚举遗漏的 `item_added/removed/modified`（修复 V1.2 在严格模式 MySQL 上的潜在崩溃）
- `c5e7a9b2d4f6`：`orders.source_type → entry_method`，枚举收敛为 `manual/excel_import/api_sync`（MySQL `CHANGE COLUMN`）
- `d7f9b1c3e5a8`：建 `products`（商品库）表
- `e1a3c5b7d9f2`：`orders` 新增 `commercial_status` / `source_status_raw` / `is_historical_archive`
- `f3b5d7c9e1a2`：`orders` 新增 `campaign`（营销活动标签，可空 + 索引）
- `b8e3a1c5d7f0`：`order_items` 新增 `issue_label`（单期归一化期次，`String(32)` + 索引）
- `c4f1a9e2b6d3`：`orders` 新增 `original_amount`（原价 / 折前标价，`Numeric(10,2)` 可空）

> 部署见 README §8。

### 3.17 邮局管理（投递记录层 + 邮局工单）

「发行履约 → 邮局管理」现有 4 个三级入口：①**投递明细**（`/post-delivery/deliveries`，纯台账/查询）②**待续投**（`/post-delivery/renewals`，核对订单邮局权益与投递段缺口）③**订报转投**（`/post-delivery/subscription`，唯一产出「给邮局文件」——汇总表/分送表/zip，给邮局的名单只来自这里）④**邮局工单**（`/post-delivery/tickets`，投诉/信息变更/回访三合一，按类型筛选）。「收款发票」已迁到「财务管理」，作为财务管理第三个 Tab「邮局收款」（见 §4.16 迁移说明）。

**前端布局（2026-07 初代正式稿，2026-08 补充订户服务入口）**：`PostDelivery.tsx` 的投递明细、待续投和邮局工单共用统一的标题、操作、筛选和紧凑表格层级；投递明细将编号 / 收报人、投递单位 / 订单来源分别拆列，便于快速扫描，投递记录详情和新增 / 编辑使用 Ant Design `Drawer`，避免离开列表上下文。投递明细可直接按订阅状态筛选；“即将到期”使用含首尾的 30 天窗口，显示剩余天数及汇总并按止订日升序排列。`DeliveryDetailDrawer` 通过 `GET /api/postal/tickets?postal_delivery_id=...` 加载投诉、信息变更和回访，在“服务处理”区展示最近记录；管理员可由“新增处理”直接发起三类工单，表单复用当前 `PostalDelivery` 作为预填。未解决投诉会汇总提示重复风险，“处理未解决投诉”按工单日期和 id 打开最早一条。已应用的信息修改来源仍按 `copy_allocations` 展示“已转出 + 原信息保留 / 去向待确认”，并依据 `unresolved_copies` 显示“份数待核对”。从订户详情打开任一服务记录时，投诉、信息变更和回访统一使用二级 `Modal`，保留底层详情抽屉；从独立邮局工单列表打开时仍使用 `Drawer`。`SubscriptionGeneration.tsx` 取消常驻左侧批次栏，改为顶部批次选择器；批次页按三步进度、摘要卡、不可变版本流水和折叠后的地区产物组织。“重新上传来源”是页面内三步工作区（上传 → 校验及与当前版本汇总对比 → 激活），只有最终确认使用 `Popconfirm`；明细和校验问题继续使用只读宽抽屉。来源 A、B 的 `Upload.Dragger` 均支持多选并各限制 20 份，前端以重复的 `file_a` / `file_b` multipart 字段提交；FastAPI 接口接收 `List[UploadFile]`，导入服务按同一来源的上传顺序逐份解析，再依次合并 A 与 B。每份源文件继续独立写入 `SubscriptionSourceFile`（文件名、路径、大小和 SHA-256 均保留），无需改表；校验问题携带原始文件名，跨文件重复订户不静默去重而是阻断激活。

**投诉表单布局（2026-07）**：`ComplaintFormModal` 继续复用原 Ant Design `Form` 和保存接口，仅将字段重排为“投诉信息 / 联系人信息 / 处理信息”三个语义区；年度、编号、来源平台提升为标题元信息，姓名、电话、地址合并为联系人信息。弹窗桌面宽度 780px，下半区双列并在窄屏回退单列，内容高度随视口受限并仅在确有溢出时滚动。

**订户服务详情状态（2026-08）**：投递详情 URL 保留 `delivery_id`，二级服务详情另使用 `ticket_type=complaint|address|follow` 与 `ticket_id`；关闭二级详情仅移除工单参数并返回当前订户。`ComplaintHandlingDrawer` 新增可选 `modal` 模式，`FollowDetailDrawer` 新增可选 `modal` / `readOnly` 模式，和已有的 `AddressDetailDrawer modal` 一起复用同一业务详情组件，避免维护两套内容。服务记录整行可点击；未解决投诉显示“去处理”，已解决投诉显示“查看”，信息变更显示“变更”，回访显示“查看回访”。

**批次投递单位核对（2026-09）**：`SubscriptionDistributionUnitsModal` 在激活成功后打开，并在批次详情提供重新进入按钮。`GET /api/subscription/batches/{id}/distribution-units` 返回分页明细（默认50、最多100）、全批次单位计数、启用的集订分送选项及版本/记录快照。明细与汇总在数据库侧分页、聚合；快照流式读取本批次的 id、单位、更新时间及窗口展示的编号、收报人、地区和份数，避免 MySQL 秒级时间戳漏掉同秒修改。`PUT` 接收 `active_version_id/snapshot/request_id/all_distribution_unit_id/updates`，全批次默认单位可叠加逐条例外。保存与激活共用批次行锁，保存另锁投递行并复核快照；跨批次、已归档、失效快照返回409，非法或停用单位返回422。仅修改 `postal_delivery.distribution_unit_id`；整批变更前后单位和操作人在同一事务写入 `operation_logs`（`update_distribution_units`），按操作人及 request_id 安全重试。不改变原省份映射、来源版本或地区文件生成逻辑，无 schema 变更。

**起投月与批次范围**：投递明细同时传入 `year/month` 时，按 `year` 及 `coverage_start_date ∈ [当月1日, 次月1日)` 筛选未归档记录；批次投递单位接口则严格限定 `subscription_batch_id = batch_id AND is_archived = false`。`subscription_batch_id IS NULL` 的历史记录即使起投月份相同也不会进入批次窗口。一次性按月数据维护应先复核两类记录及原单位分布，保存后核对目标范围、实际变更数和非投递单位业务字段；审计保留记录标识、原单位、新单位与操作人。维护结果保存在业务数据库，部署代码或应用迁移不会重放这类调整。

订报文件采用“全部内存构建 → 全部落盘 → 单事务切换当前产物”流程；构建、落盘或数据库提交任一步失败时，上一套完整产物继续保持当前状态，本轮已写的半成品文件会清理，并单独记录一条失败生成任务。

订报导入接口 `POST /api/subscription/batches/{id}/imports` 接收 A 或 B 至少一种。A 按批次起投并读止月日，B 在 1 月接纳覆盖本月的跨年邮局行。明细的 `months` 保存当年实际月数，历史无月数时截止当年年底。版本 `summary_json` 保存起止对照、各月份数、份月、分订提示、已登记投递 ID 和续投预览。相同地区的北京局汇总按止日分组，明细与分送表使用同一月末计算。无新增表或迁移。

`POST /api/subscription/imports/{id}/activate` 对分订、短横线截止、已登记或待续投记录要求 `confirm_terms=true`。已登记的独立台账核对起投时生效的收件信息、份数及连续日期。B 的缺口按月复用待续投候选，唯一匹配时展示正式订期和拟登记段。确认时复用续投锁及资格校验，重新核对订单、日期和覆盖结果，续投、批次投递、版本和操作日志同事务提交。对按刊期生成的正常订单段，`verified_last_issues` 批量核对来源订单、有效履约目标、退款停发和正式刊期。仅当台账止日、订单自然止日与当月最后一个未休刊出版日三者一致，才在确认窗口展示月末拟报范围。版本保存原始日期和报订日期快照，激活、生成、下载当前文件时复核。版本保存投递记录 ID 对应的计划止日，重传优先匹配同收件人同止日，人工截断或归档的投递受保护。

生成前和锁定批次切换产物时，`check_postal_export` 复核已有投递快照及各段的起止范围、份数和投递状态。原读者确认收完且覆盖原报订范围时可继续交付。生成和当前产物下载遇到冲突或版本已变更返回 HTTP 409，下载端解析 Blob 中的核对提示。保留历史产物的下载权限及原件。

`subscription_batches.unit_price` 表示“每份完整订期单价”：显式配置时，版本金额、明细 Excel 公式和邮局汇总表统一使用 `份数 × unit_price`；未配置时才回退为 `份数 × 明细实际月数 × 20`。

> **重构说明（2026-07，PR#76/#77/#78）**：①**「月度起投明细」整层已删除**（`PostalDeliveryBatch`/`PostalDeliveryRow` 两表、`/api/postal/batches*` 端点、前端 BatchesTab 全部删除；迁移 `c3d5e7f9a1b3` 删表，删表前用 `backend/scripts/export_postal_snapshot.py` 导 json 归档）；投递明细删除**守卫也已移除**（可直接删，不再有 409）。②「收款发票」迁到财务管理（后端 `/api/postal/finance/*` → `/api/finance/postal-receipts/*`）。③原「投诉工单/改地址/回访」三个独立 tab 合并为**邮局工单**；页面中“改地址”统一显示为“信息变更”，历史 Excel 和接口类型保持兼容。

**邮局投递 = 一种投递方式，与中通 ZTO-MF 同级**（照 `shipping_details` 的成熟模型：投递记录，可挂订单/可独立）。数据来源于平台订单，但**邮局明细本身是投递记录、不是订单**——用户只对 CBJ/淘宝/中经报有赞 等平台有订单详情，其余平台只有投递数据；中通与邮局的明细里都可能出现「订单里没有的数据」。

> **重构说明（2026-07）**：早先版本把邮局每行做成 `post_office` 订单（`create_imported_order`），会污染订单列表/客户管理、并与电商真实订单双算。现改为独立的 `PostalDelivery` 投递记录层——不再造订单；邮局记录不进订单列表/客户管理；有平台订单号且平台对得上才挂真实订单（读者明细本身无平台订单号 → 多数 `order_id=NULL`，独立）。**注：本系统无独立客户资料表**，订单收报人真值在 `FulfillmentTarget`。

**投递记录 `postal_delivery`（迁移 `b5d7f9a1c3e6`，照 `shipping_details`）**：`(year, delivery_no)` 唯一（`delivery_no`=编号去前导零），组合展示为投递编号并供邮局工单关联；`order_id`/`order_item_id`/`fulfillment_target_id` 全可空（SET NULL，仅在存在真实订单时作内部关联）；`external_order_no` 是来源单号，与订单管理同名字段统一指原平台订单号；`source_channel` 是订单来源（平台）；`source_type` 是录入方式（`historical_import`/`order_generated`/`manual`）。其余字段包括收报人（姓名/电话/省市区/详细地址/邮编）、`product`（认不出留原文，不强求刊物枚举）、`copies`/`amount`/`coverage_start_date`/`coverage_end_date`、`distribution_unit_id`→`partners`（投递单位，原表未填则留空、不推断）、`salesperson`/`remittance_name`/`remittance_date`/`notes`。本次仅统一 UI 术语和展示，无数据库迁移。

**月度起投明细批次（已移除，PR#77）**：早先的「月度起投明细」层（`postal_delivery_batches` / `postal_delivery_rows` 两表 + `postal_batch_service.generate_batch` 冻结成行 + `/api/postal/batches*` 端点 + 前端 BatchesTab）**整层已删除**。迁移 `c3d5e7f9a1b3` 删除两表；删表前先用 `backend/scripts/export_postal_snapshot.py` 把两表导成 json 归档。给邮局的名单改由「订报转投」（`/post-delivery/subscription`）独立产出。：`postal_order_import_parser`（按表头解析「邮局读者明细」，零改动）+ `postal_delivery_import_service`（映射→`PostalDelivery`，不造订单；`(year, delivery_no)` 去重；投递单位有则挂 `Partner(distribution)` 无则空；产品留原文）。**投递明细**：`postal_delivery_service.list_deliveries`（年度/渠道/投递单位/起投月/搜索筛选）——邮局记录不进订单列表，这里是完整名册的家。投递明细列表另返回 `summary` 聚合（合计份数·未填单位数）供页面顶部「概览行」使用。

**服务 / API**：`app/services/postal_{order_import_parser,delivery_import_service,delivery_service}.py`；`app/api/postal.py`（`/api/postal/deliveries`、`/import/preview|commit`）。`partners` 删除守卫检查 `PostalDelivery.distribution_unit_id`（在用则 409）。

**统一邮局工单（PR-E，迁移 `d4e6f8a0b2c4`）**：投诉 / 信息变更（内部类型 `address`）/ 回访通过 SQLAlchemy 单表继承统一存入 `postal_tickets`，类型列为 `complaint/address/follow`，公共字段含 `postal_delivery_id/order_id/external_order_no/year`，类型专属字段保持可空。投诉处理、关联回访和应用变更留痕统一存入 `postal_ticket_events`。迁移保留投诉主键，重排信息变更 / 回访主键；同编号回访设置 `parent_ticket_id` 并写入投诉时间线，独立回访仍作为工单展示。前端新建三类工单统一复用投递明细查询选择读者，支持年度编号、姓名、电话、地址检索，选择后自动提交唯一的年度+编号并带入快照。旧模型模块仅保留兼容导出。

**邮局工单列表显示（2026-08）**：界面术语统一为“投诉 / 信息变更 / 回访”，内部 `address` 类型和历史《改地址》Excel 保持兼容。卡片列依次为编号、收报人（姓名 / 电话）、工单类型、处理情况、登记日期、状态和操作；纯数字编号不足 4 位时仅在显示层左侧补零。处理情况按类型派生为投诉处理次数、信息是否已更新到投递明细、回访是否已记录；不再重复展示“已关联投递明细”。日期与状态拆列，操作列固定宽度并使用详情 / 编辑 / 删除图标，避免不同权限或已应用工单造成列漂移。

**投诉中通补发闭环（迁移 `d1f3a5c7e9b2`）**：一张投诉可建立多次 `postal_complaint_makeup_tasks`，每次任务通过 `postal_complaint_makeup_items` 选择一个或多个刊期及份数。创建任务时自动生成 `source_type=complaint_makeup` 的 `shipping_details`，保留订单、邮局投递、投诉工单和补发任务四向追溯；从邮局工单或 ZTO-MF 登记发出均会同步任务状态、运单号和时间线。原订单投递方式保持邮局不变，补发明细显式排除在订单主履约进度、报数对账、跨期复制和 ZTO-MF 主清单合计之外，但仍保留在 ZTO-MF 操作明细及导出中。待发任务可取消并移除对应 ZTO-MF 行；已发任务只能完成，不能直接删除。`ComplaintHandlingDrawer` 的补发区使用任务数据派生默认状态：`rows.length === 0` 时收拢，存在任务时展开；用户选择以 `{ complaintId, expanded }` 保存，避免切换投诉时串用状态，关闭详情时清除。折叠标题汇总任务次数和去重后的状态标签，正文仅在展开时渲染；创建表单明确提示期次选项来自已创建的 `issues`，不是完整 `publication_schedule`。`PostalComplaintMakeup.stories.tsx` 覆盖“无补发默认收拢”“已发出补发任务自动展开”和期次来源提示。

**投诉工单（P2）**：投诉 `编号`(去前导零) + `年度` 经 `postal_common.delivery_map` → `postal_delivery`（`postal_delivery_id` 可空 SET NULL；关联的投递记录挂了真实订单才继承 `order_id`；匹配不上保留 external 字符串）。`处理情况` 归一为 `routed_label`（`\d*11185` 热线 / `XX局`）；状态为 open/in_progress/resolved；`投递渠道单位` → `partners.distribution`（删除受 partner guard 保护）。

**信息变更 + 回访（P3）**：均按 编号+年度 关联投递记录；历史独立表已由 PR-E 迁入 `postal_tickets`。投递记录后续与订单建立、重建或解除关联时，`sync_delivery_ticket_order` 会同步工单的冗余 `order_id`；订单查询同时以 `PostalDelivery.order_id` 为权威关系恢复历史工单，避免导入先后顺序造成记录丢失。迁移 `e2a4c6f8b0d2` 回填历史工单关联，迁移 `f3b5d7e9a1c4` 把已应用信息变更对应的当前投递地址修复到履约目标。
- **信息变更**：导入按编号(去零)，结合表头年度、变更登记年度及原姓名 / 电话定位 `postal_delivery`，兼容跨年改址和沿用旧表头的混合年度历史表；`change_date` 为 `DateTime`（迁移 `b7d9f1a3c5e8`；历史日期保留为当天 `00:00`），处理情况归一 `routed_label`（XX局）；迁移 `a6c8e0f2b4d6` 新增 JSON `copy_allocations` 与整数 `unresolved_copies`，完整保存“变更后收件人 / 原信息保留 / 去向待确认”的份数分配。**「应用变更」** `apply_address_change` 把新姓名/电话/地址/份数更新到**投递记录**并置 `applied_to_order`/`applied_by`/`applied_at`（幂等，行锁 `with_for_update`）——若该读者挂了真实订单则同步当前 `FulfillmentTarget`（=同步履约订单），详情标注「已应用·已同步履约订单」或「已应用·仅名册」；未关联投递记录（`postal_delivery_id` 空）→ 400。应用后原始工单字段保持只读，通用更新/删除均以行锁复查并返回 409；剩余去向通过 `/api/postal/address-changes/{id}/resolve-pending` 更新份数分配并记录补充确认事件。管理员可通过 `POST /api/postal/address-changes/{id}/allocations/{allocation_index}/start-date` 为已明确收件人的去向补齐缺失日期：请求仅含 `start_date` 和查看时的 `expected_allocation` 快照，行锁内核对去向、份数及原日期，仅写入该行 `copy_allocations.start_date`，不修改原始字段、投递订期、履约目标或 `unresolved_copies`；同日期重试幂等，去向变化、待确认收件人、已有日期覆盖均返回 409。操作人、时间、去向与补充日期同事务写入 `postal_ticket_events`。再次更正已有信息仍须新建工单，避免审计记录与已写入信息失配。导入备注附加 `来源:邮局年改地址!第N行`。
- **回访**：迁移 `e3f5a7c9b1d4` 新增 `communication_content`，手工记录拆为沟通内容与结果；历史 Excel 的 `batch_label` 仅作导入兼容。若回访先于投诉创建，补建同编号投诉时会自动把独立回访并入投诉时间线。
- 公用小工具 `postal_common.py`（编号归一/年度/日期/处理情况归一/`order_map`/`delivery_map`）。服务 `postal_{address_change,follow_up}_{parser,import_service}.py` + `postal_change_service.py`；前端统一使用 `/api/postal/tickets*` 完成列表、详情、CRUD、应用、处理和导入。旧 `/complaints`、`/address-changes`、`/follow-ups` 的 CRUD 路径保留部署兼容；份数去向确认和补日期接口仍归于 `/address-changes`。

**收款/发票（P4，已迁至财务管理，PR#76）**：迁移 `a4c6e8b0d2f4` 建 `postal_finance`（自成台账，**不改共享财务 Invoice/Payment/finance_service**）。导入《提现发票合集》：`发票信息` 正则拆 `发票抬头`/`购方税号`；链接 = `原始订单号(external_order_no)→orders` 优先、`姓名` 兜底（唯一命中才挂，`link_by` 记来源）；`net_amount` = 到款金额或 金额−手续费；去重键 (订单号或姓名, 到款日期, 金额-规范2位)。`postal_finance_{parser,import_service,service}.py`。**此模块已从邮局管理迁到「财务管理」**，作为财务管理第三个 Tab「邮局收款」：后端 API 从 `/api/postal/finance/*` 迁到 **`/api/finance/postal-receipts/*`**（筛选 平台/普专票/是否挂单/搜索 + import）；前端页在 `pages/PostalReceipts.tsx`（财务管理内），api 在 `api/finance.ts`。**并进财务发票工作台留待原始订单号补齐后**（那时再扩 Invoice.tax_category / Payment.fee_amount + 建真发票）。

**手工 CRUD + 投诉三态处理（P5 / PR#41）**：各源台账均有页面内新增/编辑/删除，写端点均 `require_admin`。投递明细删除**无守卫、可直接删**。投诉状态为 `open(待处理)/in_progress(处理中)/resolved(已解决)`；每次处理经 `POST /tickets/{id}/handlings` 写入 `postal_ticket_events`，`handling_count +1`、`status` 由最新处理驱动（删记录则回退）。

## 4. API 接口一览

所有 API 路径以 `/api` 为前缀。

### 4.1 用户认证

#### POST /api/auth/login
用户登录，返回 JWT 令牌。

**请求体**：
```json
{
  "username": "admin",
  "password": "<管理员密码>"
}
```

**响应**：
```json
{
  "access_token": "eyJhbGciOiJIUzI1NiIs...",
  "token_type": "bearer"
}
```

**错误**：
- 401：用户名或密码错误

#### GET /api/auth/me
获取当前登录用户信息（需要认证）。

**响应**：
```json
{
  "id": 1,
  "username": "admin",
  "role": "admin"
}
```

**说明**：
- JWT 令牌有效期默认 12 小时，可通过 `ACCESS_TOKEN_EXPIRE_HOURS` 调整（1–24 小时）
- 前端通过 localStorage 存储令牌
- 所有需要认证的 API 通过 axios 拦截器自动附加 `Authorization: Bearer <token>` 请求头
- 令牌过期或无效时返回 401，前端自动跳转到登录页面
- `main.py` 对常规业务路由使用 `require_mutation_permission`，仅管理员可发起写请求。`orders`、`order_import`、`order_coverage` 三组路由使用 `get_current_user` 验证登录，每个写接口再声明 `require_order_editor` 或 `require_admin`。敏感下载单独验证管理员身份。越权请求返回 403。
- `/api/admin/seed` 需要管理员权限（`require_admin`）
- 前端启动时无论 localStorage 是否有缓存用户，都会调用 `/api/auth/me` 验证 token 有效性
- axios 全局超时设置为 120 秒（`timeout: 120000`），适配远程数据库延迟

### 4.2 系统管理

#### GET /api/health
健康检查。

**响应**：
```json
{"status": "ok"}
```

#### GET /api/dashboard
Dashboard 聚合接口，返回最近期数、统计、下一期信息、可创建期数列表、周印数统计和最新报数时间。使用 30 秒内存缓存，创建期数时自动清除缓存。

**响应**：
```json
{
  "recent_issues": [
    {
      "id": 1, "issue_number": 2650, "publish_date": "2026-05-18",
      "status": "confirmed", "print_total": 9355
    }
  ],
  "stats": {"total": 10, "draft": 2},
  "next_issue": {"issue_number": 2652, "publish_date": "2026-05-18", "previous_issue_id": 2},
  "available_issues": [{"issue_number": 2635, "publish_date": "2026-01-05"}, ...],
  "weekly_stats": {
    "this_week_total": 9355,
    "last_week_total": 9200,
    "change": 155
  },
  "latest_report_time": "2026-05-27T15:26:00"
}
```

**字段说明**：
- `print_total`：每个期数的总印数（排除临时加印自留、营报传媒加印等内部分类）
- `weekly_stats`：本周与上周印数对比（按周计算，非月累计）
- `latest_report_time`：最新创建期数的时间（ISO 格式）

#### POST /api/admin/seed
运行种子数据初始化（2026年刊期表 + 报数模板）。

**响应**：
```json
{
  "message": "Seeded 52 schedule entries, 30 report templates"
}
```

### 4.3 刊期查询

前端提供两个刊期表管理页面，从「业务首页 → 发行计划 → 刊期表管理」进入：

- **期刊表**（`/schedule`，`ScheduleView.tsx`）：使用 `GET /api/schedule` 按年份展示全年计划、出刊进度、休刊次数、期号范围和版数调整，支持按月份、日期、期号、出刊状态（已出刊/未出刊/休刊）筛选。`publicationScheduleUtils.ts` 使用 `Intl.DateTimeFormat` 的 `Asia/Shanghai` 时区生成当天日期，再与接口 `YYYY-MM-DD` 的 `publish_date` 比较（包含当天，休刊优先）；页面通过午夜定时器及 focus/visibilitychange 更新日期。出刊状态不依赖 `Issue.status` 或 `actual_page_count`，也不落库。`actual_page_count` 为空的历史卡片显示“已出刊（按刊期）”“计划版数”“未录入印数”；仅计划与实际版数均非空时参与调整统计，无可比记录显示“—”，部分可比时同时显示覆盖期数。年度/月度进度使用完整年份/月份数据；矩阵筛选仅隐藏不匹配的格，保留月内列位置，下一期始终取本年最早未来非休刊期。原有 `summarizeScheduleRows().published_count` 仍代表非休刊计划期数，保持导入预览语义；页面已出刊数量由独立的 `summarizeScheduleProgress` 计算。接口及数据库结构不变，数据通过 TanStack Query 以 `['schedule', year]` 缓存。年份下拉框由 `GET /api/schedule/years` 数据驱动（库内实际年份 ∪ 近年窗口），所有历史年份使用同一规则。
- **导入期刊表**（`/schedule/import`，`ScheduleImport.tsx`）：管理员上传年度刊期 PDF 并预览确认。使用 `GET /api/schedule/uploads` 展示上传记录。数据通过 TanStack Query 以 `['scheduleUploads', year]` 缓存。

刊期上传实现位于 `backend/app/api/schedule.py`、`backend/app/services/publication_schedule_parser.py` 和 `backend/app/services/publication_schedule_upload_service.py`。解析服务使用 `pypdf` 从文字版 PDF 抽取 `raw_text`，识别年份、出版日期、期号和休刊行；如果运行环境缺少 `pypdf` 会返回明确的依赖缺失错误，PDF 文本抽取出的粘连日期/期号数字会按 1-2 位日期 + 4 位期号尽量拆分，超范围日期数字会被记录为解析错误而不是触发 500。上传服务保存原始 PDF 到 `backend/app/uploads/publication_schedules/<year>/`，并在 `publication_schedule_uploads.stored_path`、`raw_text`、`summary_json`、`rows_json`、`error_json` 中保留审计信息。写入类接口仅管理员可用，提交时只读取服务端保存的 `rows_json`，并执行期号连续性、休刊行不占号、日期唯一性/年份一致性和已创建期数保护校验。管理员可通过 `PUT /api/schedule/uploads/{upload_id}/rows` 替换待确认上传的预览行，服务端会重新计算摘要和校验错误。

#### GET /api/schedule?year=2026
查询指定年份的刊期表。如果某期次已在印数管理中创建，会附带 `actual_page_count`（Issue 表的实际版数）。

**响应**：
```json
[
  {
    "id": 1,
    "year": 2026,
    "issue_number": 2635,
    "publish_date": "2026-01-05",
    "is_suspended": false,
    "page_count": 24,
    "actual_page_count": null
  },
  {
    "id": 227,
    "year": 2026,
    "issue_number": 2651,
    "publish_date": "2026-05-11",
    "is_suspended": false,
    "page_count": 24,
    "actual_page_count": 28
  },
  ...
]
```

- `page_count`：期刊表中的计划版数
- `actual_page_count`：Issue 表中的实际版数（未创建期次时为 `null`）

#### GET /api/schedule/years
返回 `publication_schedule` 中实际存在的全部年份（去重、升序）。供期刊表页年份下拉框构建可选项，确保已导入的历史年份（如 2024）始终可选。空库时返回 `[]`。

**响应**：
```json
[2024, 2025, 2026]
```

#### GET /api/schedule/uploads?year=2026
查询刊期 PDF 上传记录，按上传时间倒序返回。`year` 可省略。

**响应**：
```json
[
  {
    "id": 1,
    "year": 2026,
    "original_filename": "2026-publication-schedule.pdf",
    "status": "previewed",
    "summary_json": {
      "total_rows": 52,
      "published_count": 49,
      "suspended_count": 3,
      "first_issue_number": 2635,
      "last_issue_number": 2683,
      "remarks": null
    },
    "error_json": [],
    "uploaded_by": "admin",
    "created_at": "2026-05-22T15:30:00",
    "committed_at": null
  }
]
```

#### POST /api/schedule/uploads/preview
管理员上传年度刊期 PDF 并解析预览，不会写入正式刊期表。该接口要求管理员权限。

**请求**：`multipart/form-data`
- `file`：PDF 文件，仅支持文字版 PDF。

**响应**：
```json
{
  "upload_id": 1,
  "year": 2026,
  "rows": [
    {"publish_date": "2026-01-05", "issue_number": 2635, "is_suspended": false},
    {"publish_date": "2026-02-16", "issue_number": null, "is_suspended": true}
  ],
  "summary": {
    "total_rows": 52,
    "published_count": 49,
    "suspended_count": 3,
    "first_issue_number": 2635,
    "last_issue_number": 2683,
    "page_count": 32,
    "remarks": null
  },
  "errors": [],
  "can_commit": true
}
```

#### POST /api/schedule/uploads/{upload_id}/commit
管理员确认服务端已保存的预览行，系统从 `publication_schedule_uploads.rows_json` 读取行数据并替换对应年份的 `publication_schedule`。该接口要求管理员权限，请求体为空，可选查询参数 `page_count`（整数）用于保存用户编辑后的版数。

**提交规则**：
- 非休刊行必须填写正数期号，期号必须连续递增。
- 休刊行不能填写期号。
- 同一年内出版日期不能重复，出版日期年份必须与上传年份一致。
- 上传记录存在解析错误时不能提交。
- 如系统中已有该年份期数，提交不能移除已创建期号，也不能改变已创建期号的出版日期。
- 提交成功后清理 Dashboard 内存缓存，并将上传记录状态改为 `committed`。
- 提交成功后自动删除同年份其他待确认（`previewed`）的上传记录。

#### DELETE /api/schedule/uploads/{upload_id}
管理员手动删除一条待确认（`previewed`）状态的上传记录。已保存或失败的记录不可删除。

### 4.4 期数管理

#### GET /api/issues
列出所有期数（按期号倒序）。

**查询参数**：
- `skip`（默认 0）：跳过条数
- `limit`（默认 20）：返回条数

**响应**：
```json
[
  {
    "id": 1,
    "issue_number": 2635,
    "year_issue_index": 1,
    "year_issue_label": "一",
    "publish_date": "2026-01-05",
    "status": "confirmed",
    "notes": null,
    "created_at": "2026-01-03T10:00:00",
    "updated_at": "2026-01-03T15:30:00",
    "print_total": 9355
  },
  ...
]
```

> `print_total`：该期总印数（批量计算，排除「临时加印_自留」「营报传媒加印」等内部子类）。历史期数页据此显示每期「印数（份）」列与「本年累计印数」统计卡。

#### GET /api/issues/next
获取下一个待创建的期数信息。

**响应**：
```json
{
  "issue_number": 2636,
  "publish_date": "2026-01-12"
}
```

**错误**：
- 404：没有更多计划中的期数

#### GET /api/issues/available
获取刊期表中尚未创建的所有期数，供前端下拉选择。

**响应**：NextIssueInfo 数组，包含 `issue_number` 和 `publish_date`。

#### POST /api/issues
创建新期。

**请求体**：
```json
{
  "issue_number": 2636,
  "publish_date": "2026-01-12",
  "notes": "春节前最后一期"
}
```

**响应**：201 Created + Issue 对象

**错误**：
- 409：期号已存在

#### GET /api/issues/{issue_id}
获取期数详情。

**响应**：Issue 对象

**错误**：
- 404：期数不存在

#### PATCH /api/issues/{issue_id}
更新期数信息（版数、备注等）。

**请求体**：
```json
{
  "page_count": 28,
  "notes": "本期加版"
}
```

**响应**：更新后的 Issue 对象

#### DELETE /api/issues/{issue_id}
管理员删除指定期数。用于清理误建或测试期数，会同时删除该期关联的报数数据、发货记录、临时加印明细和同期期号的ZTO-MF。

**权限**：管理员

**响应**：
```json
{
  "message": "Issue deleted"
}
```

**错误**：
- 403：当前用户不是管理员
- 404：期数不存在

### 4.5 印数管理

#### GET /api/issues/{issue_id}/report
获取指定期的报数数据（按 display_order 排序），并返回总印数、按报数去向汇总的 `destination_summary`、以及实时的 `shipping_check`（报数中通合计 vs 当期发货明细合计的一致性快照）。

**响应**：
```json
{
  "issue_id": 1,
  "issue_number": 2635,
  "entries": [
    {
      "id": 1,
      "category": "postal",
      "sub_category": "外埠",
      "destination": "北京市报刊发行局",
      "value": 3200,
      "is_variable": true
    }
  ],
  "total": 5200,
  "destination_summary": [
    {"destination": "北京市报刊发行局", "total": 3200},
    {"destination": "中通物流公司", "total": 2000}
  ],
  "shipping_check": {
    "report_zt_total": 2000,
    "shipping_total": 1950,
    "delta": 50,
    "is_match": false
  },
  "confirmation_summary": null
}
```

`shipping_check` 字段说明（始终返回，与是否确认无关）：
- `report_zt_total`：报数中"中通物流公司"目的地的合计
- `shipping_total`：当期 `shipping_details.quantity` 合计
- `delta`：`report_zt_total - shipping_total`（正数说明报数多、负数说明明细多）
- `is_match`：两者是否相等

**实时校验 vs 确认快照**：
- `shipping_check`（本字段）：**始终返回**，反映"此刻"两边数据是否一致，供前端在草稿阶段就显示实时黄色警告
- `confirmation_summary`（POST `/confirm` 之后才有）：基于确认时快照对比当前明细，反映"确认后是否发生漂移"
两者并存：前者是 draft 阶段的早期校验，后者是 confirmed 之后的偏移追踪

#### PUT /api/issues/{issue_id}/report
批量更新报数数据。

**请求体**：
```json
[
  {
    "category": "邮发",
    "sub_category": "北京邮发（外埠）",
    "value": 3200
  },
  ...
]
```

**验证规则**：
- 已确认（confirmed/exported）的期数不能修改，返回 403
- 变动项不能为空
- 数值不能为负

**响应**：`{"message": "Report updated"}`。更新后可重新调用 `GET /api/issues/{issue_id}/report` 获取包含 `destination_summary` 和实时 `shipping_check` 的最新报数对象。

#### POST /api/issues/{issue_id}/report/confirm
确认报数（状态变更为 confirmed）。需要用户认证。若当期没有ZTO-MF，系统会自动从上一期复制明细，并清空 `confirmation` 与 `shipped_at`；确认响应会同时校验报数目的地"中通物流公司"合计与当期发货明细份数是否一致。

MySQL 对 `SUM(shipping_details.quantity)` 返回的 `Decimal` 会在报数读取与确认路径中显式归一为 `int`。通用 `record_operation` 在持久化 JSON 日志前还会调用 FastAPI `jsonable_encoder`，统一处理 `Decimal`、日期和枚举等非原生 JSON 类型，避免日志序列化异常中断报数确认事务。

**验证规则**：
- 所有变动项必须有值
- 总印数不能为 0

**响应**：
```json
{
  "message": "Report confirmed",
  "issue_number": 2650,
  "shipping_details_copied": 81,
  "zt_report_total": 1240,
  "zt_shipping_total": 1200,
  "warning": "中通物流份数不一致：报数合计 1240 份，发货明细合计 1200 份，请核查。"
}
```

字段说明：
- `shipping_details_copied`：确认时若当期没有ZTO-MF，自动从上一期复制的行数；若已有明细则为 0
- `zt_report_total`：报数去向为"中通物流公司"的份数合计
- `zt_shipping_total`：当期 `shipping_details.quantity` 份数合计
- `warning`：仅当两项合计不一致时返回，提示用户核查当期ZTO-MF

此外，接口会写入一条 `issue_audit_snapshots(snapshot_type='confirm')` 快照；`GET /api/issues/{issue_id}/report` 会额外返回 `confirmation_summary`，其中包含：
- `confirmed_*`：确认时快照值
- `current_*`：当前最新 `shipping_details` 合计对比值
- `has_shipping_drift`：确认后明细是否已发生漂移

#### POST /api/issues/{issue_id}/report/revoke
作废已确认的报数（仅限管理员）。将状态从 `confirmed` 重置为 `draft`。

**查询参数**：
- `reason`（可选）：作废原因

**响应**：
```json
{
  "message": "Report revoked",
  "issue": { Issue 对象 }
}
```

**错误**：
- 403：非管理员用户
- 400：期数不是 confirmed 状态

#### GET /api/issues/{issue_id}/report/temp-details
获取指定期的临时加印归属明细。

**响应**：
```json
[
  {
    "id": 1,
    "issue_id": 1,
    "department": "营报传媒",
    "custom_name": null,
    "quantity": 100,
    "self_quantity": 20
  },
  ...
]
```

#### PUT /api/issues/{issue_id}/report/temp-details
批量更新临时加印归属明细。

**请求体**：
```json
[
  {
    "department": "营报传媒",
    "custom_name": null,
    "quantity": 100,
    "self_quantity": 20
  },
  {
    "department": "其他",
    "custom_name": "特殊渠道",
    "quantity": 50,
    "self_quantity": 10
  }
]
```

**响应**：更新后的 temp_print_details 列表

#### GET /api/issues/{issue_id}/report/revisions
获取指定期的修订历史（确认和作废记录）。

**响应**：
```json
[
  {
    "id": 1,
    "issue_id": 1,
    "revision_number": 1,
    "operator_id": 1,
    "reason": null,
    "changes_json": { 数据快照 },
    "confirmed_at": "2026-01-03T15:30:00",
    "revoked_at": null
  },
  ...
]
```

#### POST /api/report-sources/upload

上传并归档来源文件，同时返回 OCR 建议。`multipart/form-data` 字段：`file`、`channel`、可选 `issue_number`、`document_type`、`source_date`。支持 PDF、JPG、JPEG、PNG；响应中的 `suggestions` 只能作为人工核对初值。相同渠道和 SHA-256 的文件返回已有文档并标记 `duplicate=true`，同时按当前命名规则刷新旧 `display_name`。

#### POST /api/report-sources/{document_id}/confirm

用人工核对后的 `items` 原子替换该文档的刊期映射。基础项可写入尚未确认的 `report_entries`；调整项根据 `adjustment_kind` 生成结算 / 补发增量。服务端逐项锁定目标刊期，已确认 / 已导出目标自动按仅归档凭证保存，不回写印数。「继续核对」同一未完成文档时，基础来源唯一性检查排除该文档将被替换的自身映射，但仍阻断其他文档创建第二份基础来源；前端按行回传已有 `source_action`，避免跨期文件的基础 / 追加 / 归档用途被统一改写。上传与确认分别写入 `operation_logs` 的 `upload_source`、`confirm_source` 操作。

#### POST /api/report-sources/{document_id}/correction

更正已人工确认来源的核对数字，请求体与确认接口相同，但每条明细必须以 `supersedes_item_id` 指向所选文档中当前有效且目标期未锁定的印前来源。服务端读取并校验原归档附件，创建同 SHA-256 的新核对版本后复用确认事务；旧明细仅在新版本完整校验并成功写入后标记为 `replaced`。该接口不重新执行 OCR，也不物理删除或直接改写旧记录。

#### GET /api/report-sources/issues/{issue_id}

返回某期通过刊期明细或上传刊期锚点关联的全部文档和渠道汇总，包括文件可用状态、基础数量、结算增量 / 合计、应补发 / 已补发 / 待补发及待确认数量。每条明细附带实时计算的 `target_issue_status`，因此历史 `OCR待核对` 文件可直接继续核对并显示草稿写入 / 锁定期仅归档提示，无需重新上传。报数确认只检查本期待确认明细；文件上传于本期却没有任何本期映射时仍按未识别文件阻断。同一文件仅其他期存在待处理明细时保留跨期提示，但不阻断本期已核对报数。报数编辑页右侧「数据来源与调整」将所有用途统一渲染为文件卡片。

#### GET /api/report-sources/{document_id}/download

下载归档原文件。路径必须通过附件服务解析，数据库路径无效或文件丢失时返回 404。

#### PATCH /api/report-sources/items/{item_id}/shipping

登记调整项的已补发数量、快递单号和发出时间。`shipped_quantity` 必须在 0 到 `shipping_delta` 之间，基础来源项不可登记。

#### DELETE /api/report-sources/{document_id}

管理员删除来源文档时，系统同时移除全部刊期映射与对应附件并写入 `delete_source` 日志。历史待核对文件也由管理员撤销。

**确认报数联动**：`POST /api/issues/{issue_id}/report/confirm` 会查询该期 `report_source_items`；存在非 `confirmed` 来源项时返回 422，防止关闭抽屉后遗漏 OCR / 渠道待确认数据。同时按 `(category, sub_category)` 聚合 `confirmed + active + base/prepress_addition` 的 `print_delta`，逐项比较本次提交的报数值；北京邮发、北京报零、广州日报、成都杂志铺任一来源项目不一致时返回 422。校验不只比较渠道合计，避免两个项目一增一减后错误抵消。

### 4.6 物流管理

#### GET /api/recipients
列出所有收件人。

**查询参数**：
- `status`（可选）：active/inactive
- `type`（可选）：business/reader/sample

**响应**：
```json
[
  {
    "id": 1,
    "name": "张三",
    "phone": "13800138000",
    "address": "北京市朝阳区xxx",
    "type": "reader",
    "frequency": "weekly",
    "status": "active",
    "created_at": "2026-01-01T10:00:00",
    "updated_at": "2026-01-01T10:00:00"
  },
  ...
]
```

#### POST /api/recipients
创建新收件人。

**请求体**：
```json
{
  "name": "张三",
  "phone": "13800138000",
  "address": "北京市朝阳区xxx",
  "type": "reader",
  "frequency": "weekly"
}
```

> **地址自动规范化**：系统使用 cpca 地址解析库，自动补全缺失的省/市/区前缀，并自动填充 `province` 和 `city` 字段。例如输入 `广州市白云区增槎路1113号` 会自动补全为 `广东省广州市白云区增槎路1113号`。

**响应**：201 Created + Recipient 对象

#### PUT /api/recipients/{recipient_id}
更新收件人信息。

**请求体**：同创建（地址同样会自动规范化）

**响应**：Recipient 对象

#### PATCH /api/recipients/{recipient_id}/status
修改收件人状态（停发/恢复）。

**请求体**：
```json
{
  "status": "inactive"  // 或 "active"
}
```

**响应**：Recipient 对象

### 4.7 订阅管理

#### GET /api/recipients/{recipient_id}/subscriptions
获取收件人的所有订阅记录。

**响应**：
```json
[
  {
    "id": 1,
    "recipient_id": 1,
    "type": "new",
    "start_date": "2026-01-01",
    "end_date": "2026-12-31",
    "quantity": 2,
    "created_at": "2026-01-01T10:00:00"
  },
  ...
]
```

#### POST /api/recipients/{recipient_id}/subscriptions
为收件人添加订阅。

**请求体**：
```json
{
  "type": "renewal",
  "start_date": "2027-01-01",
  "end_date": "2027-12-31",
  "quantity": 2
}
```

**响应**：201 Created + Subscription 对象

### 4.8 发货管理

#### GET /api/issues/{issue_id}/shipping
获取指定期的发货明细。

**响应**：
```json
[
  {
    "id": 1,
    "issue_id": 1,
    "recipient_id": 1,
    "quantity": 2,
    "status": "pending",
    "recipient": { Recipient 对象 },
    "created_at": "2026-01-03T10:00:00",
    "updated_at": "2026-01-03T10:00:00"
  },
  ...
]
```

#### PUT /api/issues/{issue_id}/shipping
批量更新发货明细。

**请求体**：
```json
[
  {
    "recipient_id": 1,
    "quantity": 3
  },
  ...
]
```

**响应**：更新后的 shipping_records 列表

#### POST /api/issues/{issue_id}/shipping/regenerate
重新生成发货明细（删除旧记录，重新计算）。

**响应**：
```json
{
  "message": "Regenerated shipping records",
  "count": 45
}
```

### 4.9 Excel 导出

#### GET /api/issues/{issue_id}/export/report
导出报数表 Excel。

**响应**：Excel 文件（application/vnd.openxmlformats-officedocument.spreadsheetml.sheet）
登录用户可下载。仅管理员导出时写入一条 `issue_audit_snapshots(snapshot_type='report_export')`。

#### GET /api/issues/{issue_id}/export/shipping
管理员可导出发货明细 Excel。

输出 Excel 主表“ZTO-MF”。存在补发时，另写“投诉补发”页及两类小计，补发页附加责任和运费结算标识。
**副作用**：写入一条 `issue_audit_snapshots(snapshot_type='shipping_export')`

#### GET /api/issues/{issue_id}/export/all
管理员可打包下载报数表和发货明细。

**响应**：ZIP 文件
**副作用**：同时写入 `report_export` 与 `shipping_export` 两条快照

### 4.10 模板管理

#### GET /api/templates
获取所有报数项模板，按 sort_order 排序。

**响应**：
```json
[
  {
    "id": 1,
    "category": "postal",
    "sub_category": "外埠",
    "display_name": "外埠",
    "default_value": 0,
    "is_variable": true,
    "sort_order": 1,
    "excel_sheet": null,
    "excel_cell": null
  }
]
```

#### POST /api/templates
创建新的报数项模板。

**请求体**：
```json
{
  "category": "postal",
  "sub_category": "新渠道",
  "display_name": "新渠道",
  "default_value": 0,
  "is_variable": false,
  "sort_order": 10
}
```

**响应**：201 Created，返回创建的模板对象。

#### PUT /api/templates/{template_id}
更新指定模板（所有字段可选）。

**响应**：返回更新后的模板对象。

#### DELETE /api/templates/{template_id}
删除指定模板。仅影响新创建的期数，不影响已有期数数据。

**响应**：204 No Content

#### POST /api/templates/reorder
批量更新报数项模板的排序，供「报数模板」页的**拖拽排序**使用（在同一类别内拖动行改变顺序）。

**请求体**：
```json
{
  "items": [
    { "id": 3, "sort_order": 10 },
    { "id": 1, "sort_order": 20 }
  ]
}
```

**响应**：204 No Content。若任一 `id` 不存在，返回 404 且整批不做任何修改。

### 4.11 ZTO-MF

#### GET /api/shipping-details
获取ZTO-MF列表，支持多条件筛选。前端使用 `issue_number` 按期管理明细，并显示所选期的份数合计。

**查询参数**：
- `issue_number`：期号筛选
- `channel`：渠道类型筛选
- `company`：签约公司筛选（支持逗号分隔多选，如 `广州日报,成都杂志铺`）
- `transport`：运输方式筛选
- `frequency`：频率筛选
- `status`：状态筛选（正常/停发）
- `search`：姓名模糊搜索
- `skip`/`limit`：分页

**响应**：ShippingDetail 数组

#### GET /api/shipping-details/companies
获取去重的签约公司列表，用于前端筛选下拉框。

**查询参数**：
- `issue_number`：可选，按期号筛选

**响应**：字符串数组（如 `["北京悦途出行", "广州日报", "国图贸", "成都杂志铺"]`）

#### POST /api/shipping-details
新增发货明细记录。

**必填字段**：`issue_number`, `sheet_name`, `channel`, `name`

> **地址自动规范化**：提交时 `address` 字段会自动通过 cpca 解析补全省/市/区前缀。

**响应**：201 Created + ShippingDetail 对象

#### PUT /api/shipping-details/{detail_id}
更新发货明细记录（地址同样会自动规范化）。

**响应**：更新后的 ShippingDetail 对象

#### DELETE /api/shipping-details/{detail_id}
删除发货明细记录。

**响应**：`{"message": "Deleted"}`

#### POST /api/shipping-details/copy-from-previous
手动将上一期发货明细复制到指定期。需要用户认证。

**查询参数**：
- `issue_number`：目标期号
- `previous_issue_number`：来源期号

**复制规则**：目标期已有发货明细时跳过；否则复制来源期所有行，目标行使用新的 `issue_number`，并将 `confirmation`、`shipped_at` 置空。复制操作写入 `operation_logs`，`action` 为 `batch_copy`。确认报数时若当期没有明细，也会按同样规则自动复制上一期明细作为人工调整起点。

**响应**：
```json
{
  "message": "已从2649期复制81条发货明细",
  "copied": 81
}
```

#### POST /api/shipping-details/batch-update
批量更新发货明细字段。当前支持批量更新 `status` 和 `deadline`。每条实际发生变化的记录都会写入操作日志。

**请求体**：
```json
{
  "ids": [1, 2, 3],
  "updates": {
    "status": "停发",
    "deadline": "2026-06-30"
  }
}
```

**响应**：`{"affected_count": 3}`

#### POST /api/shipping-details/batch-delete
批量删除发货明细记录。每条被删除的记录都会写入操作日志。

**请求体**：
```json
{
  "ids": [1, 2, 3]
}
```

**响应**：`{"affected_count": 3}`

#### DELETE /api/shipping-details/by-issue/{issue_number}
管理员清空某一期的全部ZTO-MF。该接口只删除 `shipping_details` 中指定 `issue_number` 的记录，不删除期号、报数数据、发货记录或临时加印；会写入一条 `batch_delete_issue` 操作日志。

**响应**：`{"affected_count": 55}`

#### POST /api/shipping-details/issues/{issue_id}/import-preview
管理员上传系统中通模板或原始多工作表 `.xlsx`，预览已存在期次的中通计划替换结果，不写库。服务复用往期导入解析器，校验文件期号、空文件和负数份数，并计算导入行、可替换行、保留行、导入后计划与报数中通合计。可替换范围为 `manual` / `historical_import`（兼容历史 `NULL`），`order_generated` 与 `complaint_makeup` 永久保留。若可替换行已关联运单、实发、核销、延期或包裹分摊，则 `can_commit=false`。

**请求**：`multipart/form-data`，字段 `shipping_file`。

**响应摘要**：`import_session_id`、`can_commit`、`errors`、`warnings`、`imported/replaced/preserved/resulting` 的行数与份数、`report_zto_total`、`confirmed_shipping_total`、前 8 条 `sample_rows`，以及逐条 `adjustments`（字段规范化的工作表、收件人、份数、修正前后内容和具体操作）。预览会话有效期 10 分钟。

#### POST /api/shipping-details/issues/{issue_id}/import-commit
管理员提交预览会话和更正原因，在一个数据库事务内原子替换可替换行。提交前锁定刊期并重新比对旧行 `id / updated_at / quantity` 签名；预览后发生并发修改或新增核销数据时返回 409，要求重新预览。新行标记为 `historical_import`，确认时印数快照不变。成功后写入 `replace_shipping` 操作日志，记录文件名、原因、删除 ID、替换前后条数与份数以及保留数据汇总。

**请求体**：
```json
{
  "import_session_id": "uuid",
  "reason": "修正手工测试数据",
  "adjustments_confirmed": true
}
```

预览存在 `adjustments` 时，`adjustments_confirmed` 必须为 `true`，否则提交返回 400；操作日志同时记录格式修正条数。

**响应**：`issue_id`、`issue_number`、`deleted_count`、`created_count`、`preserved_count`、`resulting_quantity`。

#### POST /api/shipping-details/normalize-addresses
批量规范化所有发货明细地址。使用 cpca 解析补全缺失的省/市/区前缀。

**响应**：
```json
{
  "message": "Normalized 14 addresses out of 81 total"
}
```

#### 运单核销 API（/api/shipping-waybills）

| 方法 | 路径 | 说明 |
|------|------|------|
| `POST` | `/issues/{issue_id}/preview` | 上传 `.xlsx/.xlsm` 运单文件，解析中通、顺丰、邮政、挂号及备用/社用工作表，按明细 ID 或收件人/电话/地址匹配，只生成预览批次 |
| `GET` | `/issues/{issue_id}/draft` | 优先返回该期未确认草稿；没有草稿时返回仍有待处理份数的最近确认批次，便于继续人工关联 |
| `GET` | `/imports/{batch_id}` | 读取指定导入批次和全部解析行 |
| `PATCH` | `/imports/{batch_id}/rows/{row_id}` | 修正解析字段、选择/取消发货明细、填写原因后忽略或恢复，并重算整批汇总；确认后仅允许处理尚未生成包裹的行 |
| `POST` | `/imports/{batch_id}/rows/{row_id}/warehouse-stock-in` | 将误标为无需运单的“马飞—库房留存”导入行原子转换为库存入库；原行保留为转库凭证并从运单生成集合排除，将同明细已有无需发货核销改按库存入库分类 |
| `POST` | `/imports/{batch_id}/rows` | 为文件漏行或完全未识别的数据手工补充一行 |
| `POST` | `/imports/{batch_id}/rows/bulk-match` | 将多个未匹配运单一次关联到同一条本期发货明细；确认后调用会立即生成多个包裹 |
| `POST` | `/imports/{batch_id}/confirm` | 确认批次；仅写入匹配成功的包裹或无需运单标记，未匹配/重复/歧义/无效行保留为告警 |
| `GET` | `/issues/{issue_id}/summary` | 返回确认印数、计划、实际寄出、归属/未归属无需发货、累计已处理、待补/超额、物理发货状态和核销状态 |
| `POST` | `/issues/{issue_id}/adjustments` | 登记无需发货份数、原因和必填的本期发货明细归属，并保存收件信息快照 |
| `POST` | `/issues/{issue_id}/deferrals` | 按具体发货明细批量登记每月两次或月底合寄份数，并固化目标批次 |
| `GET` | `/deferrals/pending` | 读取全系统所有刊期累计、当前仍未完成的合寄记录；接口结果不是单期或单月统计 |
| `DELETE` | `/deferrals/{deferral_id}` | 撤销尚未完成的待合寄记录 |
| `POST` | `/packages/consolidated` | 为同一收件人的多个历史刊期登记一张合寄运单并完成分摊核销 |
| `POST` | `/issues/{issue_id}/plan-transfer` | 在两条明细间净额转移计划份数，或转入新建收件明细；本期计划总数保持不变 |
| `PATCH` | `/adjustments/{adjustment_id}/attribution` | 为历史无归属的无需发货记录补充具体发货明细与快照 |
| `DELETE` | `/adjustments/{adjustment_id}` | 撤销一条期级无需发货核销记录 |
| `POST` | `/details/{detail_id}/packages` | 为某条发货明细人工补录一个包裹/运单 |
| `DELETE` | `/packages/{package_id}` | 删除一个包裹并重新计算该明细的兼容实发字段 |
| `POST` | `/details/{detail_id}/no-tracking` | 设置或取消“无需运单”；已有包裹时必须先删除包裹 |

匹配状态为 `matched / unmatched / ambiguous / duplicate / invalid / ignored`。`ignored` 必须携带人工原因，不计入未解决行，但原始行和原因永久保留。预览按当前累计已处理量计算导入后的 `pending_quantity`；同一承运商+运单号在当前批次或数据库中重复时不会再次建包裹。预览唯一匹配到“马飞—库房留存”时不再计为普通 `matched`，而是返回 `invalid` 并要求改按库存入库；转换接口会锁定批次、导入行和计划明细，确认没有真实运单、实发或合寄记录后，将同一明细的活动导入行在内部改为 `ignored` 以排除运单生成、纠正已有错误无需发货核销并补足完整计划数量。前端同时识别实时转换与历史迁移的两种原因，将这些内部排除行统一显示为“转库留存/已入库”，不计入用户可见的“已忽略”。确认后的已匹配行不可改写，未匹配行仍可编辑或批量关联，避免已入库包裹被反向篡改。

旧版非标准运单表按工作表标题和逐行列特征兼容解析。标题含“高铁”且运单号位于 C 列时，解析器同时兼容两种列布局：紧凑布局使用 C/E/F/G/H 作为运单号、电话、地址、实际收件人和份数；带展示名称的布局使用 C/E/F/H/I，G 列“展示名称”仅作原始数据保留。解析器依据 H/I 列中的有效份数自动判断布局。月底/整月表额外识别 D/F/G/H/J 的邮政挂号版式：D 必须为 `SC` 开头的有效单号、F/G 必须有地址和姓名、J 必须为正数；判断逐行执行，不依赖第 15 行或任何固定起始行，普通 C 列版式可与其混排。标题含“样报缴送清单”的工作表在解析运单行前排除，转入独立凭证解析。

若上传的是含“每周（对公）/每周（读者）/高铁展示/上犹/停发-双周（读者）/月底-整月”的原始中通发货计划，而非带运单号的回执，解析器保留各明细页的来源行、姓名、电话、地址和份数，并排除“每周合计”和样报缴送清单等辅助页。有效收件行统一标记为 `invalid / 缺少运单号`，补录运单或人工确认无需运单前不进入 `matched_quantity`，不得计为实际发货。

重新解析会用集合删除语句清理旧草稿，并以一次批量写入保存全部解析行，避免远程 MySQL 按行往返。若上传连接在后台提交后中断，前端会读取本期最新草稿并在批次 ID 已更新时自动恢复；超时提示不得再等同于“后端服务不可用”。

前端路由 `/logistics/issues/:id/waybills/import` 对应 `WaybillImportWorkbench.tsx`。页面读取期级草稿或待处理确认批次、确认快照、核销摘要和全部本期发货明细。筛选区采用三级结构：先在“导入明细（行）/计划缺口（份）”之间选择查看对象；导入明细再按互斥的“全部导入 / 已匹配 / 待核对 / 转库留存 / 已忽略”一级状态筛选；选择“已匹配”后可按“有运单 / 无需运单”细分，选择“待核对”后可按“待人工匹配 / 缺单、未识别或无效 / 重复运单”细分。`summarizeWaybillRowFilters` 统一生成各级计数，其中库存入库转换行从 `ignored` 中剥离并单列，`no_tracking` 只统计 `matched` 行，确保一级计数互斥且二级计数不重复相加。实际发货状态分别展示待每月两次合寄、待月底合寄和未解释待补。计划缺口工作台可登记两种合寄、执行计划纠错、转库留存或从标准原因下拉登记真正无需发货。误标为无需运单的“马飞—库房留存”行会在表格操作区和核对弹窗同时提供库存入库转换入口。全局 `GET /deferrals/pending` 的条数与份数只在 `LogisticsOverview.tsx` 的快递管理总览展示；`LogisticsIssueDetail.tsx` 和运单工作台以 `target_issue_number === currentIssue.issue_number` 精确筛选本期批次，仅在目标期显示“本期待完成合寄”。旧数据只有目标日期时可按与本期出版日期完全相等回退匹配；目标期号和目标日期都为空的记录归入“历史未分批”，不得按逾期逻辑混入后续每一期。共享 `ShippingDeferralModal.tsx` 继续复用手工登记承运公司和合寄运单号的既有流程。历史原因为“每月两次合寄 · 暂停寄送”或“双周停刊”的无需发货记录只提示人工复核，不自动改账；管理员可逐条确认撤销，撤销后份数重新进入计划缺口，再明确登记为每月两次合寄。

### 4.12 操作日志

#### GET /api/operation-logs
查询操作日志，支持按表名和记录ID筛选。

**查询参数**：
- `table_name`（必填）：表名（如 `shipping_details`）
- `record_id`：记录ID（查看单条记录的日志）
- `skip`/`limit`：分页

**响应**：OperationLog 数组，按时间倒序排列

**说明**：ZTO-MF的新增/编辑/删除/批量复制操作会自动写入操作日志。编辑操作仅记录实际变化的字段差异。所有 `changes` 载荷写入数据库前统一经过 `jsonable_encoder`，因此 MySQL `Decimal` 聚合值、日期和枚举可安全写入 JSON 字段。

响应模型通过 `ACTION_LABELS` 将数据库中的 `action` 机器码派生为 `action_label`，供工作台“最近操作记录”展示业务中文；历史日志无需回填。新增操作类型时，应同时补充中文标签和对应测试，避免界面向非技术用户暴露英文机器码。

### 4.13 往期导入

#### GET /api/history-import/templates/report
下载印数导入模板（Excel 文件）。模板由系统根据当前 `report_item_templates` 动态生成，包含三个 sheet：

| Sheet | 内容 |
|-------|------|
| `基本信息` | 期号、出版日期、版数、备注 |
| `报数项` | 分类编码、分类名称、项目名称、去向、是否变动、数值 |
| `临时加印明细` | 部门、自定义名称、加印数量、自留分发数量 |

**响应**：Excel 文件（`印数导入模板.xlsx`）

#### GET /api/history-import/templates/shipping
下载中通发货导入模板（Excel 文件）。包含两个 sheet：

| Sheet | 内容 |
|-------|------|
| `基本信息` | 期号、出版日期 |
| `发货明细` | 19列字段（工作表名称、渠道、子渠道、运输方式、频次、状态、姓名、地址、电话、数量、截止日期、备注、附加信息、网点名称、网点大厅、联系人、序号、期数、公司） |

**响应**：Excel 文件（`history_shipping_template.xlsx`）

#### POST /api/history-import/preview
上传报数文件和中通发货文件，执行解析与校验，返回预览结果（不写入数据库）。

报数文件支持两种格式：

1. 系统下载的单表导入模板：`基本信息` + `报数项` + `临时加印明细`
2. 可识别的原始印数多工作表文件：包含 `北京印厂`、`零售渠道\``、`订阅渠道\``、`社用报\``、`收发室自留分发（需打印）` 等工作表

中通发货文件支持两种格式：

1. 系统下载的单表导入模板：`基本信息` + `发货明细`
2. 原始中通多工作表文件：包含 `每周（对公）`、`每周（读者）`、`高铁展示`/`北京悦途出行（高铁）`、`上犹`、`停发-双周（读者）`、`月底-整月` 等工作表

**请求**：multipart/form-data，包含两个文件字段及一个可选文本字段：
- `report_file`：报数文件（.xlsx）
- `shipping_file`：中通发货文件（.xlsx）
- `report_password`：可选；Office 加密印数文件的打开密码。`workbook_loader` 使用 `msoffcrypto-tool` 在内存中解密，不落库、不记录日志；中通发货文件目前不接收密码。

**校验规则**：
- 两份文件必须属于同一期（`基本信息.期号` 一致）
- 原始印数多工作表文件从标题中的“期数 / 版数 / 出版日期”识别基本信息
- 原始印数表会校验原表总印数与“已识别 + 待归类”合计一致；已识别数据通过 `report_rows` 展示。未命中映射的正数项（包括旧表 I/J 侧栏中无标签的数字）通过 `unmapped_report_items` 返回工作表、单元格、原始标签和数量，前端从 `report_mapping_options` 选择系统报数项，提交时通过 `manual_report_mappings` 补齐。
- 存在临时加印未分配，或原始社用报中出现“XX加印”部门加印项时，预览会生成导入会话并返回待手工分配数量和预填明细，前端提交时通过 `manual_temp_rows` 补齐。
- 原始中通多工作表文件从标题中的“总第XXXX期”识别期号；月底多期标题取最大期号作为本次导入期号
- 系统模板和原始中通文件统一按渠道执行子渠道规范化：`赠阅` 保留 `监管` / `政府` / `客情维护`，`自用` 保留 `业务` / `会议`；其他非空值以 `历史说明：原值` 追加到 `notes`，清空 `sub_channel`，并通过预览 `warnings` 返回处理数量和最多三个示例
- 目标期号不能已存在（防止重复导入）
- 报数项行必须与 `report_item_templates` 中的 `(category, sub_category)` 完全匹配
- 不支持的中通发货文件格式会在预览阶段返回错误，不会写入数据库
- 报数中去向为“中通物流公司”的合计必须与ZTO-MF数量合计一致；不一致时预览返回差额并阻止提交
- 2026 年文件中的上犹固定 3 条先从上传行排除；对账时再加上数据库中保留的固定生成行，避免固定 30 份既被漏算又被重复计数

**第 2638 期存量修复脚本**：`python -m scripts.cleanup_issue_2638_sub_channels` 默认只输出干跑预览；加 `--apply` 后，仅将匹配“8位日期 + 新增/修改/更新/续订/变更”的30条历史说明移入备注。脚本要求命中数精确一致，在同一事务写明细和操作日志，并校验明细数、计划份数、已核销份数、运单数不变。

**响应**：
```json
{
  "issue_number": 2635,
  "publish_date": "2026-01-05",
  "page_count": 24,
  "report_entry_count": 30,
  "temp_detail_count": 2,
  "shipping_detail_count": 81,
  "shipping_fixed_detail_count": 3,
  "shipping_fixed_quantity": 30,
  "shipping_resulting_detail_count": 84,
  "shipping_resulting_quantity": 1569,
  "can_commit": false,
  "import_session_id": "uuid-string",
  "errors": [],
  "warnings": [],
  "readiness": {
    "same_issue": true,
    "issue_exists": false,
    "can_commit": true,
    "errors": []
  },
  "manual_temp_print_required_quantity": 0,
  "manual_temp_print_self_quantity": 0,
  "manual_temp_rows": [],
  "report_rows": [
    {
      "category": "postal",
      "display_name": "北京邮发（本市）",
      "sub_category": "本市",
      "destination": "北京市报刊发行局",
      "is_variable": true,
      "value": 1212
    }
  ],
  "source_total": 9000,
  "mapped_total": 8896,
  "unmapped_report_items": [
    {
      "item_id": "社用报`:I6",
      "sheet_name": "社用报`",
      "source_label": "未标注项目（I6）",
      "cell_reference": "I6",
      "value": 74
    },
    {
      "item_id": "社用报`:I7",
      "sheet_name": "社用报`",
      "source_label": "未标注项目（I7）",
      "cell_reference": "I7",
      "value": 30
    }
  ],
  "report_mapping_options": [
    {
      "category": "social_use",
      "sub_category": "营报传媒_备用报",
      "display_name": "备用报"
    }
  ]
}
```

校验失败时 `can_commit` 为 `false`，`errors` 包含具体错误信息，`import_session_id` 为空字符串。只有临时加印或未识别报数项需要人工处理时，`errors` 为空且 `import_session_id` 有值：`manual_temp_print_required_quantity` / `manual_temp_rows` 用于临时加印分配，`unmapped_report_items` / `report_mapping_options` 用于报数项归类。前端补齐后可提交；服务端会重新校验归类后的总印数和中通份数，防止绕过预览校验。

`warnings` 用于不阻塞导入的提示。当印数表识别出的实际 `page_count` 与刊期表（`publication_schedule.page_count`）的计划版数不一致时，预览会提示差异，但两者分别保留；导入实际印数不会覆盖刊期计划。

预览结果通过内存缓存（`history_import_cache`）保存 15 分钟，由 `import_session_id` 索引。

#### POST /api/history-import/commit
将已预览通过的导入会话写入数据库（原子操作）。

**请求体**：
```json
{
  "import_session_id": "uuid-string",
  "manual_report_mappings": [
    {
      "item_id": "社用报`:I6",
      "category": "social_use",
      "sub_category": "营报传媒_备用报"
    }
  ],
  "manual_temp_rows": [
    {
      "department": "财经中心",
      "custom_name": "",
      "quantity": 12,
      "self_quantity": 0
    }
  ]
}
```

`manual_temp_rows` 仅在预览返回 `manual_temp_print_required_quantity > 0` 时必填；服务端会校验明细 `quantity` 合计等于该待分配份数，且 `self_quantity` 不得大于对应行 `quantity`。

**响应**：
```json
{
  "issue_id": 1,
  "issue_number": 2635,
  "report_entry_count": 30,
  "temp_detail_count": 2,
  "shipping_detail_count": 81,
  "schedule_page_count_updated": false,
  "previous_schedule_page_count": null,
  "new_page_count": 32
}
```

`schedule_page_count_updated` 为了兼容旧版客户端而保留，现固定返回 `false`。`new_page_count` 表示导入到印数记录的实际版数；刊期计划版数不会被改写。

**错误**：
- 400：会话不存在或已过期
- 422：临时加印手工分配明细缺失、合计不一致或数量不合法
- 409：目标期号在提交时已被其他操作创建

创建成功后前端 invalidate `issues`、`dashboard` 以及 `publication-schedule(s)` 查询缓存，并自动跳转至新期的报数编辑页。

### 4.14 订单管理（V1.3）

所有订单接口位于 `backend/app/api/orders.py`，统一路径前缀 `/api/orders`，需 JWT 鉴权。

**订单权限**

- `require_order_editor` 允许管理员和订单操作员新建、编辑订单与明细，预览定价和订期，单笔或批量确认，批量补订期以及预览、核对和提交本人的电商导入。普通订单编辑沿用原状态与版本约束。
- `require_admin` 保护收退款、确认我方主体、取消、作废、删除、订单导出、排发同步和标记已发，包括单笔与批量接口。订单操作员手工建单时 `paid_amount` 只能为零。编辑时在订单锁内校验已付金额，并检查修改来源单号是否会解除既有邮局关联。
- 电商导入保留平台原表实付金额。提交时在服务端导入锁内检查草稿归属和权限。订单操作员提交含 `source_update` 或已选运费分配的批次时整批返回 403，防止重置已核实退款或调整投递。管理员须在本人会话重新预览、核对后提交。

| 方法 | 路径 | 说明 |
|------|------|------|
| `GET` | `/api/orders` | 分页列表，支持 `status` / `source_type` / `payer_name_like` / `coverage_start` / `coverage_end` / `order_date_start` / `order_date_end` / `unpaid` / `has_drift` / `needs_attention` / `search`(订单编码/来源单号/付款主体 ilike) / `sort`(`order_date`/`total_amount`/`outstanding`,仅 DB 列) / `order`(asc/desc) 筛选排序，返回 `{ rows, total }`（`source_type` API 参数保留以备后续版本批量导入 / API 同步扩展，前端 UI 不再暴露筛选器，详见 §3.15 录入方式说明）。列表行的 `fulfilled_count` 复用详情履约口径：邮局按已到出刊日的刊期数，中通按已发出的主履约明细数；补发不重复累计。`needs_attention=true` 取期数偏差或仍有欠款的订单，供总览“需关注”视图使用。`order_date_start/end` 为**下单日期闭区间，服务端过滤**（不再前端逐页过滤，跨页准确）。`unpaid=true/false` 按 `paid_amount < / >= total_amount` 筛未付清/已付清。`has_drift` / `needs_attention` 含 Python 聚合谓词、无法完整下推 SQL：设了它们时取全集 → 内存过滤 → 内存分页，`total` 反映**过滤后**条数（每页满、计数一致）；不设则走 SQL 分页、`total` 为 DB 计数 |
| `POST` | `/api/orders` | 创建草稿订单，内嵌 items + v1 allocation + targets，事务一致 |
| `POST` | `/api/orders/pricing-preview` | 根据订阅期限、起始月份、投递/收费方式与每期总份数，预览实际覆盖期、预计发货期数与套餐价 |
| `GET` | `/api/orders/{id}` | 详情，含 items / allocations / targets / 各明细的 `FulfillmentProgress` |
| `PUT` | `/api/orders/{id}` | 更新字段，active 状态下仅允许 `ACTIVE_EDITABLE_FIELDS` 白名单，否则 422 |
| `PUT` | `/api/orders/{id}/items` | 批量编辑 active 订单明细；带 `id` 的明细原地更新，targets 变化时按 `effective_from_issue` 切出新 allocation 版本；无 `id` 的明细新增；缺失的 active 明细标记为 `cancelled` |
| `POST` | `/api/orders/{id}/confirm` | 草稿 → 生效，自动分配 `order_code`、写入 `expected_issues_at_creation` 快照、记录 `confirmed` 事件 |
| `POST` | `/api/orders/{id}/void` | 作废订单，须填原因。保留原收退款流水及实寄历史，停止未寄部分并处理邮局待顶替。重复作废返回 409 |
| `POST` | `/api/orders/{id}/refund` | 生效单登记退款，超过可退余额返回 422。部分退款可仅退钱，也可指定明细或停发起始期。全退停止整单未寄部分。按实际退款额更新商业状态和发票额度 |
| `POST` | `/api/orders/{id}/cancel` | 取消生效订单，须填原因。按实收减已退登记剩余退款，停止未寄部分，保留既有实寄记录，登记取消事件。重复取消返回 409 |
| `POST` | `/api/orders/{id}/payments` | 记一笔收款（到账），body `{ amount, method?, collected_at?, notes?, request_id?, expected_paid_amount? }`。建 `payment_collections` 流水行 + 累加 `paid_amount` + 记 `payment_recorded` 事件。收款是商业事件、不动 `OrderStatus`；允许超付（欠款按 max(0,应收−实付) 展示） |
| `GET` | `/api/orders/export` | 按与列表相同的筛选/排序导出 .xlsx（无分页，上限 5 万行）。`StreamingResponse` |
| `POST` | `/api/orders/bulk-confirm` | 批量确认（draft→active），body `{ order_ids }`。逐单独立提交，单个失败(如已激活)收进 `failed`、不中断。返回 `{ succeeded, failed }` |
| `POST` | `/api/orders/bulk-void` | 按共享理由逐单执行作废规则，逐单提交，返回 `{ succeeded, failed }` |
| `GET` | `/api/orders/{order_id}/shipping-sync/preview?issue_number={issue}` | 预览 active 订单在指定期号将创建/更新/跳过/冲突的 `shipping_details` 行，不修改数据 |
| `POST` | `/api/orders/{order_id}/shipping-sync/apply` | 按 body `{ "issue_number": 2625 }` 写入无冲突的订单目标到 `shipping_details`；有冲突时返回 409 且不产生部分写入 |
| `GET` | `/api/orders/shipping-sync/issues/{issue_number}/gap-report` | 某期「谁该排却没排」报表（只读）：候选订单(active+非历史归档+覆盖该期)逐单分类为 待排/需更新/冲突/已同步/跳过(带原因)。`IssueGapReport` |
| `POST` | `/api/orders/shipping-sync/issues/{issue_number}/apply-all` | 某期一键排发所有活跃订单。**冲突单只报告、不覆盖、不中断整批**；每单独立提交；幂等。返回 `BatchSyncSummary`(建/改行数、各类订单数、冲突单、跳过原因直方图) |
| `POST` | `/api/orders/{order_id}/shipping-sync/apply-all-issues` | 单订单覆盖期内所有期一次排齐（仅同步 `issues` 表已存在的期；覆盖期推出但无刊期行的计入 `issues_no_calendar`）。`OrderAllIssuesSyncSummary` |
| `GET` | `/api/orders/shipping-sync/issues/{issue_number}/reconciliation` | 某期「应发 vs 实发」对账（只读）：应发份数(Σ已生成行计划份数)/已发份数(Σ实发)/缺口 + 未发清单。`IssueReconciliation` |
| `POST` | `/api/orders/shipping-sync/issues/{issue_number}/ship-all` | 按期一键标已发：把本期已生成且未发的行标已发（`shipped_at`=发货日、实发=计划份数）。`ShipBatchResult` |
| `POST` | `/api/shipping-details/{id}/ship` | 标记一行已发：body `{shipped_at?, shipped_quantity?, tracking_no?}`（默认 shipped_at=今天、实发=计划份数）。非 SYNC_FIELD，不会把 order_generated 行置 manually_modified |
| `POST` | `/api/shipping-details/{id}/unship` | 撤销已发：清空 shipped_at / 实发份数 / 运单号 |
| `GET` | `/api/orders/{id}/events` | 统一事件流，含订单事件、关联邮局工单及处理事件、投递段、快递实寄、正票及冲红登记，返回稳定 `stream_id/source/source_id` 与中文摘要所需的 `payload_json` |
| `GET` | `/api/orders/{id}/fulfillment-progress` | 各明细的进度（创建时预估 / 当前预估 / 已同步 / 偏差）；`synced_count` 统计已关联到该订单明细的 `shipping_details` 行数 |

#### POST /api/orders/pricing-preview

根据订阅期限、起始月份、投递/收费方式、每期总份数，预览实际覆盖期和套餐价。

请求：
```json
{
  "subscription_term": "half_year",
  "delivery_method": "zto_mf",
  "term_start_month": "2026-01",
  "total_quantity": 2
}
```

响应：
```json
{
  "month_range_label": "2026年1月～2026年6月",
  "coverage_start_date": "2026-01-05",
  "coverage_end_date": "2026-06-29",
  "expected_issue_count": 23,
  "unit_price": 195,
  "subtotal": 390,
  "price_label": "ZTO-MF 快递半年套餐",
  "schedule_incomplete": false,
  "warning": null
}
```

**期数估算（`backend/app/services/expected_issues_calculator.py`）**

- 输入：`fulfillment_type` / `coverage_start` / `coverage_end` / `publication`
- 算法：**按刊种区分频次**——中国经营报（周报，默认）在 `publication_schedule` 中按周排期 + 跳过 `is_suspended` 的休刊期数；**商学院月刊（`publication=business_school`）按 `bs_issues` 刊历数命中的期数**（全年=11 而非按周算的 ~52，避免月刊期数高估 ~4.7×、污染 drift）；单期固定为 1。`publication` 默认 `None` → 走周报路径（兼容旧调用）
- `expected_issues_at_creation`：confirm 时快照写入，后续刊期表修改不会回溯
- `current_expected`：详情接口实时计算，与快照对比得 `drift`，列表接口也据此回填 `has_drift`

**订单 → 发货明细同步（`backend/app/services/order_shipping_sync_service.py`）**

- Preview：`GET /api/orders/{order_id}/shipping-sync/preview?issue_number=2625` 返回 `OrderShippingSyncPreview`，只预览 active 订单在指定期号的每个 active 明细 + 履约目标将创建、更新、跳过或冲突的结果，不修改数据。**商业状态为 `refunded` / `cancelled` 的订单整单跳过、不生成发货明细**（停发；`partial_refund` 仍发货，精确停发待退款模块）。
- Apply：`POST /api/orders/{order_id}/shipping-sync/apply` 使用同一预览逻辑；仅在无冲突时把订单目标写入 `shipping_details`，订单生成行写 `source_type=order_generated`、`sync_status=synced`，并记录 `synced_to_shipping` 事件。
- 幂等键：`order_id + order_item_id + fulfillment_target_id + issue_number`。同一键再次同步会更新订单生成行；若发现手工修改、重复关联或其它冲突，返回 409、记录 `shipping_sync_conflict` 事件，且不做部分写入。
- `ShippingDetailOut` 会暴露订单关联字段（`order_id` / `order_item_id` / `fulfillment_target_id`）以及 `source_type` / `sync_status` 等来源与同步元数据，便于前端在 ZTO-MF 中展示“来源=订单生成”。
- 进度：订单详情与 `/fulfillment-progress` 中的 `synced_count` 直接统计已关联到 `order_id + order_item_id` 的发货明细行；`shipped_count` 统计其中 `shipped_at` 非空的行（已发），缺口 = synced−shipped；`skipped_count` 暂保留为 0。
- **已发货回写 + 应发vs实发对账（B）**：`shipping_details` 加 `shipped_quantity`(实发份数) + `tracking_no`(运单号) 两列（迁移 `a9c3e5f70b21`），「已发」标记 = `shipped_at` 非空。**人工标记为主**（无中通回执导入）：`POST …/issues/{n}/ship-all` 按期一键标已发、`POST /shipping-details/{id}/ship` `…/unship` 逐行标/撤。对账 `reconcile_issue`：某期 应发(Σ计划份数)/已发(Σ实发)/缺口 + 未发清单（已排但未标已发的行）。v1 只对账报缺口，自动补寄留作后续。
- **批量排发（`order_shipping_batch_service.py`）**：在单订单×单期之上包一层——`gap_report`(某期漏期报表，只读)/`apply_all_for_issue`(某期一键排发所有活跃单)/`apply_all_issues_for_order`(单订单覆盖期内所有期一次排齐)。订单集合 = `active` + **非历史归档** + 有 active 纸刊明细覆盖该期。批量**先 preview 再 apply**：冲突单只报告、不 apply、不中断整批；每单独立提交（已排订单不因后续失败回滚）；幂等。**无调度器**——出刊后由管理员在「按期排发」页手动一键 + 漏期报表查残单（自动定时为后续可选项）。**纯计算 + 复用现有同步，无迁移**。

**订单状态机**

```
draft ──confirm──> active ──void──> void
  │                  │
  └──void──> void    └──update (whitelist only)
```

- `draft`：允许任意编辑、可作废
- `pending_confirmation`：（保留状态，目前未自动跳入）
- `active`：`PUT /api/orders/{id}` 仅允许 `ACTIVE_EDITABLE_FIELDS`（13 个非结构字段，含发票抬头 / 税号 / 接收邮箱）；items / targets 结构改动走 `PUT /api/orders/{id}/items`，并要求提供新版本生效期号
- `void`：终态，任何编辑/重新确认返回 409

### 4.15 活动订单统计（Analytics）

「经营分析」门户下的「活动订单统计」页（前端 `/analytics`，`frontend/src/pages/Analytics.tsx`）。后端文件：`app/api/analytics.py`、`app/services/order_analytics_service.py`、`app/schemas/analytics.py`，均需 JWT 鉴权。

两张表均可按**下单日期**区间筛选，且**只统计 active（已确认 / 已导入）订单**——草稿 / 待确认 / 作废一律不计；**商业状态为 `refunded` / `cancelled` 的订单整单排除**（手工单 `commercial_status` 为 NULL → 照常计入）。**按活动统计的实收为净额**：`total_paid = SUM(paid_amount − refunded_amount)`（部分退款按 `refunded_amount` 净额冲减），另出 `total_refunded` 列；折扣仍按 `折前原价 − 毛实付` 算（不被退款污染）。⚠️ **按份数的口径**（按期统计 / 商学院发行量）的退款净额**暂未做**——退款只冲减金额、份数仍按原覆盖期算，待后续。

- **按活动统计**（by campaign）：仅统计**携带 `campaign` 标签**的订单，列为 活动 / 订单数 / 原价合计 / 实收金额 / 折扣（省 ¥X 及百分比）。折扣公式：`原价合计 = SUM(COALESCE(original_amount, paid_amount))`、`折扣额 = 原价合计 − 退款前付款合计`（未捕获原价的订单按无折扣计）。
- **按期统计**（by issue）：仅统计携带 `issue_label` 的单期行（主要是商学院月刊），列为 刊物 / 期次（`issue_label`）/ 销量（份）/ 销售额 / 行数。
- **按期发行量**（商学院·含订阅）：某期实际发行量 = 单期销量 + 覆盖该期的订阅份数。订阅按 `[coverage_start, coverage_end]` 落到商学院刊历（`bs_issues` 表，迁移 `a3f1c8e2b5d9`）展开成命中各期，**合刊靠 `issue_label` 去重**、每张计 `quantity`；缺覆盖期的订阅计入 `unexpanded_subscriptions` 单独提示；卖出过但不在刊历的期仍列出（`in_calendar=false`）。`summarize_bs_circulation`。

#### GET /api/analytics/campaigns

按活动汇总。查询参数：`date_from` / `date_to`（下单日期区间）。

#### GET /api/analytics/issues

按期汇总。查询参数：`publication`（刊物）/ `date_from` / `date_to`。

#### GET /api/analytics/bs-circulation

商学院按期发行量（单期 + 订阅展开）。查询参数：`year`。返回每期 单期 / 订阅 / 合计 + `unexpanded_subscriptions`（缺覆盖期未展开的订阅数）。

#### GET /api/analytics/outstanding

欠款汇总：`total_receivable`（Σ应收）/ `total_paid`（Σ实付）/ `total_outstanding`（**逐单** Σ max(0,应收−实付)，超付单不抵销）/ `unpaid_orders`（未付清单数）。只计 active 且非退款/取消单。

**收款 / 欠款追踪（C，收款流水）**：订单已有 `total_amount`(应收) + `paid_amount`(实付)；欠款 = max(0,应收−实付)，净收 = 实付−已退。新增 `payment_collections` 子表（迁移 `c1d3f5a7b9e2`，一笔到账一行，与退款台账 `refunds` 对称），`record_payment` 累加 `paid_amount` + 记 `payment_recorded` 事件。电商单导入 `total=paid` → 欠款 0；欠款主要在对公/手工单。前端：订单列表「未付清」筛选 + 欠款列、订单详情金额区(应收/实付/已退/欠款) + 收款台账 + 记一笔收款、Analytics 页欠款汇总卡。月度营收走势/导出留后续。

### 4.16 邮局管理

邮局管理接口位于 `backend/app/api/postal.py`，统一前缀 `/api/postal`，需 JWT 鉴权。登录用户可查阅列表和详情。订报产物下载仅限管理员。**写**（各 `import/commit`、台账手工 `POST`/`PUT`/`DELETE`、`address-changes/{id}/apply`、投诉 `handlings` 处理登记/删除）均需 `require_admin`。业务模型见 §3.17（邮局＝投递方式、投递记录层）。**「收款发票」已迁至财务管理**（`/api/finance/postal-receipts/*`，见本节末）；**「月度起投明细」层已删除**（`/api/postal/batches*` 端点连同两表随 PR#77 移除）。

| 方法 | 路径 | 说明 |
|------|------|------|
| `GET` | `/api/postal/deliveries` | **投递明细**：全部投递记录，筛选 `year`/`channel`/`distribution_unit_id`/`month`(起投月)/`search`(年度编号·姓名·电话·地址·邮编·平台单号) + 分页；邮局工单新建选择器复用此查询 |
| `POST` | `/api/postal/import/preview` | 上传《邮局读者明细》.xlsx 预览 → 投递记录（不造订单）；计数 import/duplicate/unresolved |
| `POST` | `/api/postal/import/commit` | 提交导入（建 `PostalDelivery`；`(year, delivery_no)` 去重幂等） |
| `GET` | `/api/postal/tickets` | **邮局工单统一查询**：从 `postal_tickets` 按 `type`/`year`/`status`/`applied`/`postal_delivery_id`/`search` 做数据库筛选与分页；返回 `TicketOut` 和同口径类型计数 `summary{complaint,address,follow}` |
| `POST` | `/api/postal/tickets` | 按 body `type` 新增投诉 / 信息变更 / 独立回访工单 |
| `GET`/`PUT`/`DELETE` | `/api/postal/tickets/{id}` | 统一详情 / 编辑 / 删除；响应带类型判别字段；投诉详情含 `complaint_source` 与动态派生的 `source_platform`；已应用信息变更的 `PUT`/`DELETE` 返回 409；删除投诉会删除其时间线，但关联回访解除归属后恢复为独立工单 |
| `POST` | `/api/postal/tickets/{id}/apply` | 应用信息变更：更新投递记录；挂真实订单时精确同步已绑定 `FulfillmentTarget`，未绑定仅接受唯一当前邮局目标，多目标返回 409 |
| `POST`/`DELETE` | `/api/postal/tickets/{id}/handlings[/{handling_id}]` | 新增 / 删除投诉处理时间线 |
| `GET`/`POST` | `/api/postal/tickets/{id}/makeups` | 查询 / 创建该投诉的中通补发任务；创建时按期次同步生成 ZTO-MF 行 |
| `GET` | `/api/postal/makeups?order_id=&complaint_id=` | 按订单或投诉查询同一批补发任务，供订单详情和邮局工单同步展示 |
| `POST` | `/api/postal/makeups/{id}/ship` · `/complete` · `/cancel` | 登记发出、完成或取消补发；发出写运单和时间线，取消只允许待发任务 |
| `POST` | `/api/postal/tickets/import/{type}/preview` · `/commit` | 按类型导入投诉 / 信息变更（兼容历史《改地址》Excel）/ 回访；同编号回访并入投诉时间线 |

> **收款发票已迁至财务管理**：原 `/api/postal/finance` + `/api/postal/finance/import/*` 迁为 **`/api/finance/postal-receipts`**（筛选 `platform`/`tax_category`/`linked`/`search`）+ **`/api/finance/postal-receipts/import/preview` · `/commit`**，作为财务管理第三个 Tab「邮局收款」；台账表 `postal_finance` 不变（见 §3.17 P4）。

**旧类型接口兼容层（始于 PR #41；PR #80 后暂留，写操作均 `require_admin`）**：以下路径供旧调用方过渡使用，实际同样读写 `postal_tickets` / `postal_ticket_events`；新前端和新调用统一使用上表的 `/api/postal/tickets*`，不得继续扩展旧路径。

| 方法 | 路径 | 说明 |
|------|------|------|
| `GET` | `/api/postal/deliveries` | 投递明细查询；支持 `year`/`channel`/`distribution_unit_id`/`month`/`status`/`search`。`status` 为 `pending|active|expiring|completed`；`expiring` 是含边界的未来 30 天窗口，按止订日升序，汇总另返回 `nearest_expiry_date` |
| `POST`/`PUT`/`DELETE` | `/api/postal/deliveries[/{id}]` | 投递明细：手工建/改/删投递记录（`source_type=manual`）；`(year, delivery_no)` 重复 409；**删除无守卫、可直接删**（月度起投明细层已随 PR#77 移除，不再有批次引用） |
| `POST`/`PUT`/`DELETE` | `/api/postal/complaints[/{id}]` | 投诉工单 CRUD（详见下方三态处理流程） |
| `POST` | `/api/postal/complaints/{id}/handlings` | 登记一次处理（body `{action, follow_result?, result_status?}`）；未指定 `result_status` → 置「处理中」；`handling_count +1`；投诉 `status` 由本次处理驱动；返回投诉详情（含处理时间线） |
| `DELETE` | `/api/postal/complaints/{id}/handlings/{handling_id}` | 删除一条处理记录；`handling_count −1`；`status` 回退为最新剩余处理记录的 `result_status`（无剩余且导入基线亦无 → open） |
| `POST`/`PUT`/`DELETE` | `/api/postal/address-changes[/{id}]` | 信息变更工单兼容 CRUD |
| `POST`/`PUT`/`DELETE` | `/api/postal/follow-ups[/{id}]` | 回访 CRUD |
| `POST`/`PUT`/`DELETE` | `/api/finance/postal-receipts[/{id}]` | 收款发票 CRUD（已迁至财务管理，见本节末） |

**关键点**：`import/commit` 返回 `{created, delivery_ids?, skipped_duplicates}`（投递记录导入用 `delivery_ids`，工单/发票用 `created`）。工单列表出参含 `postal_delivery_id`，用于从投递详情反查来源工单；信息变更出参含 `applied_to_order`/`applied_by`/`applied_at`。投诉导入用 `Counter` 按相同去重键的出现序号抵扣数据库现有条数，确保源表多条相同投诉可逐条保存且重导幂等；投诉及信息变更导入备注均附源工作表与行号。删除被邮局投递引用的投递单位 `Partner` 会被 §partners 守卫拦（409，见 §3.17）。

**投诉详情与三态处理流程（PR#41，PR-E 后）**：`postal_tickets.complaint_source`（迁移 `d2f4a6c8e0b1`）仅接受 **客服中心 / 发行电话接入 / 同事反馈**；`ComplaintOut.source_platform` 不重复存储，详情查询优先读取关联 `Order.source_platform`，无订单平台时回退 `PostalDelivery.source_channel`。投诉状态为 **open(待处理) / in_progress(处理中) / resolved(已解决)**；每次处理经 `POST /tickets/{id}/handlings` 追加一行到 **`postal_ticket_events`**（处理时间 / 处理人 / 处理过程 / 回访结果 / 本次处理后状态），`handling_count +1`，状态由最新处理驱动；删除处理记录会回退到剩余最新状态。删除投诉前会将关联回访的 `parent_ticket_id` 置空，因此投诉时间线随投诉删除，而源回访恢复为独立工单；外键也由迁移 `f6b8d0e2a4c7` 改为 `ON DELETE SET NULL`，避免数据库级联误删。迁移 `c7e9a1b3d5f2` 最初建立三态和旧处理子表，PR-E 迁移 `d4e6f8a0b2c4` 再将其归一到统一时间线。

### 4.17 全局搜索（顶栏快速跳转）

顶栏全局搜索接口位于 `backend/app/api/search.py`（服务 `search_service.global_search`），前缀 `/api`，登录即可用。

| 方法 | 路径 | 说明 |
|------|------|------|
| `GET` | `/api/search?q=` | 跨 **订单 / 收报人 / 商品 / 期数** 检索，各类取 top-N（默认每类 6 条）返回，供顶栏 AutoComplete 下拉快速跳转 |

**各实体匹配字段**（复用各列表已有搜索逻辑）：订单按 单号 `order_code` / 外部单号 `external_order_no` / 付款人 `payer_name` / 联系电话；收报人按 姓名 / 电话；商品按 编码 `code` / 名称 `display_name`；期数按 期号（`issue_number`，仅当输入为纯数字时匹配）。

**前端跳转**（顶栏 AutoComplete 选中项）：订单 → 详情页；期数 → 报数页；收报人 / 商品 → 对应列表页并带上搜索词。

> 附带修复：收报人列表「姓名搜索」此前失效（前端传 `name`、后端 `/api/recipients` 只认 `search`），PR#42 已统一为 `search` 参数。

### 我方主体、升级与数量契约（2026-12-14）

- Alembic `f2a4b6c8d0e3` 在 `e1f3a5b7c9d2` 上建立 `financial_entities`。订单、合作渠道、合同、渠道结算与退报款实收保存 `entity_code` 外键，值为 `press`、`media` 或空。升级按已核对渠道档案、历史名称和订单来源回填。历史对公方式或对公流水留待人工确认。降级会移除新增档案和归属字段，降级前须保留这些数据。
- 管理员用 `GET /api/finance/entities` 和 `PUT /api/finance/entities/{code}` 维护档案。行锁内校验 `version`，冲突返回 409，操作日志仅记录变更字段名及版本。用户侧名称由共享展示字典提供。
- `PUT /api/orders/{id}/entity` 校验 `expected_code`、`expected_confirmed` 并写入订单事件。人工确认后优先沿用确认值。修改已入账的主体须带 `reason`。结算单变更使用 `expected_entity_code`、`entity_change_reason`，和原主体一同留审计。订单收款与发票按所属订单归集。
- 订单列表、计数和导出、发票工作台、渠道结算及退报款列表支持 `entity_code=press|media|pending`，省略时查询全部。发票状态计数按主体范围统计，状态和关键字继续只过滤展示行。
- `services/shipping_plan.py` 提供共用的有效计划 SQL 和实寄凭据判断。单期明细 `in_shipping_plan` 控制是否计入计划。报数校验、总览与运单 `planned_quantity` 使用同一计划范围。应发量扣除已归因停发，核销以 `expected_quantity` 为基准。物流总览 `pending_quantity` 表示当前计划差额，`reconciliation_pending_quantity` 表示按核销基准待补的数量。

### 4.18 财务管理 · 订单发票

订单发票接口位于 `backend/app/api/invoices.py`，统一前缀 `/api/invoices`。工作台读取、电子发票预览 / 下载对所有登录用户开放；登记、修改、删除以及附件上传 / 替换 / 删除要求管理员权限。

| 方法 | 路径 | 说明 |
|------|------|------|
| `GET` | `/api/invoices/orders` | 订单发票工作台，返回待开票 / 需冲红 / 已开票统计及每单发票记录 |
| `POST` / `PUT` / `DELETE` | `/api/invoices[/{id}]` | 发票登记、修改、删除。在订单锁内按变更后正票合计减冲红绝对额合计校验，净额上限按应收扣退款计算，终态归零。历史票据金额缺失时不自动释放补开额度 |
| `POST` | `/api/invoices/{id}/attachment` | 可选上传或替换电子发票，支持 PDF / JPG / PNG，最大 20MB |
| `GET` | `/api/invoices/{id}/attachment` | 鉴权读取电子发票，供页面预览或下载保存 |
| `DELETE` | `/api/invoices/{id}/attachment` | 只删除电子发票文件，保留开票记录 |

附件复用 `attachment_service` 落盘与路径穿越防护；数据库只存原始文件名和相对路径。替换附件或删除发票记录时会清理旧文件。附件完全选填：先登记、不传文件，以及登记后补传均受支持。

订单详情 `GET /api/orders/{id}` 同时返回 `invoice_state`、`normal_invoiced_amount`、`remaining_invoice_amount`、`needs_red_reversal`。它与财务工作台统一调用 `finance_service.summarize_order_invoices()`，避免订单详情仅凭 `invoice_required` 固定显示「待开具」。无开票需求且无历史记录时额外使用 `not_required`；其余 `pending / issued / needs_red_reversal` 与工作台完全一致。已有正票金额时，订单详情展示「查看发票」，跳转到 `/finance?invoice_order_id={order_id}`；订单发票面板读取该深链接参数，并在工作台数据加载后直接打开对应订单的发票记录弹窗。弹窗关闭时会清理参数，财务列表内的「查看记录」也复用同一 URL 状态。

### 4.19 财务管理 · 渠道结算

渠道结算接口位于 `backend/app/api/settlements.py`，前缀 `/api/settlements`。查询和附件下载允许所有登录用户，结算及附件写操作要求管理员。

`channel_settlements` 保留旧 `period` 和 `settlement_no` 作为兼容字段。迁移 `c2e4f6a8b0d3` 新增唯一 `system_no`、可重复 `external_no`、`party_type(channel/individual)`、可选 `settlement_type(consignment/buyout)`、独立 `invoice_status` / `payment_status` 以及识别审计快照。系统编号在插入取得数据库主键后生成 `JS-QD|GR-YYYYMM-{id}`，并发安全；历史 `settlement_no` 复制到 `external_no`，历史记录补生成系统编号。

迁移 `d4f6a8c0e2b5` 用于修复少数长期开发数据库的版本漂移：数据库的 `alembic_version` 虽已越过 `c2e4f6a8b0d3`，实际却缺少上述结算列以及附件 `file_size / sha256`，表现为新增结算提交时 500。该迁移按当前表结构逐列、逐索引检查，只补缺失项并补齐历史编号/状态；结构完整的数据库执行时不改业务数据。修复后仍使用标准 `alembic upgrade head`，不得用 `stamp head` 代替真实迁移。前端统一解析 FastAPI 字符串和数组错误；遇到无正文的 5xx 时明确提示检查数据库迁移，不再只显示“保存失败”。

后端统一计算 `amount_due = gross_amount - return_deduction_amount`、`invoice_amount = invoice_quantity × invoice_unit_price` 和收付状态；日期必须成对且起始不晚于结束，退报扣款大于 0 时必须提供退报周期。`partners.sales_mode_policy` 取 `not_applicable / optional / required`，后端据此清空、允许或强制 `settlement_type`，不再依赖渠道名称判断。迁移 `b1d3f5a7c9e2` 将北京报零名称的历史渠道回填为 `required`，其他渠道为 `not_applicable`。

`partners` 增加渠道开票档案，供结算表单自动带出。`contract_id` 校验所选合同必须属于当前渠道。

附件从单槽升级为 `settlement_attachments` 子表，类别为 `settlement_sheet / invoice_application / invoice / other`，支持 PDF/JPG/PNG/XLS/XLSX，并保存 `file_size` 和 `sha256`。`is_primary` 标记唯一的主结算单，`recognized / recognition_parser_version / recognition_result` 把识别审计绑定到具体附件。新建页以 `primary_attachment_index` 在 multipart 中显式提交主表；未提供时为旧客户端选择首份结算单。旧单附件端点继续兼容。

`settlement_excel_parser.py` 用表头语义识别北京报零 XLSX，不依赖固定行号。它解析期次代码为日期，以含税结算款额正负区分正常/退报，校验明细净额与合计。只有主结算单触发识别，解析版本、结果和告警同时写到附件和兼容用的结算快照；识别失败只返回告警，不阻断附件归档。

新增弹窗把附件选择置于基础字段之前。前端以 `recognitionFilledFields` 记录仍由识别结果控制、且尚未被人工修改的字段：首次识别只补空值（未触碰的默认退报扣款 `0` 视作可补），用户编辑后立即移出该集合，因此后续上传或切换主结算单不会覆盖人工值。每个附件同时展示本次自动填入和保留人工值的字段清单，应结金额按最终保留后的总额与退报扣款重新计算。

结算弹窗样式集中在 `FinanceManagement.css` 的 `finance-settlement-modal-*`。弹窗复用邮局工单的紧凑标题、浅灰内容底、白色分区卡片和左提示/右操作底栏；桌面基础信息使用三列网格，周期金额使用六轨网格（两个日期范围各占三轨、三个金额各占两轨）。识别反馈作为附件行的下半部分，与对应结算单共用外框，避免用户误判反馈归属；内部仍用 `isPrimary` 和 `primary_attachment_index` 保存唯一识别来源，但新建页只在其他结算单上显示语义明确的“改用此表识别”，不再渲染“主结算单/已归类”状态标签。

合作渠道查询的 UI 状态不可折叠为 `(data ?? [])` 的单一空态：`isLoading` 显示加载中，`isError` 禁用选择并显示重试与迁移提示，成功但数组为空才显示渠道维护引导。部署仍必须先执行 `alembic upgrade head`；迁移 `b1d3f5a7c9e2` 提供 `partners.sales_mode_policy`，未应用时 `/api/partners` 会返回数据库列缺失错误，而不应由前端伪装成无数据。

新增弹窗仅提交基础结算数据。详情抽屉调用专用 `ledger/invoice`、`ledger/payment` 动作登记票款，并从通用 `operation_logs` 读取结算操作记录。开票与收付状态独立：兼容字段 `status` 由实际状态派生，已结清优先于已开票，归档状态不自动覆盖。

| 方法 | 路径 | 说明 |
|------|------|------|
| `GET` | `/api/settlements` | 支持合作方、对象类型、代销/包销、方向、开票/收付/流程状态、日期和关键词筛选 |
| `POST` / `PUT` / `DELETE` | `/api/settlements[/{id}]` | 结构化渠道结算 CRUD |
| `POST` | `/api/settlements/import/preview` | 识别 XLSX 并返回可修改的表单预填结果 |
| `POST` | `/api/settlements/with-attachments` | 新建结算并原子保存多份附件，可提交主结算单序号 |
| `POST` | `/api/settlements/{id}/attachments?category=&is_primary=` | 上传分类附件 |
| `GET` / `PUT` / `DELETE` | `/api/settlements/{id}/attachments/{attachment_id}` | 下载、修改类别/主表或删除单份附件 |
| `GET` | `/api/settlements/{id}` | 原单、附件、`billing_batch_id` 和含作废记录的 `ledger` |
| `POST` | `/api/settlements/{id}/ledger/{payment或invoice}` | multipart 提交 `payload_json` 与可选 `file`，写入或更正单笔票款 |
| `POST` | `/api/settlements/{id}/ledger/{entry_id}/void` | 带 `reason` 作废指定流水，重新计算已结额及状态 |
| `POST` | `/api/settlements/{id}/invoice` | 兼容已上传附件后的 JSON 开票登记 |
| `POST` | `/api/settlements/{id}/payment` | 按次登记收款/付款并累计已结金额 |
| `GET` | `/api/settlements/{id}/history` | 查询结算创建、修改、附件、开票和收付操作记录 |

旧接口单独上传 `invoice` 附件会设置 `invoice_status=issued` 和 `invoice_received=true`，总览对未补齐登记的附件单列待核。已绑定流水的文件禁止直接删除或改类。正式登记时校验正应结额、票号、票日及原件。作废或更正保留原始流水、附件与经办人。收付状态和票据状态分别派生。


发货明细的生成遵循以下优先级规则：

### 5.1 生成条件检查（按顺序）

1. **休刊检查**：
   - 如果当期为休刊（`is_suspended=true`），不生成任何发货记录

2. **收件人状态**：
   - 必须为 `active`
   - `inactive` 的收件人不会生成发货记录

3. **订阅有效性**：
   - 必须存在有效订阅（`start_date <= publish_date <= end_date`）
   - 使用订阅的 `quantity` 作为发货数量

4. **频率匹配**：
   - **weekly**：每期都发
   - **biweekly**：仅在半月（issue_number 为偶数）发送
   - **monthly**：仅在月最后一期发送（通过比对 publish_date 判断）

### 5.2 代码实现

核心逻辑位于 `backend/app/services/shipping_service.py` 中的 `generate_shipping_records_for_issue()` 函数。

### 5.3 手动调整

生成后的发货明细可以通过以下方式调整：
- 修改数量（PUT /api/issues/{issue_id}/shipping）
- 重新生成（POST /api/issues/{issue_id}/shipping/regenerate）

## 6. Excel 导出

系统使用 `openpyxl` 库生成 Excel 文件。

### 6.1 报数表

**文件名**：`{year}年《中国经营报》（总第{issue_number}期）报数.xlsx`

**表头**：导出的报数表会在 `北京印厂` 页标题中同时写入总期号和年内期次，例如 `期数：2648 第十四期`。

**模板驱动导出**：使用原始报数 Excel（解密后）作为模板 `backend/app/templates/report_template.xlsx`，保留所有格式、合并单元格、公式和跨 sheet 引用。导出时仅写入源数据单元格，公式自动计算其余值。

**Sheet 结构**（6 sheets）：
1. `北京印厂` — 汇总表（公式引用其他 sheet）
2. `人民日报印厂`` — 分类汇总 + 本期/上期对比
3. `零售渠道`` — 零售数据
4. `订阅渠道`` — 订阅数据
5. `社用报`` — 社用报分项（24 项）
6. `收发室自留分发（需打印）` — 部门分发表

**数据填充逻辑**：
1. 加载解密模板（`report_template.xlsx`）
2. 查询当前期 `report_entries`，通过 `CELL_MAPPING` 写入源数据单元格
3. 查询上一期数据，通过 `PREV_CELL_MAPPING` 填入"上期"列
4. 计算并填入 `人民日报印厂`` D 列的汇总值
5. 更新 `北京印厂` 表头（期数、出版日期、制表时间）
6. 输出未加密的 Excel 文件

**单元格映射**定义在 `excel_service.py` 的 `CELL_MAPPING` 和 `PREV_CELL_MAPPING` 字典中，将 `(category, sub_category)` 映射到 `(sheet_name, cell)` 列表。

### 6.2 发货明细

**文件名**：`第{issue_number}期发货明细.xlsx`

**Sheet 结构**：1 个 sheet，名称为「ZTO-MF」。

**数据来源**：`shipping_details`

**字段**：序号、期号、原工作表、渠道、子渠道、签约公司、姓名、电话、地址、份数、频率、运输方式、发货时间、截止日期、状态、备注、附加信息、站点、站厅、联系人、高铁序号、期数、信息确认。

### 6.3 合并文件

**文件名**：`issue_{issue_number}.zip`

**结构**：ZIP 内包含 2 个文件
1. `第{issue_number}期报数表.xlsx`
2. `第{issue_number}期发货明细.xlsx`

**实现**：
1. 生成报数表工作簿
2. 生成发货明细工作簿
3. 打包为 ZIP 输出
4. 记录两条导出快照：`report_export` 和 `shipping_export`

## 7. 部署指南

### 7.1 开发环境

**本地数据库恢复隔离**：运行数据使用根目录下被 Git 忽略的 `local-data/`，其中 `mysql/` 是 MySQL 数据目录，`private/` 是仅当前用户可读的私密连接配置，`restored-attachments/` 是附件验证副本，`verification/` 保存恢复核对结果。备份仍独立保存在 `backups/`。本机 MySQL 仅监听回环地址，关闭事件调度器及通用查询日志。备份导入使用全新的独立数据库，并核对表集合、逐表行数、迁移版本、表健康状态及附件 SHA-256；业务验证使用独立副本，正式切换前再次逐表比较云端与恢复库的完整内容并校验原附件，保留切换前数据库快照及私密原配置后再修改根目录 `.env`。原账号密码哈希及 JWT 配置保留。正式应用使用原 `backend/uploads/`，不会把验证库或合成验收数据复制进正式库。

**本机正式运行**：已准备的 `local-data/app-control.py` 支持 `start / stop / status`。启动检查配置与私密恢复配置一致，并检查数据库 Alembic revision 与代码 head 一致；不自动执行迁移。使用项目虚拟环境启动 Uvicorn，在本机提供 `frontend/dist` 及 API，关闭访问日志。进程信息和应用日志保存在被忽略的本地运行目录，通过正常终止信号关闭。该工具不配置开机自启或定时备份。数据在外接盘时，必须先停止应用、再正常关闭 MySQL，之后才能卸载磁盘。

**启动顺序**：
1. 启动 MySQL
2. 运行后端：
   ```bash
   cd backend
   venv\Scripts\activate
   uvicorn app.main:app --reload --port 8000
   ```
3. 运行前端：
   ```bash
   cd frontend
   npm run dev
   ```
4. 访问 `http://localhost:5173`

**数据初始化**：
```bash
# 运行数据库迁移
cd backend
alembic upgrade head

# 初始化种子数据
curl -X POST http://localhost:8000/api/admin/seed
```

### 7.2 生产环境

**构建前端**：
```bash
cd frontend
npm install
npm run build
```

**启动服务**：
```bash
cd backend
venv\Scripts\activate
uvicorn app.main:app --host 0.0.0.0 --port 8000
```

**访问**：
- 直接访问 `http://your-server:8000`
- FastAPI 会自动提供前端静态文件

**注意事项**：
- 确保 `backend/app/main.py` 中静态文件路径正确
- 生产环境建议使用反向代理（Nginx）
- 使用进程管理工具（如 systemd、supervisor）保持服务运行

### 7.3 数据库迁移

**创建新迁移**：
```bash
cd backend
alembic revision --autogenerate -m "description"
```

**应用迁移**：
```bash
alembic upgrade head
```

**回滚**：
```bash
alembic downgrade -1
```

### 7.4 项目脚本（`scripts/`）

仓库根目录的 `scripts/` 存放与构建无关、但能提升开发体验的辅助脚本。

#### `use-dawnace.ps1` —— 多账号 GitHub 切换

适用场景：本机同时登录多个 GitHub 账号（典型情况是 Copilot CLI 会向子
进程注入个人账号的 `GH_TOKEN`，但本仓库需要以仓库 owner `DawnAce`
身份创建 PR / 调用 GitHub REST API）。

**工作原理**：
1. 通过 `git credential fill` 从 Windows Credential Manager 取出 DawnAce
   的 PAT（`git push` 一直在用同一把 token，所以一定存在）。
2. 仅覆盖**当前 PowerShell 进程** 的 `$env:GH_TOKEN`，不写 User /
   Machine 环境变量，不动 `~/.config/gh/hosts.yml`。
3. 原 token 备份到 `$env:GH_TOKEN_BACKUP`，关闭窗口即一切归零。

**用法**：
```powershell
. .\scripts\use-dawnace.ps1   # 必须 dot-source（开头有点 + 空格）
gh api user --jq .login       # 应输出 DawnAce
gh pr create --base main ...  # 此后 gh / API 调用全部以 DawnAce 身份
```

**故障排查**：脚本第一行会校验是否 dot-source 调用，若直接 `.\scripts\use-dawnace.ps1`
执行只会在子进程里短暂生效，回到父 shell 就失效。如果 GCM 里没有 DawnAce
凭据（弹出错误："无法从 Git Credential Manager 读取"），先执行一次
`git push` 让 GCM 弹窗存下 PAT。

## 8. 技术要点

### 8.1 FastAPI 特性
- 自动生成 OpenAPI 文档（`/docs`）
- 类型验证（Pydantic）
- 依赖注入（`Depends`）
- 异步支持

### 8.2 SQLAlchemy ORM
- 声明式模型定义
- 关系映射（`relationship`）
- 级联删除（`cascade="all, delete-orphan"`）
- 会话管理（`SessionLocal`）

### 8.3 数据库连接性能优化
2026-08 远程腾讯云数据库的 DB 往返曾约 500ms+，因此采用以下策略；2026-10 正式系统已迁至本机，这些数值保留为历史基线，当前运行方式见 §7 与文末「本机迁移后的运行与备份」：
- **启动预热**：`warmup_pool()` 在 FastAPI startup 事件中预建连接，避免首次请求冷启动
- **连接超时**：`connect_timeout=5s`、`read_timeout=10s`、`write_timeout=10s`
- **优先复用热连接**：`pool_pre_ping=True`、`pool_recycle=3600`、`pool_use_lifo=True`，避免正常页面浏览反复承担公网 MySQL 握手成本
- **认证突发缓存**：已认证用户缓存 30 秒；同一页面的并发 API 请求共享一次用户查询，登录成功后立即预热缓存
- **Dashboard 缓存**：30 秒内存缓存（`backend/app/cache.py`），写操作时自动清除
- **批量聚合**：刊期列表、Dashboard、订单列表、邮局投递均使用固定次数的批量查询，禁止随可见行数增长的 N+1 查询
- **订单页面合并**：订单行、总数和六个状态视图数量由一个请求、同一个数据库会话和同一份聚合上下文返回
- **响应压缩与计时**：大于 1 KB 的响应使用 GZip；API 返回 `Server-Timing`，超过 2 秒的请求写入 `app.performance` 慢请求日志

2026-08-11 的远程库复测中，刊期列表由 20 次 SQL 降为 3 次，订单列表由 9 次 SQL 和 7 个页面请求降为约 3 次 SQL 和 1 个页面请求，Dashboard 为 3 次 SQL。完整基线、接口约定和回归检查见 [性能优化记录](performance-optimization-2026-08.md)。公网 MySQL 冷连接仍可能超过 10 秒；如需稳定进入 1 秒级，应把应用和数据库部署到同一地域的内网，而不是继续增加应用层缓存掩盖网络延迟。

### 8.4 React + TypeScript
- 函数式组件 + Hooks
- 客户端路由（react-router-dom）
- 类型安全（TypeScript）
- 组件库（Ant Design）
- 页面组件通过 `React.lazy` 按路由拆包；TanStack Query 默认数据新鲜期为 60 秒、缓存回收期为 10 分钟，减少短时间往返页面时的重复读取
- ZTO-MF 单期页通过 `logisticsIssueState.ts` 显式区分 Query 的 loading / error / success-empty 状态：请求失败不得回退为 `[]` 后渲染业务空态。计划区使用「发货计划对账」，以确认报数中通合计为业务基准，按“确认报数 = 当前计划 + 已归因停发”计算未解释差异；`IssueAuditSnapshot.shipping_total` 继续作为不可变的确认时发货明细快照，只用于橙色漂移审计。确认流程仅在当前期不存在非固定计划时复制上一期明细，复制查询排除 `complaint_makeup` 和 `recurring_generated`，因此固定政府明细既不阻断初始化也不会跨期重复。实际区独立展示物理发货与核销；取得核销摘要后可区分「待录入运单 / 部分已发货 / 已完成发货核销 / 核销已完成 · 部分发货」。运单操作优先展示后端 `detail`，500 错误提示检查数据库迁移状态。
- 发行履约在 `AppLayout` 中使用统一的展开式树形导航：「邮局管理」直接展开投递明细、待续投、订报转投、邮局工单，「快递管理」直接展开发货计划、实际发货。两个父项共用同一段菜单生成逻辑与交互，不再为邮局替换整套侧栏；旧入口 `/business/fulfilment/postal` 保留并重定向至 `/post-delivery/deliveries`。选中态由 `findPostalFunction` / `findCourierFunction` 按深层路由映射，面包屑统一为“业务首页 / 发行履约 / 模块 / 子功能”。
- 快递管理的列表入口拆为 `/logistics/plans` 与 `/logistics/shipments`；列表页不再用内容区标签卡模拟导航。两页共用 `GET /api/analytics/overview?scope=periods`，服务层从正式刊历出发，在 SQL 中限定非休刊、期号非空及 `publish_date <= date.today()`；保留过去无 `Issue` 的【未创建】，不删除未来数据。前端按列表模式先确定展示行（实际发货额外要求 `detail_count > 0 || shipping_total > 0`），再生成年份选项、默认最新年份和统计，状态/搜索筛选后分页；两页均默认按年份、期号倒序，允许手动排序。列表 Query 显式区分 error 与 success-empty，接口失败不得显示为 0 期。
- `scope=workbench` 仍查询完整本年非休刊刊历以生成当天及未来的后续预告（出版日期正序），但返回的 `rows`、KPI、待办提醒、最近期数和本月最新更新只取已到出版日期的行。旧 `/recipients` 工作台与 `/business/fulfilment` 首页共用这一投影；前端不依赖浏览器时钟重复计算出版截止日。接口字段结构与计划/核销状态算法不变，缓存仍为 30 秒并在写操作后失效，无数据库迁移。
- 迁移 `f0a2c4e6b8d9` 为 `shipping_details` 增加 `actual_name / actual_phone / actual_address / actual_adjustment_reason / actual_adjusted_at`。这些字段只保存实际发货阶段的临时收件调整，空值表示沿用计划字段；实际调整不反向覆盖计划，清空或替换计划时必须保护已有实际历史。部署本版本必须执行 `alembic upgrade head`。
- 表格固定列使用 `fixed: 'end'` + `scroll={{ x: 'max-content' }}`，操作列固定在右侧
- 表格行 hover 使用不透明语义背景色（`var(--color-bg-subtle)`），避免固定列穿透问题
- 操作按钮使用图标 + Tooltip 替代文字按钮，节省空间

#### 前端设计系统与 Storybook
- `frontend/src/theme.tsx` 是 Ant Design token 与 CSS variables 的唯一主题入口；生产应用和 Storybook 均通过 `DesignSystemProvider` 使用同一套配置。
- 登录页使用 `Login.tsx` + `Login.css` 实现无边框全屏双栏布局，960px 以下切换为单栏；认证接口、表单校验、密码显隐和提交状态继续复用现有 Ant Design 与认证上下文。
- `frontend/src/components/UiPrimitives.tsx` 统一提供 `PageHeader`、`MetricCard`、`StatusPill`、`DrawerTitle` 和 `LargeStatusIcon`；对应 Story 位于 `UiPrimitives.stories.tsx`，业务页面优先复用这些模式。大号实色圆形状态徽标统一使用 `LargeStatusIcon`：内部线性图标固定为白色、30px、3.25px 圆角描边，覆盖成功、等待、异常和重新校验状态；`SuccessCheckIcon` 作为成功对号的兼容封装继续供订单创建成功提示使用。
- 印数管理各模块标题以“报数流程”为视觉基准，统一字号、字重、颜色和行高；次要文本及成功/警告状态文字使用主题中的高对比度语义色。
- 普通 DOM/CSS 使用 `var(--color-*)` 等语义变量；Canvas/ECharts 等不能直接消费 CSS 的渲染器通过 `theme.useToken()` 取得当前主题色。
- 所有 Ant Design `Modal` 在 `frontend/src/index.css` 统一复用“邮局工单”弹窗的遮罩、容器、标题、表单和操作栏样式；新增弹窗直接使用 `Modal`，仅在业务布局确有差异时添加局部类名。
- 所有 Ant Design `Drawer` 使用 `app-drawer-root` 共享结构化标题（图标 / 主副标题 / 状态）及固定底部操作栏，并遵循全站抽屉排版规范：只读抽屉页脚的「关闭 / 返回列表」按钮使用默认样式（主色按钮仅用于保存、确认、编辑等写操作），头部不与正文重复头像或主状态，地址与长备注不得无提示死截断。客户管理详情抽屉（`CustomerList.tsx`）采用顶部 3 列指标与常用收件地址摘要卡 + 紧凑订单卡片流（支持电话/地址一键复制、点击订单号跳转 `/orders/:id`、多地址仅在异地订单卡片内标出）；订报转投解析明细与校验问题抽屉使用列合并 + `scroll.x` 与地址 Tooltip；订单导入新增商品抽屉内的 `ProductForm` 采用容器自适应 Grid 避免 560px 窄抽屉溢出；财务结算详情抽屉采用响应式 1/2 列 `Descriptions`（外部单号与备注跨行、附件文件名限宽 + Tooltip）；邮局信息变更抽屉地址支持自然换行与 Tooltip 全文查看；订单导入详情保持 640px 紧凑分组布局。
- 报数编辑页 `ReportEditor.tsx` 使用分区卡片式表单：临时加印、完整报数类别与右侧实时汇总在同一工作区内联动；实际版数继续使用原生 `InputNumber` 编辑，保存、确认、作废、导出、删除和发货等既有业务流程不变。页面专属响应式样式位于 `ReportEditor.css`。
- Storybook 顶部工具栏可统一切换亮/暗主题、舒适/紧凑密度和圆润/克制圆角。新增或迁移业务页面时应补代表性 Story，并检查这些全局组合。
- 邮局投递明细的字号、控件高度和信息密度以“发行计划 → 印数管理”为基准；通用值应在 `theme.tsx`、共享组件或 `index.css` 中修改，Storybook 负责复用这些配置做预览验证，不作为独立样式源。当前交互稿保存在 `docs/preview/postal-*.html`。
- `ReportEditor.stories.tsx` 提供含全部 31 个可见项目、临时加印归属和中通校验数据的草稿态场景，用于核对完整页面而非精简占位稿。
- Storybook 的“应用框架 / 发行履约展开导航”场景覆盖邮局与快递的完整树形菜单，便于检查展开、选中和统一导航层级。
- 历史业务页面已按普通页、复杂详情页、图表页三类完成迁移；`frontend/src/pages` 不再保留直接色值，新页面继续复用上述语义变量或当前 Ant Design token。

### 8.5 安全性
- **JWT 认证**：所有业务路由均通过 `get_current_user` 依赖强制认证
- **管理员权限**：种子数据等管理接口通过 `require_admin` 限制
- 往期印数表导入支持 Office 加密 OOXML：后端使用 `msoffcrypto-tool` 在内存中解密，再交给 `openpyxl` 解析；上传密码只随本次请求使用，不落库、不写日志、不写入代码或配置。
- 环境变量管理（python-dotenv）
- SQL 注入防护（SQLAlchemy ORM）
- CORS 配置

### 8.6 中文本地化（i18n）
- 全局在 `frontend/src/bootstrap.tsx` 用 `DesignSystemProvider` 包裹应用；其内部通过 `<ConfigProvider locale={zhCN}>`（`antd/locale/zh_CN`）设置中文，并配合 `dayjs.locale('zh-cn')`，一次性将所有 Ant Design 内置文案中文化：Modal/Popconfirm 的「确定 / 取消」按钮、表格「暂无数据」空状态、分页、列筛选（搜索/重置）、排序提示、DatePicker 面板（含月份/星期）、Select「无匹配结果」、Upload「删除文件」、Form 默认校验提示等。
- **静态方法例外**：`Modal.confirm/.error/.warning/.info` 等静态调用在 antd v6 下不消费 `ConfigProvider` 上下文，其默认按钮仍为英文，需在调用处显式传 `okText`（必要时 `cancelText`）。
- **文案约定**：所有面向用户的文字一律中文，包括后端 `HTTPException.detail` 错误信息——它经 `err.response.data.detail` 在前端 toast 弹出，因此后端报错文案也用中文（f-string 占位符如 `{order_id}` 保持不变）。后端成功响应体的 `message` 字段仅供程序读取、不直接展示给用户，可保留英文（部分被测试断言）。

## 9. 常见问题

### Q1: 如何添加新的报数项目？
**A**: 在 `backend/app/seeds/report_templates.py` 中添加新模板，然后重新运行种子数据。

### Q2: 如何修改 Excel 导出格式？
**A**: 编辑 `backend/app/services/excel_service.py` 中的导出函数，或使用自定义模板。

### Q3: 数据库连接失败怎么办？
**A**: 检查 `.env` 文件配置，确保 MySQL 服务正在运行，用户有足够权限。

### Q4: 前端打包后无法访问 API？
**A**: 检查 `vite.config.ts` 中的 `base` 配置，确保与部署路径一致。

### Q5: 如何备份数据？
**A**: 在 `backend` 目录运行统一备份命令；归档同时包含数据库、`backend/uploads` 附件和 SHA-256 校验清单：

```bash
python -m scripts.backup --output /path/to/offsite-backups --keep 14
```

任务计划程序或 cron 每天调用一次即可。恢复演练前先校验归档：

```bash
python -m scripts.backup --verify /path/to/offsite-backups/zgjyb_YYYYMMDD_HHMMSS.zip
```

校验通过后，在**非生产库**解压并导入 `database.sql`，再把 `uploads/` 恢复到 `backend/uploads/`。至少每季度做一次完整恢复演练；备份目录必须位于另一块磁盘或远端存储，不能只留在应用服务器。

## 10. 未来扩展

- [x] 用户认证与权限管理
- [x] 操作日志记录
- [x] 往期数据导入（基于系统模板）
- [x] 订单管理 V1.1（手工创建、确认、作废、偏差跟踪；范围：**个人客户预付 + 同事赠阅**）
- [x] 订单管理 V1.2（active 状态明细就地编辑、多版本 allocation、订阅期限与套餐价）
- [x] 订单管理 V1.3 优先级 1：单订单按期手动预览 / 应用同步至 order_generated `shipping_details`
- [x] post-V1.3：电商订单导入（**CBJ 小程序 + 淘宝** Excel，上传按表头自动识别平台）+ 商品库（三段式命名，名称与匹配解耦）+ 活动标签/赠品 + **商学院按期发行量**（单期 + 订阅展开）（详见 §3.16；有赞等其它平台与 API 同步留待后续）
- [x] post-V1.3：渠道结算台账（应收/应付、结算/退报周期、结款、开票、多附件）
- [ ] post-V1.3：订单级财务对账（实付 / 应收 / 退款、欠款追踪、未付清筛选）
- [ ] post-V1.3：客户自助下单
- [ ] 数据统计与报表分析
- [ ] 自动发送邮件通知
- [ ] 移动端适配
- [ ] 多年度管理
- [ ] 历史数据对比
- [ ] 导入 Excel 数据
- [ ] 操作日志记录

### 订单原始交易（2026-09-10）

迁移 `a7c9e1f3b5d8` 新增 `order_sources`、`order_source_versions`、`order_source_links`、`order_source_events`。revision 对应原件版本，lock_version 控制编辑冲突。`GET /api/order-sources` 支持 search/pending/order_id/skip/limit；`GET /api/order-sources/{id}` 返回原件及版本。导入新增 retain/source_update 决策，通过 confirmed_source_updates 逐笔确认变化；订单与来源同事务写入，成功才消费会话。提交保留旧返回字段，增加 source_ids/retained_sources。

导入 preview / commit 捕获来源交易缺表、缺列错误（MySQL 1146 / 1054；SQLite 对应错误供回归验证），回滚并返回带中文迁移提示的 HTTP 503，不向响应暴露 SQL、业务参数或库名。连接失败及无关数据库异常不误报为来源迁移缺失。前端复用统一错误解析并保留页面错误提示；预览失败或运行中禁止确认旧预览，文件和批次设置保留以便重试。这里不自动迁移业务数据库，也不跳过来源写入。

确认导入仍是同步的整批原子事务。该请求单独使用 Axios `timeout: 0` 等待服务器结果，其他请求保留 120 秒超时；页面显示保存中并禁用重复提交。未收到响应的超时/网络错误显示“尚未收到导入结果”，引导核对订单及来源交易后重新预览，不自动重试。后端在 `db.commit()` 前提取返回所需的标量 ID，提交后不再访问已过期 ORM 对象，避免按订单数量新增 SELECT 或因回读失败将已保存的批次误报为 500；只有提交成功才消费预览会话。

### 来源关联接口

`GET /api/order-sources/{id}/candidates` 推荐最多100个当前有效订阅目标；`POST /{id}/link-preview` 校验金额和目标签名；`PUT /{id}/links` 管理员显式确认（version 乐观锁 + 写事务）。旧关联 active=0 留存。主单搜索使用原件子查询，在分页前去重；source_count 批量聚合，避免逐行查询。全局搜索新增 order_source 类型与命中 source_id。

### 来源费用及转投实现

管理员通过 `POST /api/order-sources/{id}/delivery-history-preview` 和 `POST /api/order-sources/{id}/delivery-history` 核实自首期中通周寄。`delivery-options.history_start_date` 表示可进入历史核对的首期日期。请求只接受已保存的关联 ID（`link_id`）、来源版本（`version`）、依据（`reason`）及确认字段。服务端按 `publication_schedule` 计算边界，排除休刊，并比对已建期日期。预览返回首期、历史截止期、系统关联实寄期数及下次排发日期。提交携带 `expected_state` 和 `history_confirmed=true`，锁内复核来源、目标、停发、台账、实寄期及后续发货冲突。普通转投和导入仍限未来。

补录沿用原目标 ID，`order_source_delivery_changes` 的 `from_target_id` 和 `to_target_id` 相同，保留发货外键，收件人替换链不追加自身。`previous_state` 记录原渠道、目标签名、版本及 `history_as_of` 和 `history_through_issue`。同一事务更新实际渠道和运费起始期，写来源事件 `delivery_history_confirmed` 和订单事件 `allocation_updated`。单笔与批量同步共享 `managed_delivery_targets`，按固定截止日期或期号跳过历史，即使日后补建期也保留原发货明细。实寄期数沿用订单关联、实寄判定和投诉补发排除规则。此变更复用已有字段。

**2026-10-29 运费关联与投递范围统一**：`order_source_arrangement_service` 在同一外层事务中完成关联与逐目标投递变更，任一步失败全部回滚。原 `SourceAllocationIn` / `ImportFeeAllocation` 兼容可选 `delivery`：`scope=full_period|from_issue`、中途起始期、邮局记录选择、人工确认和 `expected_state`。来源 `link-preview` 返回逐目标签名和投递预览；新增 `POST /api/order-import/sessions/{session_id}/fee-links/preview` 只读预览。导入关联仅保存带签名草稿，最终提交前重新核对正式刊期、目标、费用与邮局记录；支持同批尚未落库的订阅，不创建临时订单。

全订期取覆盖期内首个非休刊正式刊期；中途保留此前邮局段，前段截止使用前一个正式刊期，不能简单将期号减一。两者都只修改未来、未确认报数、无既有发货范围；原订期、份数、价格不重算。费用已退或待核时保留纯关联，不由费用状态推定投递。原同一交易内的商品投递识别核对仍沿用导入规则，此处针对独立运费关联。

`order_delivery_policy` 统一订单详情、快递同步、邮局待续投及履约进度的实际渠道。尚未确认转投或历史补录的邮局明细按原订阅处理，历史默认中通值给出差异提示；显式转投按目标链和有效刊期分段。新建邮局明细显式保存邮局目标渠道。响应新增 `resolved_shipping_channel`、`delivery_warning` 及有类型的 `delivery_segments`，前端显示全订期中通、转换顺序或分收件人履约。

本次复用已有表和审计，无新增 schema 或迁移，也不批量修复历史数据。`PostalDelivery` 的关联记录与续投缺口参与转投边界；订报转投的上传源版本、独立文件和模板不自动重写，出具给邮局的文件仍需按实际手续核对有效来源版本。

迁移 `b8d0f2a4c6e9` 新增 `order_source_delivery_changes`，来源增加 `finance_review_required`，关联增加 `refund_amount`。`GET /api/order-sources/financial-summary` 在 SQL 中按运费来源唯一汇总；传 order_id 时只用该主单的有效分配，退款或分配待核时合计为 null。原订阅来源不重复入账，也不自动创建付款、退款流水或发票。

`POST /{id}/refund-preview` 与 `PUT /{id}/refund` 核对累计退款、日期及精确目标分配；单目标自动归全额，多目标须明确金额。全退须等于付款，部分退款介于0与付款之间；正退款需实际日期。重新导入使原核对失效。所有写接口管理员权限并核对 version，失败回滚。

`GET /{id}/delivery-options?link_id` 读取订期内正式未来刊期。`POST /{id}/delivery-preview` 返回生效日、邮局截止、候选邮局记录及 expected_state；`POST /{id}/delivery` 必须提交状态签名和 postal_confirmed，重新核对来源、目标、刊期及邮局/发货范围后锁定来源和父订单，原子写入。

运费关联、转投预览及确认、撤回和邮局续投共用 `order_delivery_policy.refund_cutoffs`。按整单和明细的最早停发日限制可选刊期。预览签名纳入实际截止日期，恢复邮局时按该日期写入投递段。撤回若会恢复已停发的投递范围则返回 409。

转投在当前 allocation 中保留单目标替换链及前后期号边界，item.delivery_method 保留原商业产品属性。旧 postal 明细可能保留默认 zto 目标值，继续兼容；显式转投或历史补录确认的目标按实际渠道决定后续投递。邮局已开始的记录缩短截止，尚未开始且完全落入新中通范围的记录归档，原值留审计且可按条件撤回；恢复邮局时新建后续投递段且不重复计订阅金额。中通发货仍走现有同步流程。

转投、更正及发货同步写入共用父订单锁，写入前使用 MySQL 当前读重新读取目标与版本，避免 REPEATABLE READ 的旧快照覆盖其他操作。CI 的临时 MySQL 包含双事务目标变更测试；该测试在本地或非 CI 数据库环境跳过，不连接用户业务库。

`delivery-undo-preview` / `delivery-undo` 只撤回未来、无发货且未被后续修改的安排：新目标 suspended，新增邮局段归档，原记录不删除。普通订单编辑不能覆盖已转投明细的结构；更正走来源入口。有转投的进度批量读取刊期与目标，当期所有有效目标均完成才累计一期，邮局按出刊日、中通按实发；无转投记录继续使用旧口径。邮局待续投限制到目标生效段。

### 销售来源身份规则（2026-09-22）

`order_source_identity.py` 集中维护销售平台、店铺与已知别名，区分于 `entry_method`、邮局历史渠道和物流业务分类。手工创建、编辑与导入确认共享身份互斥锁：单进程使用 RLock，MySQL 额外由独立连接持有按库命名的 GET_LOCK，直到业务事务提交／回滚结束才释放。整批导入一次当前读锁定候选订单，不逐单查询去重。

来源查询与原件指纹比较兼容旧名称，原始版本 JSON 不重写；多重身份返回可操作冲突提示。未知历史平台保持可读取，已知平台的错误店铺组合在写入时返回 422。已有来源关联的交易身份不能通过普通订单编辑改成另一笔交易。

平台筛选通过同一 SQL 别名条件在分页前完成；列表及详情响应、补订期候选、门户统计和订单导出统一展示标准名称，读取不更新历史记录。前端 `salesSourceCatalog.json` 由 `scripts/generate_sales_sources.py` 从后端目录生成，回归测试执行 `--check` 防止漂移。

`GET /api/finance/postal-receipts/platforms` 返回标准平台和去重后的已有历史平台，供录入和筛选复用；查询缓存归属 `postalFinance`，既有写入失效会覆盖它。邮局原始渠道继续存储，已知别名按标准平台检索和展示。中通映射采用履约／计费业务属性，未知分类作为预览冲突阻断；销售来源保留在备注和关联订单，签约公司留空而不误用店铺。

### 销售来源存量修复

`backend/scripts/repair_order_sources.py` 调用 `order_source_repair_service.py`：只读预览包含身份规范化、重复组、下游计数和状态签名；执行要求管理员、逐组保留主单决定及原因。MySQL 与入口去重共享命名锁，在当前读锁定订单、来源、版本和下游后重新校验。重复单有财务／邮局／发货等下游时阻断；支持的订阅原件关联以旧关联失效＋新关联追加迁移，作废重复单并保留原件、履约和历史。

整个修复与三类审计同事务提交；`operation_logs.action=identity_repair` 保存 plan_id、请求签名及计数，用于幂等。该工具不需要 schema 迁移，也不在应用启动／Alembic 升级时自动执行。具体操作见 [修复说明](order-source-repair.md)。

预览可用 `--order-id` 限定范围，服务对应 `preview_repair(order_ids=...)`。范围按规范销售身份展开，锁定并签名同身份全部订单、原件及下游，包含后来新增的重复单；其他交易不参与规范化或作废。执行使用预览内 `scope_order_ids`，保留原有权限、冲突、幂等及下游保护。

### 本机迁移后的运行与备份（2026-10-12）

本机私密 `local-data/system-control.py` 串行协调 MySQL、应用和备份，文件锁防止重复启停；正常停止应用后备份，再正常停止 MySQL。备份只允许根 `.env` 与本地正式凭据一致且 host 为 loopback，拒绝连接云库。MySQL 8.4 dump 使用一致性事务；归档前后比较所有表内容指纹、附件集合和哈希，发生并发修改会重试，不能发布不一致快照。ZIP 校验 CRC、路径、成员集合、大小、SHA-256 和 SQL 完成标记，不自动清理旧归档。

MySQL 启动工具会检查残留的 PID、socket 和 socket lock：拒绝符号链接、无效 PID、仍存活的记录进程、运行中的 mysqld 及活跃或状态不明的端点；确认均已失效时，将这些运行标记移动到 `local-data/private/stale-mysql-runtime/` 保留后启动。不会删除或重建数据库数据目录。该修复覆盖异常退出后残留状态文件阻断下次启动的情况。

`cloud-backup.py` 使用 AES-256-GCM 和随机 nonce，上传前实际解密并核对主归档哈希及全部成员。密钥在内置盘独立私密目录，不包含在归档；密文暂存于内置盘 `~/FirstTryEncryptedBackups/cloud-ready/`，供极空间客户端单向自动上传至用户指定目录。禁用本地删除联动远端删除，排除隐藏临时文件。每次备份生成新文件，不覆盖历史密文。必须区分本机加密就绪、上传完成和远端回下载校验；本地指针不证明远端成功。Codex 每日任务不启动用户已停止的服务，也不执行迁移或修复业务数据。

### 本机发行系统升级（2026-12-15）

本机正式应用使用当日工作区的前后端。升级前完成数据库和附件备份校验，随后通过 Alembic 从 `e1f3a5b7c9d2` 应用 9 个迁移至 `e58f3c4d5a01`。升级前后原业务表既有列的内容指纹和附件哈希一致。重启后登录检查业务首页及五个业务中心，首页的三项查询均返回 HTTP 200。

后端运行期间会直接提供 `frontend/dist` 中的文件。若验证构建覆盖该目录，新页面可能在旧后端上请求尚未注册的接口，提示 `API route not found`。在 `frontend/` 验证构建时使用独立输出目录，例如 `npm run build -- --outDir ../local-data/verification/frontend-build`。排查时检查运行中服务的 `/openapi.json` 是否包含以下 GET 路由，再用登录账号核对页面。

- 经营摘要 `/api/operations/home`
- 续订提醒 `/api/subscription-reminders`
- 邮局待续投 `/api/postal/renewals/summary`

本机 `local-data/app-control.py` 在 macOS 上会等待子进程的完整命令行可读，核对启动时间、解释器路径与 Uvicorn 参数后登记进程，再检查服务就绪状态。已在运行时再次启动会沿用现有进程。该工具由本机单独维护，Git 忽略整个 `local-data/` 目录。

### 本机订单与财务联动更新（2026-12-16）

本机已启用双刊分摊、退款冲红、邮局续投、中通查重及跨页刷新修复。此次沿用 `e58f3c4d5a01`。在独立目录完成构建，备份原入口并保留旧静态资源，停止应用后原子替换入口，再启动后端。重启会清空内存中的导入预览，正在核对的批次需重新预览。

启动工具已核对数据库版本及应用就绪状态。静态文件与验证构建逐一匹配。登录后只读核对了首页与待续投明细、首页与财务工作台的待开金额，并从订单发票追溯到同笔订单的来源原件、分摊和订期。

### 本机历史履约补录发布（2026-12-17）

本机正式版本以 `b43a69d` 为基线，单独加入历史履约补录，沿用 `e58f3c4d5a01`。切换前已备份数据库和附件并校验归档，保留上一版应用和静态资源。重启后核对了前端入口、依赖、补录接口和正式订单页。

本机的 `local-data/app-control.py` 在存在 `local-data/deployments/active` 符号链接时，从其指向的同级发布目录加载后端、Alembic 迁移及 `frontend/dist`。解释器和进程管理仍使用原位置，发布目录中的配置和附件引用本机原件。启动时核对正式库版本与所选发布目录的迁移版本。未设置该链接时使用工作区。

下次发布或回退先核对目标目录、数据库兼容性及备份，停应用后原子切换链接，再按原方式启动并核对页面和接口。若切回工作区，停应用后移开该链接。工作区构建和重启本身不会更新已选中的发布包。办理过补录后，后续版本需保留历史排发保护。

### 本机邮局转投发布（2026-12-18）

在历史履约补录版上独立发布 PR #230 和 #231，沿用 `e58f3c4d5a01`。备份后切换发布目录，核对实际止月、分订、已有台账和末刊日期，创建首批待确认版本。该次发布未包含新单 12 月自动拆段和个人待办。后续以最新发布记录和当前目录为准。

### 本机统一发布（2026-12-18）

主干 `d85b5bbd`（PR #233）与发布包源码一致。发布目录取自合并前验证过的工作树，目录后缀 `4e7397f`。构建后比对了前端资源、后端及迁移文件。原发布目录与旧静态资源留存。保留现有配置和附件引用。下一次检查版本时先查 `local-data/deployments/active`。

正式库及附件已备份并核验归档。停应用后执行 Alembic 升级，依次经过 `f691e5ac2801` 到 `a173c0b68f42`。升级前后逐表核对既有业务内容指纹及附件清单，全部一致。切换发布目录后启动，核对版本、页面入口、鉴权及免提醒事项持久化。原邮局待确认版本仍待人工办理。

本次一起启用了 12 月新单自动拆段、独立个人待办与无截止日选项。旧版应用及迁移须配套使用，已有待办时按[个人待办降级条件](#个人待办2026-12-17)处理。

### 订单按刊期起投（2026-09-22）

- 迁移 `c9e1f3a5b7d0` 为 `order_items` 增加可空 `coverage_start_mode`（month/issue/date）和 `coverage_start_issue`。不回填历史行，不修改历史日期或金额；降级只删除新增字段。
- `coverage_start_date / coverage_end_date` 仍是履约权威范围。前端期限与起投方式独立，显式选择的日期不再被定价预览覆写；旧客户端未传起投方式时保留原有新建套餐定价路径。编辑已有订单不自动重算套餐价。
- 刊期选择复用 `/api/schedule/years` 和 `/api/schedule?year=...`；仅中国经营报订阅、续订开放。保存时 `validate_start_selection` 锁定并重查唯一非休刊正式刊期，日期不一致返回 409，无效刊期返回 422。
- `POST /api/orders/coverage-preview` 接收实际起止日期，返回 `first_issue`、`last_issue`、`expected_issue_count`、`schedule_incomplete`，不修改任何订单。刊期表不完整仅影响预览提示，不截短合同日期。
- `PUT /api/orders/{id}` 可传 `items_update`（结构同明细更新端点），基础资料、明细和事件流在同一事务中提交。`PUT /api/orders/{id}/items` 支持草稿；已生效订单仍要求 `effective_from_issue`。草稿保留初始 allocation；已生效订单沿用原有版本变更、来源及转投保护。日期调整如果排除非孤立的已关联发货刊期，则 409 阻断。
- 编辑页重新打开优先使用已存起投模式；旧数据没有模式时按实际日期回显，避免舍入。日期、模式和起投刊期变更写入 `item_modified` 事件；订单详情同步展示起投方式。

### 机构渠道需求一期（2026-10-16）

- Alembic `d0e2f4a6b8c1` 新增 `channel_demand_profiles / channel_demands / channel_demand_lines / channel_demand_attachments / channel_demand_adoptions`。升级仅按已知旧档案建立稳定 `partner_id` 映射，不改旧名称、旧报数、旧发货或金额；降级直接按依赖顺序删除新增表。机构与合同删除检查新增需求引用，未使用的机构映射可随档案删除。
- `/api/channel-demands` 提供数据库分页列表、选项、创建／保存草稿、人工确认、更正版本、原件上传／鉴权下载、逐期追溯、年度价格，以及 `/print/{issue_id}` 预览和 `/apply` 采用。仅管理员可写入及下载原件。`channel_demand_service.py` 在同一事务写入业务数据和 `operation_logs`。
- 原件使用通用附件服务和既有渠道 OCR 解析器，内容去重；建议、警告与原文独立保留，不自动创建需求行。上传递增单据版本；确认明确提交当前版本和 `reviewed=true`，附件记录人工核对版本。更正复制原件引用，原有效单在新版本确认后才标为 superseded。跨期更正允许保持锁定行的日期、数量、状态和单价完全不变，仅修改未锁定行；追溯用递归版本链查找实际采用来源，保留旧采用快照。
- 明细依据 `publication_schedule` 校验完整分项；成都年度价格要求已提交的年度刊期确认记录且数量一致，保存价格与刊期指纹，确认再验证。整数数量区分 null / 0 / 明确不订。单据乐观版本与 MySQL 当前读行锁保护保存、确认和重复基础需求；价格及正式刊期变化返回 409，不猜测。
- 印数预览按渠道／分项聚合有效需求并保留来源版本，指纹同时覆盖当前报数、需求、旧来源冲突与锁定状态。采用在锁定刊期后重新当前读校验，原子替换项目并记录来源快照、采用请求 token；重复相同请求返回当前采用结果，不累加、不重复审计。报数确认同时验证待定项、需求版本和数量偏移；原始来源反向写入也检查采用记录，阻止双重贡献。
- 前端 `/orders/channel-demands[/new|/:id]` 懒加载，入口在订单管理。复用 Ant Design、主题变量和 TanStack Query；写入失效需求域，采用还刷新报数、刊期、总览与追溯。印数预览先保存当前编辑，采用后同步编辑态和自动保存引用，防止旧本地数值回写。
- 第一阶段只记录需求与印数引用，不生成销售订单、履约目标、发货、结算、收款或发票。旧来源到新需求的切换必须单独核对，不能绕过冲突保护。

验证边界：已在独立临时 MySQL 完成空库完整 `alembic upgrade head`、新增迁移 downgrade／upgrade，以及使用 ORM 合成库验证过期快照重复确认与印数采用。完整历史迁移虽能执行，但空库 `issues` 缺少当前 ORM 的 `page_count` 列，这是本次检查发现的既有迁移缺口；开发隔离验证阶段未连接或修复正式库。该历史缺口由后续迁移 `92fa84d6cb31` 补齐。

2026-10-16 经用户授权，机构渠道需求一期已部署至本机正式系统，正式库从 `c9e1f3a5b7d0` 升至 `d0e2f4a6b8c1`；升级前核实正式库已有 `issues.page_count`，本次无需修复该字段。升级前后备份、原有业务表与附件一致性及正式只读接口／页面验证见 [实施记录](channel-demand-progress.md#本机正式部署2026-10-16用户授权后)。

### 阶段 3：邮局坑位、库存补发和退报款 API

- 唯一迁移 `d0e2f4a6b8c1 → e1f3a5b7c9d2`：为 `postal_delivery` 增加坑位状态、停发期号与日期、交接来源与分段类型；为补发任务增加可空退款关联、责任归属与免运费标记，同步发货明细；为 `partners` 增加 `has_return_business`，仅开启成都杂志铺、北京报零、广州日报的现存匹配档案；新增 `channel_return_receipts`。若已产生无投诉关联的退款补发任务，旧结构不能表达其历史，降级会在执行 DDL 前拒绝，避免静默删除。SQLite 阶段 3 往返从 `d0e2f4a6b8c1` 等价夹具验证；完整历史从空库只在独立 MySQL 验证（旧 SQLite 链首个迁移包含不兼容的 `DEFAULT now()`）。
- `GET /api/postal/deliveries?slot_status=...` 与详情返回 `slot_status`（`normal`、`pending_replacement`、`gift_kept`、`replaced`）、`vacated_from_issue`、`vacated_from_date`、`replaced_from_delivery_id`、`segment_kind`（`formal`、`replacement_handover`）。停止订单履约与坑位标记同事务；不删除邮局台账。重传同批次保护不可恢复状态，返回 `skipped_protected`、`warnings`。
- 管理员 `POST /api/postal/deliveries/{id}/mark-gift-kept` 仅接受待顶替台账。`POST /api/postal/deliveries/{id}/replace` 必填 `recipient_name`、`handover_start_date`；可选收件信息、`copies`、`new_order_id` / `new_order_item_id` / `new_fulfillment_target_id`、`external_order_no`、`handover_end_date`、`notes`。同时给出 `formal_start_date`、`formal_end_date` 时登记连续双段；省略交接截止时，双段在正式段前一天衔接，且不能超出旧坑位。响应 `{original, created}`；状态冲突返回 409。
- `GET /api/postal/renewals` 每行新增 `has_period_mismatch`。续投生成与换人顶替写入默认不接受不一致日期；以 `409 detail.message` 和 `entitlement_*_date` / `proposed_*_date` 返回两套日期（续投批量放在 `detail.rows`）。人工确认后重试，传 `confirm_period_mismatch: true`。新订期保持不变。
- `POST /api/orders/{id}/refund` 保持旧 `order_item_id`，可改传 `item_ids`，二者互斥。多明细只记一笔财务退款，额外停发范围由同事务退款事件持久化。可附 `makeup:{issue_numbers,copies,recipient_name,recipient_phone?,recipient_address,responsibility?,notes?}`。沿用投诉补发已建刊期校验，任一失败全部回滚。补发任务 `complaint_id`、`refund_id` 可空，`responsibility` 为 `zto` / `non_zto`（默认），`freight_exempt` 由责任派生。已实寄明细由本期库存台账计入出库。
- `GET /api/shipping/makeup-freight-reconciliation`（`shipping_details.py`）支持 `start_date`、`end_date`（按实发日，未发按登记日，闭区间）、`responsibility`、`page`、`page_size`，返回 `{rows,total,summary}`；汇总统计筛选后的总条数、份数、免运费和正常计费条数及份数，不受分页影响。历史未标责补发行按默认非中通口径。发货 Excel 仅在「投诉补发」工作表追加「责任归属」「运费结算标识」。
- `/api/partners` 增读写 `has_return_business`。`GET /api/finance/channel-returns` 可按 `partner_id`、到账 `date_from` / `date_to` 及 `page`、`page_size` 查询，返回 `{rows,total,total_amount}`；金额为 Decimal 字符串。管理员 `POST` 必填 `partner_id`、`amount > 0`、`received_date`，关联 `settlement_id` 如填须同一机构，未开启返回 400；`DELETE /{id}` 删除误录。写入与审计同事务，只触及退报款实收账，不更改发票、冲红工作台、订单收款或结算金额。

## 发行系统第三阶段 · 单期发行核对（2026-12-15）

升级链为 `92fa84d6cb31 → c36d1a2b3e01 → c36d1a2b3e02 → c36d1a2b3e03`。分别新增 `channel_delivery_events`、`issue_inventory_movements` 和 `circulation_records`。旧报数、运单和已确认调整直接按原凭证读取。降级依次删除三张新表，含第三阶段核对记录，上线和回退前须备份。含上述凭证或转库核销的期数受删除保护。

前端路由为 `/circulation/:issueId?`。按期号入口通过 `GET /api/issues?issue_number=N` 精确解析内部 ID。切期按 ID 重建工作台。查询共用 `appQueryKeys.circulation(issueId)`，订单、报数、渠道、邮局、合寄和发货变动会刷新相关投影。工作台各接口均要求登录，写入与渠道操作预览要求管理员。

| 接口（前缀 `/api/issues/{issue_id}`） | 用途 |
|---|---|
| `GET /circulation` | 核对五项数量、报数、库存、零售实销、邮局应投及发行分类，返回分项来源和核对令牌 |
| `POST /circulation` | 按来源 `key` 与 `token` 登记原始需求、实印、直接交付、分类拆分或差异说明，返回凭证 ID |
| `GET /channel-delivery` | 读取渠道分项、凭证、退报、结算量和调整执行，备选中通明细仅管理员可见 |
| `POST /channel-delivery/preview`、`POST /channel-delivery/apply` | 预览后以原请求和令牌确认。按原发期与实际业务日期记账，撤销记录指向原事件 |
| `GET /inventory`、`POST /inventory` | 查询两库流水和余额，按版本及操作前余额登记。直入更正按 `correction_of` 关联前一版本并记净差额 |

`circulation_service` 按已采用快照及报数分项核对需求。草稿显示已确认需求，待定数量保留空值。实印采用独立凭证。使用 `PRINT_TOTAL_EXCLUDED_SUBS`、`valid_shipping_plan_row` 和 `physical_shipped_quantity` 复用报数与运单口径。已关联中通明细在渠道中计入一次。广州零售与订阅的合并关联共用一条实寄，实寄不足时退回逐明细核对。渠道排发受全期缺口约束，已关联计划受编辑、删除、净额转移和整批替换保护。

`circulation_classification` 批量读取订单、投递段与赠阅依据。中通按实寄分类，邮局按出版日的台账拆分交付凭证，已取消明细单列排除。电商自动延长订期时在明细备注保留「促销赠期N个月」，仅当标准订期、赠期长度和日期边界一致时自动认定。用途拆分的总量必须等于可归类交付。工作台差额为实印减交付、印厂直入和转库入库。库存自动变动取转库核销及补发实寄，人工流水按期、库房、版本唯一。

写事务锁定期数后复核原始凭证和版本。发行、渠道确认使用独立于鉴权读取的会话，库存用锁定读核对余额。过期请求返回 409。原样重放按版本或令牌去重，业务和操作日志同事务写入。分类关联的来源发生变化后提示核对并保留上一版说明。

## 发行系统第二阶段 · 订单、订期与售后（2026-12-14）

- `invalidateOrderDomain` 与 `invalidatePostalChangeDomain` 按 `customerQueryKeys.all` 刷新客户总数、各页搜索结果和新旧收报人详情，并刷新来源交易的综合收款和运费关联候选。订单写入同时刷新经营统计和全局搜索。订单、发票及物流写入刷新工作台最近操作，按期物流变更同步刷新操作记录。客户抽屉只保存姓名和电话，代表地址从当前查询结果读取，查询确认无履约明细时清除旧址及复制按钮。
- 订单中通同步和批量排发只选 `cbj` 纸刊。`shipping_plan.eligible_shipping_item` 同时约束计划查询和实际发货，历史已取消明细按履约方案截止期识别旧计划。同步、换址、缩短订期与进度统计按 `shipping_plan.shipping_item_id()` 识别同订单的明细，直接关联优先，旧行可从履约目标回溯。同期同目标多条记录或旧版本仍有有效计划时，预览提示冲突。移除明细复用 `order_action_service.shipping_stop` 锁定生效期起的计划和待合寄记录，已实寄或已关联渠道则阻断。`item_removed` 记录作废的发货明细 ID。
- `GET /api/subscription-reminders` 供登录用户查询，支持 `as_of`、`window=all|0-30|31-60`、`status=outstanding|pending|partial|review|renewed`、`search`、`skip` 和 `limit`。默认北京时间当日。服务先按有效付费订阅或续订明细及首末刊期解析有效目标和换址版本，按姓名、完整电话、刊物和介质匹配独立订单。日期直接衔接或周报有正式连续刊期证据才可抵扣。按目标份数分配后再搜索、筛选及分页。同一份续订只抵扣一次。汇总应用搜索条件，`due_30`、`due_60` 分别为 0–30、31–60 天，`outstanding_30`、`outstanding_60` 为两档累计待跟进数。
- `GET /api/postal/renewals/summary?target_month=YYYY-MM` 和待续投明细共用 `postal_renewal_service`。生成时锁定来源订单、目标及投递段，重新检查停发上限、已覆盖区间、目标版本和份数。已有投递段会截短拟补的缺口，同月换版金额及旧版台账重叠等情况返回 `needs_link` 与 `review_reason`。下一年度已有换址工单按生效日期承接。两类提醒分别由订单域和邮局域刷新。
- `postal_overlap_service` 按姓名、联系方式、投递区间、平台和刊物批量筛查无来源号且未绑定的投递记录。续投列表与提交共用 `needs_link`，停止履约操作在 `warnings` 提示并在事件记录 `unlinked_postal_review_ids`。促销延长期疑似匹配的应投份数归 `pending`，正式关联后按原规则计算。订单和台账均保留原来源。
- `GET /api/postal/deliveries?search=...` 在汇总和分页前按 `delivery_recipients` 解析已应用的工单及续投承接的换址，编号和来源单号独立匹配。
- 管理员调用 `POST /api/orders/{id}/refund/preview`、`cancel/preview` 或 `void/preview`，请求体与对应正式操作一致。返回 `OrderActionPreview`，含收退款及发票测算、受影响的明细及数量、待顶替记录、补发及责任。提交时携带 `preview_token`，批量作废传按订单 ID 索引的 `preview_tokens`。服务在行锁内重算，数据或内容变化返回 409。旧调用仍可省略校验值，旧中通直调可指定尚未录入年历的未来期号。新界面预览要求停发期可核对。部分实寄的剩余停发量由 `order_stop` 调整核销，发货、包裹与运单写入共用停发检查。
- `GET /api/orders/{id}/events` 在读取时合并订单及邮局审计、实际寄出、邮局投递段和开票记录。以 `stream_id` 区分来源和包裹分摊，寄出使用实际寄件快照，投递段来自当前台账，开票和冲红来自现存登记。展示订单详情时用 `effective_invoicable_amount` 与 `required_red_reversal_amount` 核对当前额度及剩余差额。中通换址保留版本链，已排未寄的系统明细按生效期重绑，手改、合寄或实寄冲突时阻断。
- 兼容迁移 `f2a4b6c8d0e3 → 92fa84d6cb31` 逐项检查既有结构。补缺 `issues.page_count`（默认 24）、`report_revisions`、`temp_print_details`，允许休刊行的 `publication_schedule.issue_number` 为空。保留原库唯一键。旧应用也依赖这些表和字段，降级只回退修订号，保留已登记的版数、休刊行、修订和加印历史。

## 发行系统第四阶段 · 财务对账与票款流水（2026-12-15）

### 迁移与数据保留

依次应用 `d47e2b3c4f01`、`d47e2b3c4f02`、`d47e2b3c4f03`。新增 `channel_billing_batches`、`channel_billing_lines`、`settlement_ledger_entries`、`order_cash_adjustments` 四张表，以及 `payment_collections.request_id` 和 `refunds.commercial_status_before`。历史已结正金额按单迁为一笔结转，已开且有票日的发票迁为历史发票流水。只有附件的单据在详情补登记。升级前备份库和附件。降回 `c36d1a2b3e03` 会移除上述快照、逐笔明细、更正历史及新增字段，原业务表仍保留累计值，恢复逐笔历史需使用备份。

### 对账来源与汇总

- `GET /api/finance-overview` 按 `entity_code`、`kind`、`task`、`q`、`date_from/date_to` 筛选，返回 `summary` 及 `page/page_size` 指向的单据。订单发票、运费分配先按来源聚合，再与结算单、退报实收合并。汇总采用与分页前相同的条件。分主体查询可选 `press`、`media`、`pending`。独立运费按唯一来源计，订阅原件单独随订单核算。重复或退款金额无法确认时保留待核行。邮局历史回款单独查询。
- 订单的 `outstanding_amount` 统一供详情、列表、排序和未付清筛选使用。取消、全退、作废欠款为零。其他订单按每单应收减累计实收取非负数。原有实收按实际退款计算净收。退报款仅进入实收，`GET /api/finance/channel-returns` 增加精确 `receipt_id` 过滤。
- `GET /api/channel-billing/partners` 和 `GET /api/channel-billing/sources` 选择机构及期间。自然月份、季度、半年取决于渠道，实物退报按业务日期记负数。历史分项归属需人工确认。每条来源保存原期、交付事件、发货明细和数量，按已分配数量计算可用量。
- 管理员 `POST /api/channel-billing/preview` 核实金额和原单，`POST /api/channel-billing/apply` 带原请求、摘要令牌和人工确认标记，取得行锁后复核再保存。重复确认相同预览复用批次。广州季度、成都半年按机构及期间唯一，广州两单同事务关联。已引用的刊期和结算单受删除保护。`GET /api/channel-billing` 分页返回批次，`GET /api/channel-billing/{id}` 对比来源快照、当前值和新增来源。

### 票款并发与审计

- 结算新端点要求 `request_id`，可同时校验原单已结额、应结额、主体及方向。单据加锁后校验载荷、凭据号、当笔可付余额及一单一张有效票。更正提交 `replaces_id`、`reason`，同事务作废原笔并写入新笔，可复用原凭证。操作写入 `operation_logs`。已关联批次的原单保护来源和金额，广州双单主体固定为营报传媒。
- 订单收款按订单和请求号去重，兼容原有无请求号客户端。管理员 `POST /api/orders/{id}/cash-adjustments` 提交 `kind=payment|refund`、`entry_id`、`expected_version`、`amount`、`reason`。首版为 0，金额为 0 表示作废。订单及原始流水加锁，按金额差额调整实收或已退，验算净收及全退边界，原停发和补发凭证继续有效。原始金额保留在 `amount`，详情内 `adjustments` 按版本递增，最后一版的 `amount_after` 是有效金额。更正与操作日志、订单事件同事务提交。
- 订单正票创建和编辑按订单、发票顺序锁定并重新读取金额。发票和附件新增、修改、删除均写操作审计。前端跨页刷新集中在 `api/invalidation.ts`，渠道对账和应收应付使用 `channel-billing`、`finance-overview` 查询前缀。退报款仅刷新实收账和总览。

## 发行系统第五阶段 · 中通账单（2026-12-15）

### 迁移与快照

`e58f3c4d5a01` 接在 `d47e2b3c4f03` 后。新增刊重 `zto_issue_weights`、月批次 `zto_bill_batches`、原件 `zto_bill_documents` 和明细 `zto_bill_lines`。两张实发表 `shipping_packages`、`shipping_details` 增加实发时间和运单号索引。升级前备份数据库及附件。降级会移除四张表及新增索引，恢复月结来源及核实记录需使用备份。

- 月份唯一，`version` 用于并发校验，`revision` 指向当前核算明细，`file_version` 指向原件组。替换和重新计算保留旧版。按月锁定后更新，文件写入失败时回滚并清理本次新增文件。原件存于 `backend/uploads/zto-billing/`，数据库存路径和 SHA-256。确认及管理员下载核验摘要。
- `zto_bill_parser` 校验模板、精度、公式缓存和合计，提取省份、刊物线索等核算字段。分段标题日期单独标记。`zto_freight_service` 按实发范围加账上运单批量取包裹、合寄分摊和旧实发，不重复计入包裹回填的发货摘要。按实发日选择 `TARIFFS` 中已生效的版本。首版 `ZTO-v1` 作为现有历史基准，后续调价按生效日追加。金额用 Decimal，核算快照保留资费、份数、克重及差异。
- `zto_billing_close` 再读来源并比对逐行快照，核验重复收费、责任扣减和已有应付。正向净收费运单号及已结原件摘要以唯一键兜底。各刊正额关联或新增 `channel_settlements` 应付，主体 `press`。票款沿用结算流水；关联单据的主体、结算依据和删除受保护。结算列表和详情返回 `zto_month` 与 `zto_publication`。

### 接口与刷新

前缀为 `/api/zto-billing/{month}`，账期格式 `YYYY-MM`。登录用户可用 GET 查询月度数据、`/weights` 精确查询刊重、`/export` 导出脱敏表。查询支持 `status`、`publication`、`tracking_no`、`page` 与 `page_size`。汇总覆盖当前版本全月，导出按筛选取所有页。管理员使用 `GET /files/{index}` 下载原件，序号从 0 开始。

- 管理员 `PUT /weights` 按刊物与期号、独立版本更新克重。`POST /upload` 接收 multipart 多值 `files`、`partner_id`、`version` 与替换原因 `reason`，首次版本为 0。相同原件重试复用草稿。
- `POST /refresh` 重新核算，依据相同的处理结果沿用。`POST /lines/{line_id}/review` 接收版本、处理方式、最终金额、开票刊物、成本归属与说明。`POST /confirm` 接收版本、两刊待关联单据 ID 和必要的账期核实说明。相同确认重试复用结果，过期版本返回 409。核实、更正和确认写入 `operation_logs`。
- 前端入口 `/finance?tab=zto-billing&month=YYYY-MM`。查询前缀 `zto-billing`，月结后刷新结算列表、单据、财务汇总和审计，运单、补发与结算变动联动刷新工作台。

## 发行系统第六阶段 · 经营分析（2026-12-15）

### 只读接口

- `GET /api/operations/home` 按上海日期读取已到出版日的最近确认或导出期、全账期 `FinanceSummary` 及中通未确认批次和待核实行数。缺确认期时 `issue` 为 `null`。订阅与邮局继续使用原提醒接口。
- `GET /api/operations` 支持互斥的 `issue_id`、`month=YYYY-MM`、`year=YYYY`，默认上海当前月。参数冲突返回 422，刊期缺失返回 404，草稿返回 409。可选 `channel` 和 `entity_code` 仅筛选金额。响应包含 `circulation`、`finance` 和 `cost`。两个接口均需登录，复用现有表。
- `GET /api/finance-overview` 支持 `channel`、`issue_id` 和 `allocation_pending`。按期默认查询已归属单据，`allocation_pending=true` 需指定期次，返回单独列示的待分摊整单。月年下钻传 `date_from` 和 `date_to`。前端首页和 `/operations` 共用查询前缀 `operations`，随报数、渠道、订单、邮局、发货、库存、发票、结算、退报款和中通月结变动刷新。

### 汇总与归属

- `operating_circulation` 通过 `iter_circulation` 按所选出版日期批量读取凭证，逐期复用工作台的交付、分类、库存与人工处理结果。需求、实印及未核对印数缺一期则合计为 `null`。渠道结算和邮发交付按已知数小计，退报率按总退报量除以零售毛发行量计算。
- `operating_finance` 与 `finance_overview_service.finance_queries` 共用单据、净收及票款表达式。按渠道、主体和归属状态在数据库分组，年度一次查询增加月份维度并补齐空月。按期查询按付费明细、有效运费分摊、渠道批次和中通开票刊物关联应付。缺乏唯一归属的相关整单进入 `unallocated`。经营金额按单据业务日选取当前累计额，首页覆盖全部业务日期。
- `operating_cost` 读取中通当前 `revision` 的实发快照。按批次与运单分组，缺运单时逐行隔离。单期通过 SQLite `json_each` 或 MySQL `JSON_CONTAINS` 匹配包裹内容，同号扣项继承实物期次。已确认批次按 `cost_publication` 汇总 `final_amount`。只有单期单刊、份数为正、实发月一致且同号归属相符的包裹进入每份净运费，按总净额除以总份数，用 Decimal 四舍五入至四位小数。广州服务费由 `fee_settlement_id` 独立取一次应付额。单期共用金额列入 `shared_amount`，已核实金额 `verified_amount` 缺凭证时为 `null`。
