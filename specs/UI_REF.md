# UI 复用规格 —— 学习通刷课工具（tkinter）界面拆解

> 目标：把 `xxt-auto/gui.py` 的**观感与结构**抽成可照抄的规格，供 U校园 刷课工具实现"同款界面"。
> 本文所有数值、文案、颜色均**逐字取自源码**，不臆造；凡属"原版没有、建议新增"的内容都会显式标注 `【新增建议】`。
>
> 溯源（行号以本文写作时的文件为准）：
>
> | 文件 | 作用 | 关键行 |
> |---|---|---|
> | `xxt-auto/gui.py` | tkinter 全部界面 + 线程/队列/子进程 | 常量 62–94；工具函数 97–155；组件 161–244；建界面 286–552；配置读写 595–837；线程 1130–1197；状态栏/关闭 1335–1416 |
> | `xxt-auto/app.py` | 配置读写、Cookie 解析、子进程环境 | `CONFIG_TEMPLATE` 104–227；`DEFAULTS` 229–266；`load_config` 269–280；`save_config` 283–288；`normalize_course_list` 291–294；`parse_cookie_input` 442–470；`prepare_engine_env` 526–536 |
> | `xxt-auto/使用说明.md` | 用户操作路径（第 4 节"方式 B"） | 88–97 |
> | `xxt-auto/preview_tui.png` | 同项目的 TUI 版截图，仅作**深色日志区配色**参考 | — |

---

## 0. 一句话观感定位 + 速查表

浅灰蓝底（`#f3f6f9`）+ 左侧窄栏表单 + 右侧大面积**深色终端风日志**（`#12171e` 底 / `#d9e4ee` 字 / Consolas 9）+ 底部一条浅灰状态条。主操作只有一个蓝色实心按钮（`▶ 开始刷课`），其余按钮全部扁平描边。整体是"工具型桌面软件"而不是卡片式仪表盘：没有圆角、没有阴影、没有图标库，靠**分区小标题 + 灰色提示小字 + 留白**建立层次。

| 项目 | 值 |
|---|---|
| 窗口尺寸 | `980 × 680`（打开时） |
| 最小尺寸 | `820 × 560` |
| 标题 | `学习通自动刷课` |
| 主题 | ttk `clam`（失败静默忽略） |
| 分栏 | 2 行 2 列 + 底部横条；左栏固定 380px 起，右栏吃掉剩余宽度 |
| 日志上限 | `MAX_LOG_LINES = 5000` 行 |
| 队列轮询 | 每 `120 ms` 取一次，每次最多 `600` 条 |
| `\r` 进度节流 | 每 `0.25 s` 最多放行一行 |
| 计时刷新 | 每 `1000 ms` |
| UI 字体 | `Microsoft YaHei UI 9`（粗体 9、小字 8） |
| 日志字体 | `Consolas 9` |

---

## 1. 窗口骨架

### 1.1 创建与居中

```python
root = tk.Tk()
root.title("学习通自动刷课")
root.configure(background=BG)          # #f3f6f9
root.minsize(820, 560)
_center_window(root, 980, 680)          # 水平居中，垂直上移 24px（避开任务栏视觉重心）
root.protocol("WM_DELETE_WINDOW", self._on_close)
root.report_callback_exception = self._on_tk_exception   # 把 Tk 回调异常显示到界面
```

- 居中算法：`x = max(0, (screen_w - w) / 2)`，`y = max(0, (screen_h - h) / 2 - 24)`，全程 `try/except`，失败退化成只设尺寸（见 §7 `_center_window`）。
- 窗口只在 `main()` 里创建；`import gui` 无副作用（无窗口、无网络）。

### 1.2 grid 布局（根窗口）

```python
root.grid_columnconfigure(0, weight=0, minsize=380)   # 左栏固定，最小 380
root.grid_columnconfigure(1, weight=1)                # 右栏伸展
root.grid_rowconfigure(0, weight=1)                   # 内容行伸展
root.grid_rowconfigure(1, weight=0)                   # 状态栏固定高

left  .grid(row=0, column=0, sticky="nsew", padx=(10, 6), pady=(10, 6))
right .grid(row=0, column=1, sticky="nsew", padx=(0, 10), pady=(10, 6))
bar   .grid(row=1, column=0, columnspan=2, sticky="ew")   # padding=(12, 6)
```

结构示意：

```
┌──────────────────────────────────────────────────────────┐
│ 左栏 380px（ScrollableFrame, 10/6 边距） │ 右栏 weight=1 │
│  ① 登录方式                              │ ┌───────────┐│
│  ② 课程与播放                            │ │ 工具条 5 键││
│  ③ 章节测验 / 题库                       │ ├───────────┤│
│  [保存配置][导入 Cookie]                 │ │ 深色日志区 ││
│  环境状态小字（wraplength=330）          │ │ (weight=1) ││
├──────────────────────────────────────────┴───────────┬──┤
│ 状态：运行中 · 刷课                          已运行 01:23 │  ← Bar.TFrame
└──────────────────────────────────────────────────────┴──┘
```

内层权重：

| 容器 | 配置 |
|---|---|
| 左栏 `ScrollableFrame` | `canvas` `pack(side=left, fill=both, expand=True)`；`vbar` `pack(side=right, fill=y)`；`width=356` |
| 左栏 `inner` 表单网格 | `col0 weight=0`（标签列）、`col1 weight=1`（控件列） |
| 右栏容器 | `col0 weight=1`；`row1 weight=1`（日志行） |
| 右栏 `log_frame` | `row0 weight=1`、`col0 weight=1` |
| 底部 `bar` | `padding=(12, 6)`，`col0 weight=1`（左侧状态占满，用时贴右） |

### 1.3 边距节奏（照抄即可）

- 窗口外边距：左栏 `padx=(10, 6)`、右栏 `padx=(0, 10)`、两栏 `pady=(10, 6)`。
- 分区标题 `pady=(10, 4)`；普通控件行 `pady=3`；按钮行 `pady=(10, 4)`；状态小字 `pady=(8, 2)`。
- 控件之间的水平间距：单选框 14px，工具条按钮 8px。

---

## 2. 左侧参数面板

### 2.1 控件总表（按界面从上到下）

| # | 文案 | 控件类型 | 默认值 | 取值范围 / 约束 | 提示文字 | 绑定变量 |
|---|---|---|---|---|---|---|
| ① | **① 登录方式** | 分区标题（`Section.TLabel`） | — | — | — | — |
| 1 | `手机号 + 密码` | `ttk.Radiobutton` | **选中**（`"account"`） | 与下一项互斥 | — | `login_mode_var` (`StringVar`) |
| 2 | `浏览器 Cookie` | `ttk.Radiobutton` | 未选（`"cookie"`） | 互斥，`padx=(14,0)` | — | 同上 |
| 3 | `手机号` | `ttk.Entry`（普通） | `""`（从 config 读） | 自由文本，保存时 `strip()` | — | `ent_user` |
| 4 | `密码` | `ttk.Entry(show="*")` | `""` | 自由文本（**不 strip**，保留原样） | — | `ent_pass` |
| ② | **② 课程与播放** | 分区标题 | — | — | — | — |
| 5 | `课程 ID` | `_PlaceholderEntry` | `""` | 自由文本，`normalize_course_list()` 归一化成 `a,b` | 占位符 `留空 = 全部课程`（灰色 `#607587`） | `ent_course` |
| 6 | `视频倍速` | `ttk.Scale`（长 140）+ 右侧数值标签 | `1.5` | `1.0 ~ 2.0`；松手吸附到 0.1 的整数倍 | 数值标签 `1.5x`，`Value.TLabel`（Consolas 9 bold，`#2f6fdb`，`width=5`） | `speed_var` (`DoubleVar`) |
| 7 | `同时章节数` | `ttk.Spinbox`（`width=6`，1~8） | `"4"` | `1 ~ 8`；`validate="key"` 只允许纯数字且长度≤2 | 行内右侧 `（1~8，网络差调小）`，`Hint.TLabel` | `jobs_var` (`StringVar`) |
| ③ | **③ 章节测验 / 题库** | 分区标题 | — | — | — | — |
| 8 | `题库` | `ttk.Combobox`，`state="readonly"`，`width=24` | 第 1 项（空 provider） | 5 个固定选项，见下表 | — | `provider_var` |
| 9 | `言溪 token` | `ttk.Entry(width=22)`（**条件显示**） | 读 config `tokens` | 自由文本 | 第 2 行灰字 `多个 token 用英文逗号分隔` | `ent_tokens` |
| 10 | `API 地址` | `ttk.Entry(width=22)`（**条件显示**） | 读 `endpoint` | 自由文本 | — | `ent_endpoint` |
| 11 | `API Key` | `ttk.Entry(width=22)`（条件显示） | 读 `key` | 自由文本，**非 `show="*"`**（原版明文） | — | `ent_key` |
| 12 | `模型名` | `ttk.Entry(width=22)`（条件显示） | 读 `model` | 自由文本 | — | `ent_model` |
| 13 | `自动提交答案（会影响成绩）` | `ttk.Checkbutton`（开关） | **不勾**（`False`） | 布尔；勾选时弹 `askyesno` 二次确认，取消则回滚 | 下一行灰字 `默认不勾：只把答案填上、不点提交，最安全` | `submit_var` (`BooleanVar`) |
| 14 | `保存配置` | `ttk.Button`，与下一个各占半行 | — | 点击后校验再写盘 | — | — |
| 15 | `导入 Cookie` | `ttk.Button`，与上一个各占半行 | — | 打开 680×470 子窗口 | — | — |
| 16 | （环境状态） | `ttk.Label`，`wraplength=330`、`justify=left`、`Hint.TLabel` | 启动后自动算 | 只读 | 形如 `✔ 依赖已安装  ·  ✔ 已配置账号 181****5503` | `env_status_var` |

**题库下拉的 5 个条目（显示名 → config 值，逐字）**

| 显示名 | `provider` 值 |
|---|---|
| `不使用（跳过章节测验）` | `""`（空） |
| `手动答题` | `TikuManual` |
| `言溪题库` | `TikuYanxi` |
| `AI 大模型` | `AI` |
| `OpenAI 兼容接口（v4.1-flash 等）` | `OpenAICompat` |

> **兼容分支（值得照抄）**：如果 `config.ini` 里的 `provider` 不在上表内（例如 `TikuLike`、`SiliconFlow`），不覆盖、不丢配置，而是动态追加一项 `原配置：{provider}（保持不变）` 并选中它。这样"界面没做的功能"不会被界面保存动作抹掉。

### 2.2 条件显示（动态行）

`_refresh_provider_rows()` 根据当前 provider 值 `grid()` / `grid_remove()` 两个预建好的容器：

| provider | 显示 |
|---|---|
| `TikuYanxi` | `yanxi_frame`（第 9 行 token） |
| `AI` / `OpenAICompat` | `ai_frame`（第 10–12 行 API 地址 / Key / 模型名） |
| 其它（空、`TikuManual`、未知值） | 两个都 `grid_remove()` |

实现要点：两个 frame **都先建好放在同一个 cell**（`extra_frame` 的 `row=0, column=0`），靠网格显隐切换，不重建控件、不丢已输入值。

### 2.3 交互细节（容易被忽略但决定"手感"）

1. **倍速滑块**：拖动时实时刷新 `1.5x` 标签；`<ButtonRelease-1>` 时把值吸附到 0.1 倍数（`round(...,1)` 并夹在 1.0–2.0）。取值函数额外处理 `NaN`（`value != value`）与异常，统一回落到 1.5。
2. **并发输入**：`validatecommand` 只校验格式（空串允许、纯数字、≤2 位），真正的范围夹取在 `_current_jobs()` 里做 `max(1, min(8, x))`。
3. **自动提交开关**：勾上时立即弹 `askyesno("确认自动提交", ...)`，说明"答错会影响成绩、提交后无法撤销"；用户点否 → `submit_var.set(False)` 并写一行日志 `已取消：保持「不自动提交」`。
4. **切换登录方式**：只刷新底部环境状态小字，**不隐藏账号/密码输入框**（两种方式字段常驻）。
5. **配置回填**：`_load_config_into_ui()` 一进来先把 config 全部读进控件；倍速/并发做类型容错与夹取；文件缺失或 `app` 导入失败时用默认值并在日志里说明。
6. **保存前校验**（`_validate_config`）：
   - `use_cookies == "true"` 且 `cookies.txt` 不存在 → 提示"Cookie 登录模式需要先导入 cookies.txt"；
   - 账号模式缺手机号 / 缺密码 → 分别提示"（或改用 Cookie 登录）"。
   - 题库配置不全**不阻断保存**，只写一条 `⚠` 日志（`_provider_hint`）：言溪无 token / AI 三项没填全 / `TikuManual` 在 GUI 下无法交互。
7. **保存按钮**：成功 → 日志 `✔ 配置已保存：{CONFIG_PATH}` + `messagebox.showinfo`；`silent=True` 时只写日志（`_on_start` / `_on_course` 启动前会自动静默保存）。

### 2.4 「导入 Cookie」次级窗口（可作为"粘贴大段文本"的通用范式）

| 项目 | 值 |
|---|---|
| 尺寸 | `680 × 470`，居中于父窗口（垂直偏 1/3 处） |
| 属性 | `Toplevel` + `transient(root)` + `grab_set()`（模态） |
| 内边距 | `ttk.Frame(top, padding=14)` |
| 说明文字 | 3 行、左对齐：浏览器登录 `https://i.chaoxing.com` → F12 → Network → 复制 Cookie 整行；也支持 EditThisCookie 的 JSON |
| 编辑区 | `scrolledtext.ScrolledText(height=12, wrap="word", font=("Consolas", 9), bg="#ffffff", fg=#22303c)` |
| 状态小字 | `Hint.TLabel`：`粘贴后点「保存并切换为 Cookie 登录」` |
| 按钮 | 右下 `取消`（普通）；`保存并切换为 Cookie 登录`（`Accent.TButton`）；`side="right"`，间距 8 |
| 焦点 | 打开后 `editor.focus_set()` |

导入流程：`app.parse_cookie_input()` 解析（支持整行 `a=1; b=2`、EditThisCookie JSON 数组、JSON 对象）→ 解析为空则报错 → 缺 `_uid`/`UID` 时二次确认 → 写 `cookies.txt`（utf-8、`newline="\n"`）→ 同步一份到 `engine/cookies.txt`（失败只记 ⚠）→ 把登录方式切到 `cookie` → 静默保存配置 → 关窗刷新状态小字。

---

## 3. 右侧日志面板

### 3.1 控件组成

```
right (Frame, col0 weight=1, row1 weight=1)
├─ row0  toolbar (Frame, sticky="ew")
│   ▶ 开始刷课(Accent) │ ■ 停止(disabled) │ 📚 查课程 │ 📄 打开日志 │ 🧹 清空日志
└─ row1  log_frame (Frame, sticky="nsew", pady=(8,0), row0/col0 weight=1)
        └─ scrolledtext.ScrolledText(state="disabled")
```

### 3.2 工具条按钮组

| 顺序 | 文案 | 样式 | 初始状态 | 运行中 | 行为 |
|---|---|---|---|---|---|
| 1 | `▶ 开始刷课` | `Accent.TButton`（蓝底白字） | normal | **disabled** | 静默保存配置 → 校验 → 打印横幅 → 起子进程跑刷课 |
| 2 | `■ 停止` | `TButton` | **disabled** | **normal** | `terminate()`，2 秒后未退则 `kill()` |
| 3 | `📚 查课程` | `TButton` | normal | **disabled** | 静默保存 → 起子进程跑课程查询工具 |
| 4 | `📄 打开日志` | `TButton` | normal | normal | `os.startfile(LOG_DIR)`（缺目录先建） |
| 5 | `🧹 清空日志` | `TButton` | normal | normal | 清空后补一行 `🧹 日志已清空` |

- 排布：`pack(side="left")`，第 2–5 个 `padx=(8, 0)`。
- 状态联动集中在 `_set_running(running)` 一个函数里，只改这三颗按钮的 `state`（第 4、5 颗始终可用）。

### 3.3 日志控件参数（照抄）

```python
scrolledtext.ScrolledText(
    log_frame, wrap="word", font=("Consolas", 9),
    bg="#12171e", fg="#d9e4ee", insertbackground="#d9e4ee",
    selectbackground="#2f5c8a", selectforeground="#ffffff",
    relief="flat", borderwidth=0, padx=8, pady=6, height=20,
    state="disabled",
)
```

- 只读：写入前 `configure(state="normal")`，写完 `configure(state="disabled")`。
- 行距没有显式设置，靠 `padx=8 / pady=6` + Consolas 9 的自然行高；**不要加 `spacing1/3`**，否则滚动观感会变"松散"。

### 3.4 写入策略：行数上限 / 批量 / 自动滚动

```python
def _append_log_lines(self, lines):
    text = self.log_text
    text.configure(state="normal")
    text.insert("end", "\n".join(lines) + "\n")      # 一批一次 insert，不逐行插
    total = int(text.index("end-1c").split(".")[0])
    if total > MAX_LOG_LINES:                        # 5000 行
        text.delete("1.0", f"{total - MAX_LOG_LINES}.0")   # 丢最早的
    text.see("end")
    text.configure(state="disabled")
```

| 常量 | 值 | 作用 |
|---|---|---|
| `MAX_LOG_LINES` | `5000` | 超出后从头部删除，内存与滚动性能恒定 |
| `DRAIN_INTERVAL_MS` | `120` | 主线程定时取队列的间隔（≈8 次/秒，肉眼实时） |
| `QUEUE_BATCH` | `600` | 单次最多取多少条，避免一次插入几千行卡住界面 |
| `PROGRESS_THROTTLE` | `0.25` | tqdm 的 `\r` 行最快 0.25s 放行一行 |

### 3.5 进度行（`\r` 原地刷新）的处理

子进程里 tqdm 用 `\r` 原地刷新进度条。读取线程**按字符读**，遇到 `\r` 就当作一行候选：

```python
elif ch == "\r":
    line = "".join(buf); buf = []
    now = time.time()
    if line and now - last_progress >= PROGRESS_THROTTLE:   # 0.25s 节流
        last_progress = now
        self.queue.put(("line", line))
```

效果：进度条以"每 0.25 秒追加一行"的形式落进日志，既能看到进度推进，又不会把 5000 行上限刷爆、也不会让界面卡顿。**不要**试图在文本框里实现真·单行覆盖（Tk 里代价高且与滚动冲突）。

### 3.6 日志着色：**现状 + 建议**

> ⚠️ **以源码为准的事实**：tkinter 版日志是**单色**的（整块 `fg="#d9e4ee"`），只做了 **ANSI 剥离**（`_strip_ansi` 去掉 loguru / tqdm 的 `\x1b[...m` 颜色码），**没有**按 `INFO/WARNING/ERROR` 分色，也没有用 Text tag。分色只存在于同项目的 TUI 版（`tui.py`，见 `preview_tui.png`）。

原版实际行为：

| 规则 | 实现 |
|---|---|
| ANSI 转义 | 一条正则同时覆盖 CSI（`ESC[...m`）与 OSC（`ESC]...BEL`）两类序列 → `sub("", text)`，失败原样返回；完整写法见 §7.5 |
| 行尾空白 | 每行 `_strip_ansi(value).rstrip()`，空串丢弃 |
| 换行 | `"\n".join(lines) + "\n"` 批量插入 |
| 颜色 | **无**（单色） |

`【新增建议】` 若 U校园 版要"同款但更好读"，按 TUI 的等级规则加 3 个 tag 即可（Tk Text 的 `tag_configure` 很便宜）：

| 等级 / 关键词 | 颜色 | 建议 tag |
|---|---|---|
| 含 `ERROR` / `CRITICAL` / `Traceback` / `错误` / `失败` | `#ff6b6b`（可加粗） | `error` |
| 含 `WARNING` / `警告` / `重试` / `跳过` / `未开启` | `#f5c542` | `warn` |
| 含 `SUCCESS` / `完成` / `成功` / `已保存` | `#7bd88f` | `ok` |
| 其余 | `#d9e4ee`（正文） | 无 |
| 自己打的横幅（`▶ 开始` / `━` / `=`） | `#4ea1ff` | `banner` |

```python
# 【新增建议】插入时按关键词打 tag，其余逻辑（裁剪/滚动）完全不变
for tag, color in (("error", "#ff6b6b"), ("warn", "#f5c542"),
                   ("ok", "#7bd88f"), ("banner", "#4ea1ff")):
    text.tag_configure(tag, foreground=color)

def _tag_for(line):
    low = line.lower()
    if "error" in low or "critical" in low or "traceback" in low or "失败" in line:
        return "error"
    if "warning" in low or "警告" in line or "重试" in line or "跳过" in line:
        return "warn"
    if "success" in low or "完成" in line or "成功" in line or "已保存" in line:
        return "ok"
    return ""
# 逐行 insert 时带上 tag：text.insert("end", line + "\n", _tag_for(line))
```

### 3.7 首屏横幅（启动后 250ms 写入）

```text
（空行）
==================================================================
学习通自动刷课 · 图形界面
程序目录：D:\file\xxt-auto
提示：左侧填好配置 → 点「保存配置」→ 点「▶ 开始刷课」。
==================================================================
✔ 运行环境就绪：...\.venv\Scripts\python.exe
```

- 用 `root.after(250, self._check_environ)` 延迟写，保证窗口先画出来再灌文本。
- 分隔线固定 `66` 个字符（`"=" * 66`、`"━" * 66`），与日志面板宽度视觉匹配。
- 开跑时再打一段同款横幅：时间戳、账号（脱敏或 `Cookie 登录`）、课程、倍速、并发、题库、自动提交。

---

## 4. 底部状态栏

```python
bar = ttk.Frame(root, style="Bar.TFrame", padding=(12, 6))
bar.grid(row=1, column=0, columnspan=2, sticky="ew")
bar.grid_columnconfigure(0, weight=1)
ttk.Label(bar, textvariable=self.status_var,  style="Bar.TLabel").grid(row=0, column=0, sticky="w")
ttk.Label(bar, textvariable=self.elapsed_var, style="BarHint.TLabel").grid(row=0, column=1, sticky="e")
```

| 字段 | 变量 | 初始值 | 取值示例 | 样式 |
|---|---|---|---|---|
| 状态 | `status_var` | `空闲` | `运行中 · 刷课` / `正在停止…` / `已结束（退出码 0）` / `已结束（已手动停止，退出码 1）` | `Bar.TLabel`（`#e7edf3` 底 / `#33485c` 字 / YaHei 9） |
| 已用时长 | `elapsed_var` | `已运行 00:00` | 运行中 `已运行 01:23`；结束后 `用时 01:23`（>1h 变 `01:02:03`） | `BarHint.TLabel`（`#607587` / YaHei 8） |

- **刷新频率**：`root.after(1000, self._tick)`，只在 `running and start_ts` 时更新；`closing` 时不再重排。
- **没有"日志行数"字段**。`使用说明.md` 里写的"状态 / 已用时 / 日志行数"是 **TUI 版**的三段式；tkinter 版只有前两段。
  `【新增建议】` U校园 版若照说明文档做三栏，加一个自增计数即可（`self.log_lines += len(lines)`，在 `_append_log_lines` 里累加，中间 `column=1` 放 `日志 N 行`，用时挪到 `column=2`）。
- 结束后用时改为 `用时 mm:ss` 并冻结（不再被 `_tick` 覆盖，因为 `running` 已置 `False`）。

---

## 5. 线程模型

### 5.1 隔离原则

```
主线程 (Tk mainloop)
 ├─ 只做：建控件、读 StringVar、after() 定时器、messagebox
 ├─ 每 120ms: _drain_queue()  ← 唯一读 queue 的地方
 ├─ 每 1000ms: _tick()        ← 只更新 elapsed_var
 └─ 从不：subprocess.Popen().stdout.read()、time.sleep、阻塞 join

工作线程 (daemon, 名称 "刷课-reader")
 ├─ proc = subprocess.Popen(..., stdout=PIPE, stderr=STDOUT, text=True)
 ├─ 逐字符读 stdout → 切行 → queue.put(("line", text)) / 切 \r 节流
 ├─ proc.wait() → queue.put(("exit", code))
 └─ 从不：碰任何 Tk 控件 / StringVar
```

| 关注点 | 做法 |
|---|---|
| 线程 → 界面通信 | 只用 `queue.Queue`，元素为 2 元组 `("line", str)` 或 `("exit", int)` |
| 日志批量 | 主线程每 120ms 取最多 600 条，合并成**一次** `insert` |
| 停止 | `proc.terminate()`；`root.after(2000, _force_kill)` 兜底 `kill()` |
| 关窗 | `_kill_sync(timeout=2.0)`：terminate → 每 100ms 轮询 `poll()` → 超时 kill；随后 `after_cancel` 两个定时器再 `destroy()` |
| 子进程异常 | `Popen` 失败 → 日志 + `messagebox.showerror`；读取线程异常 → 往 queue 塞一行 `[读取进程输出失败] ...` |
| Tk 回调异常 | `root.report_callback_exception = self._on_tk_exception` → 完整 traceback 写日志 + 弹窗 |
| 退出码 | `("exit", code)` 回到主线程后统一在 `_handle_process_exit` 里改状态栏、写结束日志、恢复按钮 |

### 5.2 关键代码（读取线程 + 队列消费，约 28 行）

```python
def _reader_loop(self, proc):                      # 工作线程：只碰 queue
    buf, last_progress = [], 0.0
    stream = proc.stdout
    while True:
        ch = stream.read(1)                        # 逐字符，才能正确处理 \r
        if not ch:
            if buf:
                self.queue.put(("line", "".join(buf)))
            break
        if ch == "\n":
            self.queue.put(("line", "".join(buf))); buf = []
        elif ch == "\r":                            # tqdm 进度：节流成独立行
            line = "".join(buf); buf = []
            if line and time.time() - last_progress >= PROGRESS_THROTTLE:
                last_progress = time.time()
                self.queue.put(("line", line))
        else:
            buf.append(ch)
    self.queue.put(("exit", proc.wait()))

def _drain_queue(self):                            # 主线程：唯一消费者
    lines, exit_code = [], None
    for _ in range(QUEUE_BATCH):                   # 600 条/次
        try:
            kind, value = self.queue.get_nowait()
        except queue.Empty:
            break
        if kind == "line":
            text = _strip_ansi(value).rstrip()
            if text:
                lines.append(text)
        elif kind == "exit":
            exit_code = value
    if lines:
        self._append_log_lines(lines)
    if exit_code is not None:
        self._handle_process_exit(exit_code)
    self._drain_id = self.root.after(DRAIN_INTERVAL_MS, self._drain_queue)
```

### 5.3 子进程启动参数（照抄，Windows 专用注意点）

```python
cmd = [VENV_PY, "-u", script_path] + list(args)          # -u 关掉 Python 缓冲，才能实时出日志
subprocess.Popen(
    cmd, cwd=ENGINE_DIR, env=app.prepare_engine_env(),
    stdout=subprocess.PIPE, stderr=subprocess.STDOUT,     # 错误并入同一路输出
    stdin=subprocess.DEVNULL, text=True, encoding="utf-8", errors="replace",
    bufsize=1,
    creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),  # 不弹黑框
)
```

- `prepare_engine_env()` 负责：复制 `cookies.txt` 到引擎目录、设 `PYTHONUTF8=1` / `PYTHONIOENCODING=utf-8` / `PYTHONUNBUFFERED=1` / `XXT_LOG_DIR=<日志目录>`。
- 文案里必须告诉用户日志同时落盘：`→ 已启动刷课进程（PID 1234），日志同时写入 ...\日志\chaoxing.log`。

---

## 6. 配色与字体常量表

### 6.1 常量原样（`gui.py:81-94`）

```python
BG          = "#f3f6f9"   # 窗口浅色底
TEXT_FG     = "#22303c"
TEXT_MUTED  = "#607587"
ACCENT      = "#2f6fdb"

UI_FONT     = ("Microsoft YaHei UI", 9)
UI_BOLD     = ("Microsoft YaHei UI", 9, "bold")
UI_SMALL    = ("Microsoft YaHei UI", 8)
LOG_FONT    = ("Consolas", 9)
LOG_BG      = "#12171e"
LOG_FG      = "#d9e4ee"
```

| 常量 | 值 | 用在哪 |
|---|---|---|
| `BG` | `#f3f6f9` | 根窗口、所有 `TFrame`/`Panel.TFrame`、左栏 `Canvas` 背景 |
| `TEXT_FG` | `#22303c` | 普通标签、输入框正文、placeholder 隐藏后恢复的颜色 |
| `TEXT_MUTED` | `#607587` | `Hint.TLabel` 提示小字、`_PlaceholderEntry` 的占位文字、状态条用时 |
| `ACCENT` | `#2f6fdb` | `Accent.TButton` 底色、`Value.TLabel`（倍速数值） |
| `LOG_BG` | `#12171e` | 日志 `ScrolledText` 背景（深色终端风） |
| `LOG_FG` | `#d9e4ee` | 日志正文、光标色 |
| `UI_FONT` | YaHei UI 9 | 全局默认字体（`style.configure(".", font=...)`）、状态条 |
| `UI_BOLD` | YaHei UI 9 bold | 分区标题 `Section.TLabel` |
| `UI_SMALL` | YaHei UI 8 | 所有 `*Hint.TLabel`、状态条右侧 |
| `LOG_FONT` | Consolas 9 | 日志正文 |

### 6.2 内联色值（未提成常量，照抄时建议提成常量）

| 色值 | 位置 | 用途 |
|---|---|---|
| `#1d4e78` | `Section.TLabel` foreground | 分区标题（深蓝，比正文重一档） |
| `#1f5cc4` | `Accent.TButton` map `active` | 主按钮悬停/按下 |
| `#b7c8e4` / `#f1f5fb` | `Accent.TButton` map `disabled` | 主按钮禁用态底/字 |
| `#e7edf3` | `Bar.TFrame` / `Bar.TLabel` / `BarHint.TLabel` | 底部状态条底色 |
| `#33485c` | `Bar.TLabel` foreground | 状态文字 |
| `#ffffff` | `TEntry` / `TCombobox` / `TSpinbox` fieldbackground、子窗口编辑区 | 输入域白底 |
| `#2f5c8a` / `#ffffff` | 日志 `selectbackground` / `selectforeground` | 日志选中高亮 |

### 6.3 ttk 样式表（`theme_use("clam")` 后逐条 configure）

```python
style.configure(".", font=UI_FONT, background=BG, foreground=TEXT_FG)
style.configure("TFrame",  background=BG);  style.configure("Panel.TFrame", background=BG)
style.configure("TLabel",  background=BG, foreground=TEXT_FG)
style.configure("Section.TLabel", background=BG, foreground="#1d4e78", font=UI_BOLD)
style.configure("Hint.TLabel",    background=BG, foreground=TEXT_MUTED, font=UI_SMALL)
style.configure("Value.TLabel",   background=BG, foreground=ACCENT, font=("Consolas", 9, "bold"))
style.configure("TRadiobutton", background=BG, foreground=TEXT_FG)
style.configure("TCheckbutton", background=BG, foreground=TEXT_FG)
style.configure("TEntry",    fieldbackground="#ffffff", foreground=TEXT_FG, padding=3)
style.configure("TCombobox", fieldbackground="#ffffff", foreground=TEXT_FG, padding=2)
style.configure("TSpinbox",  fieldbackground="#ffffff", foreground=TEXT_FG, padding=2)
style.configure("TButton",   padding=(9, 4))
style.configure("Accent.TButton", background=ACCENT, foreground="#ffffff", padding=(12, 5))
style.map("Accent.TButton",
          background=[("active", "#1f5cc4"), ("disabled", "#b7c8e4")],
          foreground=[("disabled", "#f1f5fb")])
style.configure("Bar.TFrame",   background="#e7edf3")
style.configure("Bar.TLabel",   background="#e7edf3", foreground="#33485c", font=UI_FONT)
style.configure("BarHint.TLabel", background="#e7edf3", foreground=TEXT_MUTED, font=UI_SMALL)
```

> `clam` 是必须的：只有它支持 `background` 自定义且按钮能真正变色（`vista`/`winnative` 主题下 `Accent.TButton` 的底色会被系统外观吃掉）。

---

## 7. 可直接复用的组件与函数清单

> 以下均为**独立可拷**，除 `ScrollableFrame` / `_PlaceholderEntry` 依赖 `BG`、`TEXT_FG`、`TEXT_MUTED` 三个常量外无其它依赖。

### 7.1 `ScrollableFrame(ttk.Frame)`

```python
class ScrollableFrame(ttk.Frame):
    """带竖向滚动条的容器；内容放在 .inner 里。width 默认 356。"""
    def __init__(self, master, width=356, **kwargs):
        super().__init__(master, style="Panel.TFrame", **kwargs)
        self.canvas = tk.Canvas(self, bg=BG, highlightthickness=0, borderwidth=0, width=width)
        self.vbar = ttk.Scrollbar(self, orient="vertical", command=self.canvas.yview)
        self.canvas.configure(yscrollcommand=self.vbar.set)
        self.canvas.pack(side="left", fill="both", expand=True)
        self.vbar.pack(side="right", fill="y")
        self.inner = ttk.Frame(self.canvas, style="Panel.TFrame")
        self._window = self.canvas.create_window((0, 0), window=self.inner, anchor="nw")
        self.inner.bind("<Configure>", lambda e: self.canvas.configure(
            scrollregion=self.canvas.bbox("all")))
        self.canvas.bind("<Configure>", lambda e: self.canvas.itemconfigure(
            self._window, width=e.width))       # 内容宽度始终跟随可视宽度
```

配套的**全局滚轮路由**（避免日志区抢滚轮）：`bind_all("<MouseWheel>")` → 用 `winfo_containing(x_root, y_root)` 判断指针是否落在左栏子树 → 是则滚动左栏 canvas，否则放行给控件自己。

### 7.2 `_PlaceholderEntry(ttk.Entry)`

```python
class _PlaceholderEntry(ttk.Entry):
    """空值且失焦时显示灰色占位文字；取值请用 get_value()，不要用 get()。"""
    def __init__(self, master, placeholder, **kwargs):
        super().__init__(master, **kwargs)
        self.placeholder, self._shown = placeholder, False
        self.bind("<FocusIn>",  self._hide, add="+")
        self.bind("<FocusOut>", self._show, add="+")
        self._show()

    def _show(self, *_):
        if self._shown or super().get(): return
        self._shown = True; self.insert(0, self.placeholder)
        self.configure(foreground=TEXT_MUTED)

    def _hide(self, *_):
        if not self._shown: return
        self._shown = False; self.delete(0, "end")
        self.configure(foreground=TEXT_FG)

    def get_value(self):                     # 占位符不算用户输入
        return "" if self._shown else super().get().strip()

    def set_value(self, value):              # 回填配置时用
        self._hide(); self.delete(0, "end")
        if value:
            self.insert(0, str(value))
        elif self.focus_get() is not self:
            self._show()
```

### 7.3 `_center_window(win, width, height)`

```python
def _center_window(win, width, height):
    """窗口居中屏幕；垂直上移 24px。任何异常都不抛。"""
    try:
        win.update_idletasks()
        x = max(0, int((win.winfo_screenwidth()  - width)  / 2))
        y = max(0, int((win.winfo_screenheight() - height) / 2) - 24)
        win.geometry(f"{width}x{height}+{x}+{y}")
    except Exception:
        try: win.geometry(f"{width}x{height}")
        except Exception: pass
```

### 7.4 `_center_over(win, parent, width, height)`

同上，但基准是父窗口：`x = px + (pw - width)/2`，`y = py + (ph - height)/3`（子窗口略偏上更好看）。

### 7.5 `_strip_ansi(text)`

```python
_ANSI_RE = re.compile(r"\x1b\[[0-9;?]*[A-Za-z]|\x1b\][^\x07]*(?:\x07|\x1b\\)")

def _strip_ansi(text):
    try:    return _ANSI_RE.sub("", text)   # 同时剥 CSI 与 OSC 两类序列
    except Exception: return text
```

### 7.6 `_mask_account(value)`

```python
def _mask_account(value):
    value = str(value or "")
    if len(value) >= 7 and value.isdigit():        # 手机号：181****5503
        return value[:3] + "****" + value[-4:]
    if len(value) > 4:                              # 其它：ab***c
        return value[:2] + "***" + value[-1:]
    return value or "（空）"
```

用途：状态小字、启动横幅、日志里所有出现账号的地方。

### 7.7 `_fmt_elapsed(seconds)`

```python
def _fmt_elapsed(seconds):
    secs = max(0, int(seconds))
    h, rest = divmod(secs, 3600)
    m, s = divmod(rest, 60)
    return f"{h:02d}:{m:02d}:{s:02d}" if h else f"{m:02d}:{s:02d}"
```

### 7.8 `_app_attr(name, fallback)`（可选，解耦壳与引擎）

```python
def _app_attr(name, fallback):
    """优先取 app.py 里的同名常量，取不到/为空则用本地兜底。"""
    try:
        value = getattr(app, name, None)
    except Exception:
        value = None
    return value if value else fallback

BASE_DIR    = _app_attr("BASE_DIR", _HERE)
CONFIG_PATH = _app_attr("CONFIG_PATH", os.path.join(_HERE, "config.ini"))
VENV_PY     = _app_attr("VENV_PY",  os.path.join(_HERE, ".venv", "Scripts", "python.exe"))
```

### 7.9 复用清单速查

| 名称 | 签名 | 作用 |
|---|---|---|
| `ScrollableFrame` | `(master, width=356)` → `.inner` / `.canvas` | 左栏滚动容器 |
| `_PlaceholderEntry` | `(master, placeholder, **kw)` → `.get_value()` / `.set_value(v)` | 灰色占位输入框 |
| `_center_window` | `(win, w, h)` | 主窗口居中 |
| `_center_over` | `(win, parent, w, h)` | 子窗口居中于父窗 |
| `_strip_ansi` | `(text) -> str` | 剥终端颜色码 |
| `_mask_account` | `(value) -> str` | 账号脱敏 |
| `_fmt_elapsed` | `(seconds) -> "mm:ss" / "hh:mm:ss"` | 用时格式化 |
| `_app_attr` | `(name, fallback)` | 跨模块常量兜底 |
| `_is_descendant` | `(widget, ancestor) -> bool` | 判断指针是否在左栏内（滚轮路由） |

---

## 8. 配置项与界面映射

### 8.1 读写契约（`app.py`）

```python
def load_config():
    """文件不存在返回 None；否则 = DEFAULTS + [common] + [tiku] 的扁平 dict（值全是 str）。"""
    if not os.path.exists(CONFIG_PATH): return None
    cp = configparser.ConfigParser(); cp.read(CONFIG_PATH, encoding="utf-8")
    data = dict(DEFAULTS)
    if cp.has_section("common"): data.update(dict(cp.items("common")))
    if cp.has_section("tiku"):   data.update(dict(cp.items("tiku")))
    return data

def save_config(data):
    """整体重写 config.ini：模板 + DEFAULTS 合并，缺失键回落默认值。"""
    merged = dict(DEFAULTS); merged.update({k: str(v) for k, v in data.items() if v is not None})
    with open(CONFIG_PATH, "w", encoding="utf-8", newline="\n") as f:
        f.write(CONFIG_TEMPLATE.format(**merged))

def normalize_course_list(raw):
    """'123，456 789' -> '123,456,789'（去重且保序）"""
    ids = [x for x in re.split(r"[,，;；\s]+", raw or "") if x]
    return ",".join(dict.fromkeys(ids))
```

GUI 侧的写入策略：**先读旧配置 → 覆盖界面负责的键 → 原样回写其余键**，避免把界面没暴露的高级参数（`notopen_action`、`verify_mode`…）冲掉：

```python
data = dict(app.load_config() or {})     # 保住界面不管的键
data["use_cookies"] = "true" if self.login_mode_var.get() == "cookie" else "false"
data["username"]    = self.ent_user.get().strip()
data["password"]    = self.ent_pass.get()          # 密码不 strip
data["course_list"] = app.normalize_course_list(self.ent_course.get_value())
data["speed"]       = f"{self._current_speed():g}"  # 1.5 -> "1.5"
data["jobs"]        = str(self._current_jobs())
data["provider"]    = self._current_provider()
data["submit"]      = "true" if self.submit_var.get() else "false"
data["tokens"], data["endpoint"], data["key"], data["model"] = ...
```

### 8.2 `config.ini` 结构（`[common]` / `[tiku]` 两段读写，`[notification]` 被模板重置）

```ini
[common]
use_cookies= / username= / password= / course_list= / speed= / jobs= /
notopen_action= / retry_interval= / work_redo_enabled= / work_max_retries= /
add_learning_count= / target_count=

[tiku]
provider= / submit= / cover_rate= / delay= / tokens= / url= /
endpoint= / key= / model= / temperature= / vision_model= /
fallback_model= / thinking= / json_mode= / max_tokens= / timeout= / max_retries= /
verify_mode= / abstain_on_low_confidence= /
questionnaire_mode= / questionnaire_answer= / questionnaire_format= / questionnaire_submit= /
completion_separator= / textbook_hint= / manual_mode_default= / manual_mode_separator= /
true_list= / false_list= / siliconflow_key= / siliconflow_model= / siliconflow_endpoint=

[notification]
provider= / url= / tg_chat_id=
```

### 8.3 界面 ↔ 配置映射（界面只碰这 12 个键）

| 界面控件 | section.key | 转换 | 界面默认 |
|---|---|---|---|
| 登录方式单选 | `common.use_cookies` | `cookie`→`"true"`，`account`→`"false"` | `"false"` |
| 手机号 | `common.username` | `strip()` | `""` |
| 密码 | `common.password` | 原样（不 strip） | `""` |
| 课程 ID | `common.course_list` | `normalize_course_list()` | `""` |
| 倍速滑块 | `common.speed` | `float` 夹 1–2，`f"{x:g}"` | `1.5` |
| 同时章节数 | `common.jobs` | `int` 夹 1–8，转 `str` | `4` |
| 题库下拉 | `tiku.provider` | 显示名 → 值（含"原配置"透传） | `""` |
| 自动提交开关 | `tiku.submit` | `"true"` / `"false"` | `"false"` |
| 言溪 token | `tiku.tokens` | `strip()` | `""` |
| API 地址 / Key / 模型名 | `tiku.endpoint` / `tiku.key` / `tiku.model` | `strip()` | `""` |

**界面不暴露、但必须保留的键**（`common`）：`notopen_action`、`retry_interval`、`work_redo_enabled`、`work_max_retries`、`add_learning_count`、`target_count`；
（`tiku`）`cover_rate`、`delay`、`url`、`temperature`、`vision_model`、`fallback_model`、`thinking`、`json_mode`、`max_tokens`、`timeout`、`max_retries`、`verify_mode`、`abstain_on_low_confidence`、`questionnaire_*`、`completion_separator`、`textbook_hint`、`manual_mode_*`、`true_list`、`false_list`、`siliconflow_*`。

### 8.4 两个必须知道的坑

1. **`[notification]` 会被界面保存清空**：`load_config` 只读 `[common]` / `[tiku]`，而 `save_config` 用 `CONFIG_TEMPLATE` 整体重写，模板里 `[notification]` 的 `provider/url/tg_chat_id` 写死为空 → GUI 点一次"保存配置"，原有的通知设置就被抹掉。U校园 版若保留通知功能，**必须**把该段也读进 `data` 或在模板里占位。
2. **保存会丢弃用户手写的注释**：模板注释固定，用户自行加的说明行不会保留。文档里应提醒"改高级参数请保存后再改 config.ini"。

---

## 9. 照抄 / 必须替换（给 U校园 版）

| 类别 | 元素 | 处理 |
|---|---|---|
| 照抄 | 窗口骨架（980×680 / min 820×560 / 居中 / 两列 + 底部条） | 直接复用，只改标题 |
| 照抄 | `ScrollableFrame` + 左栏"分区标题 + 标签列 + 控件列"表单 | 直接复用 |
| 照抄 | 右栏深色日志（`#12171e` / Consolas 9 / 5000 行 / ANSI 剥离 / `\r` 节流） | 直接复用 |
| 照抄 | 队列线程模型、120ms 批量取、按钮禁用联动、`terminate → 2s → kill` | 直接复用 |
| 照抄 | `Bar.TFrame` 状态条 + 1s 计时 | 复用，字段按需加"日志 N 行" |
| 照抄 | `Accent.TButton` 主按钮 + `clam` 主题 + 禁用态色 | 复用 |
| 替换 | ① 登录方式（手机号+密码 / 浏览器 Cookie） | U校园 的登录方式（账号 / 扫码 / Token），文案与 `use_cookies` 键随之改名 |
| 替换 | ② 课程与播放（课程 ID / 倍速 / 并发章节） | 教材/单元选择 + 听力播放倍速 + 并发任务数（倍速上限按 U校园 实际能力） |
| 替换 | ③ 题库下拉（言溪 / AI / OpenAI 兼容） | 题型策略（跳过 / 手动 / 自动作答 / AI），不要保留"言溪"等平台专属项 |
| 替换 | `📚 查课程` + `工具_查看课程.py` | `📚 查教材 / 单元`，跑对应查询脚本 |
| 替换 | `导入 Cookie` + 680×470 粘贴窗 | 导入 Token / 学号登录态，窗口尺寸与交互可沿用 |
| 删除 | `chaoxing.log`、`XXT_LOG_DIR`、`cookies.txt` 路径 | 换成 U校园 的日志/凭证路径 |
| 新增建议 | 日志等级着色（§3.6）、状态栏"日志行数"（§4） | 原版没有，实现成本极低，观感提升明显 |

---

## 附：实现自查清单

- [ ] `theme_use("clam")` 且失败静默
- [ ] 主窗口 `980x680`、`minsize(820,560)`、居中上移 24px
- [ ] 左栏 `minsize=380`、`ScrollableFrame(width=356)`、滚轮不抢日志区
- [ ] 3 个分区标题 + 全部 `Hint.TLabel` 灰字提示
- [ ] 唯一蓝色实心按钮 = 开始；停止初始禁用；运行中开始/查课程禁用
- [ ] 日志深色 + Consolas 9 + 只读 + 5000 行裁剪 + `see("end")`
- [ ] 队列 120ms / 600 条；`\r` 0.25s 节流；ANSI 剥离
- [ ] 子进程 `-u` + `encoding="utf-8"` + `CREATE_NO_WINDOW` + stderr 并入 stdout
- [ ] 关窗先确认再 `terminate → 2s → kill`，并 `after_cancel` 定时器
- [ ] 账号在一切可见位置脱敏
- [ ] 保存配置"读旧 → 改界面键 → 写回"，不丢高级参数