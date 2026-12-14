# generate-video 模板库（多轮导演圆桌 Prompt 与对话框卡片）

> 供 `generate-video` 按需读取。模式 A 从模板 A 开始，模式 B 从模板 D 开始。只发送填好的 Prompt 正文，派发参数留在 `dispatch_swarm_tasks` 调用中。Claude 简报必须保留首行 `# 稀缺顾问关口简报` 与 `## 关口类型`。

---

## 一、对话框展示卡片规范

每次收到真实回复，立即在当前对话框出卡。只展开【核心立场】原文 4～6 句，短回复 ≤250 字直接全文展示。长文给本地链接，不在对话里复述或折叠重贴。

```markdown
---
### 🟢 ChatGPT / Codex · Round N（导演提案 / 看片复盘 / 靶向精修）
> 【核心立场】{{原文}}

📄 完整回复原文：[task-xxxxxxxx.out.md](file:///C:/.../task_logs/task-xxxxxxxx.out.md)

> 📊 **动态进度**：`Round N` ｜ 未闭环分歧：`X` 项（简列具体项）｜ 预计还需：约 `Y` 轮（预计还需 Claude `Z` 次）
```

各模型标头统一约定：
- GPT / Codex：`### 🟢 ChatGPT / Codex · Round N（导演提案 / 看片复盘 / 靶向精修）`
- Gemini（主控）：`### 🔵 Gemini · Round N（观众视角 / 留存挑刺）`
- Claude（顾问）：`### 🟠 Claude · Round N（视觉定调 / 情绪与统一性裁决）`

链接替换为实际 `<task_id>.out.md` 路径。Gemini 在当前对话直接发言，无独立文件时省略链接行，严禁编造。进度随成片、分歧和老板插话实时重估，轮次不等于片子版本号。顾问跳过时原样报告 `skipped: true` 和 `skip_reason`，请老板选择跳过或授权 `override: true` 重试，不套发言卡。

> **Codex 异步派发通则**：模板 A、B、D、E 均用 `wait=false`，同一回合立即用宿主 `run_command` 后台执行返回的 `wait_any_command`（`wait_tasks.py --any`）。唤醒后核对任务，记录真实 `task.session_id` 和输出路径。老板显式指定的 `model`、`reasoning_effort` 只透传给指定任务。

---

## 二、模板 A · GPT 看参考片与初版导演提案（模式 A）

> `mode="research", wait=false`。只读分析，按路径自行看片，抽帧可在内存中完成。无参考片时删除对应行及看片要求。

```markdown
你是这支片子的导演。先自由探索方向，本轮只读，不改文件。

老板原话：{{USER_REQUEST}}
参考视频：{{REFERENCE_VIDEO}}
产品 / 项目素材：{{READ_ONLY_ASSETS}}

请亲自抽帧看参考片、听音轨。哪一刻抓住了你？画面和声音怎样配合，才让下一刻值得等？结合真实产品素材，说说哪些手法值得借鉴、哪些照搬会让人忘了产品。注明关键时间点，没看到或听不到的部分直说。

### 【核心立场】
用 4～6 句提出你最想拍的方向。让人能想象开场、情绪转折和看完后会记住什么。

### 【导演提案】
自由说明判断依据和创意取舍，点出最值得圆桌讨论的问题。
```

---

## 三、模板 B · GPT 导演圆桌多轮收敛（模式 A · Round N）

> `mode="research", resume_session_id=研究会话ID, wait=false`。只传新增反馈与必要基线，无实质分歧就提交一页纸方向。

```markdown
继续担任导演，第 {{ROUND_NUM}} 轮只讨论方向，不改文件。

当前方向与希望保留的亮点：{{BASELINE}}
新增反馈与未决分歧（注明来自老板、Gemini 或 Claude）：{{NEW_FEEDBACK}}

回到参考片的具体时刻或真实产品素材，判断这条反馈会怎样改变观众的感受。你会坚持什么、改什么？如有更好的拍法，直接提出。

### 【核心立场】
用 4～6 句说清取舍和理由，指出是否还有需要老板拍板的分歧。

### 【修订方向】
给出能放进一页纸的最新创意基调，保留执行自由。
```

---

## 四、模板 C · Claude 稀缺顾问视觉 / 调性定调

> `mode="consult", gate="visual_or_tone", wait=true`。从下方第一个标题开始原样透传，不带代码围栏或前言。替换后连同标题总计 ≤1500 字，超长先压缩。只给文字简报，无对应内容的项删去，严禁附整仓源码或大视频。

```markdown
# 稀缺顾问关口简报

## 关口类型
visual_or_tone

## 老板目标与原话
{{GOAL_AND_FEEDBACK}}

## 已核验的视听事实（≤10 行）
{{REFERENCE_OR_CUT_TIMECODES_AND_OBSERVATIONS}}

## 当前方向与争议
- 导演的选择与理由：{{DIRECTOR_CHOICE}}
- Gemini 担心观众在何处出戏：{{AUDIENCE_CONCERN}}
- 本轮需要裁决的取舍：{{OPEN_QUESTION}}

## 请给出定调意见（中文，≤250 字）
只依据简报判断，不查仓、不假称看过原片。哪种选择更能维持视觉统一与情绪张力？哪里可能是创作者自嗨？用【核心立场】给出明确取舍、理由和最值得保留的感受。证据不足时指出缺口。
```

---

## 五、模板 D · 极简原生放权出片 Prompt（两种模式共用）

> **派发前**：优先选用已有有效 `docs/STATE.md` 的工作区。默认 `require_state_doc=True` 时，若用全新目录作为工作区，须在 Phase 0 先调用 `open_swarm_console(workspace_dir=新工作区, ide_workspaces=[当前工作区], state_action="scan_init")` 初始化，或由主控先在新工作区建极简 `docs/STATE.md`。只有老板可自行在控制台关闭该检查。
>
> **派发参数**：`mode="work", owned_paths=["video_output/"], wait=false`。出片与精修均必填非空 `owned_paths`，只列相对 `workspace_dir` 的独立输出子目录，严禁传绝对路径或 `docs/STATE.md`。`{{OUTPUT_WORKSPACE}}` 填对应的输出子目录。
>
> **正文**：默认 `inject_guardrails=True` 时，后端自动为写任务附加最小安全领地护栏。只发下方四项，切勿手动叠加代码工单、规格表、分波计划或回复格式。第 3 项二选一，模式 A 填老板拍板的一页纸，模式 B 直接填老板原话。无参考片则删第 1 项。已有本机工具线索可随第 4 项附一句“{{已探测的工具路径}}，按需自由选用”。

```markdown
参考片（请亲自看画面、听音轨）：{{REFERENCE_VIDEO}}
产品素材（只读）：{{READ_ONLY_ASSETS}}
创作方向：{{APPROVED_ONE_PAGER_OR_VERBATIM_REQUEST}}
只在 {{OUTPUT_WORKSPACE}} 内创作。你是导演，拍法完全由你决定。请交付可播放的 MP4，亲自复看自检后告诉我成片路径。严禁修改原视频、产品源码和 docs/STATE.md。
```

---

## 六、模板 E · 成片看片互评与靶向精修 Prompt

### 看片互评（按需补看）

> 已有充分自检证据就直接互评。补看时用 `mode="research", resume_session_id=只读看片会话ID, wait=false`，无可用只读会话时省略 `resume_session_id`。Gemini 依据真实时间点独立点评，审美分歧按需交模板 C。

```markdown
请只读复看实际成片 {{MP4_PATH}}，抽查关键帧并听音轨。
老板肉眼反馈：{{OWNER_FEEDBACK_OR_PENDING}}

开头 3～5 秒给了观众什么继续看的理由？哪一刻最打动人，哪一刻可能失去耐心？对照老板反馈，用实际时间点、画面与声音解释，区分观察与推测。
用【核心立场】4～6 句说清最值得保留和最需要改善的地方。看不到或听不到的部分注明，本轮不改片。
```

### Round N+1 靶向精修

> 用 `mode="resume", resume_session_id=出片会话ID, owned_paths=["video_output/"], wait=false` 续接制作该版的导演，沿用原输出子目录，传当轮真实反馈，保留上一版供对照。仅当原出片会话不可用且确认无在途渲染时，才用 `mode="work", owned_paths=["video_output/"], wait=false` 冷启动，补充必要上下文，省略 `resume_session_id`。

```markdown
请精修 {{MP4_PATH}}。老板原话：{{OWNER_FEEDBACK}}
{{TIMECODE_AND_OBSERVED_PROBLEM}}。希望观众感受到 {{DESIRED_EFFECT}}，保留 {{WHAT_WORKS}}。

怎么改由你决定。只在 {{OUTPUT_WORKSPACE}} 内另存新版 MP4，严禁修改原视频、产品源码和 docs/STATE.md。亲自复看新旧两版对应片段，告诉我新版路径、播放自检结果和观感变化。
```

---

## 七、最终一页纸定调与成片交付卡片格式

### 一页纸方向（模式 A · 拍板后将正文交给导演）

```markdown
## 🎬 {{片名}} · 一页纸创意方向
- **观众与记忆点**：{{给谁看，看完记住什么}}
- **开头 3～5 秒**：{{什么让观众愿意看下去}}
- **情绪与节奏**：{{从什么感受走向什么感受，产品价值在哪里被看见}}
- **视听基调**：{{参考片最值得借鉴的气质，画面与声音共同营造的感受}}
- **收尾**：{{希望留下的印象或引发的行动}}

> 老板，这个方向可以拍板开工吗？也可以直接指出想改的地方。
```

### 成片交付（首版 / 精修版 / 老板确认版）

```markdown
## 🎞️ {{片名}} · {{实际版本}}（{{待看片 / 已确认}}）
▶️ [播放 MP4](file:///C:/.../video.mp4)

- **建议回看**：{{实际时间点与看点，精修版注明对应痛点的前后变化}}
- **播放自检**：{{实际画面、音轨检查结论与未核实项}}

> 哪一刻最打动你，哪里还想改？给个大致时间点或直接说感受就行。
```

替换为本次真实成片链接。未确认时保留看片邀请，老板满意后标为已确认并去掉追问。
