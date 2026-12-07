# 多实验室新旧量具比对核查系统

多家实验室用新旧两种量具对同一批工件逐件比对。计量中心需要判断差值差异的来源:

- **实验室内波动**(同一实验室重复测量的离散程度,`SS_within`)
- **实验室间偏移**(各实验室平均偏差不一致,`SS_between`)

本系统用 Flask + SQLite 实现,按实验室保存配对充分统计量,支持线性换算、
平方和分解、核查单签发与旧单复算,可用 Docker Compose 一键启动。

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
  数值为 NaN/Inf 时返回 400,库中旧数据保持不变。
- **试算**:勾选实验室 + 填写四个换算参数,生成草稿核查单,
  保存当时的实验室摘要快照(含版本号)与参数。
- **签发前核对**:签发时逐室比对快照版本与当前版本——
  所选实验室在试算后成功换报则拒绝签发(409),要求重新试算;
  **未选实验室换报、或换报被退回(版本不变)都不影响签发**。
- **旧单复算**:`GET /api/sheets/<单号>` 用保存的原摘要与参数当场重新计算,
  并与签发时保存的结果比对,返回 `recompute_matches`。
- 另对摘要做自洽性检查:若换算后室内平方和为明显负值(摘要伪造/不自洽),
  计算返回 400 而不是吐出负平方和。

## 3. 目录结构

```
app/
  __init__.py      应用工厂
  db.py            SQLite 连接、建表(labs / sheets)
  stats.py         参数校验、换算充分统计量、平方和分解
  samples.py       确定性样例(4 室,含原始配对与汇总摘要)
  routes.py        全部 HTTP 路由
  templates/index.html  单页前端(原生 JS,无构建步骤)
run.py             本地开发入口
tests/
  test_stats.py    统计单元测试(含逐对暴力参照实现)
  test_api.py      Flask 测试客户端业务流程测试(临时库)
  smoke_e2e.py     gunicorn 真实进程 + HTTP 端到端冒烟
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
容器重建不丢数据。

### 本地直接运行

```bash
python -m venv .venv && . .venv/bin/activate
pip install -r requirements.txt
python run.py                       # http://localhost:8000
# 或与容器同款的 gunicorn:
gunicorn --bind=0.0.0.0:8000 --workers=2 run:app
```

### 网页样例

打开首页后:
1. 页面①区直接展示 4 个样例实验室(L1–L4)的原始配对,可逐对核对;
2. 点击「载入网页样例(4 室)」把样例摘要写入数据库(L3/L4 带不同室间偏移,
   使室间分量显著非零);
3. 在②区保持默认换算参数(斜率 1、截距 0)直接「试算」,查看分解结果后签发;
4. 在③区按单号复算旧单。

## 5. API 一览

| 方法 | 路径 | 说明 |
|---|---|---|
| GET | `/` | 单页网页 |
| GET | `/api/labs` | 列出已保存实验室摘要 |
| POST | `/api/labs` | 上报/整份替换,缺项或非法返回 400 |
| GET | `/api/samples` | 样例原始配对与摘要 |
| POST | `/api/samples/load` | 样例摘要入库 |
| POST | `/api/trial` | 勾选实验室 + 参数试算,生成草稿单 |
| POST | `/api/sheets/<id>/issue` | 签发;所选室版本变化返回 409 |
| GET | `/api/sheets` | 核查单列表 |
| GET | `/api/sheets/<id>` | 按单号取原摘要/参数并复算核对 |

## 6. 实测结果

在 Python 3.11 + Flask 3.1.3 + gunicorn 27.0.1 下实测:

- `tests/test_stats.py` —— **7/7 通过**:
  恒等参数与仿射参数下,充分统计量法与逐对暴力计算结果一致(1e-8 容差);
  截距平移只改平均差不改平方和;单实验室、零波动、纯室间偏移、
  非法参数、不自洽摘要等边界用例均符合预期。
- `tests/test_api.py` —— **9/9 通过**:
  upsert 换报升版本;缺项/非正整数 n/NaN/Inf 退回且旧数据不变;
  所选室换报后签发 409、重算后可签;未选室换报与换报被退回均可正常签发;
  旧单复算与保存结果一致。
- `tests/smoke_e2e.py`(gunicorn 双 worker 真实 HTTP)—— **11/11 通过**,
  样例数据实测:`SS_within=1.269650, SS_between=2.676266,
  SS_total=3.945916, d̄=1.158808`,两分量之和与总平方和严格吻合。
- 样例摘要与页面展示的原始配对手工汇总一致;仿射参数
  `(a_old=0.92,b_old=0.15,a_new=1.03,b_new=−0.25)` 下与逐对计算
  在 1e-7 容差内一致。

## 7. 未完成项 / 已知限制

- 本环境没有 Docker 守护进程,`docker compose build/up` 未实际执行,
  仅做了 compose YAML 静态校验;Dockerfile 与本地实测通过的
  gunicorn 启动命令一致,部署时请在有 Docker 的机器上跑一次确认。
- 没有账号/权限体系,任何访问者均可上报与签发(内网计量中心工具的假设)。
- 充分统计量无法做逐对粗大误差(异常值)剔除,只能做摘要自洽性检查;
  若上报数据本身有偏但统计量自洽,系统无法识别。
- 核查单不支持作废/删除,草稿会长期保留在列表中;当前没有分页,
  数据量很大时列表接口需要加分页。
- gunicorn 多 worker 共用一个 SQLite 文件,适合本场景的低频写入;
  若并发上报量大,需加写队列或换用 C/S 数据库。
