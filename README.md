<div align="center">

# RPT · Replay Proof Test

**视觉实证型 AI QA 闭环引擎与企业级 TestOps 控制台**

*让 AI 不再“口头宣布已修复”——全程 1080P MP4 录屏取证 · 5 道反摆烂验收硬门禁 · 0-Token 确定性回归 · 自动生成交互式人工测试向导*

[![Release](https://img.shields.io/badge/Release-v1.0.0%20Stable-16a34a.svg)](https://github.com/acoustic-solver-lab/RPT/releases/tag/v1.0.0)
[![License: MIT](https://img.shields.io/badge/License-MIT-2563eb.svg)](./LICENSE)
[![Python 3.10+](https://img.shields.io/badge/Python-3.10%2B-3b82f6.svg)](https://www.python.org/)
[![Playwright](https://img.shields.io/badge/Engine-Playwright%201920%C3%971080-0ea5e9.svg)](https://playwright.dev/)
[![Unity Branch](https://img.shields.io/badge/Branch-unity%20(3D%20Game)-4f46e5.svg)](https://github.com/acoustic-solver-lab/RPT/tree/unity)

<br/>

![RPT 企业级控制台动态演示](./assets/demo-console.gif)

</div>

---

## 为什么做 RPT？（直击 AI 编程与 QA 的 6 个真痛点）

| 传统做法 / 常见坑 | RPT 的工程解法 |
|---|---|
| **AI 改完代码口头说“已修复”**，其实页面根本没打开或一点击就报错 | **看图说话 + F12/HTTP 零报错硬门禁**：建单与验收全部基于真机实拍截图 |
| **验收模型偷懒摆烂**：改完后台随便登个录、甚至只凭 `commit` / `HTTP 200` 就自己放行 | **5 道服务端反摆烂硬门禁**：无验收后新图拒审、拿原图/旧图顶包拒审、停在 `/login` 或根首页拒审，工单卡片并排展示修复前后对比图 |
| **小屏视口制造假排版 Bug**：默认 1366 视口把正常表格挤换行，浪费研发排查 | **默认 1920×1080 标准桌面视口**，所见即用户真实大屏 |
| **每次回归都要重新调大模型**，慢且烧光 Token | **结构化动作日志 + 0-Token 回放 + 高缓存命中**：AI 执行动作天然沉淀为几 KB 的 JSON 日志，复测/复刻时上下文高度复用、基本走 **Prompt Cache 缓存命中**，日常回归直接 **0 Token** |
| **测完还要另外写文档教新人/客户怎么手动验收** | **衍生功能「交互式人工测试向导」**：直接基于结构化用例拉起带教浏览器，脉冲红框一步步指引，人点「下一步」就能完成验收 |
| **录屏塞满硬盘 / AI 乱删数据 / 密码试错锁号** | **四层防爆盘瘦身** + **删除分级红线**（仅清自己建的临时脏数据，删原有数据必问）+ **密码错 2 次自动转人工登录** |

---

## 核心技术亮点：结构化动作日志驱动，极省空间与极省 Token

很多 AI 测试工具之所以跑不动，是因为每走一步都要把整页 DOM + 超大截图塞给大模型，同时在磁盘里堆满几百 MB 的录屏与 Trace。**RPT 从底层换了一条完全不同的路：**

1. **视频是 AI 执行动作的结构化日志产物**：
   - AI 探索时发出的每一步操作（跳转、点击、输入、核查）都会同步落盘为**仅几 KB 的结构化 JSON 动作日志**（`cases/*.json`），底层引擎同步流式编码为紧凑的 **H.264 MP4**，默认关闭动辄 400–500 MB 的 `trace.zip`，常规步骤不堆积冗余 PNG。
2. **日常回归 0 Token，AI 复刻也基本走缓存命中（Prompt Cache Hit）**：
   - 正常回归直接用确定性引擎重放结构化 JSON，**0 Token 消耗**；
   - 即使需要 AI 重新复刻或独立盲测验收，由于动作协议固定、上下文结构高度一致、且只在关键核验点按需看图（`RPT-Unity` 常规预览更压缩为 3 槽滚动 `960×540 JPEG`），**绝大部分输入直接命中大模型 Prompt Cache**，新增 Token 成本极低，真正做到“跑得起、跑得久、不爆盘”。

---

## 真实开源标杆实测基准：OrangeHRM OS 5.7（本地自托管）

为了用客观数据说话，我们在本地 Docker 自托管了全球公认的开源企业 HR 后台 [**OrangeHRM OS 5.7**](https://github.com/orangehrm/orangehrm)（`mariadb:10.11`，端口 `127.0.0.1:8088`），用 RPT 真机完整跑完一套 **22 步端到端企业中后台业务流**（完整结构化用例源码见 [`cases/orangehrm-57-benchmark.json`](./cases/orangehrm-57-benchmark.json)）。

### 本次具体测了什么？（6 阶段 22 步实测明细）

| 阶段 | 步骤范围 | 具体操作内容 | 验证点与实测结果 |
|---|---|---|---|
| **1. 登录认证** | 步骤 1–5 | 打开 `127.0.0.1:8088/web/index.php/auth/login` → 填入 `Admin` / `Admin@1234` → 点击 Login | 成功跳转 `/dashboard/index`，无接口报错 |
| **2. 仪表盘与 F12 巡检** | 步骤 6 | 1920×1080 画面核查 Dashboard 全部卡片与图表渲染 | Console 报错 `0`，HTTP 4xx/5xx `0` |
| **3. PIM 新增测试员工** | 步骤 7–13 | 进左侧 `PIM` → 点 `Add` → 填 `First Name = TEST-RPT`、`Last Name = Benchmark` → 点 `Save` | 表单提交返回 200，正常触发落库 |
| **4. 数据持久化核验** | 步骤 14 | 自动跳转 `/pim/viewPersonalDetails/empNumber/2` 核查个人档案页 | `TEST-RPT Benchmark` 档案与员工号 `0002` 完整落库 |
| **5. 跨模块路由巡检** | 步骤 15–18 | 切换左侧 `Leave` 考勤请假模块，等待页面与筛选表加载 | 页面渲染完整，无白屏与接口异常 |
| **6. 测试脏数据自清理** | 步骤 19–22 | 返回 `PIM` 列表定位 `TEST-RPT` 行 → 点删除图标 → 弹窗点 `Yes, Delete` → 核验列表清空 | 左下角提示 `Successfully Deleted`，**0 脏数据残留** |

<div align="center">

![OrangeHRM 5.7 本地自托管 RPT 实机录制演示](./assets/demo-orangehrm.gif)

</div>

### 实测关键画面（实机 1920×1080 截帧，带中文冰蓝 HUD）

| 1. 打开本地 OrangeHRM 5.7 登录页 | 2. 核查 Dashboard 仪表盘与 F12 零报错 |
|---|---|
| ![登录页实拍](./assets/orangehrm-1-login.png) | ![仪表盘核查实拍](./assets/orangehrm-2-dashboard.png) |

| 3. 新建测试员工 `TEST-RPT Benchmark` 落库档案页 | 4. 自动清理自建脏数据（左下角 `Successfully Deleted`） |
|---|---|
| ![员工落库档案页](./assets/orangehrm-3-employee.png) | ![脏数据清理完成](./assets/orangehrm-4-cleanup.png) |

### 实测数据对比（100% 真机跑出，可复现）

| 实测指标 | RPT 首次实机录制（`solo.py`） | RPT 确定性回归（`replay.py`） | 传统每步传全页 DOM/截图代理（估算基线） |
|---|---|---|---|
| **22 步端到端耗时** | **`67.25 s`**（含 1080P 录屏与自动转码 MP4） | **`28.70 s`**（22/22 步全通过，提速 **2.34×**） | 约 180–360 s |
| **模型 Token 消耗** | 仅轻量结构化动作 + 关键点看图；AI 复刻基本命中 **Prompt Cache** | **`0 Token`**（零模型调用） | 约 80,000–200,000+ Token / 轮 |
| **结构化用例体积** | **`4.73 KB`**（[`orangehrm-57-benchmark.json`](./cases/orangehrm-57-benchmark.json)） | 直接复用 **`4.73 KB`** | 无沉淀脚本，每次重头烧 Token |
| **1920×1080 MP4 体积** | **`1.14 MB`**（H.264 含中文冰蓝 HUD + 红框） | 按需留证 | 30–100+ MB（未压缩 WebM / Trace） |
| **F12 / HTTP 报错** | `0` Console 报错 / `0` HTTP 4xx/5xx | `22/22 PASS`，退出码 `0` | 仅视觉猜测，易漏后台报错 |
| **环境卫生（脏数据）** | 自动创建并清理 `TEST-RPT`，**0 脏数据残留** | 每次回放自动建、自动清 | 常遗留测试垃圾数据 |

> 沉淀出的 4.73 KB 用例文件可直接在控制台一键点 **「回放」**（28.7s 零成本回归），也可以一键点 **「人工向导」** 立即变成教新人操作 OrangeHRM 的交互式带教浏览器。

---

## 跑一次 RPT，你能拿到什么？（核心产出 + 衍生功能）

因为每一步实机操作都会沉淀为标准结构化动作日志，跑完一次测试不仅能完成验收闭环，还能直接复用出整套衍生功能与交付物：

| 分类 | 能力 / 交付物 | 解决什么问题 |
|---|---|---|
| **核心产出 1** | **通过硬门禁验货的闭环缺陷修复** | 每条 `FIXED` 工单同时挂着「缺陷原图」与「绿框验收后新实拍图」，拒绝虚假修复 |
| **核心产出 2** | **企业级 TestOps KPI 看板**（`http://127.0.0.1:39899`） | 实时量化闭环率、首次盲测通过率、打回率、缺陷分级、Web/终端覆盖与近 7 天趋势 |
| **核心产出 3** | **可直接发群交差的验收包（嵌图 Excel + H.264 MP4）** | Excel 单元格内直接嵌入真实红框截图（不是死路径），MP4 兼容微信/Windows/macOS 直接播放 |
| **衍生功能 1** | **交互式「人工测试向导」（`guide.py`）** | 基于沉淀的用例一键拉起带教浏览器：顶部冰蓝向导栏 + 脉冲红框聚光灯，教测试新人、产品经理或客户一步步手动点验收，还支持「替我执行」与「现场截图建单」 |
| **衍生功能 2** | **0-Token 确定性回放用例库（`cases/*.json`）** | 每次 AI 探索自动录制标准回放脚本，后续发版回归 **0 模型消耗** 一键重跑 |
| **衍生功能 3** | **跨端统一审计（Web + 托管终端 + Unity 3D）** | 除 Web 外，天然聚合托管终端（SSH/部署脚本 WebP 录屏 + 完整日志），3D 游戏由姊妹仓库 [RPT-Unity](https://github.com/acoustic-solver-lab/RPT-Unity) 独立承接 |

---

## 衍生功能详解：交互式「人工测试向导（Guided Manual QA Coach）」

很多团队在交付客户验收、培训新测试、或把 AI 跑通的复杂业务流程交接给产品/运维手动复核时，最头疼的是：**静态 Word/PDF 操作手册写完就过时，照着文档找不到按钮在哪，测出问题还要自己截屏、查 F12、填工单。**

RPT 直接复用沉淀下来的结构化用例（`cases/*.json`），衍生出 **交互式人工测试向导（[`scripts/guide.py`](./scripts/guide.py)）**——让浏览器自己开口一步步带教人工测试：

<div align="center">

![RPT 交互式人工测试向导演示](./assets/demo-guide.gif)

</div>

### 核心交互能力

| 能力模块 | 实际体验与工程细节 |
|---|---|
| **脉冲红框聚光灯 + 操作标签** | 自动把当前步骤的目标元素滚动到视野中央并套上脉冲红框，按动作类型动态标注 **`✏️ 填写这里`**、**`👉 点击这里`**、**`👀 核对这里`**、**`⚠️ 高危删除·请先确认`** |
| **跨页持久化冰蓝向导栏** | 通过 `context.add_init_script` 注入，页面整页跳转或刷新后自动重挂不丢当前步数；支持**鼠标拖拽移动**与**一键折叠**，绝不遮挡页面操作 |
| **四大现场控制按钮** | **`← 上一步`**（回看上一步指引）· **`⚡ 替我执行这一步`**（繁琐表单/跳转让 AI 代点代填）· **`✅ 下一步 (通过)`**（人工确认后推进并记录 `PASS`）· **`🐞 标记异常并建单`**（现场填一句现象，自动截高清实拍图 + 抓取当前 F12/HTTP 报错直写 39899 工单池） |
| **高危安全双重拦截** | 识别到包含「删除 / 清空 / 移除 / 注销」的步骤时，自动标红警示 **`⚠️【高危删除确认】`** 并**禁用「替我执行」**，强制人工核对后手动点；登录密码连续错误 2 次自动停止代填并切回人工输入防锁号 |
| **全程自动录屏留证** | 人工跟着向导点完最后一步后，自动转码生成紧凑 **H.264 MP4** 与 `report.json`，自动汇总进控制台「录屏与批次」，随时可导出交差 |

### 怎么使用人工测试向导？
1. **控制台一键启动**：打开 `http://127.0.0.1:39899` → 左侧 **「0-Token 用例库」** → 任意一条 Web 用例右侧点 **`人工向导`**。
2. **命令行直接带教**（例如直接带教刚刚录好的 OrangeHRM 22 步用例）：
   ```powershell
   py -3 scripts/guide.py --case cases/orangehrm-57-benchmark.json
   ```
3. **PDF / 需求文档转带教**：把验收文档丢给 Harness，让 AI 先转成标准 `cases/*.json`，再拉起 `guide.py`，30 秒把静态文档变成可交互的实时浏览器向导。

---

## 三种核心工作流与架构流程图

### 1. RPT 核心引擎与衍生能力架构（一次探索，多份复用）

```mermaid
flowchart TD
    START(["用户输入目标站点 / 验收文档<br/>或调用 rpt / rpt-unity 技能"]) --> ENGINE["实机执行引擎（1920×1080 桌面视口）<br/>Playwright + 冰蓝中文 HUD + F12/HTTP 监听"]
    ENGINE --> LOG["结构化动作日志（cases/*.json · 仅数 KB）<br/>+ 流式 H.264 MP4 录屏"]
    LOG --> OUT1["核心产出：企业级 KPI 看板<br/>闭环率 · 首次通过率 · 打回率"]
    LOG --> OUT2["核心产出：一键交付验收包<br/>内嵌实拍图 Excel + 微信直发 MP4"]
    LOG --> DER1["衍生功能：0-Token 确定性回归<br/>replay.py 零大模型消耗重放"]
    LOG --> DER2["衍生功能：交互式人工测试向导<br/>guide.py 脉冲红框逐步带教"]

    style START fill:#eff6ff,stroke:#2563eb,color:#1e3a8a
    style ENGINE fill:#0f172a,stroke:#38bdf8,color:#f8fafc
    style LOG fill:#ecfeff,stroke:#0891b2,color:#164e63
    style OUT1 fill:#f0fdf4,stroke:#16a34a,color:#14532d
    style OUT2 fill:#f0fdf4,stroke:#16a34a,color:#14532d
    style DER1 fill:#eef2ff,stroke:#4f46e5,color:#312e81
    style DER2 fill:#eef2ff,stroke:#4f46e5,color:#312e81
```

### 2. 研发 / QA 双边解耦与 5 道反摆烂硬门禁流程

```mermaid
flowchart TD
    QA_SCOUT["方式三 · QA 轮询值守（斥候 · 只测不改）<br/>1920×1080 实机探索 / 按文档测试"] -->|带红框实拍图写入| POOL[("RPT 工单池<br/>http://127.0.0.1:39899<br/>状态: OPEN / STILL_BROKEN")]
    POOL -->|GET /api/bugs/next 原子领单| DEV["方式二 · 研发 Harness（猎人 · 只修不自验）<br/>定位根因 → 修改代码 → 构建部署"]
    DEV -->|POST /api/bugs/notify-fixed<br/>严禁自调 verify| VERIFY_Q[("待验队列<br/>状态: VERIFYING")]
    VERIFY_Q -->|每 2 分钟轮询接单| QA_JUDGE["方式三 · QA 独立裁判（盲测验货）<br/>进入目标业务页实机复测并拍新图"]
    QA_JUDGE -->|POST /api/bugs/verify-result| GATE{"5 道服务端反摆烂硬门禁<br/>① 新实拍图 ≥15KB ② 禁复用原图/旧图<br/>③ 禁停 /login ④ 禁停根首页 ⑤ 证据 ≥10字"}
    GATE -->|门禁拦截 HTTP 400| QA_JUDGE
    GATE -->|实测通过| FIXED(["✅ FIXED 核销结单<br/>卡片并排展示修复前后实拍图"])
    GATE -->|实测未过 / 假修| BOUNCE["❌ 打回 STILL_BROKEN<br/>附打回原因重入队列（上限 3 轮）"]
    BOUNCE --> POOL

    style QA_SCOUT fill:#fffbeb,stroke:#d97706,color:#78350f
    style QA_JUDGE fill:#fffbeb,stroke:#d97706,color:#78350f
    style DEV fill:#eff6ff,stroke:#2563eb,color:#1e3a8a
    style POOL fill:#f8fafc,stroke:#64748b,color:#0f172a
    style VERIFY_Q fill:#f0f9ff,stroke:#0284c7,color:#0c4a6e
    style GATE fill:#fef2f2,stroke:#dc2626,color:#7f1d1d
    style FIXED fill:#f0fdf4,stroke:#16a34a,color:#14532d
    style BOUNCE fill:#fef2f2,stroke:#dc2626,color:#7f1d1d
```

1. **方式一 · 单兵全自动闭环**：适合单人自测自修，给 Harness 发一句话自动跑完探查、建单、修码与盲测验货。
2. **方式二 · 研发领单流水线（只修不自验）**：在控制台点击顶部 **「复制 Harness 领单指令」**，编码 Agent 自动循环领单 → 修码部署 → 仅调 `notify-fixed` 交接为 `VERIFYING`（严禁自批通过）。
3. **方式三 · QA 轮询值守（只测不改 · 斥候 + 裁判）**：在「快速开始」一键复制 QA 值守指令，一边按文档/探索录屏建单，一边每 2 分钟轮询 `VERIFYING` 工单做独立盲测；内置**三层自动停机条件**（全部终态 / 连续 15 分钟无新回调 / 达 60 分钟上限），不空转、不烧 Token。

---

## 控制台实拍一览

| 效能总览 (KPI) | 缺陷工单池（实拍对比 + 反摆烂门禁） |
|---|---|
| ![KPI 效能总览](./assets/kpi-overview.png) | ![缺陷工单池](./assets/issue-pool.png) |

| 0-Token 用例库（含「人工向导」一键入口） | 快速开始（三模式流程图 + 一键复制指令） |
|---|---|
| ![0-Token 用例库](./assets/cases-library.png) | ![快速开始](./assets/quick-start.png) |

---

## 3 分钟快速上手

### 1. 克隆与安装依赖

```powershell
git clone https://github.com/acoustic-solver-lab/RPT.git
cd RPT
pip install -r requirements.txt
pip install openpyxl pillow imageio-ffmpeg
playwright install chromium
```

### 2. 安装为本地 Agent Skill（简称 `rpt`）

将 [`skill/rpt`](./skill/rpt) 复制到你的 Agent Skills 目录（如 `~/.agents/skills/rpt/` 或 `~/.gemini/config/skills/rpt/`）。

### 3. 启动企业级控制台

```powershell
py -3 scripts/dashboard.py --port 39899
```

打开浏览器访问 `http://127.0.0.1:39899`：
- 想立刻开跑：点左侧 **「快速开始」**，按你的场景复制方式一 / 二 / 三的 Harness 指令。
- 想手把手带教人工验收：点左侧 **「0-Token 用例库」** → 任意用例右侧点 **`人工向导`**，或运行：
  ```powershell
  py -3 scripts/guide.py --case cases/example-demo.json
  ```

---

## 安全红线与防爆盘机制

- **5 道服务端反摆烂门禁**：`POST /api/bugs/verify-result` 在 `fixed=true` 时强制校验新实拍图存在且 ≥ 15 KB、禁止复用原图或历史旧图、禁止停留在 `/login` 登录页或根首页 `/` 过审。
- **删除操作分级红线**：测试中自己新建的临时脏数据（如 `TEST-` / `RPT-` 前缀）测完直接清理；任何平台原有业务数据或本地文件删除前必须先征得用户确认，人工向导对删除步骤自动禁用「替我执行」。
- **密码错 2 次自动转人工登录**：检测到连续登录失败、密码错误或验证码提示立即停止自动重试并切回人工操作，防止锁号/封 IP。
- **四层磁盘防爆**：默认关闭超大 `trace.zip`、结束自动转码 H.264 MP4 并删原始 WebM、常规过程图不堆积、控制台顶部一键「存储瘦身」且自动保护所有工单证据图。

---

## 分支与稳定版本

本仓库采用**单仓双分支**统一管理，稳定版为 [**`v1.0.0`**](https://github.com/acoustic-solver-lab/RPT/releases/tag/v1.0.0)：

- **`main` 分支（默认 · 端口 `39899`）**：Web 浏览器 + 托管终端视觉实证 QA 控制台与闭环技能。
  ```powershell
  git clone -b v1.0.0 https://github.com/acoustic-solver-lab/RPT.git
  ```
- **[`unity` 分支](https://github.com/acoustic-solver-lab/RPT/tree/unity)（Tag `v1.0.0-unity` · 端口 `39900`）**：Unity 3D 游戏版（1920×1080 MP4 录屏 + 2D 战术雷达回放 + NTFS-Junction 零拷贝并发沙箱池 + 3 槽滚动 960×540 省 Token 预览）。
  ```powershell
  git clone -b unity https://github.com/acoustic-solver-lab/RPT.git
  ```

## License

[MIT](./LICENSE)
