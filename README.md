# U校园 自动刷课（桌面版）

> 一个 Window 桌面工具，界面与你之前那套「学习通自动刷课」保持一致：
> 左边参数栏、右边深色终端风日志、底部状态栏，点一下「▶ 开始刷课」或者「⏱ 刷时长」就自己跑。
>
> 协议实现移植自开源项目 **[Duster-Cule/UnipusHelperPro](https://github.com/Duster-Cule/UnipusHelperPro)**（MIT），
> 交互与节奏设计参考 **[uxudjs/UnipusAIAutoPlayer](https://github.com/uxudjs/UnipusAIAutoPlayer)**（GPL-3.0）的刷时长思路。
> 本项目只做"个人学习效率工具"，**请勿用于代刷、盈利或任何违反学校规定的用途**。

---

## 它做什么

| 能力 | 说明 |
|---|---|
| 账号登录 | U校园 SSO（手机号 / 学号 / 邮箱 + 密码），登录态可保存成 Cookie 免密复用 |
| 课程与进度 | 拉取你的课程列表、每本教材的必修完成度（如 `12/36（33%）`） |
| 刷任务点 | 教学视频、阅读、词汇、听力等学习型任务，自动逐个完成 |
| 刷学习时长 | 通过学习页的实时计时协议，为所选课程的**必修任务**累计“教程学习时长” |
| 自动答题 | 优先用平台自带答案（AES 解密），没有时用 LLM（DeepSeek / 任意 OpenAI 兼容接口）兜底 |
| 节奏控制 | 保守 / 标准 / 快速三档；任务间随机停顿、单元间停顿、随机休息，降低机械化特征 |
| 断点续刷 | 已完成的任务自动跳过；中途关掉下次接着刷 |
| 0 分保护 | 连续出现 0 分自动暂停，避免"越刷越低" |
| 实时日志 | 深色日志区，错误红色、警告黄色、成功绿色，同时落盘到 `日志/` |

## 界面

```
┌───────────────────────────┬──────────────────────────────────────┐
│ ① 账号                    │ ▶开始刷课 ⏱刷时长 ■停止 📚查课程 📄日志 │
│   账号 / 密码 / Cookie     ├──────────────────────────────────────┤
│ ② 课程（可多选）           │  U校园 自动刷课 · 图形界面            │
│   ┌─────────────────────┐ │  工程目录：<程序所在目录>             │
│   │ 大学英语·读写教程1   │ │  ……                                  │
│   └─────────────────────┘ │  （深色终端风，实时滚动）              │
│ ③ 刷课节奏                 │                                      │
│   速度档位 / 跳过已完成     │                                      │
│ ④ 答题（API 地址 / Key）   │                                      │
│ ⑤ 刷学习时长（目标分钟）   │                                      │
├───────────────────────────┴──────────────────────────────────────┤
│ 状态：运行中 · Unit 2 Quiz 1          完成 8·跳过 2·失败 0  01:23 │
└──────────────────────────────────────────────────────────────────┘
```

## 快速开始

1. 装 Python 3.9+（安装时勾选 *Add python.exe to PATH*）
2. **双击桌面上的「U校园刷课」图标**（或项目里的 `启动.bat`）
3. 填账号密码 → 点 **「登录并查课程」**
4. 在课程列表里按住 `Ctrl` 多选（不选 = 全部）→ 点 **「▶ 开始刷课」**

> 仓库不带任何真实账号或凭据：`config.example.ini` 是空白模板，
> 运行后由程序在你本机生成 `config.ini`。`.gitignore` 已排除配置、登录态和日志。

> **只刷学习时长**：选好课程 → 在「⑤ 刷学习时长」填目标分钟 → 点工具栏的 **「⏱ 刷时长」**。
> 它只向平台上报学习计时，**不会提交答案或改变任务完成度/成绩**。

> **桌面快捷方式**：`U校园刷课.lnk` 直接调用 `pythonw.exe gui.py`，没有黑窗口。
> 如果桌面图标失效（比如移动了项目文件夹），删掉它，重新双击 `启动.bat` 即可。
>
> **双击没反应怎么办**：先双击 **`启动诊断.bat`**，它会检查 Python、依赖、三个域名和配置；
> 每次启动的经过也会写进 `日志\启动.log`。

> 只刷任务点、不答题：把「答案来源」改成 *不使用* 即可，纯学习任务照样能完成。

## 目录结构

```
u-campus-app/
├─ 启动.bat                 双击入口（自动检查 Python / 依赖）
├─ gui.py                   图形界面（tkinter，无第三方 GUI 依赖）
├─ core/
│  ├─ api.py                U校园 12 个接口的封装
│  ├─ http.py               HTTP 传输、限速（5 次/分钟）、Cookie 持久化
│  ├─ token.py              x-annotator-auth-token（HS256 JWT）
│  ├─ cipher.py + aes.py    答案密文解密（AES-ECB，纯标准库实现）
│  ├─ course.py             课程任务树、题型、时间窗
│  ├─ submit.py             交卷请求体（逐字段对齐源码）
│  ├─ answer.py             平台答案提取 + LLM 兜底
│  ├─ engine.py             刷课主循环（可中断的节奏控制）
│  ├─ realtime.py           学习时长实时计时协议（Socket.IO / Engine.IO）
│  ├─ duration.py           刷学习时长引擎（逐目录 kick → 停留 → stop）
│  ├─ config.py             config.ini 读写（原子写）
│  └─ logbus.py             日志总线（界面 / 文件 / 引擎解耦）
├─ tools/
│  ├─ doctor.py              DNS / TCP / 代理 / 配置 一键体检
│  └─ _gui_probe.py          开发用：导出窗口尺寸（截图脚本用）
├─ tests/
│  ├─ test_core.py          AES/JWT/解密 单元测试（含 FIPS-197 标准向量）
│  ├─ test_mock_flow.py     本地 mock 服务器跑通登录→查课→刷课全流程
│  ├─ test_duration.py      刷时长：分配 / 目录收集 / 协议帧 单元测试
│  └─ test_gui_smoke.py     界面冒烟测试
├─ specs/                   逆向整理出来的接口规格与流程文档
├─ docs/gui-screenshot.png  界面截图
├─ requirements.txt
├─ config.example.ini       空白配置示例（无账号 / 无 Key）
└─ 使用说明.md / 免责声明.md / LICENSE
```

## 自测

```bat
python tests\test_core.py        :: AES + JWT + 解密
python tests\test_mock_flow.py   :: 端到端（本地 mock，不需要账号）
python tests\test_duration.py    :: 刷时长分配 / 协议帧
python tests\test_gui_smoke.py   :: 界面
python tools\doctor.py             :: 网络体检
```

## 配置（config.ini）

第一次运行会在项目根目录生成 `config.ini`。常用项：

```ini
[account]
username = 13800000000
password = ******

[study]
speed_mode      = standard   ; conservative 最安全 / standard 推荐 / fast 有风险
max_submit_per_minute = 5    ; 平台限制约 5 次/分钟，别调太高
stop_on_zero    = true       ; 连续 0 分自动暂停
multi_question  = false      ; 多小题任务（实验性）

[answer]
provider = Platform          ; None / Platform（平台答案+LLM兜底）/ LLM
endpoint = https://api.deepseek.com
key      = sk-******
model    = deepseek-chat

[duration]
target_minutes       = 30    ; 一次“刷时长”的总目标（分钟），按所选课程目录平分
max_segment_seconds  = 900   ; 单次 kick 最长多久自动 stop 再续（秒）

[network]
proxy =                      ; 例如 http://127.0.0.1:7897
timeout = 20
```

## 常见问题

**1. 提示"无法识别目录 / 找不到任务"**
这是同类工具最常见的故障：U校园 前端改版后题型/结构会变。先跑 `tools\doctor.py` 确认网络，再看 `日志/` 里具体哪一步失败；`specs/API_SPEC.md` 里有一份"坑位清单"可以对照。

**2. 提交很快但得分为 0**
说明答案不对或题型不匹配。工具默认连续 3 次 0 分就暂停，此时把日志发出来对照 `specs/FLOW_SPEC.md` 的题型矩阵排查。

**3. 会不会被封号**
工具做了保守节奏（随机停顿、休息、限速），但**没有任何工具能保证安全**。速度档位建议保持 `conservative` / `standard`，别用 `fast` 刷整学期。

**4. 学习时长怎么涨 / 和刷任务点是一回事吗**
不是一回事。刷任务点走的是交卷接口；学习时长走的是学习页的**实时计时通道**
（Socket.IO `/userActivities`，`kick-v2` / `stop`）。新版已经把它内置成
**「⏱ 刷时长」**：填目标分钟，程序会把时间平分给所选课程的每个**必修任务**，
逐项向平台上报计时，不会交卷、不会改变任务点数或成绩。

> 注意：平台总览的“学习时长”只累加每个单元的**必修任务**。刷选修目录时
> 单个目录的 `duration` 会涨，但不会被计入总览时长——所以本功能只刷必修任务。
> 以“读写教程3”为例：6 个单元 × 4 个必修任务 = 24 个任务，240 分钟目标 = 每项 10 分钟。

> 刷时长期间请保持程序窗口开着；点「停止」会先向平台发送 `stop` 结算当前这一段。
> 实测平台回执 ``{"code":0,"msg":"ok"}``，脚本时长随后能看到增长。

**5. 登录提示"需要图片或者短信验证"，或者我根本不想输密码**
用 **「导入浏览器登录态」**——不登录，直接借用浏览器的会话：

1. 浏览器登录 uai.unipus.cn → F12 → Network → 刷新 → 点任意请求；
2. 在 Request Headers 里复制 **`Cookie:`** 和 **`Authorization: Bearer eyJ...`** 两行；
3. 程序里点「导入浏览器登录态」粘贴 → 自动切换 Cookie 模式并立即验证。

Cookie 只代表会话，业务接口还要 Authorization 里的 jwt，所以两行都给最稳。
详见 [使用说明.md](使用说明.md)。

**6. 点了没反应 / 弹错误框**
先看 `日志\当天.log` 末尾的 `[ERROR]` 行。1.0 版本修掉了两个界面线程 bug
（队列消息解包、工作线程读 Tk 变量），如果还遇到问题，把那句日志发出来即可定位。

## 许可与致谢

- 本项目代码：**MIT**
- 协议实现参考 [Duster-Cule/UnipusHelperPro](https://github.com/Duster-Cule/UnipusHelperPro)（MIT），已在其基础上重写为 Python 并修正若干已知缺陷
- 交互与节奏思路参考 [uxudjs/UnipusAIAutoPlayer](https://github.com/uxudjs/UnipusAIAutoPlayer)（GPL-3.0，本项目未包含其代码）
- 研究学习时长实时计时协议时也参考了该脚本的“按目录平均分配总时长”思路
- 界面骨架参考同作者的「学习通自动刷课」桌面工具

详见 [LICENSE](LICENSE) 与 [免责声明.md](免责声明.md)。
