# 条件登记表设计与填写平台

业务人员自行设计一份**会随答案变化的登记表**：填写者改动前面的选项后，后面不再适用的答案不会继续生效。
React + TypeScript 前端、FastAPI 后端、PostgreSQL 存储，自带虚构登记样例、本地账号与提交列表，**不连接任何外部政务系统**。

表单既可以是单页（字段按显示条件显隐），也可以是**分页向导**：按答案在不同页面间走不同分支，改早期答案会重算页面路径，退出路径的答案自动退出本次申请。

---

## 1. 功能与语义（实现要点）

### 字段与条件
- 字段类型：`text` 文本、`boolean` 布尔、`single_select` 单选、`decimal` 十进制定点数（声明 `scale` 小数位）。
- 每个字段有**稳定身份 `id`**（发布后不可改语义）、顺序 `position`、类型、`required`、显示条件 `condition`。
- 条件表达式只允许：`equals` 相等、`num` 数值大小（`lt/le/gt/ge`）、`isEmpty` 为空、`and/or/not`。**不执行任何脚本**。
- `condition = null` 表示始终显示。

### 显示状态计算
- 依赖图按**拓扑顺序**求值：字段只在它引用的字段求值之后才计算。排序键为 `(position, id)`，前端与后端一致。
- 被隐藏字段**视为空值**参与下游条件：`isEmpty(隐藏字段)` 为真，`equals` / `num` 与该字段比较为假。
- 被隐藏字段**不进入当前有效答案集合**，**不触发必填校验**。

### 空值语义（关键）
- **空 ≠ 0 ≠ false ≠ ""**。空（未填写 / 隐藏）是一个独立状态。
- 仅 `isEmpty` 对空成立；`equals`、`num` 遇空一律为 `false`（`and`/`or`/`not` 照常组合）。
- 隐藏前的输入可暂存在本机（localStorage），重新显示时可一键恢复；但**服务端正式提交只接受提交当时显示且通过校验的字段**。

### 十进制（拒绝二进制浮点）
- 值以**整数 minor units + 声明 scale** 保存（例如 `0.10` @ scale=2 → `10`），前后端都用整数/BigInt 运算。
- 输入小数位超过声明精度直接**拒绝**（错误码 `decimal_precision`），绝不静默舍入；输入浮点数或指数表示同样拒绝。
- 呈现时按 scale 还原为 `"0.10"` 这样的精确字符串。

### 求值策略（解释 vs 编译）
- **解释模式**：每次填写重新遍历条件定义求值，易跟随新定义，但大表反复解析。
- **编译模式**：发布时把每个字段的条件编译成后缀指令序列（`ISEMPTY/EQ/NUM/AND/OR/NOT`），同版复用；发布或引擎语义变化（`ENGINE_VERSION` / 定义哈希变化）时自动判定计划过期并需重建。
- 发布时同时用**随机 + 边界探针**对照解释语义核对编译计划，不一致则拒绝发布。
- **设计预览、填写、服务端复核三处使用同一引擎语义**，产出相同有效集合。

### 版本与提交
- 发布生成**不可变表单版本**（`form_version`），草稿绑定其 `version_id`；设计改稿不影响已填记录。
- 提交携带：`requestNo` 请求号、`draftRevision` 草稿修订、`versionId`。
  - **同请求号同内容**重试 → 返回原提交结果（`idempotentReplay: true`）。
  - **同请求号不同内容** → `409 request_conflict`。
  - 草稿版本已非最新发布版 → `409 stale_version`（旧版提交被拒）。
  - 草稿修订号过期 / 两端同时保存 → `409 draft_conflict`（乐观锁）。

### 分页向导与页面分支（本次新增）

**页面图设计**（`definition.pages` + `entryPageId` / `submitPageId`）
- 每个页面有：`id`、`title`、`order`，以及**有序条件边** `edges: [{id, when, to}]` 与**唯一默认边** `defaultTo`。
- 每步取**第一条成立的条件边**；都不成立走默认边。**不支持脚本跳转**：边只带声明式条件，未知属性会被发布校验拒绝。
- **每个字段只能属于一个页面**（`field.pageId`）。

**发布校验**（`app/core/pages.py: validate_layout`）
- 页面路由**无环**（`route_cycle`）。
- 边目标都存在（`edge_target`）；所有页面从入口**可达**（`page_unreachable`），且都能**通向提交页**（`page_dead_end`）；提交页无出边。
- **“此前必经”规则**：页面上的条件（路由边条件、字段显示条件）只能读取位于**必经页面**（即从入口到本页的每条路径都经过的页，支配集 `dominators`）的字段，或同页字段。仅比较页面编号不够——兄弟分支的字段可能未被访问，用它选路就会让未访问分支的值控制跳转。违反时报 `edge_ref_not_mustpass` / `field_ref_not_mustpass`，并指明 `refPage`。

**两种等价的重算组织**（`resolve_route`）
- **全量**：每次从入口重新解释全部页面路由（`mode: "full"`）。
- **局部**：保存已访路径与各路边的取值；改动某字段时，从**最早受影响的路由边**开始重算后缀，之前的边复用（`mode: "incremental"` + `previousPath` + `changedFieldIds`）。
- 两者保证还原**相同的当前合法页面序列**（前后端各 131 条路由夹具 + 随机对拍锁定一致）。
- 20 页样例：回改第 2 页 → 复用 0 条、重判 18 条；回改末页 → 复用 16 条、重判 2 条。

**填写与导航**
- 下一步**只校验本页当前显示字段**；后退保留草稿。
- 修改早期答案会即时重算路径；**退出路径的答案**进入本机暂存区，**不参与条件与提交**，重新进入前按当前定义复核，不能靠暂存值绕过必填。
- 当前位置被移出路径时，落到**最早需要重填的页面**（`landing_page → earliest_refill`），不强留原页号。

**服务端提交（独立重跑路由 + 路径见证）**
- 服务端**独立**从入口重跑路由，只接纳**本路径上**的有效答案：
  - 携带**未访问页面**的值 → `409 unvisited_values`；
  - 提交携带的已访路径与服务端重算不一致（伪造跳转，如直接跳确认页）→ `409 route_mismatch`；
  - 成功时返回 **`pathWitness`**（合法页面序列 + 每步首条成立边）。
- 提交后的草稿被冻结：再次保存/恢复 → `409 already_submitted`。

**保存与恢复（换版不自动迁移）**
- 草稿保存：**发布版 `version_id`**、**内容锚点 `contentAnchor`**（版本定义的哈希）、**已访路径 `visitedPath`**、**当前页 `currentPage`**。
- 草稿绑定旧版（已有新发布版）或内容锚点不符时，`restore` / `submit` 明确拒绝（`stale_version` / `version_changed`），**不会把本次填写自动迁移到新定义**。

---

## 2. 目录

```
backend/
  app/
    core/model.py        # 定义校验：id/类型/操作数类型/未知引用/环检测/拓扑
    core/pages.py        # 分页布局：页面图/条件边+默认边/必经规则/路由与局部重算
    core/decimal_util.py # 精确定点解析（整数 minor units）
    core/engine.py       # 解释求值 + 编译计划 + 探针核对
    core/seed.py         # 虚构样例：家用器具表 / 个人-单位向导 / 二十页向导
    services/            # forms / drafts / submissions / bench
    main.py              # FastAPI 路由（API + 可选托管前端）
    openapi.py           # OpenAPI 3.1 标签化文档 + Swagger UI
  tests/test_api.py      # 32 个后端/Python 语义 + 分页路由测试
  scripts/gen_parity.py  # 生成跨引擎一致性夹具（含分页路由夹具）
frontend/
  src/engine.ts          # 与后端逐字对齐的 TS 引擎（解释 + 编译）
  src/routing.ts         # 与后端对齐的页面路由（全量 + 局部重算 + 落点）
  src/decimal.ts         # BigInt 精确定点
  src/components/WizardForm.tsx   # 分页填写：路径条/本页校验/后退/暂存
  src/components/PageLayoutCard.tsx # 设计器：页面与条件边编辑器
  src/pages/             # 总览 / 设计 / 填写 / 提交列表 / 验证实验室
  src/__tests__/         # 引擎语义测试 + 264 条字段夹具 + 131 条路由夹具
shared/parity-fixtures.json
Dockerfile / docker-compose.yml
```

---

## 3. 本地启动（容器内已预装运行时）

### 方式 A：Docker Compose（评审环境含 Docker 时）
```bash
docker compose up --build
# 前端+API: http://localhost:8000   Swagger: http://localhost:8000/docs
```
Compose 会起 PostgreSQL 18 与单服务（FastAPI 同时托管构建后的 SPA）。
> 说明：当前开发容器内没有 docker CLI，因此 Compose 镜像构建未在本轮实测；本轮实测走的是方式 B 的直接运行与完整测试。

### 方式 B：本机直接运行（本仓库默认预装了 PG）
```bash
# 1) 后端
cd backend
/opt/python-3.12/bin/python3 -m venv .venv
.venv/bin/pip install -r requirements-dev.txt
DATABASE_URL=postgresql://ccdev:ccdev@127.0.0.1:5432/ccdev FORMS_SCHEMA=forms_dev \
  .venv/bin/python -m uvicorn app.main:app --host 0.0.0.0 --port 8000
# 表结构在启动时自动建立；样例表单自动 seed 并发布 v1

# 2) 前端（开发热更新，代理 /api 到 8000）
cd frontend
/opt/node-22/bin/npm install
/opt/node-22/bin/npm run dev   # http://localhost:5173
```
> 只跑单服务也可：`cd frontend && npm run build` 后，FastAPI 会托管 `frontend/dist`，直接访问 `http://localhost:8000`。
>
> 启动时会自动 seed 并发布三张虚构样例的 v1：单页“家用辅助器具登记表”、分页“个人 / 单位登记向导”、分页“二十页向导（回改演示）”。

---

## 4. 本地账号（虚构）

| 用户名 | 密码 | 角色 |
| --- | --- | --- |
| `admin` | `admin123` | 设计者（建表/发布） |
| `clerk` | `clerk123` | 填写员 |
| `reviewer` | `review123` | 复核员 |

页面左下角可切换身份（通过 `X-User` 请求头传递）。所有数据为虚构样例。

---

## 5. 验证方式

### 自动化测试（本轮已实际执行通过）
```bash
# 后端 32 个测试（隔离 schema forms_test，自动重建）
cd backend
FORMS_SCHEMA=forms_test .venv/bin/python -m pytest tests -q
# 实测 => 32 passed

# 前端 412 个测试（9 引擎语义 + 264 字段夹具 + 131 路由夹具 + 路由行为 + 1 夹具计数自检）
cd frontend
/opt/node-22/bin/node ./node_modules/vitest/vitest.mjs run   # 实测 => 412 passed
/opt/node-22/bin/node ./node_modules/typescript/bin/tsc -b --noEmit   # 无错误
```
跨引擎夹具由 `backend/scripts/gen_parity.py` 生成：字段语义 264 条（比对 `visible/effective/errors/ignoredHidden`）+ 分页路由 131 条（比对 `pages`），后端与前端逐一核对。

### 本轮已实测的结论
- 后端 pytest：**32 passed**；前端 vitest：**412 passed**；`tsc -b` 无错误；`vite build` 成功。
- **接口级端到端**（`uvicorn` + `curl`/脚本，隔离 schema `forms_e2e`）实测：
  - 分页样例：单位路径 `p_intro→p_org→p_handler→p_confirm→p_submit`；个人路径跳过经办人页。
  - 单位→个人切换后，经办人答案进入本机暂存（`stash: handler_name, handler_phone`），退出申请；
  - 携带未访页值提交 → `409 unvisited_values`；伪造已访路径直接跳确认 → `409 route_mismatch`（返回服务端重算的真实路径）；
  - 干净提交 → `200`，返回 `pathWitness`，有效答案不含经办人字段；
  - 20 页向导回改：全量路径 21 页；回改末页复用 16 条/重判 2 条（移除 w19），回改第 2 页复用 0 条/重判 18 条（移除 w03），两者均与全量重算一致；
  - 已提交草稿再次保存/恢复 → `409 already_submitted`；
  - 发布后再改稿：旧草稿 restore / submit → `409 stale_version`（不自动迁移）。
  - `/`、`/assets/*.js`、`/docs`、`/openapi.json`、任意 SPA 路由均返回 200。
- **未执行**：本容器无 Chromium 可执行文件，未能做真实浏览器点击走查；UI 交互语义由前端单元测试（`routing.test.ts`）覆盖。
- Docker Compose 镜像构建未在本轮实测（开发容器内无 docker CLI）；本轮通过方式 B 直接运行验证。

### 手工验证脚本（浏览器中）
打开 `http://localhost:8000`（或开发态 `http://localhost:5173`），按下列步骤复现题目要求：

1. **单页“先填设备再改否”**：进入“家用辅助器具登记表” → 填写 → “是否携带设备”选“是”，填设备编号与类别 → 改回“否”。设备字段隐藏，输入进入“本机草稿暂存”；提交后有效答案不含设备号。
2. **分页向导（个人 / 单位）**：进入“个人 / 单位登记向导（分页样例）” → 开始填写。
   - 第 1 页“申请主体”选“单位” → 下一步经“单位信息”“经办人”到确认；在“经办人”页填好后返回第 1 页改成“个人” → 路径条变为 `主体→个人→确认→提交`，“经办人”离开路径，其答案进入“退出路径的本机暂存”，正式提交不含经办人字段。
   - 若停留在“经办人”页时路径把它移出，会**落到最早需要重填的页面**（个人页），而不会强留原页号。
3. **二十页向导（回改演示）**：进入后逐页下一步；在第 2 页切换“完整 / 跳过第 3 页”，注意“页面路径（合法序列）”条与“路由局部重算：从第 N 页开始重判（复用 X 条边，重判 Y 条）”的差异；再回改末段第 18 页的快捷开关，对比重判范围明显更小。
4. **设计器**：设计页右侧“页面分支”可增删页面、编辑有序条件边与唯一默认边、设置入口/提交页；每个字段可指定所属页面。尝试让某页条件读取兄弟分支的字段会立即报 `field_ref_not_mustpass`，无法发布。
5. **验证实验室**（左侧导航）一键运行全部，新增：
   - 非必经页字段被后页读取 → 发布被拒（`field_ref_not_mustpass`）；
   - 20 页回改第 2 页 / 末页的重判范围对比；
   - 伪造已访路径直接跳确认 → `409 route_mismatch`（路径见证）。

### OpenAPI / Swagger UI
- 文档：`http://localhost:8000/docs`（OpenAPI 3.1，按 `meta/forms/engine/drafts/submissions` 分组，含本地账号安全方案 `X-User`）。

---

## 6. 关键 API 速览

| 方法 | 路径 | 说明 |
| --- | --- | --- |
| GET | `/api/forms` · `/api/forms/{id}` | 列表 / 详情（含依赖图、版本、分页布局 `layout`） |
| PUT | `/api/forms/{id}/draft` | 保存设计草稿（校验失败 422） |
| POST | `/api/forms/{id}/validate` | 仅校验定义，返回依赖图 |
| POST | `/api/forms/{id}/publish` | 发布不可变版本 + 编译并核对条件计划（分页定义同时校验路由） |
| POST | `/api/forms/{id}/preview` | 用当前定义（解释语义）预览有效集合 |
| POST | `/api/forms/{id}/route` | 设计期：按当前（未发布）定义重解释页面路径 |
| POST | `/api/versions/{vid}/evaluate` | 服务端复核任意答案的有效集合 |
| POST | `/api/versions/{vid}/route` | 重新解释页面路由（`mode=full` 全量 / `mode=incremental` 局部） |
| POST | `/api/versions/{vid}/plan/rebuild` | 重建并核对编译计划 |
| POST | `/api/drafts` | 基于版本创建草稿（分页草稿含 `visitedPath`/`currentPage`/`contentAnchor`） |
| PUT | `/api/drafts/{id}` | 乐观锁保存（`expectedRevision`）；分页时重算路由、退出路径值入暂存 |
| GET | `/api/drafts/{id}/restore` | 分页草稿按当前定义复核并恢复（回落到最早需重填页）；换版不迁移 |
| POST | `/api/drafts/{id}/submit` | 正式提交（幂等请求号 + 版本 + 修订）；分页时独立重跑路由并返回 `pathWitness` |
| GET | `/api/submissions` | 提交列表（含已访路径快照） |
| POST | `/api/versions/{vid}/bench` | 20 分支解释/编译性能对照 |

---

## 7. 设计取舍说明

- **发布即编译**：每次发布同时编译条件计划并用解释引擎对拍，保证两者一致后才可发布；引擎版本或定义哈希变化时计划自动失效。
- **三处同源**：前端 `engine.ts` 与后端 `engine.py` 采用相同的数据形状与拓扑排序，264 条夹具用例逐条比对锁定一致性。
- **十进制无浮点**：全链路整数 minor units（Python `int` / TS `BigInt`），超精度拒绝而非舍入。
- **隐藏值不可伪造**：服务端以自身求值结果为准，客户端塞入的隐藏字段一律丢弃并记录于 `ignoredHidden`。
