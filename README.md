# 多实验室新旧量具比对核查系统

多家实验室用新旧两种量具对同一批工件逐件比对。计量中心需要判断差值差异的来源:

- **实验室内波动**(同一实验室重复测量的离散程度,`SS_within`)
- **实验室间偏移**(各实验室平均偏差不一致,`SS_between`)

本系统用 Flask + SQLite 实现,按实验室保存配对充分统计量,支持线性换算、
平方和分解、**试算工作台(锁定同一批摘要反复调参、预览不落库、确认后才保存草稿)**、
核查单签发与旧单复算,可用 Docker Compose 一键启动。

## 1. 统计方法

各实验室不上报原始数据,只上报配对 `(x=旧量具读数, y=新量具读数)` 的充分统计量:

| 字段 | 含义 |
|---|---|
| `n` | 配对数(正整数) |
| `sum_x`, `sum_y` | 旧/新量具读数之和 |
| `sum_xx`, `sum_yy` | 旧/新量具读数平方和 |
| `sum_xy` | 两列乘积和 |

线性换算参数(一次核查单内全局生效,可分别填写新旧量具的斜率与截距):

```
X = a_old · x + b_old      换算后的旧量具读数
Y = a_new · y + b_new      换算后的新量具读数
差值 d = Y − X             新量具读数减旧量具读数
```

换算后差值的充分统计量由原始摘要直接线性组合得到(无需原始配对),
推导见 `app/stats.py` 顶部注释:

```
Σd   = a_new·Σy − a_old·Σx + n·(b_new − b_old)
Σd²  = a_new²·Σy² + a_old²·Σx² − 2·a_new·a_old·Σxy
       + 2·a_new·b_new·Σy − 2·a_old·b_new·Σx
       − 2·a_new·b_old·Σy + 2·a_old·b_old·Σx + n·(b_new − b_old)²
```

平方和分解(相对总体平均差 `d̄ = ΣΣd / Σn`):

```
实验室内波动  SS_within  = Σ_i (Σd²_i − (Σd_i)²/n_i)
实验室间偏移  SS_between = Σ_i n_i·(d̄_i − d̄)²
恒等关系      SS_total   = SS_within + SS_between
```

页面逐室列出两部分的贡献值与占比,并附自由度、均方与 F 比
(室间自由度 k−1、室内自由度 N−k;单实验室时 F 比不适用)。

## 2. 业务规则

- **整份替换**:同一 `lab_code` 再次上报即 upsert 整份替换,成功后 `version` 自增。
- **退回规则**:摘要缺项、`n` 不是正整数(0、负数、小数、字符串、布尔均拒)、
  数值为 NaN/Inf 时返回 400,库中旧数据保持不变(版本不变)。

### 2.1 试算工作台(本版新增的主流程)

计量员常用**同一批配对摘要试几组换算参数**,因此②区被拆成三步:

1. **取齐锁定批次**:勾选实验室后点「取齐所选室摘要」(勾选变化也会自动取齐),
   后端 `POST /api/trial/fetch` 用**一条** `SELECT ... WHERE lab_code IN (...)`
   从 SQLite 一次取齐所选室的完整摘要与各室 `version`,前端把这批数据锁定为
   当前工作批次,批次表逐室显示版号与摘要。
2. **反复调参预览**:修改四个参数(防抖自动计算,也可点「计算完整结果」),
   前端把**锁定批次原样回传** `POST /api/trial/preview`,服务端用与旧试算完全相同的
   `app.stats.compute` 按原口径返回完整分解;**该接口不读库、不写库**,
   所以连试多少组参数都始终沿用同一批摘要。前端用请求序号丢弃乱序/迟到响应,
   迟到的结果不会覆盖当前结果;参数或批次变化后保存按钮立即禁用,
   **必须等对应新结果渲染完成**才重新放开。
3. **保存为草稿**:只有点「保存为草稿」才调用 `POST /api/drafts` 入库。
   服务端先做**版本闸门**(见下),通过后用收到的摘要与参数**当场重算**结果,
   再把摘要快照(含版号)、参数、结果写入一张 `draft` 核查单,
   保证单内摘要、参数、结果与当前预览逐项相符。

**保存时的版本闸门**:把保存请求携带的批次版本与 SQLite 当前版本逐条比对——

- 所选实验室在取数后**已成功换报**(版本变化或记录消失):返回 `409` 与 `stale`
  清单(含 `lab_code`、取数时版本 `trial_version`、当前版本 `current_version`),
  页面用红色横幅指出变动实验室并提示「主动重新取数」,**本次不建单**;
- **未选实验室**换报、或所选室的换报被服务端退回(版本不变):不拦截,仍可保存。

被 409 冻结后,点「主动重新取数」会重新走第 1、2 步拿到新版本与新结果,
保存闸门重新放开。

### 2.2 保留的旧路径与签发/复算

- **`POST /api/trial` 行为完全不变**:勾选实验室 + 参数仍**直接创建**一张草稿单
  (供既有脚本/集成调用;页面②区已改用工作台三步流程,不再调用它)。
- **签发前核对**:`POST /api/sheets/<id>/issue` 签发时逐室比对快照版本与当前版本——
  所选实验室在试算后成功换报则拒绝签发(409),要求重新试算;
  **未选实验室换报、或换报被退回(版本不变)都不影响签发**。
  ③区列表的草稿行新增「签发」按钮,与②区保存后的「签发已保存草稿」共用同一逻辑。
- **旧单复算**:`GET /api/sheets/<单号>` 用保存的原摘要与参数当场重新计算,
  并与保存时结果比对,返回 `recompute_matches`。
- 另对摘要做自洽性检查:若换算后室内平方和为明显负值(摘要伪造/不自洽),
  计算返回 400 而不是吐出负平方和。

## 3. 目录结构

```
app/
  __init__.py      应用工厂
  db.py            SQLite 连接、建表(labs / sheets)
  stats.py         参数校验、换算充分统计量、平方和分解
  samples.py       确定性样例(4 室,含原始配对与汇总摘要)
  routes.py        全部 HTTP 路由(旧 /api/trial + 工作台 fetch/preview/drafts)
  templates/index.html  单页前端(原生 JS,无构建步骤,含乱序防护与保存闸门)
run.py             本地开发入口
scripts/
  docker_demo.sh   Docker Compose 启动 + 自动跑演示脚本
tests/
  test_stats.py        统计单元测试(含逐对暴力参照实现)
  test_api.py           Flask 测试客户端业务流程测试(临时库)
  test_trial_flow.py    工作台取数/预览/保存闸门新流程测试(9 项)
  smoke_e2e.py          gunicorn 双 worker 真实进程 + HTTP 端到端冒烟(11 项)
  demo_trial_flow.py    任务演示脚本:三组参数只留一张草稿 + 换报后保存被拒
  ui/trial_ui_check.cjs 可选 Playwright 真实浏览器核对(20 项,需自行安装)
  ui/package.json       上述 UI 核对的 playwright 依赖声明
Dockerfile
docker-compose.yml
requirements.txt
```

## 4. 运行方式

### Docker Compose(推荐)

```bash
docker compose up --build
# 浏览器打开 http://localhost:8000
```

SQLite 数据文件位于命名卷 `metrology-data` 挂载的 `/data/metrology.db`,
容器重建不丢数据。一键演示(启动栈后自动跑 `tests/demo_trial_flow.py`):

```bash
bash scripts/docker_demo.sh
# 想跑完顺带清理栈:KEEP_STACK=0 bash scripts/docker_demo.sh
# 想在全新卷上复现:docker compose down -v 后再跑脚本(注意会清空演示数据)
```

### 本地直接运行

```bash
python -m venv .venv && . .venv/bin/activate
pip install -r requirements.txt
python run.py                       # http://localhost:8000
# 或与容器同款的 gunicorn:
gunicorn --bind=0.0.0.0:8000 --workers=2 --timeout=60 run:app
```

### 演示脚本(两种模式)

```bash
# 模式一:脚本自行启动容器同款 gunicorn(临时 SQLite,端口 8766),自动断言
python tests/demo_trial_flow.py

# 模式二:对接已启动的服务(Compose 或本地 gunicorn,端口 8000)
BASE_URL=http://127.0.0.1:8000 python tests/demo_trial_flow.py
```

脚本完整复现任务场景并打印实测数字:载入 4 室 → 一次取齐版号 →
连试 3 组参数(预览零入库)→ 只保存一次(列表仅 1 张草稿、结果与预览一致、
旧单复算通过)→ L1 自洽换报 v1→v2 → 旧批次再保存收到 409 且单数仍为 1
→ 主动重取拿到 v2 新结果。

### 可选:真实浏览器 UI 核对

```bash
cd tests/ui && npm install && npx playwright install chromium && cd ../..
# 另起一个服务(例如 python run.py,默认 8000)
BASE_URL=http://127.0.0.1:8000 node tests/ui/trial_ui_check.cjs
```

该脚本用 Playwright + Chromium 实际点击页面,核对:取数与版号显示、
参数变更后保存按钮即时禁用、**人为挂起第一次预览请求制造乱序响应后
迟到结果不覆盖**、仿射结果与服务端一致、保存后列表仅一张草稿、
③区签发、后台换报后界面 409 横幅与按钮冻结、重取恢复,并检查无未捕获脚本错误。

### 网页操作样例

打开首页后:

1. 页面①区直接展示 4 个样例实验室(L1–L4)的摘要与原始配对,可逐对核对;
2. 点击「载入网页样例(4 室)」把样例摘要写入数据库(L3/L4 带不同室间偏移,
   使室间分量显著非零);
3. 在②区保持全选,点「取齐所选室摘要」(或直接勾选/全选触发自动取齐),
   批次表显示 L1–L4 均为 v1 与完整摘要,默认参数立即给出完整分解;
4. 反复修改四个参数(每次停顿约 0.3 秒即自动预览),观察结果随参数变化、
   保存按钮在新结果返回前禁用;满意后点「保存为草稿」——核查单列表只增加一张;
5. 在③区点「按单号复算」核对快照复算一致,或点「签发」走签发前版本核对。

## 5. API 一览

| 方法 | 路径 | 说明 |
|---|---|---|
| GET | `/` | 单页网页 |
| GET | `/api/labs` | 列出已保存实验室摘要(含版本) |
| POST | `/api/labs` | 上报/整份替换,缺项或非法返回 400 |
| GET | `/api/samples` | 样例原始配对与摘要 |
| POST | `/api/samples/load` | 样例摘要入库(每次成功写入版本自增) |
| POST | `/api/trial` | **旧接口(保留)**:勾选实验室 + 参数,直接生成草稿单 |
| POST | `/api/trial/fetch` | **工作台**:选定室后一条 SQL 一次取齐摘要+版号,锁定批次(别名 `/api/labs/fetch`) |
| POST | `/api/trial/preview` | **工作台**:用回传的锁定批次+参数完整计算,只算不入库(别名 `/api/preview`) |
| POST | `/api/drafts` | **工作台**:保存为草稿;版本闸门 409 列变动室,通过后服务端重算入库(别名 `/api/trial/save`) |
| POST | `/api/sheets/<id>/issue` | 签发;所选室版本变化返回 409 |
| GET | `/api/sheets` | 核查单列表 |
| GET | `/api/sheets/<id>` | 按单号取原摘要/参数并复算核对 |

工作台三个新接口的请求/响应要点:

```jsonc
// POST /api/trial/fetch
// req : {"lab_codes": ["L1","L2","L3","L4"]}
// resp: {"ok": true, "fetched_at": "...", "lab_codes": [...],
//        "labs": [ {lab_code,n,sum_x,...,version,updated_at}, ... ]}

// POST /api/trial/preview
// req : {"labs": <上一步的 labs 批次>, "params": {a_old,b_old,a_new,b_new}}
// resp: {"ok": true, "params": {...}, "labs": [...], "result": { ...完整分解... }}

// POST /api/drafts
// req : {"labs": <含 version 的锁定批次>, "params": {...}}
// 200 : {"ok":true,"sheet_id":"CHK-...","status":"draft","snapshot":[...],"result":{...}}
// 409 : {"ok":false,"error":"...","need_refetch":true,
//        "stale":[{"lab_code":"L1","trial_version":1,"current_version":2,"reason":"..."}]}
```

## 6. 实测结果(本环境 Python 3.11.2 + Flask 3.1.3 + gunicorn 27.0.1)

- **单元 + API 测试 `python -m unittest discover -s tests -p "test_*.py"` —— 25/25 通过**:
  - `test_stats.py` 7/7:恒等参数与仿射参数下充分统计量法与逐对暴力参照一致
    (1e-8 容差);截距平移只改平均差不改平方和;单实验室、零波动、纯室间偏移、
    非法参数、不自洽摘要等边界符合预期。
  - `test_api.py` 9/9(原有流程无回归):upsert 升版本、退回不改旧数据、
    所选室换报签发 409/重算可签、未选室换报与退回不拦截、旧单复算一致。
  - `test_trial_flow.py` 9/9(本版新增):取数一次取齐带版号/校验;
    预览与旧 `/api/trial` 同口径且**零写入**;保存单内容与预览逐项相等且只建一张;
    所选室换报保存 409 且不建单、重取 v2 后可存;未选室换报/退回仍可存;
    缺版本/非法参数 400;旧 `/api/trial` 直接建单与签发复算照常;别名路由可用。
- **`tests/smoke_e2e.py`(gunicorn 双 worker 真实 HTTP)—— 11/11 通过**,
  样例恒等参数实测:`SS_within=1.269650, SS_between=2.676266,
  SS_total=3.945916, d̄=1.158808`,两分量之和与总平方和严格吻合。
- **`tests/demo_trial_flow.py` 演示脚本 —— 全部断言通过**(自启 gunicorn 与
  对接 `http://127.0.0.1:8000` 两种模式均跑通)。同一批 4 室 v1 摘要连试三组参数:

  | 参数组 | (a_old,b_old,a_new,b_new) | d̄ | SS_within | SS_between | SS_total |
  |---|---|---|---|---|---|
  | 默认恒等 | (1,0,1,0) | 1.158808 | 1.269650 | 2.676266 | 3.945916 |
  | 轻微仿射 | (0.98,0.10,1.02,−0.10) | 1.609096 | 3.595294 | 3.254484 | 6.849778 |
  | 任务书仿射 | (0.92,0.15,1.03,−0.25) | 2.518131 | 10.593782 | 4.368251 | 14.962033 |

  三组预览期间 `GET /api/sheets` 始终为空;仅按最后一组保存一次后列表恰有
  **1 张草稿** `CHK-*`,其参数/快照(4 室 v1)/四个关键结果与预览逐值相等,
  `GET /api/sheets/<id>` 的 `recompute_matches=true`。随后 L1 做自洽换报
  (y 整体 +1.5)成功升 `v2`;用锁定 v1 批次再次保存得到 **409**,
  `stale=[{L1, 1→2}]`,`need_refetch=true`,核查单数仍为 1;
  重取后 L1=v2,同参数新结果 `SS_total=30.897520`(d̄=2.993515,
  SS_within=10.593782,SS_between=20.303738),演示结束时仍只有最初一张单。
- **`tests/ui/trial_ui_check.cjs`(Playwright 1.56 + 真实 Chromium 1194 无头)—— 20/20 通过**:
  除上述后端行为的界面核对外,专门用路由挂起第一次预览请求制造响应乱序,
  验证先返回的 `a_old=1.10` 结果稳定显示、迟到的 `a_old=0.90` 响应被序号丢弃
  (释放后 `SS_total` 不变);并验证参数改动后保存按钮即时禁用、
  409 后横幅含 `L1 v1→v2` 与重取提示且按钮冻结、重取后批次表更新为 v2。
  截图证据保存在本机工具目录(未入库)。
- **Docker Compose 静态校验**:本沙箱无 `docker` 二进制/守护进程且禁止用户命名空间
  (`unshare -Ur` 被拒),无法真正 `docker compose up --build`;
  已用 Docker Compose v2.32.4 的 `docker compose config` 校验
  `docker-compose.yml`(解析出构建上下文、`8000:8000`、卷 `metrology-data→/data`
  均正确)。同时按 `Dockerfile` 的**原命令**
  `gunicorn --bind=0.0.0.0:8000 --workers=2 --timeout=60 run:app`
  在本地 venv 原样启动(`METRO_DB_PATH` 指向数据目录下的 `metrology.db`),
  首页含全部新工作台元素,并以 `BASE_URL=http://127.0.0.1:8000` 跑通上述演示。

## 7. 未完成项 / 已知限制

- **未能在本沙箱实际执行 `docker compose build/up`**:环境没有 Docker 守护进程、
  没有 docker CLI,且 rootless 所需用户命名空间被禁;只做了 Compose 配置校验与
  容器同款 gunicorn 命令的实测。请在有 Docker 的机器上执行
  `docker compose up --build` 或 `bash scripts/docker_demo.sh` 做最终确认
  (Dockerfile 与本地实测命令一致,依赖版本固定)。
- 可选 UI 核对依赖 Playwright/Chromium 与系统图形库;本次为在无 root 沙箱中跑通,
  额外下载了 Debian 运行库 `.deb` 解包到私有 `LD_LIBRARY_PATH` 并安装了
  文泉驿字体(均在被 `.gitignore` 忽略的 `.tooling/` 内),不属于项目交付物;
  普通桌面环境按 `tests/ui/package.json` 安装即可。
- 没有账号/权限体系,任何访问者均可上报与保存(内网计量中心工具的假设)。
- 充分统计量无法做逐对粗大误差(异常值)剔除,只能做摘要自洽性检查;
  若上报数据本身有偏但统计量自洽,系统无法识别。
- 核查单不支持作废/删除;工作台每次「保存为草稿」都会新增一张单
  (设计如此:预览不入库、保存即一张与当前预览相符的单);
  演示中通过「只在确认最终参数后保存一次」得到仅一张草稿。当前列表无分页,
  数据量很大时需要加分页。
- gunicorn 多 worker 共用一个 SQLite 文件,适合本场景的低频写入;
  若并发上报/保存量大,需加写队列或换用 C/S 数据库。
