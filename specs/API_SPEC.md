# U校园（Unipus）网络协议接口规格（Python 实现版）

> **文档性质**：由反编译 Java 源码逆向整理，面向 Python 客户端实现者。
> **源码快照**：`D:\file\_unipus_src\src\main\java\org\unipus\`（下称"源码根"）。
> **只读声明**：本文档仅依据源码静态阅读得出，未对线上接口做任何实际请求验证；文中"不确定"项均已标注推断依据。
> **行号说明**：文中的 `web/UnipusRequest.java:390` 指源码根下相对路径 + 行号，行号对应本次快照，换版本后可能偏移。

---

## 0. 阅读前提

### 0.1 源码清单与职责

| 文件 | 作用 | 本文引用 |
|---|---|---|
| `web/UnipusRequest.java` | 全部 12 个 HTTP 请求的定义、401 重试、OkHttpClient 配置 | 第 1、2、5 节 |
| `util/WebUtils.java` | `generateAuthToken()`（x-annotator-auth-token 算法）、`createSubmitBody()` | 第 3 节、2.13 |
| `web/RequestManager.java` | **仅请求记录器**（环形缓冲 + JSON Lines 导出），不含重试/限流 | 第 5 节（澄清） |
| `web/PersistentCookieJar.java` | Cookie 存储、域/路径匹配、过期清理、可选 AES-GCM 持久化 | 第 4 节 |
| `unipus/Task.java` | 登录编排（login → getUserInfo）、课程选择、任务线程生命周期 | 第 1 节 |
| `unipus/Learn.java` | 学习主流程、提交限流（5 次/分）、600001/600002 冷却 | 第 5 节 |
| `unipus/CourseDetail.java` | `getAllTasksofCourse` 返回的 `course` 字符串解析、任务时间窗口 | EP-06、EP-07、7.2 |
| `unipus/UnitTaskSituation.java` | 单元进度树解析（path/nodeId 双索引） | EP-10 |
| `util/StringProcesser.java` | `getAnswer` 密文解密 `decrypt(data, k)`、HTML→纯文本、非法字符清洗 | EP-08、附录 A |
| `util/JSONParsing.java` | Gson 宽松数字适配（`""`/`null`/非法数字 → 0 或 null） | 0.4 |
| `web/response/*.java` | 全部 DTO 字段名 | 第 2 节各表 |
| `unipus/User.java` | 会话态字段：`username`/`jwt`/`openId`/`name`/`schoolName`/`appUserId`/`ssoId` | 1.4 |
| `config/SpeedConfig.java` | 拟人化节奏参数（延迟、抖动、休息） | 5.6 |

### 0.2 三个 host（`web/UnipusRequest.java:27-31`）

| 常量 | 值 | 用途 |
|---|---|---|
| `scheme` | `https` | 固定，无 http 分支（调试用 http/localhost:3399 已被注释，见 :33-38，属反编译快照残留） |
| `mainHost` | `uai.unipus.cn` | 业务 API：账号、课程、策略、学习进度 |
| `ssoHost` | `sso.unipus.cn` | 仅登录 |
| `contentHost` | `ucontent.unipus.cn` | 内容域：课程结构、任务时间、答案、题目详情、提交 |
| `port` | `443` | 显式写入 URL |

### 0.3 公共请求约定

| 项 | 值 | 出处 |
|---|---|---|
| `User-Agent` | `UnipusHelperPro/1.0` | `UnipusRequest.java:44`，逐请求手动设置 |
| `Connection` | `keep-alive` | 除两个进度接口外均设置；无实际语义影响（HTTP/1.1 默认长连接） |
| `Content-Type` | `application/json; charset=utf-8` | 所有 JSON body |
| 超时 | connect 20s / read 40s / write 40s / call 60s | `UnipusRequest.java:49-55` |
| 代理 | `setProxy(host, port, type)` 可运行时切换，配置不落盘 | `UnipusRequest.java:70-88` |
| 其它隐式头 | `Host`、`Content-Length`、`Accept-Encoding: gzip` 由 OkHttp 自动生成 | 推断（OkHttp 行为），非源码显式 |

### 0.4 数据结构约定（Python 侧必须注意）

1. **时间戳单位混用**：课程起止时间、`record_grade.ts`、`lastSubmit` 用**毫秒**；任务 `start_time`/`end_time`、提交体内的 `state.lastSubmit` 用**秒**。源码里的对照：`Task.java:147` 用 `System.currentTimeMillis()` 比 `startTime/endTime`；`Learn.java:259` 用 `System.currentTimeMillis()/1000L` 比任务时间。
2. **双重编码的 JSON 字符串**：`SubmitResponse` 的 `thirdPartyJudges`、`TaskInfoResponse` 的 `state.quesData`、`getAllTasksofCourse` 的 `course`、`getTaskTimeInfo` 的 `rt.flag`，在 JSON 里都是**字符串**，需要二次 `json.loads`。
3. **数字字段容错**：后端可能把数字返回成 `""` 或 `null`（`JSONParsing.java:20-77` 专门为此写了宽松适配器）。Python 侧取值请统一做 `to_int(x, default=0)`。
4. **成功判定各接口不一致**：有的看 `code==1`，有的看 `code==0`，有的看 `success==true`，有的只看 `rs != null`。每个接口表里都有"成功判定"一行，**不要统一成一种**。

---

## 1. 登录流程

### 1.1 编排时序（`unipus/Task.java:59-91`）

```
POST sso.unipus.cn/sso/0.1/sso/login        # 用户名+密码
  └─ 取 rs.jwt / rs.openid / rs.username
GET  uai.unipus.cn/api/account/user/info    # 头: Authorization: <jwt>（无 Bearer）
  └─ 取 ssoId / name / appUserId / schName
完成。之后所有业务请求用同一个 jwt 字符串；
     ucontent 域接口额外带 x-annotator-auth-token = generateAuthToken(openId)。
```

登录成功后内存会话对象（`User.java`）：

| 字段 | 来源 | 后续用途 |
|---|---|---|
| `jwt` | `rs.jwt` | 所有请求的 `Authorization` 头 |
| `openId` | `rs.openid`（注意 DTO 用 `@SerializedName("openid")` 映射到 Java 字段 `openId`） | `x-annotator-auth-token`、URL 路径、提交体 `openId` |
| `appUserId` | `user/info` → `value.userInfo.appUserId` | 两个进度接口的 query |
| `ssoId` | `user/info` → `value.userInfo.ssoId` | `unitTaskSituation` 的 query |
| `name` / `schoolName` | `user/info` | 仅展示 |

### 1.2 登录请求

| 项 | 内容 |
|---|---|
| 用途 | 账号密码登录，换取 SSO `rs.jwt` |
| Method | `POST` |
| URL | `https://sso.unipus.cn:443/sso/0.1/sso/login` |
| Query | 无 |
| Header | `User-Agent: UnipusHelperPro/1.0`、`Connection: keep-alive`、`Content-Type: application/json; charset=utf-8`（**无** `Authorization`，**无** `x-annotator-auth-token`） |
| Body | JSON 对象，5 个字段（见下） |
| 返回关键字段 | `code`(string)、`msg`(string)、`rs.jwt`、`rs.openid`、`rs.username`、`rs.grantingTicket`、`rs.serviceTicket`、`rs.tgtExpiredTime`(long)、`rs.nickname`、`rs.perms`、`rs.isSsoLogin`、`rs.status`(int)、`rs.openidHash`、`rs.rt`、`rs.links[].{rel,href}` |
| 成功判定 | 源码**不校验 `code`**，只看 `rs != null`（`Task.java:66-70`） |

Body（`UnipusRequest.java:181-187`，字段名逐字）：

```json
{
  "username": "<手机号 / 邮箱 / 用户名>",
  "password": "<明文密码>",
  "remember": true,
  "agreement": true,
  "service": "https://uai.unipus.cn/home"
}
```

要点：
- `service` 固定为 `https://uai.unipus.cn/home`，是 SSO 的服务票据回调目标，**不要改**（改了 `rs.jwt` 的受众可能不同）。
- `remember=true` 与 `agreement=true` 是硬编码布尔值，不是用户选项（`LoginPanel` 的"记住我"只影响本地保存用户名，`LoginPanel.java:210-218`）。
- 密码明文提交，依赖 https 保护。
- `code` 声明为 `String`（`LoginResponse.java:11`），与其他接口的 int 不同，比对时按字符串 `"0"` 处理更安全。

### 1.3 响应中 jwt 的确切位置

```
根.rs.jwt      ← 这就是后续 Authorization 的值（原样，无前缀）
根.rs.openid   ← openId（不是 rs.openId；JSON key 全小写）
```

同时存在 `rs.grantingTicket` / `rs.serviceTicket` 两个 SSO 票据字段，但**源码全程未使用**——只取 `jwt`、`openid`、`username`（`Task.java:70`）。

另一个容易混淆的"token"是 `x-annotator-auth-token`，它**不是**服务端下发的，而是客户端用 `rs.openid` 本地签发的 JWT（见第 3 节）。两个 token 的载荷结构完全不同。

### 1.4 Authorization 取值规则

1. **默认形态：裸 JWT，不带 `Bearer ` 前缀。**
   证据：`UnipusRequest.java:252` 等 8 处 `.header("Authorization", authorization == null ? "" : authorization)`，`authorization` 实参一律是 `user.getJwt()`（`Task.java:73`、`Learn.java:51` 等）。
2. **服务端返回 401 时，自动重试一次，本次加 `Bearer ` 前缀。**
   `UnipusRequest.java:91-105`（`execute()`）：

```java
Response resp = client.newCall(request).execute();
if (resp.code() == 401) {
    String auth = request.header("Authorization");           // 大小写不敏感
    if (auth != null && !auth.isEmpty() && !auth.startsWith("Bearer ")) {
        resp.close();
        Request retry = request.newBuilder()
                .header("Authorization", "Bearer " + auth)   // 只加这一次
                .build();
        return client.newCall(retry).execute();
    }
}
return resp;
```

3. **重试最多一次**：第二次仍是 401 就直接返回 401，不再加前缀、不再重试。
4. **空值行为**：`authorization == null` 时发送的是**空值头** `Authorization: `（不是省略该头）。若 jwt 为空串，`!auth.isEmpty()` 为假 → 不会重试，必然失败。
5. **大小写**：`getTotalAndUnitSituation` / `getUnitTaskSituation` 用小写 `authorization`（`UnipusRequest.java:751`、`:851`），HTTP 头名大小写不敏感，语义相同；但这两个请求**不设** `User-Agent`、`Connection`。
6. **`submit` 不发 Authorization**：尽管签名有 `@Nullable String authorization` 参数，方法体里从未使用它（`UnipusRequest.java:869-896`）。详见 6.1。

推荐的 Python 封装（与源码等价）：

```python
def auth_headers(jwt: str) -> dict:
    return {"Authorization": jwt if jwt is not None else ""}

# 401 处理（记住形态只是省一次往返的优化；源码是逐请求判断、不记忆）
def request_with_bearer_retry(session, method, url, jwt, **kw):
    h = dict(kw.pop("headers", {}))
    h.update(auth_headers(jwt))
    r = session.request(method, url, headers=h, **kw)
    if r.status_code == 401 and jwt and not h["Authorization"].startswith("Bearer "):
        h["Authorization"] = "Bearer " + jwt
        r = session.request(method, url, headers=h, **kw)
    return r
```

---

## 2. 接口清单

### 2.0 总览

共 **12** 个 HTTP 端点（`UnipusRequest.java` 内全部 `addPathSegments` 调用穷举，已用全仓 grep 交叉验证：无其他 `unipus.cn` URL）。

| ID | Java 方法 | 用途 | Method | Host + Path |
|---|---|---|---|---|
| EP-01 | `login` | 登录换 jwt | POST | `sso.unipus.cn/sso/0.1/sso/login` |
| EP-02 | `getUserInfo` | 用户信息 | GET | `uai.unipus.cn/api/account/user/info` |
| EP-03 | `getCourseList` | 学生课程+资源列表 | GET | `uai.unipus.cn/api/cmgt/course/getCourseListByStudent` |
| EP-04 | `getCourseResourceInfoById` | 教程资源详情 | GET | `uai.unipus.cn/api/cmgt/course/getCourseResourceInfoById/{courseResourceId}` |
| EP-05 | `getRequiredPartofCourse` | 课程策略详情=必修任务清单（即 `courseStudyStrategy/detail`） | POST | `uai.unipus.cn/api/tla/courseStudyStrategy/detail` |
| EP-06 | `getAllTasksofCourse` | 课程全部节点结构 | GET | `ucontent.unipus.cn/course/api/course/{courseInstanceId}/default` |
| EP-07 | `getTaskTimeInfo` | 单元内各任务起止时间/状态 | GET | `ucontent.unipus.cn/course/api/v2/course_progress/{courseInstanceId}/{unitNodeId}/{openId}/default` |
| EP-08 | `getAnswer` | 取加密标准答案 | GET | `ucontent.unipus.cn/course/api/v3/answer/{courseInstanceId}/{taskId}/default` |
| EP-09 | `getTotalAndUnitSituation` | 总进度+单元进度 | GET | `uai.unipus.cn/api/tla/learningDetail/studyRecord/totalAndUnitSituation` |
| EP-10 | `getUnitTaskSituation` | 单元内任务级进度树 | GET | `uai.unipus.cn/api/tla/learningDetail/studyRecord/unitTaskSituation` |
| EP-11 | `getTaskInfo` | 题目详情（`mobile/user_module`） | GET | `ucontent.unipus.cn/api/mobile/user_module/{courseInstanceId}/{taskId}-{version}` |
| EP-12 | `submit` | 交卷/提交答案 | POST | `ucontent.unipus.cn/course/api/v3/newExploration/submit` |

URL 中的 `{...}` 是路径段，含 `:`、`+` 的 `course-v2:...` 原样拼接即可；**不要**把 `:` 编码成 `%3A`、把 `+` 编码成 `%2B` 或当空格处理（推断：OkHttp 的 path segment 编码集不含这两个字符）。

---

### EP-01 登录 `login`

见 1.2 / 1.3，此处不重复。

---

### EP-02 `getUserInfo`

| 项 | 内容 |
|---|---|
| 用途 | 取 `ssoId`、`appUserId`、学号、姓名、学校；登录后**必须**调一次，否则后续进度接口缺参 |
| Method | `GET` |
| URL | `https://uai.unipus.cn:443/api/account/user/info` |
| Query | 无 |
| Header | `Authorization: <jwt>`（裸）、`User-Agent`、`Connection` |
| Body | 无 |
| 返回关键字段 | `code`(int, 1=成功)、`msg`、`success`(bool)、`value.userInfo.ssoId`、`value.userInfo.name`、`value.userInfo.code`(学号)、`value.userInfo.phone`、`value.userInfo.school`(long 学校ID)、`value.userInfo.roleType`(string)、`value.userInfo.unipusCode`、`value.userInfo.appUserId`、`value.userInfo.schName`、`value.userInfo.createType`(int)；`value.applications`/`value.ssxUserInfoList` 固定为 null |
| 成功判定 | `success == true`（`Task.java:79`）；`code` 为 1 |
| 调用点 | `Task.login` 第二步 |

---

### EP-03 `getCourseList`

| 项 | 内容 |
|---|---|
| 用途 | 列出学生所有课程及每门课的教程资源（学习入口）；提交后用同一接口刷新 `finishPointNum` 实现"进度更新" |
| Method | `GET` |
| URL | `https://uai.unipus.cn:443/api/cmgt/course/getCourseListByStudent` |
| Query | 无 |
| Header | `Authorization: <jwt>`、`User-Agent`、`Connection` |
| Body | 无 |
| 返回关键字段 | `code`(1)、`msg`、`success`、`value.courseList[].id`、`.name`、`.classId`、`.className`、`.gradeName`、`.startTime`(ms)、`.endTime`(ms)、`.schCourseId`、`.archived`(bool)、`.createTime`(ms)、`.courseResourceList[]` |
| 返回（教程资源） | `value.courseList[].courseResourceList[].id`(long, 即 `courseResourceId`)、`.resourceId`(string, `course-v2:...`)、`.instanceId`(string, 长 ID)、`.strategyId`(int)、`.name`、`.imgUrl`、`.mobileImgUrl`、`.bookCoverImage`、`.type`、`.finishPointNum`(int 已学必修知识点)、`.totalPointNum`、`.activation`、`.bookType`、`.introduceUrl`、`.goodsType`、`.zhoudaoTutorial`(bool) |
| 成功判定 | `success == true`（`Task.java:112`、`Learn.java:454`）；`code == 1` |
| 注意 | `CourseResource.equals()` 只按 `(id, instanceId)` 比较（`CourseListResponse.java:128-140`），Python 侧同样建议用这两个键做匹配 |

**三个 ID 必须分清**（这是全流程最容易错的地方）：

| 名称 | 来自 | 传给谁 |
|---|---|---|
| `courseResourceId`（数字 long） | `courseResourceList[].id`，或 EP-04 的 `value.courseResource.courseResourceId` | EP-04 的路径、EP-05 body 的 `courseResourceId`、EP-09 的 query `id` |
| `resourceId`（`course-v2:...` 短串） | 同上 `.resourceId` | 源码中仅存字段，未参与请求 |
| `courseInstanceId` / `instanceId`（`course-v2:...+...+...` 长串） | 同上 `.instanceId` | EP-06 路径、EP-07 路径、EP-08 路径、EP-11 路径、提交体 `courseId` |

---

### EP-04 `getCourseResourceInfoById`

| 项 | 内容 |
|---|---|
| 用途 | 用数字 `courseResourceId` 换 `courseInstanceId` / `strategyId` / 教程名 |
| Method | `GET` |
| URL | `https://uai.unipus.cn:443/api/cmgt/course/getCourseResourceInfoById/{courseResourceId}` |
| Query | 无（ID 在路径末段） |
| Header | `Authorization: <jwt>`、`User-Agent`、`Connection` |
| Body | 无 |
| 返回关键字段 | `code`(1)、`msg`、`success`、`value.courseResource.courseId`、`.courseName`、`.classId`、`.schCourseId`、`.courseResourceId`(long)、`.resourceId`、`.courseInstanceId`、`.strategyId`(int)、`.type`、`.zhoudaoTutorial`、`.tutorial.resourceId`、`.tutorial.resourceName`、`.tutorial.resourcePcImage`、`.tutorial.resourceMobileImage`、`.tutorial.bookCoverImage`、`.tutorial.seriesTemplate`、`.tutorial.resourceDesc`、`.tutorial.extra`、`.tutorial.skuId`、`.tutorial.courseVersion`、`.tutorial.instanceId`、`.tutorial.introduceUrl`、`.tutorial.ssxResourceRelation`、`.tutorial.zhoudaoTutorial`、`.tutorial.goodsType`、`.tutorial.collectionFlag` |
| 成功判定 | `success == true`（`Learn.java:63`） |
| 调用点 | `Learn.startLearn` 第一步；取 `courseName`/`resourceId`/`courseInstanceId`/`strategyId`/`tutorial.resourceName` |

---

### EP-05 `getRequiredPartofCourse`（= `api/tla/courseStudyStrategy/detail`）

| 项 | 内容 |
|---|---|
| 用途 | 取课程策略 + 每个单元（unit）的必修任务 ID 列表 |
| Method | `POST` |
| URL | `https://uai.unipus.cn:443/api/tla/courseStudyStrategy/detail` |
| Query | 无 |
| Header | `Authorization: <jwt>`、`User-Agent`、`Connection`、`Content-Type: application/json; charset=utf-8` |
| Body | `{"id": <int strategyId>, "courseResourceId": "<string 数字>"}` |
| 返回关键字段 | `code`(1)、`msg`、`success`、`value.courseUnitStrategyList[].id`、`.strategyId`(long)、`.unitId`(string)、`.passScore`(string)、`.scoreType`(string)、`.requiredTask`(string[] 任务 ID)、`.studyStartTime`(ms)、`.studyEndTime`(ms)、`.sort`(int)、`.unitName`、`.caption`、`.requireNodeType`、`value.courseInfo.{curriculaName,courseName,term,grade,className,classId,updateName,startTime,endTime,archived,seriesTemplate}`、`value.courseStudyStrategy.{id,schId,strategyId,strategyName,resourceId,instantId,unitUnlock,unitInnerUnlock,scoringMode,newRulesJson,tchUpdateEnable,settingSource,createTime,updateTime,studyStartTime,studyEndTime,strategyType,openId,parentId,courseResourceId,delFlag,roleType,classNum,syncData}` |
| 成功判定 | `success == true`（`Learn.java:115`） |
| 关键映射 | `unitId → requiredTask[]`（`RequiredPartofCourseResponse.java:98-109`）。**`unitId` 与 EP-09 的 `unitList[].nodeId` 是同一套 ID**，用它把"单元进度"和"必修任务"关联起来 |

Body 细节（`UnipusRequest.java:501-504`）：

```json
{ "id": 123456, "courseResourceId": "20000000000" }
```

- `id` 是 **int**（`json.addProperty("id", strategyId)`，strategyId 为 int），`courseResourceId` 是 **string**（`Learn.java:103` 用 `String.valueOf(resourceId)`）。类型不要写反。
- `strategyId` 建议取 EP-04 的 `value.courseResource.strategyId`（源码 `Learn.java:74`），不要用列表里的 `.strategyId`（两者通常相等，但源码明确用的是详情接口的）。

DTO 与样例 JSON 有两处不一致，均不影响主流程（字段未被读取）：`CourseStudyStrategy` 用 `instantId` 而注释样例写 `instanceId`；`CourseInfo` 未声明 `archived`（样例里有）。标注为反编译/DTO 手工整理留下的 artifact。

---

### EP-06 `getAllTasksofCourse`

| 项 | 内容 |
|---|---|
| 用途 | 取整门课的节点树（unit/section/node/link），获得每个任务的题量、题型 `base`、`tab_type` |
| Method | `GET` |
| URL | `https://ucontent.unipus.cn:443/course/api/course/{courseInstanceId}/default` |
| Query | 无 |
| Header | `Authorization: <jwt>`、`User-Agent`、`Connection`（**无** `x-annotator-auth-token`） |
| Body | 无 |
| 返回关键字段 | `code`(0=成功)、`course`(**JSON 字符串**)、`version`(int)、`publish_version`(int)、`k`(string) |
| 成功判定 | `code == 0`（`Learn.java:91`） |
| 注意 | `k` 在此接口**未使用**；`course` 直接 `JsonParser.parseString(course)` 解析，即它是"字符串里套 JSON"，不是加密串（`CourseDetail.java:33-53`） |

`course` 字符串内部的节点字段（`CourseDetail.traverse`，`CourseDetail.java:56-85`）：

| 字段 | 类型 | 说明 |
|---|---|---|
| `name` | string | 课程名 |
| `type` | string | 课程类型，缺省 `"unknown"` |
| `units` | array | 顶层单元列表，递归结构 |
| `id` | string | 节点 ID；缺失时回退用 `url` |
| `role` | string | `unit` / `section` / `node` / `link` / `group`（大小写不敏感，内部转大写枚举） |
| `caption` | string | 如 `Unit 1` |
| `name` | string | 节点名 |
| `url` | string | `role==section` 时不读 |
| `ref-out` | string | `role==section` 时不读 |
| `children` | array | 有子节点时存在；**有 children 的节点不读 `question_num`/`base`** |
| `question_num` | int | 叶子节点的题目数量，缺省 0 |
| `base` | string | 逗号分隔的题型列表，如 `"single-choice"` 或 `"multiFileUpload,unknown"` |
| `tab_type` | string | 如 `text` |
| `linkType` | string | 仅 `role==link` 时读 |

题型取值（`CourseDetail.java:220-241`，`base` 字段的反解析结果）：

`material-banked-cloze`、`single-choice`、`short_answer`、`translation`、`text-learn`、`discussion`、`input`、`video-point-read`、`rich-text-read`、`vocabulary`、`sequence`、`basic-scoop-content`、`video-popup`、`writing`、`multiFileUpload`、`exit-ticket`、`multichoice`、`__unknown__`。
源码的匹配是宽松的：忽略大小写、`_`/`-` 互通、驼峰转连字符（所以 `short_answer` → `short-answer` 也能命中）。

三类题型集合（实现时必须照抄，否则提交体会错）：

| 常量 | 成员 |
|---|---|
| `INVALID_TYPES` | `discussion`、`multiFileUpload`、`exit-ticket`、`multichoice`、`unknown`（`createSubmitBody` 直接抛异常） |
| `STUDY_MODES` | `rich-text-read`、`text-learn`、`video-popup`、`vocabulary`、`discussion`、`input`、`video-point-read`（决定 `submitType`） |
| `PRESET_MODES` | `rich-text-read`、`text-learn`、`vocabulary`、`input`、`video-point-read`（决定提交体走"空作答"分支） |

---

### EP-07 `getTaskTimeInfo`

| 项 | 内容 |
|---|---|
| 用途 | 取某单元下每个任务（leaf）的开放/截止时间、完成状态、必修标记 |
| Method | `GET` |
| URL | `https://ucontent.unipus.cn:443/course/api/v2/course_progress/{courseInstanceId}/{unitNodeId}/{openId}/default` |
| Query | 无（4 个参数全在路径） |
| Header | `Authorization: <jwt>`、`User-Agent`、`Connection`、**`x-annotator-auth-token: <generateAuthToken(openId)>`** |
| Body | 无 |
| 返回关键字段 | `code`(0)、`msg`、`rt.duration_time`、`rt.flag`(JSON 字符串)、`rt.leafs{<nodeId>: ...}`、`rt.micros{"<a>/<b>": {...}}`、`rt.open_id`、`rt.publish_version`、`rt.tutorialId`、`rt.unit_id` |
| 返回（单个 leaf） | `duration`、`state.{pass,pass2,perm}`、`strategies.{start_time,end_time,min_score_pct,required,statistic_mode_out}`、`tab_type` |
| 成功判定 | HTTP 2xx（`Learn.java:195` 只看 `isSuccessful()`），随后由 `initTaskTimes` 校验 `rt` 存在且 `code==0` |
| 关键参数 | `unitNodeId` **必须是 Task 所在单元的 nodeId**（注释 `UnipusRequest.java:345` 明确要求），即 EP-09 `unitList[].nodeId` |
| 调用点 | `Learn.learnUnit` 每个单元一次 |

⚠️ **本接口存在字段路径疑点**，见 7.2：DTO 样例把 `start_time/end_time` 放在 `leafs[nodeId].strategies` 下，而消费代码 `initTaskTimes` 直接从 `leafs[nodeId]` 读 `start_time`（`CourseDetail.java:101-104`，局部变量名叫 `strategies` 但实际是 leaf 对象）。若后端确实是嵌套结构，则该处的任务时间窗口校验会永远取默认值（起始 0、截止 `32503651200`），等价于**不做时间校验**。

---

### EP-08 `getAnswer`

| 项 | 内容 |
|---|---|
| 用途 | 取标准答案（密文），解密后得到每题答案 |
| Method | `GET` |
| URL | `https://ucontent.unipus.cn:443/course/api/v3/answer/{courseInstanceId}/{taskId}/default` |
| Query | 无 |
| Header | `Authorization: <jwt>`、`User-Agent`、`Connection`、**`x-annotator-auth-token`** |
| Body | 无 |
| 返回关键字段 | `code`(0=成功)、`message`、`data`(**密文串** `unipus.<hex>`)、`publish_version`(long)、`k`(string 密钥片段) |
| 成功判定 | `code == 0`（`Learn.java:302`） |
| 解密 | `plain = decrypt(data, k)`，算法见附录 A（AES/ECB/NoPadding，key = `"1a2b3c4d" + k`） |
| 解密后结构 | 每题的 JSON：`id`、`content`、`questionAnswers.children[].answer[]`、`questionAnalysis.children[].analysis`、`questionAnalysis.analysis`（`unipus/Answer.java` 的取值方式）；按题型取不同分支，见 6.11 |

---

### EP-09 `getTotalAndUnitSituation`

| 项 | 内容 |
|---|---|
| 用途 | 取总完成度 + 单元列表及每单元完成度，决定"从哪个单元开始学" |
| Method | `GET` |
| URL | `https://uai.unipus.cn:443/api/tla/learningDetail/studyRecord/totalAndUnitSituation` |
| Query | `id=<long courseResourceId>`、`appUserId=<string>` |
| Header | **仅** `authorization: <jwt>`（小写，且**不设** `User-Agent`/`Connection`/`Content-Type`） |
| Body | 无 |
| 返回关键字段 | `code`(1)、`msg`、`success`、`value.user.{ssoId,appUserId,stuName,stuCode,img}`、`value.totalDetail.{finishProgress(double 百分比),duration(秒),score(double)}`、`value.unitList[].{finishProgress,duration,score,nodeId,caption,name,path,required(bool),role}` |
| 成功判定 | `success == true`（`Learn.java:138`） |
| 提前退出 | `value.totalDetail.finishProgress == 100.0` 时直接判定"全部学完"（`Learn.java:149`），严格等于 100.0，浮点比较即源码原样 |
| 调用点 | `Learn.startLearn`，每门课一次 |

---

### EP-10 `getUnitTaskSituation`

| 项 | 内容 |
|---|---|
| 用途 | 取某单元内部的任务级进度树，用于判断哪些必修任务还没做（`finishProgress != 100`） |
| Method | `GET` |
| URL | `https://uai.unipus.cn:443/api/tla/learningDetail/studyRecord/unitTaskSituation` |
| Query | `nodeId=<单元 nodeId>`、`id=<long courseResourceId>`、`appUserId=<string>`、`ssoId=<string>`（**四个参数缺一不可**） |
| Header | **仅** `authorization: <jwt>`（小写） |
| Body | 无 |
| 返回关键字段 | `code`(1)、`msg`、`success`、`value.list[]` 递归树：每层 `nodeId`、`caption`、`name`、`path`、`required`(bool)、`role`、`children[]`；叶子额外 `finishProgress`(double)、`duration`(long)、`scoreTaskFlag`(bool)、`taskQuesTotalScore`(int) |
| 成功判定 | `success == true`（`Learn.java:207-214`，`UnitTaskSituation.parse` 返回非 null） |
| 解析要点 | 建 `path → Node` 与 `nodeId → Node` 双索引，递归；`nodeId` 为空串的节点（如 section）不入 `nodeId` 索引（`UnitTaskSituation.java:176-189`） |
| 调用点 | `Learn.learnUnit`，每个单元一次，**必须在 EP-07 之后** |

---

### EP-11 `getTaskInfo`（`api/mobile/user_module`）

| 项 | 内容 |
|---|---|
| 用途 | 提交后回查题目详情，判断是否得 0 分、以及客观题是否被判分 |
| Method | `GET` |
| URL | `https://ucontent.unipus.cn:443/api/mobile/user_module/{courseInstanceId}/{taskId}-{version}` |
| Query | 无（`{version}` 拼在路径末段，中间是连字符 `-`） |
| Header | `Authorization: <jwt>`、`User-Agent`、`Connection`、**`x-annotator-auth-token`** |
| Body | 无 |
| 返回关键字段 | `success`(bool)、`code`(0)、`msg`、`data.course`、`.module`、`.base`、`.commit`、`.state.__EXTEND_DATA__.__SUBMIT_INFO__.{course_id,group_id,record_grade.{scorePct,ts},state.{expired,lastSubmit,not_start,real_score_pct,score[],score_avg,score_pct,state},strategy.{endTime,record_every_submit,record_max_submit,required,startTime,task_mini_score_pct},strategyId,user_id,version}`、`.state.__EXTEND_DATA__.__SUMMARY__.answerList{"0":{done,questionType,question_type,right,rule,signature,student_answer,versions}}`、`.state.correlationData`、`.state.quesData`(JSON 字符串)、`.state.version` |
| 成功判定 | `code == 0`（`Learn.java:413`） |
| `{version}` 来源 | 上一步 `submit` 响应的 `data.version`（`Learn.java:401`），**不是** EP-06 的 `version` |
| 用途细节 | `answerList` 中任一项 `questionType` 为 `1` 或 `3` 时视为"含客观题"（`Learn.java:420-424`）；此时若 `submit.data.state.score_avg == 0.0`，客户端会**自动暂停任务**并弹窗警告（防 0 分刷课） |

---

### EP-12 `submit`（`course/api/v3/newExploration/submit`）

| 项 | 内容 |
|---|---|
| 用途 | 交卷：提交某任务的作答（也是唯一的写操作） |
| Method | `POST` |
| URL | `https://ucontent.unipus.cn:443/course/api/v3/newExploration/submit` |
| Query | 无 |
| Header | `User-Agent`、`Connection`、`Content-Type: application/json; charset=utf-8`、**`x-annotator-auth-token`**。⚠️ **没有 `Authorization`**（见 6.1） |
| Body | 由 `WebUtils.createSubmitBody(...)` 生成，结构见 2.13；单题/多题两种形态 |
| 返回关键字段 | `code`(0 成功；600001/600002 限流)、`message` 或 `msg`（成功用 `message`，限流用 `msg`）、`data.course_id`、`.group_id`、`.user_id`、`.strategyId`、`.version`、`.record_grade.{scorePct,ts}`、`.state.{expired,lastSubmit,not_start,real_score_pct,score[],score_avg,score_pct,state}`、`.strategy.{endTime,startTime,record_every_submit,record_max_submit,required,task_mini_score_pct}` |
| 成功判定 | `code == 0`；`600001`/`600002` 视为"太频繁"需冷却后重提（`Learn.java:387-398`） |
| 调用参数 | `groupId` = `taskId`，`courseId` = `courseInstanceId`（`Learn.java:359` 传入顺序：`(ids, answers, taskId, courseInstanceId, openId, questionTypes)`） |
| 重试 | 600001/600002 → 冷却 **120000 ms** 后**无限**重试；其它失败 → 抛 `NetworkException`，任务 ERROR |

---

### 2.13 提交体结构详解（`WebUtils.createSubmitBody`）

#### A. 单题形态（`createSubmitBody(long instanceId, List<String> answers, ...)`，`WebUtils.java:69-151`）

```json
{
  "quesDatas": [
    {
      "instanceId": "1234567890",
      "answer": "{\"value\":[],\"children\":[{\"value\":[\"answer1\"],\"isDone\":true}],\"progress\":{},\"record\":{\"url\":\"\"}}",
      "context": "{\"state\":\"submitted\"}",
      "contextVersion": 0,
      "answerVersion": 0
    }
  ],
  "groupId": "<taskId>",
  "isCompleted": [true, true],
  "thirdPartyJudges": "[{\"value\":\"answer1\",\"question_type\":\"basic\",\"payloads\":[{\"recordDetail\":{\"score\":100.0,\"comment\":\"\"}}]}]",
  "submitType": 2,
  "hideLoading": false,
  "associationGroupId": "",
  "courseId": "<courseInstanceId>",
  "openId": "<openId>",
  "version": "default"
}
```

| 字段 | 类型 | 说明 |
|---|---|---|
| `quesDatas[].instanceId` | string | **字符串化的数字 ID**（Java 用 `String.valueOf(instanceId)`）。来源是解密答案里的 `id`，`Learn.java:349` 的 `answer.getId()` |
| `quesDatas[].answer` | **string** | 字符串化 JSON：`{value: [], children: [{value:[str], isDone:true}], progress:{}, record:{url:""}}` |
| `quesDatas[].context` | **string** | 固定 `{"state":"submitted"}` |
| `quesDatas[].contextVersion` | int | 单题 `0`；多题 `1` |
| `quesDatas[].answerVersion` | int | 单题 `0`；多题 `0`（两者都是 0，仅 contextVersion 不同） |
| `isCompleted` | bool[] | 长度 = 所有空数之和（每个答案一个 `true`） |
| `thirdPartyJudges` | **string** | 字符串化 JSON 数组；每项 `{value, question_type:"basic", payloads:[{recordDetail:{score:100.0, comment:""}}]}` |
| `submitType` | int | 题型全在 `STUDY_MODES` → `2`，否则 `1` |
| `hideLoading` | bool | 正常作答 `false`；PRESET 空作答 `true` |
| `groupId` / `courseId` / `openId` | string | 见上表 |
| `version` | string | 固定 `"default"` |

#### B. PRESET 空作答形态（题型全部属于 `PRESET_MODES`，`WebUtils.java:75-88`）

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

#### C. 多题形态（`WebUtils.java:163-286`，当前主流程未启用）

每题 `quesDatas[]` 额外带 `courseAnswer` 与 `courseAnswerMap`（伪造满分快照），`contextVersion=1`；`thirdPartyJudges` 每项多 `reply_type`、`versions{course:0,group:1,template:1,answer:0,content:0}`，`payloads=[]`；`submitInfo` 含 `record_grade.scorePct=1.0`、`state.real_score_pct="1.0"`、`strategy.endTime=now+30天` 等全满分字段。**这是客户端自造的服务端状态，风险很高**（见第 6 节），Python 实现若只做单题可忽略。

#### D. 答案文本预处理（`WebUtils.java:100`，入口在 `Learn.java:359` → `createSubmitBody`）

每个答案发送前：`processIlligalCharacter(toPlainText(ans))`
1. `toPlainText`：Jsoup 解析 HTML，`<br>`→换行、`<p>`→前后换行，取 `doc.text()`，把 `\u00A0`→空格，压缩行尾空格与 3 个以上空行（`StringProcesser.java:76-93`）。
2. `processIlligalCharacter`：用一大段白名单正则把**非白名单字符替换为空格**（`StringProcesser.java:23-30`，白名单含中日韩、拉丁扩展、常见标点，**不含** `[](){}\<>?/|~"'@#$%&*+=` 等）。
Python 侧：`html.unescape` + 去标签 + `re.sub(r'[^\w\u4e00-\u9fff...]', ' ', s)`，注意保留中英文与数字即可。

---

### 2.14 关于"学习上报 / 进度更新 / 交卷"的核实结论

- **交卷提交** = EP-12 `submit`，唯一。
- **进度更新**：源码**没有**独立的"上报学习进度/时长"接口。`Learn.learnTask` 提交成功后，只是重新调 **EP-03 `getCourseList`** 读取 `courseResourceList[].finishPointNum / totalPointNum` 来刷新本地进度条（`Learn.java:443-474`）。服务端进度由 `submit` 隐式推进。
- 全仓 grep 结果：`UnipusRequest` 中 POST 只有 3 个（login、courseStudyStrategy/detail、newExploration/submit），`Learn.java` 的写调用只有 `request.submit(...)`。
- 因此：**不要臆造 `/progress`、`/heartbeat`、`/duration` 类接口**；若产品需求要"刷时长"，现有源码无法支撑（这也说明该客户端是被动跟随服务端判定，而非主动上报）。

---

## 3. `generateAuthToken(openId)` 算法

### 3.1 输入输出

| 项 | 值 |
|---|---|
| 输入 | `openId`（string，登录响应 `rs.openid`；可能为 null） |
| 输出 | 一个 **JWS/JWT 紧凑串** `header.payload.signature`，三段 base64url（无 padding），以 `.` 连接 |
| 算法 | `HS256`（HMAC-SHA256） |
| 使用位置 | 请求头 `x-annotator-auth-token`（EP-07、EP-08、EP-11、EP-12） |
| 有效期 | `now + 31,536,000,000 ms`（365 天，但单位是**毫秒**，见 3.4 警告） |
| 是否每次重新生成 | 是。`WebUtils.generateAuthToken(openId)` 在每个请求里现算（`UnipusRequest.java:410`、`:665`、`:872`、`:998`），不缓存 |

### 3.2 依赖的常量与来源

| 常量 | 值 | 出处 | 说明 |
|---|---|---|---|
| HMAC 密钥 | `a824b379f126b8b7aa5e33dee83fb0a05aa7462c` | `WebUtils.java:30`（注释为"源码中提取到的 secret"） | 40 个 ASCII 字符 = 40 字节 = 320 bit，直接作为 HMAC key 的 UTF-8 字节；`Keys.hmacShaKeyFor` 要求 ≥256 bit，满足 |
| `iss` | `c4f772063dcfa98e9c50` | `WebUtils.java:44` | 硬编码 |
| `aud` | `edx.unipus.cn` | `WebUtils.java:45` | 硬编码；注意是 `edx.` 不是 `uai.`/`ucontent.` |
| header `typ` | `JWT` | `WebUtils.java:52` | `alg` 由 jjwt 依据签名算法自动写入 `HS256` |
| 生命周期 | `31536000000L` ms | `WebUtils.java:36` | 约一年 |

### 3.3 逐行等价步骤（源码 → 可实现伪代码）

1. `expMillis = System.currentTimeMillis() + 31536000000`（**毫秒**时间戳）。
2. 组装 claims（**恰好 7 个**，无 `iat`、无 `sub`）：
   - `open_id` = `openId == null ? "" : openId`
   - `name` = `""`
   - `email` = `""`
   - `administrator` = `false`（布尔，不是字符串）
   - `exp` = `expMillis`（**数字，且是毫秒值**）
   - `iss` = `"c4f772063dcfa98e9c50"`
   - `aud` = `"edx.unipus.cn"`
3. header = `{"typ":"JWT","alg":"HS256"}`（jjwt 先 `setHeaderParam("typ","JWT")`，签名时补 `alg`；两个 key 的顺序不影响验证）。
4. `payload_b64 = b64url(utf8(json(claims, separators=(',',':'), ensure_ascii=True)))`
5. `header_b64 = b64url(utf8(json(header, separators=(',',':'))))`
6. `signing_input = header_b64 + "." + payload_b64`
7. `sig = HMAC_SHA256(key=SECRET.encode('utf-8'), msg=signing_input.encode('ascii'))`
8. 返回 `signing_input + "." + b64url(sig)`。

### 3.4 可直接照抄的 Python 实现

```python
import base64, hashlib, hmac, json, time

ANNOTATOR_SECRET = "a824b379f126b8b7aa5e33dee83fb0a05aa7462c"
ANNOTATOR_ISS    = "c4f772063dcfa98e9c50"
ANNOTATOR_AUD    = "edx.unipus.cn"
ANNOTATOR_TTL_MS = 31_536_000_000  # 365 天（毫秒）


def _b64url(raw: bytes) -> str:
    return base64.urlsafe_b64encode(raw).rstrip(b"=").decode("ascii")


def _json_bytes(obj) -> bytes:
    # 等价 Java Gson 的紧凑输出：无空格、布尔小写、非 ASCII 原样
    return json.dumps(obj, separators=(",", ":"), ensure_ascii=False).encode("utf-8")


def generate_auth_token(open_id: str | None) -> str:
    header = {"typ": "JWT", "alg": "HS256"}
    payload = {
        "open_id": "" if open_id is None else open_id,
        "name": "",
        "email": "",
        "administrator": False,
        # 注意：源码用毫秒，非 JWT 规范的秒；保持与源码一致，否则服务端可能校验失败
        "exp": int(time.time() * 1000) + ANNOTATOR_TTL_MS,
        "iss": ANNOTATOR_ISS,
        "aud": ANNOTATOR_AUD,
    }
    signing_input = _b64url(_json_bytes(header)) + "." + _b64url(_json_bytes(payload))
    sig = hmac.new(ANNOTATOR_SECRET.encode("utf-8"),
                   signing_input.encode("ascii"), hashlib.sha256).digest()
    return signing_input + "." + _b64url(sig)
```

等价的 PyJWT 写法（更短，但**必须绕过 exp 校验**，且注意 PyJWT 会拒绝把 float 写进 exp）：

```python
import jwt  # PyJWT

def generate_auth_token_pyjwt(open_id: str | None) -> str:
    payload = {
        "open_id": open_id or "", "name": "", "email": "",
        "administrator": False,
        "exp": int(time.time() * 1000) + 31_536_000_000,  # 毫秒，故意非标准
        "iss": "c4f772063dcfa98e9c50", "aud": "edx.unipus.cn",
    }
    return jwt.encode(payload, "a824b379f126b8b7aa5e33dee83fb0a05aa7462c",
                      algorithm="HS256", headers={"typ": "JWT"})
```
（`jwt.encode` 不校验 exp；只有 `jwt.decode` 默认会校验，故生成侧无需额外参数。）

### 3.5 验证与注意点

- **自检方法**：用同一密钥对生成结果做 `jwt.decode(token, secret, algorithms=["HS256"], options={"verify_exp": False, "verify_aud": False})`，应能原样取回 7 个 claim。
- **不是字节级复刻**：jjwt 的 header 可能是 `{"alg":"HS256","typ":"JWT"}`（alg 在前），Python 写 `{"typ":"JWT","alg":"HS256"}`，两者签名串不同、token 不同，但**都合法**。服务端只验签，不比对字符串，无需强求一致。
- ** `exp` 用毫秒的后果**：`exp` 数值 ≈ 1.8e12，若服务端按"秒"解释则是公元 56000 年以后——等价于永不过期；若服务端按毫秒解释则正好一年。无论哪种，**Python 侧不要把它改成秒**，否则服务端若按毫秒解释会立刻过期。
- **`open_id` 为 null → 空串**：仍会生成合法 JWT，但服务端通常会拒绝；四个带该头的接口都应保证 `openId` 非空。
- 该 token 与 `Authorization` 的 jwt **互相独立**：前者本地签发、无状态；后者服务端签发、有状态。不要把两者混用。
- 密钥、`iss`、`aud` 全部硬编码在客户端，属于**公开可伪造**的凭据；这是客户端设计的固有弱点，不是本文的实现建议。

---

## 4. Cookie 处理

### 4.1 生命周期

| 项 | 事实 | 出处 |
|---|---|---|
| 构造 | `new PersistentCookieJar(null, null, 300)` | `UnipusRequest.java:48` |
| `persistenceFile` | `null` → **不落盘** | 构造参数 |
| `encryptionKey` | `null` → **不加密、不持久化** | 同上；`saveNow()` 直接 return（`PersistentCookieJar.java:181`） |
| 清理周期 | 300 秒后台守护线程清理过期 cookie | `PersistentCookieJar.java:67-76` |
| 作用域 | 每个 `UnipusRequest` 一个 jar；每个 Task 一个 `UnipusRequest`（`Task.java:50`）→ **每个任务独立会话，互不共享 cookie** | |
| 保存时机 | 响应 `Set-Cookie` 由 OkHttp 自动写入；`scheduleSave()` 因持久化关闭而空转 | `PersistentCookieJar.java:97-109`、`:244-246` |
| 关闭 | `close()` 停止清理线程 + `saveNow()`（空操作） | `PersistentCookieJar.java:190-197` |

**结论：进程重启 = 全部 cookie 丢失 = 必须重新登录。**没有"会话复用/免密恢复"逻辑。

### 4.2 匹配规则（`PersistentCookieJar.java:113-141`、`:326-347`）

发送请求时按 URL 选出 cookie：

| 规则 | 实现 |
|---|---|
| 域匹配 | `host == cookieDomain` 或 `host.endswith("." + cookieDomain)`；比较前都转小写并去掉前导 `.` |
| 路径匹配 | `requestPath.startswith(cookiePath)`，路径为空视为 `/` |
| secure | `cookie.secure() && !url.isHttps()` → 不发（本项目全 https，等价于总是发） |
| 过期 | `expiresAt <= now` → 不发，并顺手删除 |
| 排序 | 按 `path` 长度降序 |

存储键：`name|domain|path`（`cookieIdentityKey`），同键覆盖。

### 4.3 跨域问题（关键）

- 三个 host 是**不同域**：`sso.unipus.cn`、`uai.unipus.cn`、`ucontent.unipus.cn`。
- 标准 cookie 语义下，`sso.unipus.cn` 下发的 cookie **不会**发往 `uai.unipus.cn`，除非服务端显式设置 `Domain=.unipus.cn`。源码中 jar 的域匹配实现是标准的后缀匹配，没有跨域搬运逻辑。
- 源码里**没有任何一处**按名字读写 cookie（全仓 grep `cookie` 仅命中 jar 自身与调试面板）。因此：**鉴权不依赖具体 cookie 名**，靠的是 `Authorization: <jwt>` 与 `x-annotator-auth-token`。
- 注释 `@param authorization 校验 (可选，有Cookie时可不传)`（`UnipusRequest.java` 中共 11 处，如 `:213`、`:268`、`:346`）暗示"有 cookie 可能免 jwt"，但这只是作者猜测性注释，**代码从未验证或利用**。

**给你实现的建议**：用一个 `requests.Session()`（或 `httpx.Client`）装 cookie，让 `Set-Cookie` 自动往返即可；**不要**试图手工拼 `Cookie` 头，也**不要**把 sso 的 cookie 手动复制到 uai/ucontent（源码没这么做，且可能触发风控）。

> **不确定项**：登录响应实际下发了哪些 cookie（名称、Domain、过期时间）无法从源码得知——源码从不打印/读取 cookie 名，`RequestManager` 只在调试 UI 里记录"全部 cookie"。若你抓包发现 `Domain=.unipus.cn` 的会话 cookie，则说明服务端确实跨域共享；此时 Python 的 `Session` 会自动带上，无需额外处理。

### 4.4 域名范围与过期

- 域名范围：由服务端 `Set-Cookie` 的 `Domain` 决定，客户端只做匹配，不改写。
- 过期：以服务端 `Max-Age`/`Expires` 为准；无 `Expires` 的是会话 cookie，进程退出即失效。
- 此外还有 `getAllCookies()` 只返回未过期项（`PersistentCookieJar.java:146-151`），仅用于调试记录。

---

## 5. 限流与重试

### 5.1 客户端超时（`UnipusRequest.java:49-55`）

| 配置 | 值 |
|---|---|
| connectTimeout | 20 s |
| readTimeout | 40 s |
| writeTimeout | 40 s |
| callTimeout | 60 s（整次调用上限，含重定向/重试） |

超时/IO 异常**不重试**：`executeAndRecord` 捕获 `IOException` → 记日志 → 返回 `null`（`UnipusRequest.java:120-137`），调用方（`Learn`）看到 `null` 即抛 `NetworkException`，任务置 ERROR。

### 5.2 唯一的内建重试：401 → 加 `Bearer `

见 1.4。要点复述：**只重试一次、只对非空且无前缀的 Authorization 生效、发生在 `execute()` 内部（调用方无感知）**。

### 5.3 澄清：`RequestManager` 里**没有**重试/限流

任务简报把 `RequestManager` 描述为"请求重试/限流/Cookie"，但源码事实是：

| 能力 | 实际情况 | 证据 |
|---|---|---|
| 重试 | 无 | 全文只有 `record`/`saveToFile`/`addListener`/`setCapacity`；无循环重发 |
| 限流/并发控制 | 无 | 仅有 `synchronized (lock)` 保护 `ArrayList` 增删 |
| 等待策略 | 无 | 无 `sleep`、无 `wait` |
| Cookie | 仅**记录** | `CookieInfo` 只用于导出（`allCookies`/`requestCookies`/`responseCookies`） |
| 实际职责 | 内存环形记录（默认容量 2048，超容量丢最旧）+ JSON Lines 导出 | `RequestManager.java:50`、`:130-139`、`:144-153` |
| 记录内容 | URL/method/状态码/耗时/请求体/响应体(peek ≤10MB)/全部 cookie/异常 | `RequestManager.java:161-243` |
| 敏感面 | 记录里含完整 `Authorization` 头与响应体 → 导出即泄露凭据 | `copy()` 虽清空了 headers/cookies，但 `saveToFile` 用的是原记录 |

所以 Python 侧要自己实现重试/限流，本文 5.4–5.6 是源码里**真实存在**的限速逻辑，位于 `Learn` + `SpeedConfig`。

### 5.4 提交限流（`unipus/Learn.java:40-41`、`:361-373`）

```
滑动窗口：最近 60_000 ms 内最多 5 次 submit（MAX_SUBMIT_PER_MINUTE = 5）
每次提交前：
  1) 丢弃窗口外时间戳（peek + 60s < now → poll）
  2) 若窗口已满 5 次 → 等待到"最早一次 + 60s"，显示"提交速度太快了，休息一下"
  3) 再叠加一次 SpeedConfig.delayMs() 的拟人化停顿（约 1.2–1.8 s）
  4) 发送；记录时间戳
```

注意：该计数器是 **per `Learn` 实例 = per 任务**，不是全局。多任务并发时总速率 = 5 × 任务数 / 分钟。

### 5.5 服务端限流码 600001 / 600002

| 码 | 含义（据 `SubmitResponse` 注释） | 客户端行为 |
|---|---|---|
| `600001` / `600002` | 操作过于频繁（"您的操作过于频繁，请休息几分钟后再继续学习吧!"） | 打印日志 → `waitForCooldown(120_000 ms)` → `continue`（**do-while 无限重试**，`Learn.java:394-398`） |

风险：无最大重试次数，若服务端持续返回该码，任务会**永久挂起**在冷却循环里（虽然每轮都检查停止标记，但不会自行失败退出）。Python 实现建议加上限（如 5 次）并退避。

### 5.6 拟人化节奏（`config/SpeedConfig.java`，属本地新增特性）

| 参数 | 默认值 | 应用点 |
|---|---|---|
| `speed.mode` | `conservative`，factor 1.0（standard 0.8 / fast 0.55） | 所有延迟乘数 |
| `speed.jitter` | 0.20（±20%） | 每个延迟随机抖动 |
| `speed.baseDelayMs` | 1500 | 每次 **submit 前**（`Learn.java:375`） |
| `speed.taskDelayMinMs/MaxMs` | 2000 / 6000 | **单元之间**（`Learn.java:171`） |
| `rest.everyNTasks` | 8 | 每 8 个单元休息 |
| `rest.minSeconds/MaxSeconds` | 20 / 90 | 休息时长 |
| `speed.humanize` | true | 总开关 |

配置从工作目录 `settings.properties` 读取，缺失则用默认值（`SpeedConfig.java:67-112`）。

### 5.7 并发限制

| 层 | 限制 | 证据 |
|---|---|---|
| 任务线程池 | `Executors.newFixedThreadPool(max(1, CPU 核数))` | `TaskManager.java:35-36` |
| 每任务一个 OkHttpClient | 未自定义 `Dispatcher` → OkHttp 默认 **maxRequests=64、maxRequestsPerHost=5**（per client） | `UnipusRequest.java:49-55` 只设超时；推断依据 OkHttp 默认值 |
| 实际单 host 并发 | 最多 `任务数 × 5`（因为每个任务独立 client，默认值不共享） | 推断 |
| 源码内无全局限流器 | 无令牌桶/信号量 | 全仓 grep 无 `Semaphore`/`RateLimiter` |

### 5.8 403 / 429 处理

**没有任何专门处理。** 全仓 grep `429`、`403` 零命中。`isSuccessful()` 只判断 200–299，因此 403/429 会被当作普通失败：`Learn` 抛 `NetworkException`，任务直接 ERROR，不重试、不冷却、不提示"被限流"。Python 侧应自行补上 429 的 `Retry-After` 处理。

---

## 6. 坑位清单

按"踩中概率 × 影响"排序。每条都给了证据位置。

### 6.1 高危

| # | 坑 | 证据 / 后果 |
|---|---|---|
| 1 | **`submit` 根本不发 `Authorization`**：签名有 `authorization` 参数但方法体从未使用 | `UnipusRequest.java:869-896`。多传 jwt 无效；提交鉴权只能靠 `x-annotator-auth-token`（+ cookie）。若你的实现漏了这个头，提交很可能被拒，且错误只会以业务码形式出现 |
| 2 | **`x-annotator-auth-token` 是本地签发，不是服务端下发**：secret/iss/aud 全硬编码 | 第 3 节。openId 为空必被拒；`exp` 用毫秒是"故意的非标准" |
| 3 | **`Authorization` 默认无 `Bearer `，只有 401 才补前缀，且只补一次** | `UnipusRequest.java:91-105`。把前缀写死可能与服务端期望不符（源码的 401 兜底正是为这种不确定性存在）；完全不兜底则可能在切环境后失效，多一次往返 |
| 4 | **`submit` 的重试是无限循环** | 600001/600002 → 冷却 2 分钟后 `continue`，无次数上限（`Learn.java:361-441`） |
| 5 | **多题提交伪造满分状态** `courseAnswer/submitInfo` | `WebUtils.java:288-346`。这是客户端自造字段，若服务端校验收紧会被判定作弊；不建议在新实现中复刻 |
| 6 | **0 分自动暂停**：提交后回查 EP-11，若含客观题且 `score_avg==0` 就暂停任务 | `Learn.java:418-439`。这是客户端保护逻辑，不是协议；但说明"提交成功 ≠ 判分正确" |

### 6.2 中危

| # | 坑 | 证据 / 后果 |
|---|---|---|
| 7 | **成功判定五花八门**：`code==1`（EP-02/03/04/05/09/10）、`code==0`（EP-06/07/08/11/12）、`success==true`、`rs!=null`（EP-01） | 各接口 DTO。统一按 `code==0` 判断会把 4 个接口判错 |
| 8 | **login 的 `code` 是字符串 `"0"`**，其它接口 `code` 是 int | `LoginResponse.java:11`；且代码**根本没校验** code，只查 `rs!=null` |
| 9 | **两个进度接口用小写 `authorization` 且不带 UA** | `UnipusRequest.java:751`、`:851`。语义无差，但指纹与其它请求不同；若服务端做 UA 白名单/指纹校验，这两个请求是例外 |
| 10 | **空 jwt 会发送 `Authorization: `（空值头）而不是省略** | `authorization == null ? "" : authorization`，8 处。Python 的 `requests` 对空头行为不同，建议为空时直接省略 |
| 11 | **时间戳单位混用**：课程用 ms、任务用 s、`record_grade.ts` 用 ms、提交体 `state.lastSubmit` 用 s | `Task.java:147` vs `Learn.java:259` vs `WebUtils.java:316`/`:320` |
| 12 | **`course` 是 JSON 字符串**，需要二次解析；同接口的 `k` 不用于 `course` | `CourseDetail.java:33-53`；`AllTaskofCourseResponse.course` 为 `String` |
| 13 | **`unitTaskSituation` 传参 4 个且必须齐全**，缺 `ssoId` 会失败 | `UnipusRequest.java:842-845`；`ssoId` 来自 EP-02 |
| 14 | **`requiredTask` 的节点可能不在单元进度树里** → `getNodeByNodeId(...)` 返回 null → `Learn.java:233` 直接 `.getFinishProgress()` 抛 NPE | `UnitTaskSituation.java:198-201` 返回 null；`Learn.java:232-234` 未判空 |
| 15 | **`submit` 的 `groupId` 实际是 `taskId`**，`courseId` 实际是 `courseInstanceId` | `Learn.java:359`；字段名有误导性 |
| 16 | **`answer` / `context` / `thirdPartyJudges` 是"字符串化的 JSON"**，若 Python 直接塞 dict 会被服务端当作非法类型 | `WebUtils.java:132`、`:133`、`:141` |
| 17 | **`getAnswer` 的 `k` 缺失会导致 AES key 长度非法**（`"1a2b3c4d"+null` = 12 字节，AES 需要 16/24/32） | `StringProcesser.java:47-49`。k 为空/NPE 时应直接判失败，不要尝试解密 |

### 6.3 低危 / 待观察

| # | 坑 | 证据 / 后果 |
|---|---|---|
| 18 | `CourseDetail.valueOf` 先 `get("name").getAsString()` 再 `safeGetString`，缺 `name` 会 NPE，但被 `catch (Throwable)` 包住转成 `CourseInstanceInitException` | `CourseDetail.java:38-39`、`:50-53` |
| 19 | `RequestManager` 记录含敏感头/响应体，`saveToFile` 导出即泄露 | `RequestManager.java:144-153`；`copy()` 才脱敏，但导出不用 `copy()` |
| 20 | 任务时间窗口校验可能永远放行（见 7.2） | `CourseDetail.java:101-104` |
| 21 | `submitType` 依赖题型集合判断，`discussion` 属于 `STUDY_MODES` 但属于 `INVALID_TYPES`，在 `createSubmitBody` 里会先抛异常 | `CourseDetail.java:19-21`、`WebUtils.java:71-73` |
| 22 | `getCourseResourceInfoById` 的 `courseResourceId` 走路径段，数值型 `long` 转字符串即可 | `UnipusRequest.java:587-588` |
| 23 | EP-05 的 `courseStudyStrategy.instantId` 疑为 `instanceId` 的拼写/反编译 artifact；该字段未被读取 | `RequiredPartofCourseResponse.java:168` |
| 24 | 调试用 http/localhost:3399 分支被注释保留 | `UnipusRequest.java:33-38`，别误以为支持非 https |
| 25 | `getTaskInfo` 的第二个重载参数名写成 `courseResourceId`，实际传的是 `courseInstanceId` | `UnipusRequest.java:1022` 形参名 vs `Learn.java:404` 实参 |

---

## 7. 不确定事项（含推断依据）

| # | 事项 | 为什么不确定 | 我的推断与依据 |
|---|---|---|---|
| 7.1 | 登录后到底依赖哪些 cookie、是否需要 cookie | 源码从不按名读写 cookie；`RequestManager` 仅用于展示 | **推断：协议上不需要 cookie**。全部鉴权靠 `Authorization` + `x-annotator-auth-token`；cookie 只是 OkHttp 自动透传。依据：全仓无 `cookie.name` 判断，无手工 `Cookie` 头；11 处注释"有Cookie时可不传"未被任何代码验证 |
| 7.2 | `leafs[nodeId].start_time` 的真实层级 | DTO 注释样例放在 `leafs[nodeId].strategies.start_time`，消费代码直接从 `leafs[nodeId]` 读（局部变量名却叫 `strategies`），两者矛盾 | **推断：真实响应是嵌套在 `strategies` 下，消费代码有 bug**，导致 `start_time` 恒为 0、`end_time` 恒为 `32503651200`（≈3000 年），时间窗口校验形同虚设。依据：`UnipusRequest.java:364-370` 的样例 JSON 明确嵌套；`CourseDetail.java:101-104` 读取层级不符；且 `Learn.java:196` **忽略** `initTaskTimes` 的布尔返回值，解析失败也不会报错。**实现时请两边都兼容**（先查 `leaf.start_time`，再查 `leaf.strategies.start_time`） |
| 7.3 | `getAllTasksofCourse` 的 `course` 是否真的是"字符串" | 若服务端返回对象，Gson 反序列化会抛异常，但线上客户端一直可用 → 说明确实是字符串 | **推断为字符串**。依据：DTO 类型为 `String`，且 `CourseDetail.valueOf` 直接 `JsonParser.parseString(course)`。Python 侧做 `isinstance(course, str)` 判断更稳 |
| 7.4 | URL 路径里的 `default` 段含义 | 所有内容域接口都以 `/default` 结尾 | **推断是 `version`/`publish_version` 的占位默认值**（路径模式与 `user_module` 的 `{taskId}-{version}` 同源）。依据：`getAnswer`/`getAllTasksofCourse` 无其它版本参数；响应里另有 `publish_version` |
| 7.5 | OkHttp `addPathSegments` 尾随斜杠是否产生双斜杠 | 多处形如 `addPathSegments("course/api/course/")` 后接下一段，源码看不出最终字符串 | **推断最终是单斜杠**（OkHttp 在追加新段时会丢弃前一个空段）。依据：OkHttp `Builder.addPathSegment` 对尾部空段的处理；若实测出现 `//`，以实测为准。Python 手拼 URL 时按单斜杠写即可 |
| 7.6 | 600001/600002 是否只表示频率 | 客户端把它硬编码为"太频繁" | **推断是频率类业务码**。依据：`SubmitResponse.java:55-58` 注释；`Learn.java:394-396` 的冷却逻辑。不排除其它触发条件（如会话失效），若重试 5 次仍返回该码，建议转为人工排查而非继续等 |
| 7.7 | `unitTaskSituation` 的 `value.list` 是否只含单个单元 | 样例是数组，`Learn` 只用 `getNodeByNodeId` 全树查找 | **推断数组可能包含多个单元**（传了 `nodeId` 也可能返回整棵树）。实现时按"全树索引 + 按 nodeId 查"处理即可，与源码一致 |
| 7.8 | `getTaskTimeInfo` 是否也必须带 `Authorization` | 该方法同时带 jwt 与 annotator token | **推断两者都要**（源码原样发送，未做二选一）。若你只带 annotator token 收到 401，请补上 jwt |
| 7.9 | `score_avg` 等字段在客户端被判为 0 分的语义 | 客户端仅比较 `== 0.0` | **推断 0 分 = 全错或未判分**。依据：`Learn.java:425`；注释里的可能原因列表（新题型/服务端答案错）说明作者也不完全确定 |

---

## 附录 A：`getAnswer` 密文解密（Python 等价实现）

来源：`util/StringProcesser.java:41-74`。`data` 形如 `unipus.b9b79632…`（十六进制），`k` 形如 `"20250627"`。

```python
from Crypto.Cipher import AES   # pycryptodome；也可用 cryptography 的 Cipher(algorithms.AES(key), modes.ECB())

def decrypt_answer(data_with_prefix: str, k: str) -> str:
    if not data_with_prefix or not data_with_prefix.startswith("unipus."):
        return data_with_prefix                    # 非密文原样返回（源码行为）
    hex_cipher = data_with_prefix[len("unipus."):]
    key = ("1a2b3c4d" + k).encode("utf-8")         # 必须 16/24/32 字节，否则报错
    ct = bytes.fromhex(hex_cipher)
    pt = AES.new(key, AES.MODE_ECB).decrypt(ct)    # AES/ECB/NoPadding，长度须为 16 的倍数
    return pt.rstrip(b"\x00").decode("utf-8")      # 源码从尾部裁掉 0x00
```

实现注记：
- 源码里 `hex → bytes → base64 编码 → base64 解码` 是**恒等变换**（`StringProcesser.java:51-61`），Python 可直接 `bytes.fromhex`。
- `NoPadding` 要求密文长度为 16 的倍数；不足会在 Java 侧抛异常，说明服务端总是给整块。
- 明文是 UTF-8 JSON；尾部补的是 `\x00` 而非 PKCS#7，所以用 `rstrip(b"\x00")`。
- 解密后按题取答案的分支（`Learn.java:312-356`）：
  - `questionAnswers.children[].answer[0]` → `material-banked-cloze`、`single-choice`、`sequence`、`basic-scoop-content`、`translation`、`video-popup`
  - `questionAnalysis.children[].analysis` → `short_answer`
  - `questionAnalysis.analysis` → `writing`
  - 空答案（不取内容）→ `rich-text-read`、`text-learn`、`video-point-read`、`vocabulary`、`input`
  - 其它 → 走 `default` 分支抛 `IllegalStateException`（`Learn.java:330-331`）；但 `discussion`/`multiFileUpload`/`exit-ticket`/`multichoice`/`unknown` 在 `Learn.java:281-286` 已被前置过滤，实际不可达
  - `NullPointerException` 被就地捕获、仅记日志，该题按"空答案"继续（`Learn.java:333-335`）

## 附录 B：一次完整学习的调用顺序

```
EP-01 login
EP-02 getUserInfo                     # 取 appUserId / ssoId
EP-03 getCourseList                   # 选课 + 选教程
EP-04 getCourseResourceInfoById       # courseInstanceId / strategyId
EP-06 getAllTasksofCourse             # 节点树、题型、题量
EP-05 getRequiredPartofCourse         # unitId -> requiredTask[]
EP-09 getTotalAndUnitSituation        # 单元进度；100% 则结束
  └─ for each 未完成 unit (nodeId):
       EP-07 getTaskTimeInfo          # 该单元任务时间/状态
       EP-10 getUnitTaskSituation     # 任务级进度（过滤已完成）
         └─ for each 未完成 requiredTask:
              EP-08 getAnswer         # 解密答案
              EP-12 submit            # 交卷（限流 5/min）
              EP-11 getTaskInfo       # 回查分数/0 分保护
              EP-03 getCourseList     # 刷新 finishPointNum（"进度更新"）
```

## 附录 C：Python 客户端最小骨架

```python
import json, time
import requests

BASE_UA = "UnipusHelperPro/1.0"
SSO = "https://sso.unipus.cn"
UAI = "https://uai.unipus.cn"
UCO = "https://ucontent.unipus.cn"


class UnipusClient:
    def __init__(self):
        self.s = requests.Session()
        self.s.headers["User-Agent"] = BASE_UA
        self.jwt = None
        self.open_id = None
        self.app_user_id = None
        self.sso_id = None
        self._bearer = False          # 401 后记住服务端是否要 Bearer

    # ---- 统一鉴权 + 401 重试 ----
    def _auth(self, headers=None):
        h = dict(headers or {})
        if self.jwt is not None:
            h["Authorization"] = ("Bearer " + self.jwt) if self._bearer else self.jwt
        return h

    def _call(self, method, url, *, headers=None, **kw):
        h = self._auth(headers)
        r = self.s.request(method, url, headers=h, timeout=(20, 60), **kw)
        if r.status_code == 401 and self.jwt and not self._bearer:
            self._bearer = True
            r = self.s.request(method, url, headers=self._auth(headers),
                               timeout=(20, 60), **kw)
        return r

    # ---- EP-01 ----
    def login(self, username, password):
        body = {"username": username, "password": password, "remember": True,
                "agreement": True, "service": "https://uai.unipus.cn/home"}
        r = self.s.post(f"{SSO}/sso/0.1/sso/login", json=body,
                        headers={"Connection": "keep-alive"},
                        timeout=(20, 60))
        rs = r.json().get("rs") or {}
        self.jwt = rs.get("jwt")
        self.open_id = rs.get("openid")
        return rs

    # ---- EP-02 ----
    def get_user_info(self):
        v = self._call("GET", f"{UAI}/api/account/user/info").json()
        ui = v["value"]["userInfo"]
        self.app_user_id, self.sso_id = ui["appUserId"], ui["ssoId"]
        return ui

    # ---- 其余接口按第 2 节表格逐个实现 ----
```

---

*文档结束。所有结论均可回溯到源码根下的对应文件与行号；标注"推断"的部分未经线上验证。*