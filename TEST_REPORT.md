# ManicTime MCP 测试报告

## 0.2.1 标题排除验证

- 全套测试 70 项通过，隔离账户因缺少默认数据库跳过 1 项。在实际 Windows 用户环境补跑默认路径测试通过，共 71 项。
- 合成数据验证应用名精确匹配、子域名边界、真实域名优先、无域名时的标题后缀推断、列表格式校验。时间线、搜索、日报、浏览器摘要、标题排名和交叉统计均验证了隐藏与保留两类样例。
- 在 EXE 集成测试中修改临时配置并重新启动，验证被排除应用仍返回应用名，标题字段消失。无法识别来源的浏览器标题不保证命中网站排除规则。

## 0.2.0 验证记录（2026-12-25）

- 通过 `uv run --offline --no-sync --cache-dir tmp/uv-cache python -m pytest -q --basetemp=tmp/pytest-local` 运行全套测试，65 项通过，1 项因隔离账户无默认数据库而跳过。在实际 Windows 用户环境单独复测 `tests/test_exe_integration.py::test_default_database_fallback_when_no_config` 通过。共 66 项。
- 源码与单文件 EXE 均通过 stdio 客户端验证 12 个工具。新增用例涵盖同类标签重叠、跨类混合、自动标签不计入正式标签、离开时间裁剪、跨小时、标题开关、敏感应用、域名优先和标题过滤。
- 通过独立客户端调用打包后的程序，只读核对一个已结束的真实自然日。日报五类秒数、24 小时分布、按标签集合交叉统计合计均与原时间汇总一致。未标记秒数与正式标签覆盖率一致，浏览器总秒数与独立浏览器汇总一致。未保存个人明细。
- 本轮未验证运行中的 Codex 会话热更新、ManicTime 界面逐项对照、全年新工具性能或自动标签规则的存储机制。下方为旧版历史记录。

## 0.1.0 历史记录

- 测试日期：2026-12-25
- 测试对象：`ManicTime MCP` 0.1.0（源码模式与 `dist\ManicTimeMCP.exe`）
- 测试平台：Windows 11 Pro for Workstations 10.0.26300（x64），本机 ManicTime 2025.1.1.0
- 结论：自动化测试 61 项全部通过；真实数据库只读验证通过；ManicTime 界面显示值核对与第三方 AI 客户端实际接入**未验证**（见第 7 节）。

## 1. 环境与依赖版本

| 组件 | 版本 |
|---|---|
| Python（项目 `.venv`） | 3.12.8 |
| uv | 0.12.17 |
| fastmcp | 4.2.11 |
| fastmcp-slim | 4.2.11 |
| mcp | 2.4.1 |
| pydantic | 2.14.4 |
| starlette | 1.11.2 |
| uvicorn | 0.58.0 |
| anyio | 4.16.0 |
| PyInstaller | 6.22.3 |
| pytest | 9.2.0 |

完整传递依赖及精确版本见仓库根目录 `uv.lock`（1079 行）。数据库访问使用 Python 标准库 `sqlite3`、`tomllib`，未引入其他运行时依赖。

## 2. 交付物与打包结果

| 项目 | 值 |
|---|---|
| EXE 路径 | `E:\OTHERS\Python\MancTimeMCP\dist\ManicTimeMCP.exe` |
| 打包方式 | PyInstaller `--onefile --console`（保留标准输入输出，未使用 windowed/noconsole） |
| 文件大小 | 29,793,181 字节 |
| SHA-256 | `b08920029b12f1a9c94db54057596caa1f4512eaf5900d34d0b0eaaa611bb64f` |
| 打包命令 | `uv run --no-sync pyinstaller --noconfirm --clean --onefile --console --name ManicTimeMCP --paths src --distpath dist --workpath build/pyinstaller --specpath build src/manctimemcp/__main__.py` |

`dist/`、`build/` 与 `*.exe` 已加入 `.gitignore`，EXE 作为本地交付物保留在工作区、不入库；`uv.lock` 已入库用于复现依赖。

## 3. 测试命令与通过情况

```powershell
uv run --no-sync pytest -q
# 61 passed in 28.79s
```

| 测试文件 | 用例数 | 覆盖重点 |
|---|---:|---|
| `tests/test_core.py` | 15 | 配置定位与类型校验、时间解析、自然桶边界、400 桶上限、未来桶排除、DST 检测、区间集合运算、域名/文件名/窗口标题脱敏、敏感应用识别、只读连接与写拒绝、歧义时间线 |
| `tests/test_fixed_cases.py` | 6 | 执行书第 7 节固定样例（活跃 3,000、离开 600、未覆盖 0；A/D/T 各 1,500；A 占比 50%）、时间线、搜索、窗口标题默认隐藏/显式开启 |
| `tests/test_boundaries.py` | 24 | 起止恰好相接不命中、跨午夜各 300 秒、跨年分桶之和等于总计、ReportId 动态变更、跨时间线重复 ActivityId、空分组、多标签有序组合、重复行并集、活跃/离开冲突、文档关联缺失/时间不一致/多应用、未知文档类型、未来与空日期、倒置与零时长、参数校验、分页无重复遗漏、缺失库不创建文件、错误结构、锁冲突、可选时间线/表缺失隔离、只读文件哈希不变、含空格中文路径、`get_data_range` |
| `tests/test_privacy.py` | 4 | URL 账号/令牌/参数过滤、完整路径清洗、私密路径、指令式标题、敏感应用隐藏且不参与搜索、中文/英文/`%`/`_`/单双引号字面搜索、多文档与多标签不复制父活动时长、响应不含关键词与敏感样例 |
| `tests/test_mcp_server.py` | 3 | 8 个工具名称/中文说明（输入、统计口径、隐私限制、适用场景）/只读注解/输入 Schema、内存客户端与真实 stdio 客户端（`python` 子进程）初始化、列举、调用全部工具、结构化错误、stdout 仅协议无杂音 |
| `tests/test_exe_integration.py` | 9 | EXE 在含空格中文路径 + 不同工作目录下调用全部工具、窗口标题配置开关、cwd 配置被忽略、EXE 同级无效配置启动失败、缺失数据库不建文件、默认路径回退、原始 JSON-RPC 协议与关闭 stdin 退出、空闲 1 秒无主动消息、双客户端并存与关闭一个后另一个仍可用、查询后不持有数据库连接（可取得排他锁）、响应与 stderr 日志不泄露敏感样例 |

未构建 EXE 时，`tests/test_exe_integration.py` 的 9 项会自动跳过（52 passed + 9 skipped）。

## 4. 验收用例对照

### 4.1 固定样例（合成数据）

| 检查项 | 预期 | 实测 |
|---|---|---|
| 活跃（09:00–10:00 裁剪后并集） | 3,000 秒 | 通过 |
| 离开 | 600 秒 | 通过 |
| 未覆盖 | 0 秒 | 通过 |
| 应用 A / 文档 D / 标签 T | 各 1,500 秒 | 通过 |
| A 占活跃时间比例（分母 `active_seconds_total`=3,000） | 0.5 | 通过 |
| 09:00 结束、10:00 开始的活动 | 不命中 | 通过 |
| 跨午夜 23:55–00:05 全程活跃 | 两天各 300 秒 | 通过 |

### 4.2 边界与集成

- ReportId 改为 11/12/13/14/15 后全部查询结果不变（动态解析 `Ar_Timeline.SchemaName`）。
- 跨时间线重复 ActivityId（应用与文档同时为 7）关联正确；缺失关联、时间不重叠、多应用关联均保留记录并标 `uncertain=true`，时长不扩大。
- 空分组归入 `(unknown application)` 并警告；多标签按 `DisplayOrder` 还原为有序组合；重复/重叠行按并集计秒；同一时段多标签组合不重复计秒并警告不可相加；未知文档类型不计入文件/网站。
- 空日期全计未覆盖并提示 `no_records`；未来日期不推断、`items=[]`、总计 0；当前未结束日统计截止 `effective_end` 并忽略区间内未来记录；倒置/零时长/时区偏移输入报 `invalid_argument`。
- 缺失数据库不创建空文件且错误信息不含路径；错误结构报 `database_unavailable`；空闲数据库被排他锁占用时有限等待后报 `database_locked`；只读连接对合成库的 `INSERT`/`CREATE TABLE` 被拒绝；真实库验证中只读使用 `mode=ro` + `PRAGMA query_only=ON`。
- 中文、空格、百分号、下划线、单双引号关键词均按字面子串匹配；URL 中 `token`/账号、完整路径、邮箱、Bearer/长令牌样例在响应与 EXE stderr 日志中均未出现；翻页无重复遗漏，`has_more`/`next_offset` 正确。
- 两个 EXE 实例同时运行并各自调用工具；关闭第二个后第一个仍可查询；关闭 stdin 后子进程自动退出（原始协议实测约 0.52 秒，退出码 0）；空闲 1 秒无主动 stdout 消息；查询结束后可立即对数据库取得排他锁（未持有连接）。
- 配置定位：EXE 同级 `config.toml` 生效；工作目录中的 `config.toml` 被忽略；EXE 同级无效配置以退出码 2 失败且 stdout 为空；无配置时回退默认数据库路径。
- 固定数据下分页连续翻页无重复、无遗漏（应用 30 项分 3 页、时间线 30 条分 3 页、搜索 25 条分 3 页）。

### 4.3 真实数据库只读验证

全程仅通过 `mode=ro` + `query_only=ON` 只读访问，未打开 `ManicTimeCore.db`、截图目录或活动指向的实际文件，未创建额外文件（目录中无新增 `-wal`/`-shm`）。

| 验证项 | 结果 |
|---|---|
| 默认路径（含空格）只读打开 | 通过 |
| 5 条时间线动态映射（Tags=1、ComputerUsage=2、Applications=3、Documents=4、AutoTags=5） | 通过；AutoTags 无活动 |
| 真实库默认路径回退（EXE 无配置） | `get_data_range` 返回 `ok=true`、5 条时间线条目 |
| 已结束日 2026-12-24 活跃时长 | 43,768 秒（与执行书复核值一致；74 条活跃记录逐条裁剪相加亦为 43,768 秒，区间并集与本工具结果一致） |
| 历史月份 2026-11 按日分桶之和与总计 | 30 个日桶的活跃/离开/未覆盖之和均等于总计 |
| 12 个月窗口 2025-12-25 至 2026-12-25 按月/按年分桶之和与总计 | 13 个月桶与 2 个年桶的活跃/离开/未覆盖之和均等于总计（首尾为自然月裁剪桶） |
| 8 个工具真实库执行 | 全部 `ok=true`；部分工具按预期返回敏感应用隐藏、标签组合可能重叠、证据可能重叠等警告 |
| 三个演示问题所需查询序列 | 均成功执行（只记录耗时/条数，不记录个人内容） |

**ManicTime 界面显示值对比**：未打开或操作 ManicTime 界面，**待核验**。数据库口径已与执行书提供的复核值核对一致；界面与数据库的自然日边界、离开判定及显示取整可能产生差值（若界面按整分钟取整或对离开采用不同判定），需人工在界面确认。

## 5. 性能实测（EXE，真实数据库只读）

测量环境：2026-12-25 本机运行中的 `ManicTimeReports.db`（约 281.6 MB），通过 EXE 与真实 stdio 客户端测量单次调用耗时与结构化 JSON 响应 UTF-8 字节数。结果为单次实测，随数据库大小、磁盘与机器状态变化，不作为硬性指标；自动化测试不断言时间。

**EXE 启动（进程启动 + initialize + tools/list）**：1.790 秒、1.741 秒、1.730 秒；中位数 **1.741 秒**（`--onefile` 解包开销）。

| 查询 | 耗时 | 响应大小 | 说明 |
|---|---:|---:|---|
| 日汇总 total（2026-12-24） | 43.9 ms | 455 B | 含首次打开数据库 |
| 日汇总 day（同日） | 5.4 ms | 453 B | 1 桶 |
| 应用排行（同日） | 55.2 ms | 2,034 B | 20 条 |
| 文档排行（同日） | 34.9 ms | 3,384 B | 20 条 |
| 标签汇总（同日） | 20.4 ms | 773 B | 5 条 |
| 活动时间线（同日） | 94.5 ms | 5,482 B | 20 条 |
| 搜索 `a`（同日） | 17.3 ms | 4,934 B | 20 条 |
| 月汇总 total（2026-11） | 8.4 ms | 463 B | 1 桶 |
| 月汇总 day（2026-11） | 10.9 ms | 4,508 B | 30 桶 |
| 12 个月 total | 83.8 ms | 469 B | 1 桶 |
| 12 个月 month | 56.3 ms | 2,192 B | 13 桶 |
| 12 个月 year | 48.4 ms | 611 B | 2 桶 |
| 12 个月应用排行 | 1,366.3 ms | 2,224 B | 20 条，扫描约 36.6 万条应用记录 |
| 12 个月文档排行 | 395.3 ms | 3,214 B | 20 条 |
| 12 个月标签汇总 | 355.8 ms | 1,174 B | 11 条 |
| 12 个月活动时间线 | 130.1 ms | 5,479 B | 20 条 |
| 12 个月搜索 `a` | 1,167.7 ms | 4,980 B | 20 条，常见单字符命中多 |
| 12 个月搜索 `角片` | 338.1 ms | 6,497 B | 20 条 |
| 上周/上上周应用排行 | 87.0 ms / 85.4 ms | 2,049 B / 2,078 B | 各 20 条 |
| `get_data_range` | 129.7 ms | 915 B | 首次调用 |

## 6. 测试设计与安全边界

- 所有自动化测试使用 `tests/synth.py` 生成的临时合成 SQLite 数据库，不依赖真实 ManicTime 数据库，不包含个人历史数值。
- 写拒绝测试仅针对合成库执行（只读连接执行 `INSERT`/`CREATE TABLE` 被拒绝）；真实库从未尝试任何写操作。
- 锁冲突测试仅针对合成库；未故意锁定真实库以免干扰 ManicTime。
- 真实库验证与性能测量仅输出聚合指标、耗时与响应大小；未将真实应用名、文件名、域名、标签、窗口标题或查询结果写入仓库或本报告。
- 任务书 `ManicTime-MCP-项目执行书.md` 仅保留在本地，已从 Git 全部提交历史中移除并加入 `.gitignore`。

## 7. 未验证事项

1. **ManicTime 界面核对**：未查看界面，界面活跃时长与主要应用对比**待核验**（见 4.3）。
2. **第三方 AI 客户端实际接入**：未修改用户现有 Codex、Claude Desktop 等客户端配置，仅交付配置片段；实际客户端中的加载与对话效果未实测。已实测的是官方 MCP Python 客户端/FastMCP 客户端与原始 JSON-RPC stdio 协议（源码与 EXE）。
3. **真实夏令时切换**：本机时区为 UTC+08:00，无夏令时观测；`dst_transition` 检测通过模拟 `tm_isdst` 状态单元测试，未在真实切换时区验证。
4. **跨时区场景**：第一版按本机本地时间计算，未实现跨时区换算，也未验证旅行/改时区后的数据表现。
5. **其他 Windows 版本/机器**：仅在当前 Windows 11 x64 机器验证；Windows 10、ARM64、无 Python 环境的其他机器未实测（EXE 为独立打包）。
6. **网络隔离**：服务代码路径不发起网络请求（stdio 传输、无网络调用），但未在防火墙/断网环境中单独验证。
7. **真实库锁冲突与损坏库**：仅在合成库验证锁冲突与错误结构；真实库损坏/被独占场景未测试。
8. **真实库只读访问期间并发写入**：ManicTime 持续写入时查询成功（本机验证即在此状态下进行），但未进行高并发压力测试。
9. **AutoTags**：本机真实库为空，工具不依赖该时间线；未验证含自动标签数据的库。

## 8. 已知限制

- 时间为本地时钟时间；跨时区不换算，夏令时切换只提示不重建实际经过时间。
- 同一 SchemaName 存在多条时间线时按歧义处理并报 `data_source_unavailable`，不支持多来源合并。
- 文档与应用关联仅依据 `RelatedActivityId` 并校验时间重叠；缺失、时间不一致、多应用情形标记 `uncertain=true`。
- 长跨度（整年）应用排行与常见词搜索约 1.2–1.4 秒（Python 逐行区间计算、无持久化缓存、未使用 ManicTime 预聚合表）；日/月/年汇总通常在毫秒到百毫秒级。
- 单文件 EXE 启动约 1.7 秒（解包开销）。
- 窗口标题默认隐藏；敏感应用名称统一隐藏为 `(sensitive application)`，可能合并多个敏感应用。
- 工具返回内容会发送给 AI 客户端；使用云端模型时，模型服务方可能收到应用名、文件名、域名、标签等返回内容。文件名与标签本身也可能敏感。
- 单文件 EXE 面向单机当前用户数据库；未做多用户/多设备库区分。

## 9. 复现步骤

```powershell
# 进入项目目录
cd E:\OTHERS\Python\MancTimeMCP

# 1. 按锁文件同步依赖（全新环境需要联网下载；本机已完成）
uv sync --frozen

# 2. 运行全部自动化测试（未构建 EXE 时 EXE 集成测试自动跳过）
uv run --no-sync pytest -q

# 3. 重新打包 EXE（生成 dist\ManicTimeMCP.exe）
uv run --no-sync pyinstaller --noconfirm --clean --onefile --console --name ManicTimeMCP `
  --paths src --distpath dist --workpath build/pyinstaller --specpath build src/manctimemcp/__main__.py

# 4. 打包后再次运行测试（含 9 项 EXE 集成测试）
uv run --no-sync pytest -q

# 5. 源码模式运行 MCP 服务（stdio；可选 config.toml 放在项目根目录）
uv run manctimemcp
```

- 合成数据库生成方式：`tests/synth.py` 中的 `SynthBuilder`、`fixed_sample_builder`、`cross_midnight_builder`；pytest 夹具在临时目录生成，不写入仓库。
- 真实数据库只读验证：在不放 `config.toml` 的 EXE 目录运行，默认读取 `%LOCALAPPDATA%\Finkit\ManicTime\ManicTimeReports.db`；`tests/test_exe_integration.py::test_default_database_fallback_when_no_config` 在本机默认库存在时自动执行只读验证。
- 若要复现本报告的性能数据，使用 `dist\ManicTimeMCP.exe` 与真实 stdio 客户端对真实库调用相同工具和日期区间；耗时随环境变化。
