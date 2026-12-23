# U校园「自动刷课」业务流程规格（Python 重写实现依据）

> **依据**：`D:\file\_unipus_src\src\main\java\org\unipus\` 反编译源码（只读逆向，未改动）。
> **用途**：给 Python 重写者当行为契约。凡是写「必须」「一定」的，都是源码里可验证的硬逻辑；凡是标 **【不确定】** 的，是反编译推断或边界未验证，附推断依据，实现时按保守方向处理。
> **接口名约定**：本文用 `UnipusRequest` 的 Java 方法名作为接口名（如 `getAnswer`），与 API_SPEC 对齐；括号内附 HTTP 路径便于核对。

---

## 0. 基线、源码状态与结论先行

### 0.1 本次逆向实际读取的文件

| 文件 | 作用 | 行数 |
|---|---|---|
| [Learn.java](../../_unipus_src/src/main/java/org/unipus/unipus/Learn.java) | **核心学习循环**：课程 → 单元 → 任务三级遍历、答案获取、提交、得分校验、拟人化停顿 | 507 |
| [CourseDetail.java](../../_unipus_src/src/main/java/org/unipus/unipus/CourseDetail.java) | 课程节点树（`Node` / `Role` / `BaseType` 枚举）、任务起止时间表 | 372 |
| [Task.java](../../_unipus_src/src/main/java/org/unipus/unipus/Task.java) | 单账号单课程任务：登录、课程选择、状态机、暂停/停止/冷却、`Learn` 调用 | 459 |
| [TaskManager.java](../../_unipus_src/src/main/java/org/unipus/unipus/TaskManager.java) | 任务注册表、线程池、监听器、异常兜底 | 373 |
| [UnitTaskSituation.java](../../_unipus_src/src/main/java/org/unipus/unipus/UnitTaskSituation.java) | 单元内节点进度树（`finishProgress` / `duration` / `role`） | 236 |
| [Answer.java](../../_unipus_src/src/main/java/org/unipus/unipus/Answer.java) | 单题答案对象（`answer` / `analysis` 二次 JSON 解析） | 95 |
| [SpeedConfig.java](../../_unipus_src/src/main/java/org/unipus/config/SpeedConfig.java) | 速度档位 / 抖动 / 休息 / LLM 配置，`settings.properties` 加载 | 230 |
| [LlmAnswerer.java](../../_unipus_src/src/main/java/org/unipus/llm/LlmAnswerer.java) | LLM 兜底答题（OpenAI 兼容 `/chat/completions`） | 190 |
| [UnipusRequest.java](../../_unipus_src/src/main/java/org/unipus/web/UnipusRequest.java) | 全部 HTTP 接口定义、Cookie、401 重试、请求录制 | 1039 |
| [WebUtils.java](../../_unipus_src/src/main/java/org/unipus/util/WebUtils.java) | 提交体构造、`x-annotator-auth-token` JWT 生成 | 389 |
| [StringProcesser.java](../../_unipus_src/src/main/java/org/unipus/util/StringProcesser.java) | 答案解密（AES/ECB/NoPadding）、HTML→纯文本、非法字符清洗 | 121 |

### 0.2 ⚠ 源码已不是"纯反编译版"

`Learn.java`、`SpeedConfig.java`、`LlmAnswerer.java` 带 `[本地新增]` 标记；对照 upstream 仓库
`D:\file\u-campus\DusterCule__UnipusHelperPro\UnipusHelperPro-main\...\Learn.java`（24440 B，本副本 27604 B）可确认以下改动是**后加的**，不是平台协议的一部分：

| 改动 | 位置 | 对 Python 重写的意义 |
|---|---|---|
| 拟人化节奏 `paceSleep` / `taskGapMs` / `restMsIfDue` | `Learn.java:171-175, 375, 491-506` | 自研节流，非平台要求，但**必须保留**（防封） |
| LLM 兜底答题 | `Learn.java:336-347` | 自研能力，可替换 |
| `checkpoint(task)` 协作式停止/暂停检查 | 全文 20+ 处 | Java GUI 特有；Python 用 `asyncio.CancelledError` / `threading.Event` 等价实现 |
| 所有请求显式透传 `jwt` | 各 `request.xxx(..., task.getUser().getJwt())` | upstream 靠 Cookie，本版**同时**发 `Authorization` 头 |
| `SpeedConfig` / `LlmAnswerer` 两个新类 | 新文件 | 纯本地 |

**结论**：协议层（接口、参数、提交体）以 `UnipusRequest` + `WebUtils` 为准；节奏/答题策略层是本项目自己的，可按需重设计。

### 0.3 结论先行（5 条，避免误读）

1. **没有"周期性上报进度"**。整套协议里没有任何 `progress_report` / `heartbeat` / `study_time` 接口；一个 task 的完成方式是**一次性 `submit` 提交答案**。详见 §3.1。
2. **没有真实的视频播放**。`video-point-read`（视频点读）被归入"预设学习类"，只发一个 `quesDatas: []` 的空提交；没有时长、没有倍速、没有播放器。
3. **没有本地进度库**。断点续刷完全依赖服务端 `finishProgress`（100.0 即视为完成），客户端每次启动重新查询。
4. **得分 0 会自杀式暂停**（仅当题目含客观题 `questionType ∈ {1,3}` 时判定），见 §4.4.2。
5. **单任务串行、多任务并行**：`TaskManager` 线程池 = CPU 核数，每个 `Task`（账号×课程）一线程，任务内部全串行。

---

## 1. 任务树模型

### 1.1 层级与数据来源

平台侧是「课程 → 教程(资源) → 单元 → 章节 → 任务」五层，客户端实际只操作到 **task（叶子节点）**：

```
账号 (User: jwt, openId, appUserId, ssoId, name, schoolName)
└─ CourseListResponse.Course[]            ← getCourseList()
   └─ CourseResource (教程/资源)          ← 选中后即本次"刷课"的单位
      ├─ id             (long)  资源ID，用于 getCourseResourceInfoById / getTotalAndUnitSituation
      ├─ instanceId     (String) "course-v2:xxx"，课程实例ID
      ├─ strategyId     (int)   策略ID，用于 getRequiredPartofCourse
      ├─ finishPointNum / totalPointNum  ← 仅用于 UI 进度显示
      └─ 学习范围：
         ├─ CourseDetail.Node[] units     ← getAllTasksofCourse() 返回的完整节点树
         │  └─ Node (role=unit) → section → node → **link/group 叶子 = task**
         └─ requiredTasks: Map<unitNodeId, List<taskId>>   ← getRequiredPartofCourse()
```

**关键点：客户端把三份数据"拼"起来用，任何一份缺失都会导致跳过或报错：**

| 数据 | 来源接口 | 提供什么 | 缺失后果 |
|---|---|---|---|
| 节点树 `CourseDetail` | `getAllTasksofCourse`（`/course/api/course/{instanceId}/default`） | task 的 `id / role / name / question_num / base[]` | 解析失败 → `CourseInstanceInitException` → 任务 ERROR「不支持的教程类型」 |
| 必修清单 `requiredTasks` | `getRequiredPartofCourse`（`POST /api/tla/courseStudyStrategy/detail`） | `unitId → [taskId...]` | 单元被判为"无必修课程"直接跳过（`Learn.java:225-228`） |
| 单元进度树 | `getUnitTaskSituation`（`/api/tla/learningDetail/studyRecord/unitTaskSituation`） | 每个叶子节点的 `finishProgress` | 解析为 null → NetworkException → ERROR |
| 任务起止时间 | `getTaskTimeInfo`（`/course/api/v2/course_progress/{instanceId}/{unitNodeId}/{openId}/default`） | `leafs[nodeId].start_time / end_time`（**秒**） | 请求失败 → NetworkException → ERROR（**注意：不是跳过**） |

### 1.2 `Node.Role` 枚举（`CourseDetail.java:197-215`）

| Role | 含义（推断） | 是否可学习 |
|---|---|---|
| `UNIT` | 单元 | 否（容器） |
| `SECTION` | 单元内板块（如 "Unit preview"） | 否（**该层无 `url` / `ref-out` 字段**） |
| `NODE` | 章节/知识点容器 | 否（容器） |
| `LINK` | 叶子：真正挂题的任务节点 | **是** |
| `GROUP` | 叶子：题目组 | **是**（`getQuestionType` 认可 `GROUP` 与 `LINK`，`CourseDetail.java:132`） |

> **【不确定】** `LINK` 与 `GROUP` 的语义差异：源码两者处理完全等价，`linkType` 字段只在 `role==LINK` 时解析、但从未被业务逻辑读取。推断 `LINK` 是"跳转式资源节点"、`GROUP` 是"题目组"，但反编译无法确证。

### 1.3 `Node.BaseType` 全枚举（`CourseDetail.java:220-241`，即平台 JSON 的 `base` 字段，逗号分隔多值）

| 枚举 | 平台字符串 | 中文含义（推断依据） | 处理分支 |
|---|---|---|---|
| `MATERIAL_BANKED_CLOZE` | `material-banked-cloze` | 选词填空（题库型完形） | 取答案→提交 |
| `SINGLE_CHOICE` | `single-choice` | 单选 | 取答案→提交 |
| `SHORT_ANSWER` | `short_answer` | 简答 | 取答案（`analysis.children[].analysis`）→提交 |
| `TRANSLATION` | `translation` | 翻译 | 取答案→提交 |
| `TEXT_LEARN` | `text-learn` | 文本学习/文档阅读 | **预设学习类**：不取答案，空提交 |
| `DISCUSSION` | `discussion` | 讨论 | **跳过**（在 `INVALID_TYPES`） |
| `INPUT` | `input` | 输入框类（注释说"主要出现在 role=link"） | **预设学习类**：空提交 |
| `VIDEO_POINT_READ` | `video-point-read` | 视频点读（看视频打点） | **预设学习类**：空提交（**不播放视频**） |
| `RICH_TEXT_READ` | `rich-text-read` | 富文本阅读 | **预设学习类**：空提交 |
| `VOCABULARY` | `vocabulary` | 词汇 | **预设学习类**：空提交 |
| `SEQUENCE` | `sequence` | 排序/连线 | 取答案→提交 |
| `BASIC_SCOOP_CONTENT` | `basic-scoop-content` | 基础内容块（推断：内容型小题） | 取答案→提交 |
| `VIDEO_POPUP` | `video-popup` | 视频弹窗题 | 取答案→提交 |
| `WRITING` | `writing` | 写作 | 取答案（`analysis.analysis` 单段）→提交 |
| `MULTI_FILE_UPLOAD` | `multiFileUpload`（原始驼峰） | 多文件上传 | **跳过** |
| `EXIT_TICKET` | `exit-ticket` | 出门票/课堂小测 | **跳过** |
| `MULTICHOICE` | `multichoice` | 多选 | **跳过**（源码明确不支持） |
| `UNKNOWN` | `__unknown__` | 未识别 | **跳过**（`getQuestionTypes` 直接抛异常） |

**注意**：用户需求里提到的「音频」**不存在于枚举中**，源码也没有任何音频处理分支。推断：音频资源以 `video-point-read` 或 `text-learn` 形式下发，或根本不进入必修清单 —— **【不确定】**，实现时按"未知类型→跳过"兜底。

类型字符串解析是**宽松匹配**（`BaseType.fromString`，`CourseDetail.java:282-302`）：忽略大小写、`_` 与 `-` 互换、驼峰自动转连字符（`multiFileUpload` → `multi-file-upload`）。Python 实现建议直接照抄这套归一化，避免平台字符串变体导致误判 `UNKNOWN` 而整单元跳过。

### 1.4 类型 → 分支矩阵（唯一事实来源：`Learn.java:250-356`）

三个集合（`CourseDetail.java:19-21`）决定一切：

```java
INVALID_TYPES = [DISCUSSION, MULTI_FILE_UPLOAD, EXIT_TICKET, MULTICHOICE, UNKNOWN]   // 任何命中 → 跳过
STUDY_MODES   = [RICH_TEXT_READ, TEXT_LEARN, VIDEO_POPUP, VOCABULARY, DISCUSSION, INPUT, VIDEO_POINT_READ]  // submitType=2
PRESET_MODES  = [RICH_TEXT_READ, TEXT_LEARN, VOCABULARY, INPUT, VIDEO_POINT_READ]  // 不取答案，空提交
```

判定顺序（**顺序不能变**，Python 必须照抄）：

1. `questionTypes.size() != 1` → 跳过（多题任务不支持，`Learn.java:277-279`）
2. `questionTypes ∩ INVALID_TYPES ≠ ∅` → 跳过（`:281-286`）
3. `set(questionTypes) ⊆ PRESET_MODES` → **预设学习分支**：不调 `getAnswer`，`ids=[0]`、`answers=[[]]`，直接构造提交体（`:289, 351-356`）
4. 否则 → **取答案分支**：调 `getAnswer` → 解密 → 按题型抽取 → 必要时 LLM 兜底（`:292-350`）
5. 组装提交体 → `submit` 循环（`:359-441`）

**分支细节：**

| 类型 | 取答案来源（`Answer` 对象字段） | 代码 |
|---|---|---|
| `MATERIAL_BANKED_CLOZE` / `SINGLE_CHOICE` / `SEQUENCE` / `BASIC_SCOOP_CONTENT` / `TRANSLATION` / `VIDEO_POPUP` | `questionAnswers.children[*].answer[0]`（每空取数组第 1 个） | `:318-321` |
| `SHORT_ANSWER` | `questionAnalysis.children[*].analysis` | `:322-324` |
| `WRITING` | `questionAnalysis.analysis`（单段） | `:325-327` |
| `RICH_TEXT_READ` / `TEXT_LEARN` / `VIDEO_POINT_READ` / `VOCABULARY` / `INPUT` | **不取**（`break`） | `:328-329` |
| 其他 | `throw IllegalStateException` | `:330-331` |

> 第 4 组是**死代码**：这些类型已在第 3 步被 `PRESET_MODES` 旁路，永远走不到。保留仅为完整性。
>
> 取答案时 `try/catch (NullPointerException)` 包住 switch（`:333-335`）：`answer` 字段为 null → `getChildren()` NPE → 吞掉并继续（随后会触发 LLM 兜底）。**只捕获 NPE**，其他异常继续上抛。

---

## 2. 单个任务的执行流程

### 2.1 调用链总览

```
TaskManager.startTask(taskId)
└─ executor.submit(Task::run)                    @线程池，每 Task 一线程
   ├─ login()             → login(), getUserInfo()
   ├─ getCourseList()     → 选课（1 课程 1 教程自动选；>1 弹窗）
   ├─ 课程有效期校验（startTime < now < endTime，否则 ERROR 退出）
   └─ Learn.startLearn(task, resource)
      ├─ checkpoint → getCourseResourceInfoById → 拿 5 个 ID
      ├─ checkpoint → getAllTasksofCourse     → CourseDetail 树
      ├─ checkpoint → getRequiredPartofCourse → unitId→taskId[] 映射
      ├─ checkpoint → getTotalAndUnitSituation→ 总进度 + 单元列表
      ├─ 总进度 == 100 → COMPLETED，直接返回 true
      └─ for unit in unitList:                 ← 串行
         ├─ unit.finishProgress == 100 → continue（跳过）
         ├─ paceSleep(taskGapMs)               ← 拟人化停顿
         ├─ finishedUnits++；restMsIfDue() → 可能 paceSleep(20~90s)
         └─ learnUnit(task, unit)
            ├─ getTaskTimeInfo        → initTaskTimes()（秒级 start/end）
            ├─ getUnitTaskSituation   → 单元内节点进度树
            ├─ requiredTasks.get(unitNodeId) → 空 → return false（跳过该单元）
            ├─ needLearnTasks = required.filter(finishProgress != 100.0)
            ├─ 空 → return false（跳过）
            └─ for taskId in needLearnTasks:   ← 串行
               └─ learnTask(task, taskId)
                  ├─ 时间窗校验（start/end 均非 0 且 now 不在区间 → 跳过）
                  ├─ getQuestionTypes → 类型判定 / 跳过
                  ├─ getAnswer → decrypt → 逐题抽答案（+ LLM 兜底）
                  ├─ WebUtils.createSubmitBody
                  ├─ loop: submit  ← 限速 5/min + 600001/600002 冷却 2min 重试
                  ├─ getTaskInfo(version) → 得分 0 校验 → 可能 suspendTask()
                  └─ getCourseList → 刷新 UI 进度（finishPointNum/totalPointNum）
```

### 2.2 伪代码（可直接对照实现）

```python
def start_learn(task, resource):
    # ---- 5 次元数据请求，任何一次失败 → 整个 Task ERROR（不是跳过）----
    info   = api.get_course_resource_info_by_id(resource.id)          # 5 个 ID
    course = CourseDetail.parse(api.get_all_tasks_of_course(resource.instance_id))
    req_map= api.get_required_part_of_course(resource.strategy_id, info.course_resource_id).to_map()
    total  = api.get_total_and_unit_situation(info.course_resource_id, user.app_user_id)

    if total.total_detail.finish_progress == 100.0:
        task.mark_completed(); return True

    finished_units = 0
    for unit in total.unit_list:                      # 注意：不按 required 过滤
        if task.stop_requested: return False
        if unit.finish_progress == 100.0: continue    # float 相等比较
        pace_sleep(task.gap_ms(), "模拟阅读停顿")      # 2~6s × 档位 × 抖动
        finished_units += 1
        rest = speed.rest_ms_if_due(finished_units)   # 每 8 个单元
        if rest > 0: pace_sleep(rest, "随机休息")
        learn_unit(task, unit)                        # 返回 False 只是"跳过"，继续下一个
    return True


def learn_unit(task, unit):
    course.init_task_times(api.get_task_time_info(instance_id, user.open_id, unit.node_id))
    progress = UnitTaskSituation.parse(api.get_unit_task_situation(unit.node_id, resource_id,
                                                                   user.app_user_id, user.sso_id))
    required = req_map.get(unit.node_id)              # ← 空 → 单元跳过
    if not required: return False
    need = [t for t in required if progress.by_node_id(t).finish_progress != 100.0]
    if not need: return False                         # ← 全完成 → 单元跳过
    for tid in need:
        learn_task(task, tid)                         # 失败只记"不支持的任务"，不中断单元
    return True


def learn_task(task, tid):
    # 1) 时间窗
    s, e = course.start_time(tid), course.end_time(tid)
    if s and e and not (s < now_s() < e): return False

    # 2) 类型
    types = course.get_question_types(tid)            # UNKNOWN / 非 LINK|GROUP → 异常 → 跳过
    if len(types) != 1: return False
    if set(types) & INVALID_TYPES: return False

    # 3) 答案
    if set(types) <= set(PRESET_MODES):               # 预设学习：不取答案
        ids, answers = [0], [[]]
    else:
        plain = StringProcesser.decrypt(api.get_answer(instance_id, tid, user.open_id).data, .k)
        ids, answers = [], []
        acc = []                                      # ⚠ 注意：所有小题共用同一个 list（见 §8.2）
        for i in range(course.question_num(tid)):
            a = Answer.parse_index(plain, i)
            before = len(acc)
            try:  extract_by_type(a, types[i], acc)   # 见 §1.4 表
            except NullPointerException: log_error()  # 平台答案缺失
            if len(acc) == before and speed.llm_enabled:
                acc += LlmAnswerer.answer(a.content, types[i].name, "")
            answers.append(acc); ids.append(a.id)

    # 4) 提交（带本地限速 + 服务端限流重试）
    body = create_submit_body(ids, answers, group_id=tid, course_id=instance_id,
                              open_id=user.open_id, question_types=types)
    while True:
        prune(submit_ts, 60s)
        if len(submit_ts) >= 5:
            task.wait_for_cooldown(oldest + 60s - now, "提交速度太快了，休息一下")
        pace_sleep(speed.delay_ms(), "提交前停顿")     # 1.5s × 档位 × 抖动
        resp = api.submit(body, user.open_id)          # POST /course/api/v3/newExploration/submit
        submit_ts.append(now())                        # ⚠ 失败也计数
        if resp is None or not resp.ok: raise NetworkError
        if resp.code not in (0, 600001, 600002): raise NetworkError
        if resp.code in (600001, 600002):              # 服务端限流
            task.wait_for_cooldown(120s, "提交速度太快了，休息两分钟"); continue
        verify_score(task, tid, resp.data.version, resp.data.state.score_avg)
        break

    # 5) 刷新 UI 进度（失败只 warn，不影响任务结果）
    for c in api.get_course_list().course_list:
        for r in c.course_resource_list:
            if r == task.current_resource:
                TaskManager.update_task_progress(task.id, r.finish_point_num, r.total_point_num)
    return True
```

### 2.3 环节 → 接口对照表

| # | 环节 | 接口名 | 方法 + 路径 | 关键参数 / 返回 |
|---|---|---|---|---|
| 0 | 登录 | `login` | `POST sso.unipus.cn/sso/0.1/sso/login` | `{username, password, remember:true, agreement:true, service:"https://uai.unipus.cn/home"}` → `rs.jwt / rs.openid / rs.username` |
| 0.5 | 用户信息 | `getUserInfo` | `GET uai.unipus.cn/api/account/user/info` | → `appUserId / ssoId / schName / name` |
| 1 | 课程列表 | `getCourseList` | `GET uai.unipus.cn/api/cmgt/course/getCourseListByStudent` | → `courseList[].courseResourceList[]` |
| 2 | 教程信息 | `getCourseResourceInfoById` | `GET uai.unipus.cn/api/cmgt/course/getCourseResourceInfoById/{id}` | 入参=`resource.id`；出参 `courseResourceId / resourceId / courseInstanceId / strategyId / courseName / tutorial.resourceName` |
| 3 | 全部节点树 | `getAllTasksofCourse` | `GET ucontent.unipus.cn/course/api/course/{instanceId}/default` | 入参=`resource.instanceId`（**不是** courseInstanceId）；出参 `code==0` + 课程 JSON |
| 4 | 必修清单 | `getRequiredPartofCourse` | `POST uai.unipus.cn/api/tla/courseStudyStrategy/detail` | body `{id: strategyId, courseResourceId}`；出参 `value.courseUnitStrategyList[].{unitId, requiredTask[]}` |
| 5 | 总/单元进度 | `getTotalAndUnitSituation` | `GET uai.unipus.cn/api/tla/learningDetail/studyRecord/totalAndUnitSituation?id=&appUserId=` | `id` = `courseResourceId`（**long**，不是 resourceId） |
| 6 | 任务起止时间 | `getTaskTimeInfo` | `GET ucontent.unipus.cn/course/api/v2/course_progress/{instanceId}/{unitNodeId}/{openId}/default` | 需 `x-annotator-auth-token`；出参 `rt.leafs[nodeId].{start_time,end_time}`（**秒**） |
| 7 | 单元任务进度 | `getUnitTaskSituation` | `GET uai.unipus.cn/api/tla/learningDetail/studyRecord/unitTaskSituation?nodeId=&id=&appUserId=&ssoId=` | 出参递归树，叶子带 `finishProgress / duration / scoreTaskFlag` |
| 8 | **取答案** | `getAnswer` | `GET ucontent.unipus.cn/course/api/v3/answer/{instanceId}/{taskId}/default` | 需 `x-annotator-auth-token`；出参 `{code:0, data:"unipus.<hex>", k:"<keyfrag>", publish_version}` |
| 9 | **提交答案** | `submit` | `POST ucontent.unipus.cn/course/api/v3/newExploration/submit` | 需 `x-annotator-auth-token`；body 见 §2.4 |
| 10 | 题目信息/得分 | `getTaskInfo` | `GET ucontent.unipus.cn/api/mobile/user_module/{instanceId}/{taskId}-{version}` | `version` 来自 submit 响应；出参 `data.state.__EXTEND_DATA__.__SUMMARY__.answerList` |
| 11 | 进度刷新 | `getCourseList` | 同 #1 | 取 `finishPointNum / totalPointNum` |

**鉴权要点**（Python 必须复刻）：

- `Authorization: <jwt>` 原样发送（**不带** `Bearer` 前缀）；`UnipusRequest.execute()` 遇 401 会**自动加 `Bearer ` 重试一次**（`:91-105`）。
- 所有 `ucontent.unipus.cn` 的接口额外需要 `x-annotator-auth-token`：HS256 JWT，claims 为
  `{open_id, name:"", email:"", administrator:false, exp: now+365天(毫秒!), iss:"c4f772063dcfa98e9c50", aud:"edx.unipus.cn"}`，
  密钥 = `"a824b379f126b8b7aa5e33dee83fb0a05aa7462c"` 的 UTF-8 字节（`WebUtils.java:30-58`）。
- `User-Agent: UnipusHelperPro/1.0` 全局固定（含 LLM 请求）。
- 超时：连接 20s / 读 40s / 写 40s / 总 60s（`UnipusRequest:49-55`）。

### 2.4 提交体结构（`WebUtils.createSubmitBody`）

**A. 预设学习类（`PRESET_MODES`，`WebUtils.java:75-88`）** —— 唯一的"学习型"上报，注意 `quesDatas` 是空数组：

```json
{
  "quesDatas": [],
  "groupId": "<taskId>",
  "isCompleted": [],
  "thirdPartyJudges": "[]",
  "submitType": 2,
  "hideLoading": true,
  "associationGroupId": "",
  "courseId": "<courseInstanceId>",
  "openId": "<openId>",
  "version": "default"
}
```

**B. 取答案类（单题，n==1，`WebUtils.java:90-151`）**：

```json
{
  "quesDatas": [{
    "instanceId": "<Answer.id>",
    "answer": "{\"value\":[],\"children\":[{\"value\":[\"<答案文本>\"],\"isDone\":true},...],\"progress\":{},\"record\":{\"url\":\"\"}}",
    "context": "{\"state\":\"submitted\"}",
    "contextVersion": 0,
    "answerVersion": 0
  }],
  "groupId": "<taskId>",
  "isCompleted": [true, ...],                 // 每空一个 true
  "thirdPartyJudges": "[{\"value\":\"<答案文本>\",\"question_type\":\"basic\",\"payloads\":[{\"recordDetail\":{\"score\":100.0,\"comment\":\"\"}}]}]",
  "submitType": 2,
  "hideLoading": false,
  "associationGroupId": "",
  "courseId": "<courseInstanceId>",
  "openId": "<openId>",
  "version": "default"
}
```

- `submitType`：题型 ∈ `STUDY_MODES` → `2`，否则 `1`（`WebUtils.java:142`、`:271-278`）。
- `answer` / `context` / `thirdPartyJudges` 都是**字符串化的 JSON**（双重编码），Python 一定要 `json.dumps` 两次。
- 每个答案文本先 `toPlainText`（jsoup 去 HTML）再 `processIlligalCharacter`（非法字符→空格）再入 body（`WebUtils.java:100`）。
- **`thirdPartyJudges` 里塞了 `recordDetail.score = 100.0`** —— 这是客户端伪造的第三方评分记录。**【不确定】**其是否为平台正常字段：注释称"按样例要求"，反编译无法验证服务端是否采纳，但对"得分"判定有直接影响，实现时保留原样。
- **参数语义错位（照抄即可）**：调用方传的是 `groupId=taskId`、`courseId=courseInstanceId`（`Learn.java:359`），名字与含义不一致，但服务端显然按此接受。

**C. 多题（n>1，`WebUtils.java:163-286`）**：会额外构造 `courseAnswer` / `courseAnswerMap` / 全满分 `submitInfo`（`score_avg:"100"`、`pass:true`、`strategy.endTime = now+30天`）。**实际走不到**，见 §8.2 第 1 条。

### 2.5 得分校验（`Learn.java:400-439`）

```
version = submit_response.data.version
info    = getTaskInfo(instanceId, taskId, version, openId)     # 失败 → 跳过校验（skipped=true）
if info 失败 or info.code != 0: skipped = true
if not skipped:
    counted = any(a.questionType in (1, 3) for a in info.data.state.__EXTEND_DATA__.__SUMMARY__.answerList)
    if counted and submit_response.data.state.score_avg == 0.0:
        task.suspend_task()                  # 阻塞式暂停，等用户点"恢复"
        弹窗告警（含 taskId、可能原因、排查指引）
```

- `score_avg` 取自 **submit 响应**（0–100 百分制，见 `SubmitResponse` 示例 `37.5`）。
- `questionType ∈ {1,3}` 是"客观题"判定依据。**【不确定】**枚举含义：示例中 `questionType: 2` 且 `rule: "subjective"`，推断 **1/3 = 客观题、2 = 主观题**；因此"纯主观题任务得 0 分"不会触发暂停。依据 `TaskInfoResponse.java:55-61` 的样例注释 + `Learn.java:420-425`。
- `getTaskInfo` 失败时**故意放行**（`skipped = true`），宁可不校验也不误暂停。

---

## 3. 进度上报的关键细节（重点纠偏）

### 3.1 协议里**没有**周期性进度上报

`UnipusRequest` 共 12 个接口（login / getUserInfo / getCourseList / getTaskTimeInfo / getRequiredPartofCourse /
getCourseResourceInfoById / getAllTasksofCourse / getAnswer / getTotalAndUnitSituation / getUnitTaskSituation /
submit / getTaskInfo），**没有任何一个用于上报"当前进度/已看时长"**。

证据链：

1. `Learn.java` 全文无定时器、无循环上报；`learnTask` 对每个 task **只发一次 `submit`**（限流重试除外）。
2. 全仓库 grep `progress_report|reportProgress|studyTime|heartbeat|watch|Timer|schedule` 仅命中
   `PersistentCookieJar`（Cookie 清理）与 `RequestManager`（请求耗时统计），与业务无关。
3. `duration` 字段只出现在**响应模型**里（`TotalAndUnitSituationResponse:82,100`、`UnitTaskSituation:206`），从不上送。

**所以：任务的"完成"= 一次成功 submit。视频/文档/阅读类任务靠 `submitType:2` + 空 `quesDatas` 让服务端标记完成。**

> 由此推论：用户需求里的「上报间隔多少秒」「进度字段怎么算」「视频时长/倍速如何体现」在本协议中**答案都是"不存在"**。
> 若产品确实要求"边播放边上报"，那属于**源码之外的新接口**（需要另行抓包研究 review/播放器接口），不要在本规格里臆造字段。

### 3.2 进度从哪来、怎么算

- **服务端唯一权威**：`getTotalAndUnitSituation` → `totalDetail.finishProgress`（0–100 浮点）与 `unitList[].finishProgress`；
  `getUnitTaskSituation` → 每个叶子 `finishProgress`（0–100 浮点）。
- **客户端"算法"只有比较**：`== 100.0` 即完成（三处：总进度 `:149`、单元 `:161`、任务 `:233`）。
  - ⚠ 用 `!=`/`==` 直接比 double；Python 是同一个坑（`== 100.0`），建议改成 `>= 99.999` 更稳。
- **UI 进度**来自 `getCourseList` 的 `finishPointNum / totalPointNum`（必修知识点计数），与 `finishProgress` 不是一套数。
  `Task.getProgressPercent()` = `tasksCompleted*100/totalTasks` 仅用于 GUI 进度条。

### 3.3 时长与播放倍速

- 客户端**从不计算、从不发送**学习时长；`duration`（秒）只读不写。
- 没有播放器、没有倍速参数、没有 seek、没有进度条上报。`video-point-read` 只是发一个空提交。
- 服务器端的 `duration` 由平台根据其它端行为（或提交记录）自行累计 —— **【不确定】**，源码中无任何线索。

### 3.4 断点续刷（源码里是免费的）

- **无本地持久化**：没有 SQLite/JSON 进度文件；唯一的本地状态是 `PersistentCookieJar`（Cookie 落盘，300s 清理周期）与 `settings.properties`。
- 每次运行都重新查三轮进度，天然实现"续刷"：

| 粒度 | 跳过条件 | 代码 |
|---|---|---|
| 课程 | `totalDetail.finishProgress == 100.0` → 直接 `COMPLETED` | `Learn.java:149-154` |
| 单元 | `unit.finishProgress == 100.0` → `continue`（**连 `learnUnit` 都不进**，省一次 `getTaskTimeInfo`+`getUnitTaskSituation`） | `:161-165` |
| 单元内 | `requiredTasks` 为空 → 跳过；`needLearnTasks` 为空 → 跳过 | `:225-237` |
| 任务 | `finishProgress != 100.0` 才进 `learnTask` | `:232-234` |
| 任务（时间） | `start/end` 均非 0 且 `now` 不在 `(start, end)` → 跳过 | `:258-266` |

- 提交失败的 task **没有重试队列**：异常直接冒泡成 `ERROR`，下次运行靠服务端进度重来。
- 若中途 stop，单元级循环 `return false`，不写任何断点 —— 全部依赖下次重查。

### 3.5 "模拟阅读停顿"到底是什么

源码里的停顿**与进度无关**，纯粹是请求节流（`[本地新增]`）：

| 停顿 | 位置 | 触发时机 | 时长 |
|---|---|---|---|
| 单元间隔 | `Learn.java:171-172` | 每个**待学单元**进入 `learnUnit` 之前 | `U(2000,6000)ms × 档位 × (1±20%)` |
| 随机休息 | `Learn.java:174-175` | 每完成 **8 个单元**（`finishedUnits % 8 == 0`） | `U(20,90)s × 档位`（**无抖动**） |
| 提交前停顿 | `Learn.java:375` | 每次 `submit` 之前 | `1500ms × 档位 × (1±20%)` |
| 限流等待 | `Learn.java:368-373, 396` | 本地 5 次/分钟 或 服务端 600001/600002 | 剩余窗口 / 固定 120s |
| 停止响应粒度 | `Learn.java:496-504` | `paceSleep` 每 500ms 检查一次 `stopRequested` | ≤500ms 即可中断 |

> ⚠ 注意变量名误导：`restEveryNTasks` 实际按**单元**计数（`finishedUnits`），不是按任务。8 个单元才休息一次，一个单元内几十个 task 连续提交是**没有** task 级间隔的。

### 3.6 如果产品坚持要"真·看视频"

不在本规格范围。需要新增：播放器/打点接口（`x-annotator` 那套 `course_progress` 可能有写接口，但源码里的 `getTaskTimeInfo` 只有 GET，未发现有写版本），以及心跳上报。**不要用当前 submit 逻辑硬套**，会得到"已完成后仍上报"的异常行为。

---

## 4. 状态判定

### 4.1 `Task.Status`（`Task.java:445-454`）

| 状态 | 含义 | 进入点 |
|---|---|---|
| `INITIALIZING` | 构造中（含登录） | 构造函数起点 |
| `READY` | 登录完成、未启动 / 已被 stop | 构造尾、`requestStop()` |
| `NEED_OPERATION` | 等用户选课 | `waitForUserOperation()` |
| `RUNNING` | 跑学习中 | `run()` 起始、`resumeTask()`、冷却结束 |
| `WAITING` | 冷却/限流等待 | `waitForCooldown()` |
| `PAUSED` | 用户暂停或 0 分自动暂停 | `requestPause()`、`suspendTask()` |
| `COMPLETED` | `startLearn` 返回 true | `Task.run():154-157` |
| `ERROR` | 任一环节失败 | 各 `catch` / `NetworkException` / `handleUncaughtTaskException` |

### 4.2 状态迁移表

| 当前 | 事件 | 下一状态 | 副作用 |
|---|---|---|---|
| RUNNING | 用户点暂停 `requestPause()` | PAUSED | `notifyAll()` 唤醒所有 wait |
| PAUSED | `checkpoint()` 命中 → `suspendTask()` | PAUSED（阻塞） | 线程挂在 `pauseLock.wait()` |
| PAUSED | 用户点恢复 `resumeTask()` | RUNNING | 若在等选课且未选完 → 留在 NEED_OPERATION |
| RUNNING | 得分 0 自动暂停 `suspendTask()` | PAUSED（阻塞） | 弹窗，等用户确认后继续 |
| RUNNING | 本地/服务端限流 | WAITING → RUNNING | 描述每 5s 在两条文案间切换 |
| RUNNING | 用户点停止 `requestStop()` | READY | `stopRequested=true`，`notifyAll()`，`Future.cancel(true)` |
| RUNNING | 任意异常 | ERROR | `handleUncaughtTaskException` → `stopTask` |

### 4.3 "已完成"的判定（三级，缺一不可）

1. **任务级**：服务端 `finishProgress == 100.0`（下一次运行才会看到；本次提交后不复查）。
2. **单元级**：`learnUnit` 正常走完 `needLearnTasks` 循环 → 返回 true → 描述"已完成"。
3. **课程级**：`startLearn` 里 `unitList` 全部遍历完 → 返回 true → `Task.Status.COMPLETED` + "任务已完成。"

> 注意：`startLearn` 返回 `true` **不代表每个 task 都成功**——被跳过的任务（不支持类型、无必修、时间窗未开）只写日志/描述，整体仍返回 true。

### 4.4 暂停的三种来源

1. **用户手动暂停**：`requestPause()` → 下一个 `checkpoint()` 阻塞（检查点粒度 = 每 500ms / 每次 API 调用前后）。
2. **得分 0 自动暂停**（详见 §2.5）：`counted && scoreAvg == 0.0` → `suspendTask()` + 弹窗。
   - 用户恢复后**继续**执行（`submitSuccess=true` 照常置位），不会重试该题。
3. **限流等待**（WAITING，非 PAUSED）：本地 5 次/分 + 服务端 600001/600002 冷却 2 分钟后**重试同一提交**。

### 4.5 跳过矩阵（返回 false 但不报错，继续下一个）

| 场景 | 触发条件 | 日志/描述 | 代码 |
|---|---|---|---|
| 单元无必修 | `requiredTasks.get(unitId)` 为空 | "已跳过: 无必修课程或均已完成" | `:225-228` |
| 单元内全完成 | `needLearnTasks.isEmpty()` | 同上 | `:235-237` |
| 多题任务 | `questionTypes.size() != 1` | 无（静默） | `:277-279` |
| 不支持类型 | 命中 `INVALID_TYPES` | "Unsupported question type ... skipped" | `:281-286` |
| 类型未知 | `getQuestionTypes` 抛 `UnknownQuestionTypeException` | "Unknown question type ... skipped" | `:269-273` |
| 时间窗未开 | `start/end != 0 && !(start < now < end)` | "has not started yet, skipped" | `:258-266` |
| 任务级失败 | `learnTask` 返回 false | "不支持的任务 ..."（描述有误导性） | `:242-245` |

### 4.6 ERROR 矩阵（抛 `NetworkException` / 未捕获异常 → 整个 Task 终止）

| 环节 | 条件 |
|---|---|
| `getCourseResourceInfoById` / `getAllTasksofCourse` / `getRequiredPartofCourse` / `getTotalAndUnitSituation` / `getTaskTimeInfo` / `getUnitTaskSituation` / `getAnswer` / `submit` | 网络失败 或 HTTP 非 2xx 或业务码不符（`getCourseResourceInfoById`/`getRequiredPartofCourse`/`getTotalAndUnitSituation` 看 `success`；`getAllTasksofCourse` 要 `code==0`；`getAnswer`/`submit` 要 `code==0`；`getTaskInfo` 要 `code==0`）。⚠ **例外**：`getUnitTaskSituation` 只看 HTTP 状态，`UnitTaskSituation.parse` 不校验 `code`/`success`（`:114-136`），错误体也会被当空树使用 |
| `submit` | `code ∉ {0, 600001, 600002}` |
| 答案解析 | `Answer.getInstanceByJSON` 索引越界、`answer` 字段非法 JSON → 未捕获异常 |
| 提交体构造 | 见 §8.2 第 1 条（尺寸不等）→ `IllegalArgumentException` |
| 课程整体 | `CourseInstanceInitException`（课程 JSON 结构不认识）→ 专门提示"不支持的教程" |

---

## 5. 速度档位与拟人化（`SpeedConfig`）

### 5.1 加载方式

- 文件：`${user.dir}/settings.properties`，UTF-8，`Properties` 格式（`SpeedConfig.load()`，`:67-112`）。
- 启动时 `Main.ensureSettings()` 若文件不存在则写出带注释的模板（`Main.java:39-50`），随后 `SpeedConfig.get().load()`。
- 单例 `SpeedConfig.get()`，全部字段非 volatile（启动一次后只读，可接受）。
- **缺失文件 = 全部使用默认值**（默认刻意偏慢）。

### 5.2 档位表（按需求列；"上报间隔"一列如实标注不存在）

| 档位名 | 上报间隔 | 随机抖动 | 随机休息 | 其他（实际生效的延迟） |
|---|---|---|---|---|
| `conservative`（默认，"保守（最安全）"）factor=1.0 | **无周期上报**（协议无此概念）；等价节流=**每次 submit 前 1.5s** | `±20%`（`speed.jitter=0.20`） | 每 **8 个单元** 一次，`20–90s`（无抖动） | 单元间隔 2–6s；submitType 等不变；`humanize=true` |
| `standard`（"标准"）factor=0.8 | 每次 submit 前 1.2s | ±20% | 每 8 单元，16–72s | 单元间隔 1.6–4.8s |
| `fast`（"快速"）factor=0.55 | 每次 submit 前 0.825s | ±20% | 每 8 单元，11–49.5s | 单元间隔 1.1–3.3s |

### 5.3 计算后生效值（含抖动极值）

| 参数 | conservative | standard | fast |
|---|---|---|---|
| `delay_ms()`（提交前）基数 | 1500 | 1200 | 825 |
| ↑ 抖动后区间 | 1200 – 1800 | 960 – 1440 | 660 – 990 |
| `task_gap_ms()`（单元间隔）原始区间 | 2000 – 6000 | — | — |
| ↑ 乘档位后 | 2000 – 6000 | 1600 – 4800 | 1100 – 3300 |
| ↑ 再抖动后 | **1600 – 7200** | **1280 – 5760** | **880 – 3960** |
| `rest_ms_if_due()`（每 8 单元） | 20000 – 90000 | 16000 – 72000 | 11000 – 49500 |

### 5.4 公式（照抄即可，Python 用 `random`）

```python
def delay_ms():                       # 每次 submit 前
    base = round(base_delay_ms * mode.factor)          # 1500 * f
    return with_jitter(base) if humanize else base

def task_gap_ms():                    # 每单元前
    base = randint(task_delay_min_ms, task_delay_max_ms)   # 默认 2000..6000（Java 含上界）
    base = round(base * mode.factor)
    return with_jitter(base) if humanize else base

def rest_ms_if_due(finished_units):
    if not humanize or rest_every_n <= 0: return 0
    if finished_units <= 0 or finished_units % rest_every_n != 0: return 0
    secs = randint(rest_min_seconds, rest_max_seconds)   # 20..90，含上界
    return round(secs * 1000 * mode.factor)              # 注意：不做抖动

def with_jitter(base):
    if base <= 0: return 0
    return max(0, round(base * (1.0 + uniform(-jitter, +jitter))))   # jitter 默认 0.2
```

> Java 的 `ThreadLocalRandom.nextLong(min, max+1)` / `nextInt(min, max+1)` 都是**含上界**的闭区间——Python `random.randint` 语义一致；不要写成 `randrange`。

### 5.5 全部可配项、默认值与 clamp 范围（`SpeedConfig.java:41-57, 89-103`）

| 键 | 字段 | 默认 | clamp | 说明 |
|---|---|---|---|---|
| `speed.mode` | `mode` | `conservative` | 仅识别 `standard/标准`、`fast/快速`，其余一律 conservative | 未知值静默降级 |
| `speed.jitter` | `jitter` | `0.20` | 0 – 0.5 | 抖动比例 |
| `speed.baseDelayMs` | `baseDelayMs` | `1500` | 0 – 60000 | 仅用于 `delayMs()` |
| `speed.taskDelayMinMs` | `taskDelayMinMs` | `2000` | 0 – 120000 | |
| `speed.taskDelayMaxMs` | `taskDelayMaxMs` | `6000` | ≥min，≤300000 | 若 max<min 会被夹到 min |
| `rest.everyNTasks` | `restEveryNTasks` | `8` | 0 – 100 | 0 = 不休息；**按单元计数** |
| `rest.minSeconds` | `restMinSeconds` | `20` | 0 – 1800 | |
| `rest.maxSeconds` | `restMaxSeconds` | `90` | ≥min，≤3600 | |
| `speed.humanize` | `humanize` | `true` | — | 总开关；false = 无抖动无休息 |
| `llm.enabled` | `llmEnabled` | `false` | — | |
| `llm.endpoint` | `llmEndpoint` | `https://api.deepseek.com` | — | 末尾 `/` 会被剥掉 |
| `llm.key` | `llmKey` | 空 | — | 空 → `llmEnabled()` 返回 false |
| `llm.model` | `llmModel` | `deepseek-flash` | — | |
| `llm.timeoutSeconds` | `llmTimeoutSeconds` | `60` | 5 – 300 | **⚠ 死配置**：从未传入 OkHttpClient（见 §6.2） |
| `llm.minIntervalSeconds` | `llmMinIntervalSeconds` | `3` | 0 – 60 | 两次 LLM 调用最小间隔 |

### 5.6 生效点只有 2 处（实现缺口，Python 应改）

| 位置 | 是否有节流 |
|---|---|
| `getCourseResourceInfoById` / `getAllTasksofCourse` / `getRequiredPartofCourse` / `getTotalAndUnitSituation` / `getTaskTimeInfo` / `getUnitTaskSituation` / `getAnswer` / `getTaskInfo` / **每次** `getCourseList` | ❌ **无任何延迟** |
| `submit` | ✅ `delayMs()` |
| 单元切换 | ✅ `taskGapMs()` + 每 8 单元 `restMsIfDue()` |

也就是说：**一次 task 的 6~8 个元数据请求是"零延迟连发"**，只有提交那一下在装人。
Python 重写建议把 `delay_ms()` 提到**每个 HTTP 请求前**（`baseDelayMs` 就是为这个设计的），并对 `getAnswer`/`submit` 额外加权——这是当前实现最容易被风控看出来的地方（突发 6 个 GET + 1 个 POST 的固定指纹）。

---

## 6. LLM 答题

### 6.1 触发条件（`Learn.java:336-347`）

```
对每个小题 i：
  平台答案抽取后 answers0 长度没变   ← 唯一判据（等价于"这题平台没给答案"）
  且 SpeedConfig.llmEnabled()      ← enabled && key 非空
⇒ LlmAnswerer.answer(answer.getContent(), questionType.name(), "")
   → 非空：追加进 answers0
   → 空  ：logger.warn("将按空答案提交")，answers0 保持不变
```

- `answer.getContent()` 是 `getAnswer` 响应里每题的 `content` 字段（题干 HTML）。
- 第三个参数 `options` **调用点恒为 `""`**（`Learn.java:341`）——选项文本永远不传给模型。**【不确定】**是否有意为之；对单选/多选质量影响很大，Python 版建议从 `content` 里解析选项或另取字段。
- 只在 PRESET 分支**之外**触发（预设学习类不取答案也不调 LLM）。

### 6.2 调用（`LlmAnswerer.java:86-122`）

| 项 | 值 |
|---|---|
| endpoint | `{llm.endpoint 去掉末尾/}/chat/completions`，默认 `https://api.deepseek.com/chat/completions` |
| 方法 | `POST`，`Content-Type: application/json; charset=utf-8` |
| 头 | `Authorization: Bearer {llm.key}`、`User-Agent: UnipusHelperPro/1.0` |
| body | `{"model": "<llm.model>", "temperature": 0, "messages": [{"role":"system","content":"..."},{"role":"user","content":"..."}]}` |
| 超时 | 硬编码 `connect 20s / read 90s / write 30s / call 120s`；**配置项 `llm.timeoutSeconds` 完全未使用** |
| 限速 | 全局静态 `lastCallAt`；若距上次 < `minIntervalSeconds`(默认 3s) 则先 sleep 补齐 |
| 并发 | `lastCallAt` 无锁（`static long`），多线程下会漏限速 |

### 6.3 Prompt 结构（逐字还原，`LlmAnswerer.java:50-84`）

**system**（三段式：角色 → 输出契约 → 分题型规则）：

```text
你是大学英语课程的答题助手。根据题目和题型给出答案。
严格按 JSON 输出：{"Answer": ["答案1", "答案2"]}
- 单选题：只输出一个选项的原文（逐字复制选项文本，不要只给字母）
- 多选题：输出多个选项原文
- 填空题：按空位顺序输出多个答案；只有一个空就输出一个
- 判断题：只输出 "正确" 或 "错误"
- 简答/写作/翻译：输出一段通顺的答案文本
只输出 JSON，不要解释，不要 Markdown。
```

**user**（模板拼接，无 few-shot、无课程上下文）：

```text
题型：{questionType 枚举名，如 SINGLE_CHOICE；空则"未知"}
题目：{stripHtml(content)}          # 去标签 + 空白折叠
选项：
{options}                           # 调用点恒为空 → 该段不出现
```

> 题型传的是 **Java 枚举名**（`questionType.name()`，如 `MATERIAL_BANKED_CLOZE`），不是平台字符串。Python 若改成 `single-choice` 之类，模型理解可能更好，但属于行为变更，需自行验证。

### 6.4 解析（`LlmAnswerer.java:133-184`）

```
root = json.loads(response_body)
content = root["choices"][0]["message"]["content"]
          └─ 若 content 为空白 且存在 "reasoning_content" → 改用 reasoning_content
candidate = content[第一个 '{' : 最后一个 '}' + 1]      # 容忍 ```json 代码块与前后废话
obj = json.loads(candidate)
ans = obj["Answer"] 或 obj["answer"]                   # 两种大小写都认
  数组 → 逐项 trim，丢弃空串
  标量 → 按 \n ; ； 切分，逐段 trim，丢弃空串
任何异常 → 返回 []
```

### 6.5 失败回退链（这是必须实现的"降级不阻塞"）

```
HTTP 非 2xx        → []          （log warn，截断 160 字符）
IOException/超时   → []          （log warn）
外层 JSON 解析失败 → []
答案 JSON 解析失败 → []
Answer 键缺失      → []
        ↓
Learn 侧：answers0 不变 → 该题"空答案"
        ↓
提交体里 answer.children = [] / value = []
        ↓
服务端判 0 分（客观题） ⇒ 触发 §2.5 的"得分 0 自动暂停"
```

> ⚠ **LLM 全挂的连锁反应**：不是"这题跳过"，而是"提交空答案 → 0 分 → 任务自暂停 + 弹窗"。
> Python 版建议：当 `answers` 全空且题型客观时，**在提交前**就判定放弃该 task（记 warning，不提交），避免污染成绩并触发暂停。这是对原实现的主动改进，需与产品确认。

### 6.6 平台答案的加密/编码链路（"Decrypted answer string"）

**读取侧（平台 → 客户端）**：

```
getAnswer 响应：{"code":0, "data":"unipus.<hex>", "k":"<keyFragment>", "publish_version": ...}
        ↓  StringProcesser.decrypt(data, k)                     # StringProcesser.java:41-74
key    = ("1a2b3c4d" + k).encode("utf-8")                       # 16 字节 → AES-128
cipher = AES/ECB/NoPadding，key=上面
plain  = decrypt( hex_to_bytes(data 去 "unipus." 前缀) → base64 再解码 )   # 中间那次 base64 编码是冗余绕路
plain  = 去掉尾部 0x00 填充 → utf-8 解码
        ↓  结果是 JSON **数组**，每个元素一道题
Answer.getInstanceByJSON(plain, i)                              # Answer.java:34-38
        ↓  Answer.parse()：answer 字段是 JSON **字符串** → AnswerContent
        ↓                  analysis 字段是 JSON **字符串** → Analysis
questionAnswers.children[*].answers[0]                          # 客观题答案（每空一个数组，取第 0 个）
questionAnalysis.children[*].analysis                           # 简答逐空
questionAnalysis.analysis                                       # 写作整段
```

Python 等价实现（注意 Java 的 `AES/ECB/NoPadding` 需要**手工去 0 填充**，不能用 PKCS7 unpad）：

```python
from Crypto.Cipher import AES
def decrypt(data: str, k: str) -> str:
    if not data or not data.startswith("unipus."): return data
    raw = bytes.fromhex(data[len("unipus."):])
    key = ("1a2b3c4d" + k).encode("utf-8")[:16]     # 超长会抛 InvalidKey，Java 同理
    plain = AES.new(key, AES.MODE_ECB).decrypt(raw)
    return plain.rstrip(b"\x00").decode("utf-8")
```

**写入侧（客户端 → 平台）**：**不加密**。答案原文经 `toPlainText`（jsoup 去 HTML）→ `processIlligalCharacter`（非法字符→空格）后直接进 JSON，只是做了 `json.dumps` 二次编码塞进 `answer` 字段。没有签名、没有 HMAC。

### 6.7 LLM 相关缺口小结

| 问题 | 影响 | 建议 |
|---|---|---|
| `options` 恒空 | 单选/多选准确率低 | 从题干解析或补取选项字段 |
| `llm.timeoutSeconds` 死配置 | 用户以为能调超时，实际固定 120s call | 把配置接进 client |
| `lastCallAt` 无锁 | 并发任务限速失效 | 加 `threading.Lock` |
| 无重试/无模型降级 | 一次 HTTP 抖动就空答案 | 最多重试 1 次 + 退避 |
| 题型传枚举名 | 模型对 `BASIC_SCOOP_CONTENT` 等无概念 | 维护枚举→中文描述映射表 |

---

## 7. 并发

### 7.1 线程模型

| 层级 | 并发度 | 实现 |
|---|---|---|
| 任务（账号×课程） | `max(1, CPU 核数)` 个**并行** | `TaskManager`: `Executors.newFixedThreadPool(threads)`（`:35-36`） |
| 单个 Task 内部 | **完全串行** | 课程 → 单元 → 任务 → 请求，单线程顺序执行 |
| 单元 | 串行 | `for unit in unitList` |
| 任务 | 串行 | `for taskId in needLearnTasks` |
| HTTP | 每 Task 一个 `OkHttpClient`（连接池默认） | `UnipusRequest` 实例字段 |
| LLM | 与学习同线程，同步阻塞 | 无独立线程池 |

> **没有「N 个单元并发」这回事**。用户需求里的"几个单元并发"答案：**1 个**。真正的并发维度是"多个 Task（多账号/多课程）"。
> `TaskManager.startTask` 还额外为每个任务提交一个"监视 future 完成"的线程（`:168-176`），所以线程占用约为 2×任务数。

### 7.2 锁与共享状态

| 对象 | 保护方式 | 保护范围 |
|---|---|---|
| `Task.stopRequested` | `volatile boolean` | 协作式停止标志，`checkpoint()` 轮询 |
| `Task.status` | 非 volatile（**轻微不一致**） | 被 `pauseLock` 包住的主要是写路径 |
| `Task.pauseLock` | `synchronized` 监视器 | `suspendTask` / `requestPause` / `resumeTask` / `requestStop` / `waitForCooldown` / `waitForUserOperation` 全部在锁内 `wait/notifyAll` |
| `TaskManager.tasks` / `futures` | `ConcurrentHashMap` | 增删改 |
| `TaskManager.listeners` | `CopyOnWriteArrayList` | GUI 回调（异常全部吞掉，避免污染主流程） |
| `Learn` 实例 | **无锁**（每 Task `new Learn()`，天然隔离） | `submitTimestamps` 是普通 `LinkedList`，仅单线程访问 |
| `SpeedConfig` | 单例 + 启动后只读；`ThreadLocalRandom` | 无需锁 |
| `LlmAnswerer.lastCallAt` | `static long`，**无锁** | 竞态：可能突破 3s 间隔 |
| `PersistentCookieJar` | 内部 `cleaner` 定时 `scheduleAtFixedRate` + 防抖落盘 | 每 Task 独立 jar（构造时新建），不共享 |

### 7.3 停止/暂停的协作机制（Python 等价物）

```java
// Learn 里每 20 行一个检查点
private boolean checkpoint(Task task) {
    if (task.isStopRequested()) return false;      // 停止：立即退栈
    if (task.getStatus() == PAUSED) task.suspendTask();  // 暂停：阻塞等恢复
    return true;                                   // 注意：暂停恢复后返回 true
}
```

- `checkpoint` 在 `startLearn`/`learnUnit`/`learnTask` 里被调用 **20+ 次**，粒度细到"每个 API 前后"。
- `paceSleep` 用 500ms 步进 sleep，**保证 stop 最多 500ms 内响应**（`:496-504`）。
- 停止后：`stopRequested=true` → 各处 `return false` → `Task.run` 里 `if (stopRequested) return;`（**不置 ERROR**，状态保持 READY 可重启）。
- 停止同时 `futures.remove(taskId); f.cancel(true)`（`TaskManager:210-229`）——双保险（协作 + 中断）。

Python 建议：

```python
class Task:  # 等价物
    stop = threading.Event()
    pause_gate = threading.Event(); pause_gate.set()
    def checkpoint(self):
        if self.stop.is_set(): raise TaskStopped
        self.pause_gate.wait()            # 暂停 = 清空 gate
```

### 7.4 多任务并发时的现实风险

1. 同一账号开两个 Task → 提交限速分别计数 → 服务端 600001/600002 概率上升，且 `submitType` 幂等性未验证 **【不确定】**。
2. 所有 Task 共用同一 `OkHttpClient` 静态实例？**否**，每 Task 一个（`new UnipusRequest()`），连接数与 TLS 握手开销 × N。
3. Cookie 隔离：每 Task 一个 `PersistentCookieJar`，不会串号（构造时 `new PersistentCookieJar(null, null, 300)`）。

---

## 8. 给 Python 重写者的落地建议

### 8.1 建议模块划分

```
ucampus/
├── api/client.py        # 对应 UnipusRequest：12 个接口 + 401 重试 + x-annotator 头 + 录制钩子
├── api/auth.py          # 对应 WebUtils.generateAuthToken（HS256 JWT）
├── api/submit_body.py   # 对应 WebUtils.createSubmitBody（两种形态）
├── model/course.py      # 对应 CourseDetail.Node/Role/BaseType + 宽松字符串归一化
├── model/answer.py      # 对应 Answer（二次 JSON 解析）
├── model/progress.py    # 对应 UnitTaskSituation / TotalAndUnitSituation
├── crypto.py            # 对应 StringProcesser.decrypt / toPlainText / processIlligalCharacter
├── learner.py           # 对应 Learn（start_learn / learn_unit / learn_task + checkpoint + pace_sleep）
├── pacing.py            # 对应 SpeedConfig
├── llm.py               # 对应 LlmAnswerer
└── runner.py            # 对应 TaskManager + Task 状态机
```

### 8.2 必须修正的隐含 bug / 坑（源码现状 → 建议）

| # | 现状 | 证据 | 影响 | 建议 |
|---|---|---|---|---|
| 1 | **隐含强假设 `question_num == 1`**：`ids/answers` 长度 = `question_num`，而 `questionTypes` 长度 = 1；`createSubmitBody` 校验三者等长 | `Learn.java:312-356, 359`；`WebUtils.java:170-173` | `question_num == 0` 或 `> 1` → `IllegalArgumentException` → **整个 Task ERROR**（不是跳过！） | 提交前显式校验；不等长则按"不支持→跳过"处理，别抛到顶层 |
| 2 | 多小题共用同一个 `answers0` 且 `answers.add(answers0)` 加的是**同一引用** | `:290, 312, 348` | 若 n>1，第 2 题会包含第 1 题的答案 | 每题独立 list |
| 3 | `finishProgress` 用 `== 100.0` / `!= 100.0` 比 double | `:149, 161, 233` | 100.0000001 会被判"未完成"，反复重刷 | 用 `>= 99.999` / `round(x,3)` |
| 4 | `needLearnTasks` 里 `unitProgress.getNodeByNodeId(taskId)` 可能返回 null → NPE | `:232-234`；`UnitTaskSituation.getNodeByNodeId` 注释"忽略空 nodeId" | 必修清单与进度树不同步 → Task ERROR | `if node is None: skip + warn` |
| 5 | `getTaskTimeInfo` 失败被当作致命错误（抛 NetworkException） | `:193-202` | 一个单元的时间窗接口抖一下就整个任务挂 | 降级为"时间窗未知 → 不校验" |
| 6 | `answerList` / `getSummary()` 无 null 保护 | `:420` | 结构变化 → NPE → ERROR | 全部 `?.` 可选链 |
| 7 | 被跳过的任务仍可能被计为"单元完成"，整体返回 true | `:240-247` | UI 显示"已完成"但服务端进度没动 | 收集 skipped 列表并在结束时上报 |
| 8 | 只有 `submit` 前有延迟，元数据请求零间隔 | §5.6 | 风控特征明显 | 全局请求节流 |
| 9 | `submitTimestamps` 记录失败的提交 | `:378` | 连续失败会把自己锁在 5/min 里 | 只在 `code==0` 时记录 |
| 10 | 限速窗口用"固定 60s 滑动 + 5 次" | `:40-41, 364-373` | 与平台 600001 的真实阈值未必一致 | 保留双保险，但阈值可配 |

### 8.3 不确定项汇总（**不要当成事实写进实现注释**）

| 项 | 我的推断 | 依据 | 验证方式 |
|---|---|---|---|
| `finishProgress` 是否恒为整数 | 是（样例全 100） | 响应样例 | 抓包看非 100 时的值 |
| `questionType ∈ {1,3}` 含义 | 1/3=客观题，2=主观题 | `TaskInfoResponse` 样例 `questionType:2` + `rule:"subjective"` | 抓一个单选任务的 `answerList` |
| `thirdPartyJudges.recordDetail.score=100` 是否被采信 | 服务端大概率忽略 | 客户端自填、无签名 | 改小该值看分数是否变 |
| `LINK` vs `GROUP` 差异 | 等价 | 代码完全等价处理，`linkType` 未使用 | 抓不同课程对比 |
| 音频资源如何下发 | 走 `video-point-read` / `text-learn` | 枚举无 audio | 抓一个含听力的课程 |
| `submitType=2` 是否让服务端"按时长算完成" | 是（学习类标记） | `STUDY_MODES` 语义 + 空 `quesDatas` 也能完成 | 抓包对比 submitType 1/2 的进度变化 |
| 服务端 600001/600002 真实阈值 | 约 1 次/几分钟 | 客户端遇此码固定等 120s | 实测 |

---

## 附录 A：关键常量速查

| 常量 | 值 | 位置 |
|---|---|---|
| 本地提交限速 | 5 次 / 60s（滑动窗口） | `Learn.java:40-41, 364-373` |
| 服务端限流码 | `600001`、`600002` → 等 120s 重试 | `Learn.java:387-398` |
| 答案密文前缀 | `unipus.` | `StringProcesser.java:42` |
| AES 密钥前缀 | `1a2b3c4d` + `k` | `StringProcesser.java:47` |
| JWT 签名密钥 | `a824b379f126b8b7aa5e33dee83fb0a05aa7462c` | `WebUtils.java:30` |
| JWT `iss` / `aud` | `c4f772063dcfa98e9c50` / `edx.unipus.cn` | `WebUtils.java:44-45` |
| JWT 有效期 | 365 天（**毫秒**级 `exp`） | `WebUtils.java:36` |
| 默认 end_time | `32503651200`（≈ 公元 3000 年） | `CourseDetail.java:104` |
| User-Agent | `UnipusHelperPro/1.0` | `UnipusRequest.java:44` |
| 任务默认线程数 | `availableProcessors` | `TaskManager.java:35` |
| `paceSleep` 步进 | 500 ms | `Learn.java:498` |
| 描述刷新节奏（冷却） | 每 5 s 交替文案 | `Task.java:409-414` |

## 附录 B：术语

| 术语 | 含义 |
|---|---|
| task | 平台叶子节点（一道/一组题、一个视频点读、一段阅读），对应 `nodeId` |
| unit | 单元，`finishProgress` 是它的完成度 |
| course / courseResource | 课程 / 教程（一次刷课的单位） |
| 预设学习类 | `PRESET_MODES`：不取答案、空提交即可完成 |
| 空提交 | `quesDatas: []` 的 submit，`submitType: 2` |
| checkpoint | 协作式停止/暂停检查点 |
| paceSleep | 可被停止打断的分片 sleep |