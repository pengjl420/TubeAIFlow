# AGENTS.md — TubeAiFolw

> 本文件位于项目仓库根目录，用于指导 Codex、ChatGPT、Claude Code、Cursor Agent、GitHub Copilot Agent 及其他自动化编码代理理解、开发、重构和维护本项目。
>
> **项目名称必须使用：`TubeAiFolw`**
>
> 本项目的核心定位不是“又一个 AI 视频生成器”，而是：
>
> **面向 YouTube / Faceless / 长视频创作者的 Local-first AI Production Workflow（本地优先 AI 长视频生产工作流）**
>
> 产品目标是将脚本、TTS、字幕、语义分镜、素材规划、AI 插图、质量检测和剪辑工程导出组织成稳定、可恢复、可人工干预、可批量生产的桌面工作流。
>
> 当前优先平台：**Windows 10 / Windows 11**
>
> 产品形态：**Desktop + License + Local AI Engine + BYOK（Bring Your Own Key）**
>
> 主要原则：
>
> 1. 重计算尽量发生在用户本地。
> 2. 云端只负责账号、License、版本、支付状态、轻量配置等。
> 3. 用户可使用自己的本地 GPU。
> 4. 用户可配置自己的第三方 API Key。
> 5. 模型与供应商必须可替换。
> 6. 核心护城河不是模型，而是 Workflow、Visual Matching、Quality Control 和可靠的剪辑工程交付。
> 7. 优先服务已经在生产内容的专业创作者，而不是完全小白。
> 8. 产品设计必须支持长视频，不能仅围绕 Shorts 或 30 秒 Demo。
> 9. 默认追求“稳定完成 20~60 分钟视频”而不是“展示炫酷 AI 效果”。
> 10. 产品必须从第一天开始考虑长期商业化、版本升级、License、数据迁移和可维护性。

---

# 0. 当前实现状态快照（2026-12-14）

主应用入口包括制作管理、配音生成、分镜管理、音色中心、标准提示词、YouTube 下载和系统设置。首页进入配音生成。项目和批量生产的前端页面已删除，FastAPI 主应用已撤下项目流水线 API，启动时不恢复或领取历史项目任务。历史项目和工程文件保留。旧项目、风格和工程交付的后端执行实现及专属测试已移除。下文 0.1–0.6 为停用前的历史快照，本节的现行范围优先。

- [Tauri 2 桌面端](desktop-tauri/README.md) 使用独立的本地 Python 引擎、动态端口和单次启动令牌。引擎接收令牌后从环境变量移除，外部工具不继承。正式包使用应用数据目录存放工作区、模型和运行环境。保留原 Web 启动方式。Windows 安装及 WebView2 交互仍需实机验收。
- 当前 Schema 为 v67，支持 v43 及以上数据库。配音任务保存创建时的工作目录。分镜批次可以从关联任务自己的目录读取旁白，并在批次工作目录保存副本。YouTube 下载重试时按 SHA-256 校验中断前发布的文件，避免误用同名视频。
- CompShare 已接入 Provider 注册表。通用 RemoteExecutor 仅定义协议。License 已定义等级和功能开关，默认全部开放，尚未接入正式授权校验、账号、支付或设备激活。

- Schema v43 从运行库移除停用的项目、风格、数字人、旧素材库及独立视频合并表，以及未上线的配音计划分镜表。历史数据保留在迁移前的 SQLite 备份中。新库直接建立现行表，音色用量按配音计划统计，配音队列和 ComfyUI 轮询、归档使用联合索引。升级在事务内校验完整性，失败时自动回滚。
- Schema v44 将新配音任务的逐字稿、完整音频、分段和字幕归到以视频文件名命名的目录。新分镜文档原始 Excel、参考图、逐镜图片和视频、旁白与批次成片使用同一个计划目录。新建计划、文档、生成任务和批次使用 10 位内部 ID，历史路径和 ID 继续可读。
- 配音生成使用独立持久化队列与本地 TTS Provider。音色中心管理音色、参考音频和引擎配置。FFmpeg / ffprobe 支持本地音频处理。
- IndexTTS、MOSS-TTS、CosyVoice 和 Qwen3-TTS 的模型权重与 Tokenizer 从项目的 `models/` 目录加载。配音服务和独立 TTS WebUI 使用同一套项目内模型，系统设置中的模型路径为只读。引擎源码和 Python 运行环境仍由各引擎的运行配置提供。
- Schema v45 保存配音后的口播字幕状态和错误。配音完成后自动用本地 Qwen3-ForcedAligner-0.6B 生成口播 SRT，按原稿标点断句并去除字幕正文中的标点。长稿按分段 WAV 对齐，再换算到完整音频时间轴。待处理字幕可跨重启继续，字幕失败时仍可下载配音 WAV。字幕对齐依赖可选安装，不随基础启动下载模型。
- Schema v57 新增独立「YouTube 下载」任务记录。Windows 上由本地后端调用单独安装的 yt-dlp 和 Deno，复用 FFmpeg / ffprobe。「系统设置 → 下载工具」可指定路径，留空时按项目工具目录、系统 PATH 的顺序查找。每次下载单个视频，校验音视频轨道后将 MP4 保存到工作目录的 `youtube-downloads` 下。任务支持取消和重试，应用重启后保留记录。功能不接入配音、分镜或素材管理。
- Schema v58 支持一次提交最多 100 条视频链接，逐个排队下载。下载记录列表显示创建时间、开始下载时间、完成时间和本次执行用时，缺失的时间显示为空。
- Schema v59 将校验通过的新下载 MP4 按视频标题直接存入 `youtube-downloads`，同名时添加数字后缀。历史记录继续使用原文件路径。
- Schema v28 新增视频生成计划、逐字稿分段、分镜头及其逐字稿关联、标准提示词。配音页面可按行保存人工分段的逐字稿，再为已保存的计划生成配音，完成后回写分段音频路径和时长。标准提示词页可编辑「逐字稿分段」。AI 自动分段入口暂时禁用。
- 「配音生成」以响应式任务卡片展示生成记录，宽屏双列、窄屏单列。卡片可直接试听和下载完整音频及口播 SRT，更多菜单提供复制任务 ID、复制逐字稿和删除。分段音频与任务详情在同一个右侧抽屉切换，试听互斥。顶部可直接打开新建或已保存计划抽屉。新建表单按基本信息、逐字稿、分段预览分组，提交操作固定在底部。逐字稿支持纯文本输入和离开前提醒，点击遮罩可关闭抽屉并保留本次页面的草稿。提交后定位任务。音色、计划和任务独立加载，任务刷新失败时保留上次记录。
- Schema v31 支持在「分镜管理」预览并导入 `tubeaifolw.storyboard.v1` Excel 工作簿，在 SQLite 保存视频元数据、镜头、字幕、参考资产、关联和审核提醒。Schema v32 增加分镜出图任务和远端连接记录。本地 FastAPI 通过应用内 SSH 转发或已有本地隧道调用云端 ComfyUI。Schema v33 支持应用内 SSH 登录密码，Windows DPAPI 分别保存 SSH 密码和 ComfyUI Bearer Token。持久化远端任务 ID，支持重启后继续查询、下载恢复和本地归档。云端启停仍由「云 GPU 平台」管理。使用方式见 [SSH 连接云端 ComfyUI](docs/providers/comfyui-ssh.md)，目标实例实机验收待完成。
- 云 GPU 平台管理优云智算连接、实例发现、手动启停和单次定时启停。Schema v29 持久化开关机计划与结果，v30 支持每个实例添加多个不同时间的单次计划。本地后端执行到期计划，界面可逐条取消待执行计划。远程推理 Worker、按生成任务自动调度与云端 TTS 尚未接入。
- 云 GPU 平台的 AccessKey、实例管理和 ComfyUI 生成配置集中在「系统设置 → 云 GPU 平台」。展开「平台连接 → 优云智算」可查看已保存连接和配置新连接的 AccessKey，实例表和操作位于同一张卡片下方。旧 `/cloud-gpu` 地址跳转到设置页。实例状态在进入页面、保存连接、手动刷新或提交开关机后查询。定时计划在打开面板、手动刷新、添加或取消后查询。
- 分镜详情顶部直接显示并可编辑当前镜头的图片生成提示词、视频生成提示词和图片负向提示词。出图结果使用 16:9 预览框完整显示原图，并标出归档图片的实际尺寸。
- 单镜可独立生成图片。缺失的必需参考图和镜头图片都使用所选图片工作流，参考图先生成并归档。未绑定图片输入节点的参考资产通过文字描述加入镜头提示词。
- 分镜图片工作流可标记可选参考图输入。TubeAiFolw 提交前按任务移除未使用的图片节点和可选连线。FLUX 3 Image Klein Base 示例固定输出 1280 × 720，用同一份 API JSON 支持 0 至 4 张参考图，目标云实例待实机验收。
- 「分镜管理」文档列表按名称、字幕来源和画幅排列。镜头工作台并列编辑和预览，图片与视频共用预览区，底部保留保存和撤销入口。参考资产支持搜索、状态筛选和跳转关联镜头，可为具备生成提示词的资产生成候选图，再手动设为当前参考图。批量生成按图片、视频和合并展示进度，创建抽屉支持搜索和批量选镜。审核提醒按镜头、字幕等对象分组。Excel 支持拖放、校验预览和确认导入。
- 「分镜管理」默认展示已导入的分镜文档列表，可按标题、Excel 文件名或来源搜索。点击文档进入独立工作区，返回列表保留当前搜索条件。直接打开带文档 ID 的链接或导入成功后会进入对应工作区。
- 「分镜管理」可删除导入的分镜文档或单个镜头。遇到关联生成任务时可确认终止后删除，单镜会终止包含该镜头的未完成批次。对已知的云端任务按任务 ID 请求取消，无法确认时页面提示在 ComfyUI 中核对。本地文件、其他镜头的原时间和共享参考资产保留，镜头复用依赖仍需先解除。
- Schema v36 支持按 ComfyUI 连接保存图生视频 API 工作流。单镜和批量生成在图片归档后自动提交视频任务，并使用已保存的视频提示词和首张正式图片。视频归档接受有有效时长的方形像素横屏 MP4，并保存实际分辨率。逐镜可独立重新生成图片和视频，成功后替换当前资产，历史文件保留。图生视频仍待目标云实例实机验收。
- 分镜的图生视频配置可通过已保存的 ComfyUI 连接列出远端用户工作流，直接选择 API 格式 JSON，自动匹配源图、视频提示词和输出节点，多个候选时可从列表选择。保留高级 API JSON 导入，工作流选择按连接生效。
- 分镜的图片与图生视频工作流下拉框只列出当前云连接返回的工作流，列表包含上次保存的工作流时自动选中并恢复节点。已保存的配置仍可在下拉框上方查看。
- 「系统设置 → 云 GPU 平台 → ComfyUI 生成配置 → 图片生成工作流」支持编辑 FLUX 3 Klein 生产工作流的 CFG 和采样步数，默认 CFG 1.0、8 步。设置按连接的图片工作流保存，适用于新建单镜、参考图和批量图片任务。有负向提示词时仍使用配置的 CFG。
- Schema v38 支持从已保存的 ComfyUI 连接选择 Z-Image-Turbo FP8 等图片 API 工作流，按连接保存原始工作流及提示词、保存和参考图节点映射。图片与图生视频工作流可在云 GPU 平台导入 API JSON 并保存。已有任务保留提交时的快照，目标云实例上的 Z-Image-Turbo FP8 待实机验收。
- 图生视频工作流可选绑定以秒为单位的 `PrimitiveInt` 时长节点。单镜与批量任务按分镜时长向上取整至整秒并写入任务工作流。未绑定时使用模板默认值。LTX-2.5 示例已提供，目标云实例的长时长生成仍待实机验收。
- `LTX23_unified_1to5ref_api` 支持专用兼容处理。单镜和批量使用源图任务首张正式图片及同一次出图的前四张可用参考图，两阶段自动移除空参考槽。分镜时长以 25 fps 对齐到覆盖镜头所需的 `8n+1` 帧，输出 H.264 MP4。目标云实例待实机验收。
- Schema v37 支持在「分镜管理」为全部或选定镜头批量生成图片和视频。批次持久化镜头顺序与任务快照，先逐镜生成并归档全部图片，再逐镜生成视频。全部视频归档后在本地按顺序合并为 MP4，并记录每镜图片、视频用时以及全批次和合并用时。批次和合并可跨重启继续，合并失败可单独重试。
- Schema v53 支持导入分镜时选择关联配音任务。选中后带入配音任务的显示名称，导入前和导入后均可修改分镜名称。批次按所选镜头顺序合并为无音轨 MP4，历史旁白文件保留。
- Schema v39 支持在「分镜管理 → 批量生成」暂停和继续已有批次。暂停状态跨重启保留，已经开始提交或在云端运行的任务继续处理并归档，剩余参考图、镜头图片及视频在继续后按原顺序生成。等待合并时可以暂停，已开始的本地合并会继续完成。
- Schema v41 支持集中管理 SSH 隧道、默认生成连接及图片与图生视频工作流，现位于「系统设置 → 云 GPU 平台 → ComfyUI 生成配置」。单镜、参考图和批量生成自动使用全局默认连接及其已保存的工作流。已有唯一连接时迁移为默认，已有多个连接时可一次性指定。任务提交时固定连接和工作流快照。
- Schema v40 将分镜的云端提交、状态查询与本地下载归档拆到独立线程。每条 ComfyUI 连接的批次最多同时提交两个尚未确认完成的任务，云端任务和待归档任务合计上限为三个。图片和视频分别按 0.5 秒和 1.5 秒查询活动任务，有网络异常时退避。暂停停止补充云端队列，已提交的任务仍可归档。参考图归档后才进入正式出图，全部图片归档后才进入视频阶段，全部视频归档后按镜头顺序合并。目标云 GPU 的长批次吞吐量待实测。
- Schema v35 在「分镜管理」支持自动准备参考资产。单镜或批量出图直接复用已有参考图，缺失的必需参考图通过云端 ComfyUI 自动生成，同一资产版本共用生成任务。首张正式输出通过图片技术校验后自动启用，镜头继续出图。可导入或替换参考图，可逐镜将关联改为可选。任务固定参考图顺序、用途和已就绪文件的哈希，运行时经 SSH 隧道上传并接入 ComfyUI。多参考图工作流仍待目标云实例实机验收。
- 风格中心已停用。主应用已移除风格管理、优化、测试出图与资产审核入口，以及相关 DeepSeek 和 Seedream 设置页。FastAPI 启动时不再恢复或领取风格测试任务。历史风格和测试记录保存在升级前的数据库备份中，资产文件和旧库迁移逻辑留存。
- 系统设置保留本地存储、云连接、配音引擎和诊断配置。字幕、转场、视频编码和 Premiere 设置已撤下，环境检测集中在诊断页。Windows 和 macOS 普通启动只安装基础依赖，配音使用配置的模型环境。
- 后续设计从独立能力出发，托管 API 与租赁 GPU Worker 使用分开的适配器。视觉等重计算走云端，配音先保留本地，待远程执行契约验证后迁移。详见 [架构分析与迁移路线](docs/architecture/cloud-first-refactor.md)。

- 主应用统一页面标题、操作区、加载失败提示和重试入口。主导航侧栏已移除本地后端状态及其定时查询。启动器仍使用后端健康接口确认启动就绪。窄屏完整显示主导航与设置分类，音色记录改用可直接操作的卡片。音色、标准提示词和分镜编辑提供未保存确认，GPU 操作日志支持键盘关闭和焦点回到打开按钮。
- 音色中心的新建和编辑表单先选语言，再按语言推荐配音引擎。参考音频支持拖放、试听和撤销选取，CosyVoice 在保存前校验参考文本。页面已移除音色标签编辑、批量导入入口与引擎兼容说明，历史标签随原音色记录保留。
- 主应用统一下拉选择框样式，支持自定义选择菜单的浏览器同步显示当前选项和键盘焦点。音色编辑以覆盖式侧栏打开，点击遮罩时沿用未保存确认。
- 音色中心将参考文本状态和近 7 日新增收进快捷筛选，列表合并音色与原始文件、引擎与语言。试听使用独立底部播放器，切换筛选时继续播放，打开新建或编辑抽屉时暂停。复制和删除收在行内「更多」菜单。抽屉在选择参考音频后提供试听、替换和撤销，CosyVoice 的参考文本标记为必填，语速放在可展开的引擎参数中。

## 0.1 当前形态与验证基线

当前产品是：

```text
Vue 3 + TypeScript Web UI
        ↓ localhost HTTP
FastAPI + Python Local Engine
        ↓
SQLite + Project Directory + FFmpeg + Local AI
```

历史版本通过 BAT / PowerShell 启动并打开浏览器。当前桌面端状态见第 0 节。

2026-09-16 验证基线：

- Backend：`327 passed`
- Frontend：`3` 个测试文件、`7 passed`
- Frontend：`npm run build` 成功
- 已有 20 / 30 / 60 分钟规模的分段、Scene 边界和帧数精度测试
- 已有 `scripts/verify_long_form_delivery.py` 对真实项目产物、交付 QC 和 Premiere 转换记录做可重复的自动核验；尚无真实本地模型 + GPU + Premiere Pro + 目标剪映版本完成 20~60 分钟项目的全链路 Golden Test

真实项目完成后，可运行：

```powershell
backend\.venv\Scripts\python.exe scripts\verify_long_form_delivery.py --qa-report "<项目工作目录>\reports\qa.json" --export-report "<项目工作目录>\reports\prproj_export_report.json"
```

默认检查 20~30 分钟旁白、QC 通过、PRPROJ / WAV / SRT 非空、文件在 QC 后是否变化和 Premiere 转换记录。脚本不连接项目数据库；Scene 或素材分配变化应在 Project Workspace 重新检查。仍须在 Premiere Pro 和目标剪映版本中实际打开工程，检查音频、字幕、素材链接与重链接；验收脚本不能自动证明兼容性。

## 0.2 已实现的核心生产流程

当前主应用已经具备以下项目级链路：

```text
项目创建
↓
脚本导入 / 清洗 / 分段
↓
本地 TTS 分段生成与合并
↓
按 TTS 段落时长生成基础字幕与 SRT
↓
语义 Storyboard / Visual Scene
↓
本地素材匹配或云端 API 图片生成
↓
素材审阅与基础质量检查
↓
带旁白、字幕和素材链接的 Premiere PRPROJ 工程导出
```

### Project 与工程文件

已实现：

- Project CRUD、状态管理、用户自定义输出目录
- 脚本保存、参考音频上传、项目设置和视频工作流设置
- 每项目独立目录，包含 `input`、`audio`、`subtitles`、`scenes`、`assets`、`cache`、`renders`、`logs`、`reports`、`exports` 等目录
- 原子写入、项目产物清单和不含 Secret 的 `project.json`
- 项目删除时移动到 Windows 回收站
- 全局 SQLite Schema Migration、迁移前备份、失败恢复
- Schema v23 为生成图片与 SceneAssignment 增加稳定 `visual_beat_id`，旧项目可原地迁移
- Schema v24 增加版本化 Visual Style Profile、Style Revision 和 Style Test Run；项目可锁定已发布风格版本
- Schema v25 为 Style Test Run 增加客户端幂等请求标识、候选数量和运行时间字段；风格测试改为持久化异步队列
- Schema v26 增加按 Visual Style Revision 隔离的 StyleAsset、StyleAssetMatch 与复用审计；风格测试图和正式项目生成图会归档到独立风格资产目录

注意：当前权威数据库仍是全局 SQLite；AGENTS.md 规划的每项目 `project.db` 尚未实现。

### Workflow 与 Task Queue

已实现：

- `WorkflowRegistry`、`WorkflowGraph`、注册式 `WorkflowStep`
- Step 的依赖、输入产物、输出产物、Resource Class 和 Cache 声明
- 持久化 `TaskRun`
- CPU / GPU / API / FFMPEG / NETWORK Resource Class 与并发限制
- Queue Sequence、Task Lease、Heartbeat，避免 Worker 重复领取
- Pause、Resume、Cancel、Retry、Checkpoint、配置快照
- 失败的非批次项目重新运行时会创建使用当前配置快照的新 TaskRun，并保留原失败任务审计记录；分段阶段失败后允许修改项目与分段配置
- 应用启动后恢复中断任务
- Scene 级 Storyboard 与图片生成 Job
- 项目级素材扫描和 PRPROJ Project Export Job
- 稳定的部分 Error Code 与统一 API 错误响应
- LLM 输出长度截断使用 `PROVIDER_OUTPUT_TRUNCATED`，确定性截断不会重复请求同一 Provider

### Script Engine

已实现：

- TXT / Markdown 脚本输入
- 文本清洗、换行分段、AI 语义分段
- 超长 TTS 段落自动拆分，当前单段上限为 180 字符
- AI 分段后校验文本完整性，防止 LLM 改写或遗漏原稿
- AI 分段对长稿按段落/句子边界建立不超过 4000 字符的有界窗口，逐窗与全稿校验文本完整性；单窗输出截断时仅回退该窗的确定性分段
- TTS 分段结果不再生成重复的 Visual Description；中英文分别使用字符数与词数导向的分段提示
- 分段级 Visual Hint
- 长脚本的有界上下文处理

部分实现：Entity / Event / Location / Citation 等结果尚未形成独立、统一的 Script Semantic 持久模型。

明确范围：Script Engine 只围绕 TXT / Markdown 完整逐字稿工作；不规划 Word、PDF、Podcast、已有音频统一导入器，也不规划章节编辑和章节审核界面。

### TTS 与 Voice Profile

已实现的本地 TTS：

- IndexTTS
- MOSS-TTS
- CosyVoice
- Qwen3-TTS

已实现能力：

- Voice Profile 创建、修改、复制、删除
- Reference Audio、Reference Text、语言和 Provider 配置
- Segment 级生成、状态、日志和音频文件
- 单段重新生成、失败段重试、暂停、恢复和重启恢复
- 音频时长探测、Segment 合并、最终 WAV
- GPU 任务保护、进程取消、部分异常音频自动重试
- 独立 Voice Generation 兼容工具页面

未实现：ElevenLabs、OpenAI、Azure、Google 等 Cloud TTS Provider。

### Subtitle / Alignment

已实现：

- TTS Segment 与 Subtitle Cue 解耦
- 按 TTS 段落实际时长与原稿文本长度分配基础字幕时间，不加载 ASR 模型
- 字幕文本只取原始逐字稿，边界需要人工复核
- 字幕字符上限、最短/最长持续时间、CPS 配置
- SRT 生成与读取；已移除精细对齐数据与 API
- 字幕重叠、溢出、时长、字符数和 CPS 质量检查

### Storyboard 与 Scene

已实现：

- 从 Subtitle Cue 或 TTS Segment 创建 Visual Scene
- AI 语义分镜和沿用 TTS Segment 两种模式
- 仅 DeepSeek BYOK 云端 LLM；已移除本地 Qwen / llama.cpp、混合路由及模型下载管理
- 结构化 Storyboard：Visual Type、推荐来源、视觉摘要、查询词、Entity、Location、Mood、Fact Risk、Image Prompt、Negative Prompt
- Scene 手工编辑、保存、单 Scene 重新生成
- `locked_text`、`locked_audio`、`locked_visual`
- Scene Version、Revision History 和历史版本恢复
- Scene 修改后局部产物失效，避免整片全部重做

### Local Asset 与 Visual Matching

已实现基础版本：

- 扫描项目配置的本地图片和视频目录
- FFprobe 读取时长、分辨率、编码等信息
- SHA-256 去重
- MediaFile、MediaShot、SceneCandidate、SceneAssignment 数据模型
- 使用文件名、描述、标签和 Scene Query 进行候选匹配
- 技术质量评分、重复使用惩罚、候选排序
- 手动选择本地素材
- AI 图片与本地横屏素材混合分配
- Scene 内多 Shot、Trim、Playback Speed 和显示时长

视觉生成已切换为云端 API 唯一路径：

- 正式项目 Workflow 不再调用本地 BGE-M3 / Qwen / FLUX / ComfyUI / Qwen3-VL 图片生成与图片 QC 管线。
- `visual_enrichment_mode`、本地 SDXL Provider、ComfyUI Workflow 和相关模型安装/启动脚本已经移除。
- `anime_full_coverage` 与 `curated` 继续作为 Provider-neutral Prompt / 画面策略；实际图片统一交给云端 Image Provider 生成。
- 视觉策略切换会失效未锁定 Scene 的旧图片变体；历史本地图片记录只用于旧项目迁移和清理，不可再执行本地生成。

部分实现：`MediaKeyframe` 表已存在，但本地视频的关键帧提取、镜头切分和 AI Caption 尚未完成；本地素材候选匹配仍需继续统一到 BGE-M3 Embedding。

### Image Generation

已实现：

- Provider Registry 中的 Doubao Seedream 5.0 Flash 火山方舟 Image Provider；使用 `doubao-seedream-5-0-flash-260915`，共用 `2848x1600`、PNG、Base64 返回、无明水印和 600 秒读取超时，通过同一个 BYOK API Key 调用并原子落盘；只对明确未建立连接或服务端明确拒绝的限流请求做退避重试，读取超时、发送后断线和 5xx 等不确定结果不会自动重发；仅支持 Flash；旧 Pro 设置与项目配置在加载时转为 Flash，历史 Pro 风格测试不得继续调用 Pro
- Seedream API Key 使用 Windows DPAPI Secret Store，任务配置、项目文件和日志不保存明文密钥
- 图片生成只允许云端 Provider；旧设置中的 `image.local_sdxl` 和 `image.seedream_5` 会自动迁移为 `image.seedream_5_flash`
- Prompt、Negative Prompt、Seed 和云端固定输出规格
- 每 Scene 多候选图片
- GeneratedImageVariant、输入签名、模型信息、耗时和错误记录
- Scene 级重生成、未变化输入复用
- 生成图片注册为 MediaFile / MediaShot 并进入 SceneAssignment
- 独立“风格中心”可创建、复制、编辑和发布视觉风格版本，管理主提示词、排除词、连续性、构图与 Motion Preset
- 可使用 DeepSeek 生成结构化风格优化建议，用户确认后才写入草稿；内置风格不可直接覆盖
- 风格中心可用 Seedream 生成 1~4 张隔离的调试图片并保留测试历史、最终编译 Prompt、模型、耗时和错误信息；调试生成通过带客户端幂等键的持久化异步队列执行，前端轮询本地状态，应用重启或远程结果不确定时不会自动重复调用付费 API
- 风格测试图按 Profile / Revision / Asset 独立归档为待审核 StyleAsset；正式项目生成图归档为已批准资产，保留 SHA-256、感知哈希、Prompt、Storyboard 查询文本、Provider、模型和来源元数据
- 正式图片生成前会在相同 Style Revision 内执行本地资产匹配；仅对低事实风险、低身份风险、实体不冲突且高置信度的候选自动复用，命中后复制到项目目录并记录 StyleAssetMatch 审计，不直接让工程依赖全局母版路径
- 当前本地匹配使用零模型文本指纹、画面比例、实体约束与 pHash 元数据；已预留 Embedding 模型版本字段，尚未接入 CLIP / SigLIP 图文向量或 ANN 索引
- 项目锁定具体已发布风格 Revision；正式图片 Prompt 由风格契约、Scene 内容和系统排除词统一编译，生成记录保留风格 ID、版本和内容哈希
- 项目切换风格可选择仅影响后续重生成，或失效所有未锁定 Scene 的旧视觉分配与工程交付产物；锁定 Scene 不受影响

明确范围：云端图片生成当前正式支持 Doubao Seedream 5.0 Flash BYOK；不得新增或恢复任何本地图片/视频生成模型。OpenAI Image、Gemini Image 等其他 Cloud Image Provider、云端 AI Video Provider、Upscale Provider 和费用统计尚未实现。

### 剪辑工程编排与 PRPROJ 导出

产品不提供 Timeline 内容编辑，不建设 NLE、可拖拽多轨编辑器、关键帧编辑、Timeline Undo / Redo、BGM / Overlay / Text Track 编辑器。

内部允许保留只读的 SceneAssignment、时间范围、素材顺序、Trim、Playback Speed 等编排数据，因为生成 PRPROJ 必须把旁白、字幕和素材放到确定位置；这些内部数据不是用户可编辑的 Timeline 产品功能。

主工作流在素材完成后直接进入 `project_export`，通过 Premiere Pro 将中间交换格式转换为真实 `.prproj`。禁止把 XML 改后缀伪装成 PRPROJ。工程使用绝对路径链接素材，移动项目后可能需要在剪辑软件中重新链接。

目标交付软件是支持 PR 工程导入的剪映专业版；不同剪映版本兼容能力可能不同，必须同时保留 WAV、SRT 和素材作为回退交付物。

### FFmpeg / 工程交付

已实现：

- FFmpeg 和 ffprobe 集中封装，UI 不直接拼接命令
- Windows FFmpeg 自动下载、SHA-256 校验和本地安装
- NVENC / QSV / AMF 探测，并实际验证编码器能否打开设备
- 硬件编码失败后回退到 libx264
- 已移除 Scene 视频预览及其 Job / API、Scene Renderer 和只读范围预览渲染实现
- 已移除 Scene Render / Visual Track Composer；Rough Cut 和 Final Render 服务仅作为历史兼容实现，主工作流不执行
- 主项目不再以最终 MP4 为默认交付物
- Render Signature Cache 和未变化产物复用
- 原子输出与渲染后时长验证

### Quality Control

现有能力：

- 工程交付型 QA Job / API：检查 PRPROJ、WAV、SRT 文件及 SRT 与字幕时间线一致性、Scene 时间轴与素材覆盖、关联素材文件存在性和绝对路径重链接风险
- 主工作流在 PRPROJ 导出后进入独立 `delivery_quality_check` Step；Project Workspace 显示错误、提醒、文件路径和处理建议，支持定位 Scene、显示 SRT 全局条目序号与时间、手动复检
- 交付 QC 只读检查已保存的镜头范围，不重排或写回 SceneAssignment；读取报告时检查交付文件、素材和项目编排是否变化，过期报告不再显示为通过
- PRPROJ 转换报告记录导出 ID、Premiere 执行结果及 PRPROJ / 源 XML SHA-256；交付 QC 会核对证据链，且 QC 执行异常不会抹去已经成功生成的 PRPROJ
- QC 报告使用版本化强类型契约，区分自动技术验证与人工验收；通过 API 可记录 Premiere / 目标剪辑软件的人工打开验收，文件或项目编排变化后会自动失效
- 旧渲染链路中的视频和 Scene Render 技术检查服务仍作为兼容代码保留，不再是主交付 QC 的必需项
- 素材来源元数据完整性
- 重复素材
- 字幕重叠、持续时间、字符数和 CPS
- 旧渲染链路中的视频分辨率、Codec、Sample Aspect Ratio、黑帧和冻结帧检查代码
- 音频响度、削波和过长静音
- 原子写入质量报告

部分实现或待迁移：

- 当前 QC 仅检查文件与数据库编排的一致性，尚未通过重新打开 PRPROJ 验证 Premiere / 剪映实际轨道和链接状态
- QC 问题面板可定位 Scene，并显示字幕在 SRT 中的条目序号与时间；尚无 Cue 级编辑界面
- 尚无 Overall Score、Visual Diversity、Scene Matching 等统一维度分数
- 尚无 Visual 与 Text 的语义相关度检查
- 尚无连续同类画面、同人物、同构图、AI 视觉比例等高级内容检查
- 尚无正式的长视频实机 Golden Test 结果；自动核验脚本不能替代 Premiere / 目标剪映的人工导入验收

### Batch 与兼容工具

已实现：

- 一次导入最多 100 个 TXT / Markdown 脚本创建批次
- Batch Start、Pause、Continue、失败项目 Retry
- 单个项目失败后继续执行
- 批次和项目级进度、状态及耗时
- 已移除独立本地视频拼接工具、API、队列与页面；旧数据库迁移和历史记录仅供数据兼容
- FCPXML、Premiere XML 和 PRPROJ 导出

本地 Duix 数字人生成入口已移除；未来如恢复数字人或 AI 视频能力，只允许通过云端 API Provider 接入。

### Settings / Security / Infrastructure

已实现：

- 基础与存储、AI 服务、TTS、字幕、图片、渲染、转场、诊断设置页
- 工作目录、模型路径、FFmpeg 路径和 Provider 配置
- CPU、RAM、GPU、VRAM、CUDA、FFmpeg 和硬件编码器检测
- 已移除本地 LLM Model Manager 及下载 API、安装脚本
- Windows DPAPI Secret Store；SQLite 只保存 Credential ID
- 启动时迁移历史明文 Secret
- Task 配置快照自动排除 API Key、Token、Secret 和 Password
- 自动清理完成任务产物的调度器
- 原子文件、日志、诊断报告和数据库迁移备份

尚无统一 Model Manager；不再提供本地 LLM 模型管理。

## 0.3 明确尚未实现的产品模块

以下内容不要误判为已有功能：

- Electron Desktop Shell
- 正式 Windows EXE Installer、Auto Updater 和 Code Signing 流程
- Account、Login、License、Device Activation、Signed License、Offline Lease、Grace Period
- License Server、Version API、Payment Webhook
- Stable / Beta / Dev Release Channel
- Desktop / Engine / Model 独立更新和兼容矩阵
- 每项目独立 `project.db`
- Channel Profile / Style Bible / Workflow Preset
- Project Cost、LLM Token、TTS 字符和 AI Video 费用统计
- Cloud TTS Provider
- AI Video Provider 及异步轮询
- Pexels / Pixabay / Storyblocks / Envato 等 Stock Provider
- 主应用内完整的关键帧提取、镜头切分、AI Caption 和 Embedding 素材搜索
- Visual Diversity 滚动窗口和 Channel Visual Ratio 规划
- Chart、Map、Timeline、Quote Card、Text Card、Diagram 的正式生成与渲染器
- Render Preset、Thumbnail Profile 和 Thumbnail Workflow
- Project Backup / Restore 用户流程
- Plugin System / Plugin Market
- Telemetry 和 Crash Report 上传体系
- YouTube SEO、Upload、Social Scheduling
- macOS、Mobile、Cloud Project Sync、多人协作

## 0.4 当前最重要的技术债务

1. 云端图片生成目前只有 Seedream Provider；云端 AI 视频 Provider、异步轮询、Webhook/轮询恢复和统一生成契约尚未实现。
2. 全局 SQLite 仍是权威数据库，项目工程尚未拥有版本化 `project.db`。
3. Project、Scene 和 Asset 的部分核心字段仍保存在 `config_json`、`storyboard_json`、`metadata_json` 中。
4. Frontend 自动化测试只有 5 项，Project Workspace、Batch、Settings、Scene 和工程导出缺少 UI / E2E 测试。
5. 现有长视频测试和交付核验脚本不能代表真实 20~60 分钟云端生成生产及目标剪辑软件导入验收。
6. Error Code 已有基础，但部分服务仍直接返回异常文本，尚未完成全覆盖。
7. 云端图片/视频 Provider 的配额、费用、限流、幂等与长任务恢复仍需统一设计。
8. StyleAsset 当前使用本地文本指纹做保守复用，尚未接入 CLIP / SigLIP 图文向量、批量资产审核和大规模 ANN 索引。

## 0.5 后续 Agent 的读取与更新规则

2026-11-24 启动入口补充：新增 macOS 双击入口 `Start_TubeAiFolw_Mac.command` 与 `scripts/launch_mac.py`，自动创建独立 `.venv-mac`、按指纹安装基础后端和前端依赖、检查固定端口、等待健康检查后打开浏览器，重复启动通过文件锁避免重复进程，Control+C 清理本次进程组，日志位于 `runtime/mac`。已在 macOS 验证依赖安装、后端健康检查、前端启动及浏览器发出的项目/设置等 API 返回 200。仅提供基础 Web 启动，尚未完成 macOS DPAPI 替代、本地 TTS 或 Premiere 转换适配，不表示完整 macOS 生产支持。

2026-11-18 图片模型范围调整：移除 Seedream 5.0 Pro 注册与调用，图片生成仅支持 Seedream 5.0 Flash（`doubao-seedream-5-0-flash-260915`）。旧 Pro 设置和项目配置加载后使用 Flash，保留历史图片与审计记录；未完成的 Pro 风格测试执行时报错，须新建 Flash 测试。验证：相关 Backend `49 passed`；Frontend `7 passed`；`npm run build` 成功。

2026-11-18 范围调整：全面移除本地 LLM、语音识别与精细字幕对齐、Scene 视频预览、独立本地视频拼接。AI 分段与语义分镜仅使用 DeepSeek BYOK；保留按 TTS 段落实际时长生成的基础字幕、SRT、素材审阅、TTS 和 PRPROJ 交付。旧 Scene 预览活动任务在启动恢复时终止，历史文件和数据库记录保留但不执行。此决策优先于下文的历史规划。本次验证：Backend `324 passed`；Frontend `7 passed`；`npm run build` 成功。


2026-11-18 实施补充：优云智算控制平面基础接口已实现：独立 ComputeProvider 契约、HTTPS 签名查询、白名单实例响应、DPAPI 凭证、Schema v27 ComputeConnection 持久化、分页发现、绑定与只读检查 API。使用说明见 `docs/providers/compshare-control-plane.md`。前端已增加“系统设置 → 云 GPU 平台”（`/settings/cloud-gpu`）AccessKey ID / AccessKey Secret 加密配置入口，凭证保存后不回显；调试页按连接选择、实例查询绑定和操作记录整理，并标明 DescribeCompShareInstance。前端独立“云 GPU 平台”页面（`/cloud-gpu`）自动汇总所有已配置连接的全部分页实例，每 5 秒独立刷新（同一连接请求未完成时跳过重叠查询）；单连接失败保留旧数据并标记过期。实例行直接开关机，无需绑定，后端实时校验所属连接下的目标实例与状态，禁止抢占式手动关机；不确定结果不自动重发启停。实例行可打开右侧操作日志抽屉，保留本次页面会话全部操作记录，无条数截断；不保存凭证或原始平台响应。旧绑定与只读检查 API 保留兼容。尚无 Worker、远程出图、自动启停或真实平台验收；当前正式图片 Provider 仍只有 Seedream Flash。完整计划见 `docs/architecture/compshare-gpu-image-provider-plan.md`。仅允许租赁云 GPU 上执行图片生成，不允许恢复用户电脑上的本地图片/视频模型或旧本地 ComfyUI 管线。

后续 Agent 应遵守：

1. 需求分析时先阅读本节，不要为了重复制作功能清单而执行全仓库扫描。
2. 只读取当前任务直接相关的 API、Service、Model、Workflow 和 Test 文件。
3. “已实现”表示存在主应用代码和测试，不表示所有真实本地模型都已在目标硬件完成验收。
4. 独立 CLI 中存在、但没有接入 FastAPI 项目 Workflow 的能力，只能标记为“部分实现”。
5. 新增或完成一个产品模块时，必须同步修改本节对应状态。
6. 删除、替换或降级既有能力时，也必须同步修改本节，不能让本节继续宣称已经实现。

2026-11-24 页面优化补充：公共主视图样式限定到 `.taf-main`，风格中心改用容器宽度布局并折叠高级规则；音色中心使用紧凑统计和独立空库引导，移除重复统计；配音说明不再占用侧栏，批量生产按创建/监控状态收放表单。项目非 Scene 阶段隐藏 Scene 导航，设置页优先显示路径、折叠清理运行状态与非默认 TTS 配置，并独立执行环境检测。补充风格未保存保护、批次刷新过期提示、Scene 异步响应隔离和卸载后停止轮询；云 GPU 刷新状态等待实例查询结束。当前已在开发环境检查主要空态与响应式布局，真实项目/运行中任务、Windows 缩放与付费 Provider 未做端到端验收。

## 0.6 已确认的产品范围决策（2026-09-13）

以下决策优先于后文仍可能存在的历史性建议：

1. Script Engine 只接收 TXT / Markdown 完整逐字稿；不开发 Word、PDF、Podcast、已有音频统一导入器，也不开发章节编辑或章节审核界面。
2. 图片与视频生成全面禁止使用本地模型；本地 SDXL、FLUX / ComfyUI、Qwen3-VL 图片生成/QC 和 Duix 本地数字人入口均已移除。未来图片、AI 视频和数字人生成只能通过可替换的云端 API Provider 接入。（2026-11-01 更新）
3. Image Generation 当前正式支持 Doubao Seedream 5.0 Flash 火山方舟 BYOK；不开发本地回退，不开发 Upscale Provider，不统计图片生成费用。（2026-11-01 更新）
4. TubeAiFolw 不提供 Timeline 内容编辑。SceneAssignment 等时间信息只能作为自动编排和工程导出的内部数据。
5. 主交付物是带旁白、字幕和素材链接的真实 `.prproj` 工程，供支持 PR 工程导入的剪映专业版继续深度剪辑；同时保留 WAV、SRT 和素材回退文件。
6. 真实 PRPROJ 必须由 Adobe Premiere Pro 转换生成；禁止把 XML 或 JSON 简单改名为 `.prproj`。

---

# 1. 项目愿景

TubeAiFolw 的目标是成为一个：

**Creator Production OS / AI Long-form Video Production Engine**

用户最终可以从以下任意输入开始：

- 完整逐字稿
- Markdown
- TXT
- 视频脚本
- 分章节脚本
- 已有项目模板

经过自动化生产流程，得到：

- 完整 TTS 音频
- 精确字幕
- Scene / Shot 分镜
- 视觉素材清单
- AI 插图
- AI 视频片段
- 本地素材匹配结果
- 图表 / 地图 / 时间线 / 文字卡
- 带素材链接的真实 `.prproj` 剪辑工程
- WAV、SRT、素材清单和可重链接的项目中间文件
- 质量检查报告
- 可继续编辑和重新生成的工程文件

最终用户不应该被迫在多个独立工具之间手工复制：

```text
ChatGPT
↓
ElevenLabs
↓
Whisper
↓
Midjourney
↓
Runway
↓
Premiere
↓
FFmpeg
```

TubeAiFolw 负责将这些能力统一成一个完整生产工作流。

---

# 2. 非目标

当前阶段不要把项目做成以下产品：

- 不做通用视频剪辑器
- 不做 Premiere / DaVinci / CapCut 替代品
- 不做通用 TTS 平台
- 不做通用 AI 图片平台
- 不做通用 AI 视频平台
- 不做“输入一句话自动生成 100 条垃圾视频”的工具
- 不做纯云端 SaaS 渲染平台
- 不承担用户大规模 GPU 推理成本
- 不追求支持所有操作系统
- 不优先支持移动端
- 不把“支持最多模型”作为第一竞争力
- 不允许项目演变成大量无法维护的 Provider 特殊逻辑
- 不允许业务逻辑大量耦合 UI
- 不允许 FFmpeg 命令散落在各个页面组件
- 不允许 Python AI 逻辑直接侵入 Desktop UI 层
- 不允许数据库 Schema 无迁移机制地随意修改

---

# 3. 目标用户

优先服务以下用户：

## 3.1 核心用户

- YouTube 长视频创作者
- Faceless YouTube 创作者
- Documentary / Essay 类创作者
- 历史频道
- 财经频道
- 心理频道
- 教育频道
- 科普频道
- Storytelling 频道
- 商业人物频道
- 纪录片型频道
- Podcast 视频化用户
- 多频道运营者
- 小型 MCN
- 视频代运营团队
- AI 视频工作室

## 3.2 不优先用户

- 仅偶尔生成短视频的普通用户
- 纯娱乐型 AI 绘图用户
- 只需要简单字幕导出的用户
- 完全没有内容生产经验、需要大量人工客服的小白
- 只希望“一键上传到 YouTube 并自动赚钱”的用户

---

# 4. 核心商业定位

TubeAiFolw 的付费价值应围绕：

- 节省长视频生产时间
- 降低重复劳动
- 提高画面与内容匹配度
- 降低视频重复和模板化风险
- 提高批量生产稳定性
- 支持本地模型
- 支持 BYOK
- 降低云端使用成本
- 降低创作者多工具切换成本
- 支持失败恢复
- 支持 Scene 级重新生成
- 支持频道风格复用
- 支持质量检查

不要以以下卖点作为核心：

- “我们也支持 TTS”
- “我们也能调用 GPT”
- “我们也能生成图片”
- “我们也能 FFmpeg 合并”
- “支持 30 个模型”
- “一天生成 1000 个视频”

---

# 5. 产品原则

所有新功能实现前必须判断是否符合以下原则。

## 5.1 Local-first

优先本地处理：

- TTS
- STT
- 字幕对齐
- FFmpeg
- 本地 OCR（非核心）
- 本地视频处理
- 本地缓存
- 本地项目文件
- 本地素材库
- 本地日志
- 本地 SQLite

除非功能必须依赖云端，否则不要把用户内容上传到 TubeAiFolw 自有服务器。

例外：图片与视频生成必须使用用户配置的云端 API，不允许在本地执行生成模型推理。

## 5.2 BYOK

第三方 API 默认由用户自行配置：

- OpenAI
- Anthropic
- Gemini
- ElevenLabs
- Runway
- Kling
- Seedance
- 其他图片 / 视频 / TTS Provider

TubeAiFolw 只负责编排。

## 5.3 Provider 可替换

所有外部模型和平台必须通过统一 Adapter / Provider Interface 接入。

禁止在业务层出现：

```ts
if (provider === "elevenlabs") {
   ...
}
```

应改为：

```ts
const provider = providerRegistry.get(providerId)
await provider.generate(...)
```

## 5.4 Scene-first

TubeAiFolw 最重要的数据单位不是文件，而是：

**Scene**

一个 Scene 应至少能够承载：

- 文本
- 开始时间
- 结束时间
- 音频
- 字幕
- 画面类型
- 画面 Prompt
- 素材引用
- AI 图片
- AI 视频
- Motion
- Transition
- Duration
- Voice
- 状态
- 生成日志
- 失败原因
- 质量评分

## 5.5 可恢复

任何耗时任务必须：

- 支持状态持久化
- 支持失败重试
- 支持断点续跑
- 支持单个 Scene 重跑
- 支持跳过完成步骤
- 支持取消
- 支持暂停
- 支持重启应用后恢复状态

## 5.6 人类可干预

最终产品不是黑盒“一键生成”。

必须允许用户：

- 编辑 Scene
- 调整分镜
- 修改 Prompt
- 替换图片
- 替换素材
- 重新生成 TTS
- 重新生成单个 Scene
- 修改 Voice
- 调整镜头时长
- 修改 Transition
- 禁用某类画面
- 手动锁定结果
- 标记“不允许自动覆盖”

---

# 6. 总体架构

推荐架构：

```text
┌─────────────────────────────┐
│        TubeAiFolw Desktop   │
│        React + Tauri        │
│     或 React + Electron     │
└──────────────┬──────────────┘
               │ IPC / localhost
               ▼
┌─────────────────────────────┐
│       TubeAiFolw Engine     │
│           Python            │
│                             │
│ Workflow / AI / FFmpeg      │
└──────────────┬──────────────┘
               │
      ┌────────┼─────────┐
      ▼        ▼         ▼
   Local AI  FFmpeg   External API
               │
               ▼
         Project Output
```

云端：

```text
┌─────────────────────────────┐
│      TubeAiFolw Cloud       │
│                             │
│ Account                     │
│ License                     │
│ Device                      │
│ Version                     │
│ Payment Webhook             │
│ Download Metadata           │
└─────────────────────────────┘
```

云端绝对不要承担：

- 大规模视频存储
- 大规模视频渲染
- 用户视频备份
- AI GPU 推理
- 项目实时同步

除非未来商业模式发生明确变化。

---

# 7. 推荐技术栈

## 7.1 Desktop

优先：

```text
React
TypeScript
Tauri
```

如果现有开发效率明显更高，也允许：

```text
React
TypeScript
Electron
```

原则：

- 不为了技术洁癖重写
- 一人团队优先开发效率
- Desktop UI 不承担 AI 逻辑
- Desktop UI 不直接运行复杂 FFmpeg 命令

## 7.2 Engine

```text
Python 3.11+
FastAPI / IPC Server
Pydantic
SQLAlchemy 可选
FFmpeg
PyTorch
```

Engine 可作为：

- Localhost Service
- Child Process
- IPC Process

优先选择便于调试和解耦的方案。

## 7.3 本地数据库

```text
SQLite
```

用途：

- 项目元数据
- Scene
- Job
- Asset
- Provider 配置引用
- Project Setting
- 任务状态
- 生成历史
- 质量检查结果

## 7.4 云端

可选：

```text
Cloudflare Workers
+
D1
```

或：

```text
Node.js / TypeScript
+
PostgreSQL
```

原则：

- 简单
- 低成本
- 无 GPU
- 无复杂微服务

## 7.5 下载与 CDN

推荐：

```text
Cloudflare R2
+
Cloudflare CDN
```

可替代：

- AWS S3
- Backblaze B2
- GitHub Releases（开发期）
- 国内 OSS（如后续需要）

---

# 8. 推荐仓库结构

建议 Monorepo：

```text
TubeAiFolw/
│
├─ AGENTS.md
├─ README.md
├─ LICENSE
├─ package.json
├─ pnpm-workspace.yaml
├─ .github/
│  └─ workflows/
│
├─ apps/
│  ├─ desktop/
│  │  ├─ src/
│  │  ├─ src-tauri/
│  │  └─ tests/
│  │
│  └─ website/
│
├─ engine/
│  ├─ tubeaifolw/
│  │  ├─ api/
│  │  ├─ core/
│  │  ├─ workflow/
│  │  ├─ providers/
│  │  ├─ media/
│  │  ├─ subtitle/
│  │  ├─ tts/
│  │  ├─ stt/
│  │  ├─ storyboard/
│  │  ├─ visual/
│  │  ├─ render/
│  │  ├─ quality/
│  │  ├─ storage/
│  │  └─ utils/
│  ├─ tests/
│  └─ pyproject.toml
│
├─ packages/
│  ├─ shared-types/
│  ├─ ui/
│  ├─ sdk/
│  └─ license-client/
│
├─ cloud/
│  ├─ license-api/
│  └─ version-api/
│
├─ installer/
│
├─ scripts/
│
├─ docs/
│  ├─ architecture/
│  ├─ providers/
│  ├─ database/
│  └─ release/
│
└─ migrations/
```

---

# 9. 项目工程文件

每一个视频项目必须拥有独立目录。

推荐：

```text
project-name/
│
├─ project.json
├─ project.db
│
├─ input/
│  ├─ script.md
│  └─ source/
│
├─ audio/
│  ├─ segments/
│  └─ final.wav
│
├─ subtitle/
│  ├─ final.srt
│  └─ alignment.json
│
├─ scenes/
│  ├─ scene_0001/
│  ├─ scene_0002/
│  └─ ...
│
├─ assets/
│  ├─ local/
│  ├─ stock/
│  ├─ generated/
│  └─ imported/
│
├─ cache/
│
├─ renders/
│  ├─ preview/
│  └─ final/
│
├─ logs/
│
└─ exports/
```

用户可自定义项目根目录。

不要强制所有视频数据保存在：

```text
C:\Users\xxx\AppData
```

AppData 仅保存：

- 应用配置
- License
- 登录信息
- 全局数据库
- 日志
- UI 配置

---

# 10. 核心数据模型

## 10.1 Project

字段建议：

```ts
interface Project {
  id: string
  name: string
  createdAt: string
  updatedAt: string
  status: ProjectStatus
  rootPath: string

  sourceLanguage: string
  targetLanguage?: string

  scriptPath?: string
  audioPath?: string
  subtitlePath?: string

  channelProfileId?: string
  workflowPresetId?: string

  fps: number
  width: number
  height: number
  aspectRatio: string

  durationMs?: number

  locked: boolean
}
```

## 10.2 Scene

Scene 是核心对象。

```ts
interface Scene {
  id: string
  projectId: string
  index: number

  title?: string

  text: string
  normalizedText?: string

  startMs?: number
  endMs?: number
  durationMs?: number

  audioAssetId?: string
  subtitleSegmentIds: string[]

  visualType?: VisualType
  visualIntent?: string
  visualPrompt?: string
  negativePrompt?: string

  assetIds: string[]

  motion?: MotionConfig
  transitionIn?: TransitionConfig
  transitionOut?: TransitionConfig

  providerId?: string
  modelId?: string

  state: SceneState

  lockedText: boolean
  lockedAudio: boolean
  lockedVisual: boolean

  qualityScore?: number

  createdAt: string
  updatedAt: string
}
```

## 10.3 Asset

```ts
interface Asset {
  id: string
  projectId: string

  type:
    | "audio"
    | "image"
    | "video"
    | "subtitle"
    | "document"
    | "chart"
    | "map"
    | "screenshot"

  source:
    | "local"
    | "generated"
    | "stock"
    | "api"
    | "imported"

  path: string

  hash?: string

  durationMs?: number
  width?: number
  height?: number

  providerId?: string
  prompt?: string

  metadata?: Record<string, unknown>
}
```

## 10.4 Job

```ts
interface Job {
  id: string
  projectId: string
  sceneId?: string

  type: JobType

  state:
    | "queued"
    | "running"
    | "paused"
    | "success"
    | "failed"
    | "cancelled"

  progress: number

  retryCount: number
  maxRetries: number

  errorCode?: string
  errorMessage?: string

  createdAt: string
  startedAt?: string
  finishedAt?: string
}
```

---

# 11. 工作流引擎

TubeAiFolw 必须拥有独立 Workflow Engine。

不要把工作流写死在 UI 点击事件中。

推荐：

```text
Workflow
│
├─ Step
├─ Dependency
├─ Condition
├─ Retry
├─ Cache
├─ Artifact
└─ State
```

示例：

```text
Import Script
↓
Normalize Script
↓
Semantic Chunk
↓
Generate TTS
↓
Merge Audio
↓
Align Subtitle
↓
Scene Planning
↓
Visual Planning
↓
Generate / Match Assets
↓
Project Assembly
↓
Quality Check
↓
PRPROJ Export
```

每一步必须：

- 可单独运行
- 可重新运行
- 有输入
- 有输出
- 有状态
- 有日志
- 有错误信息
- 可缓存
- 可判断是否跳过

建议抽象：

```python
class WorkflowStep:
    id: str

    async def can_run(self, context): ...
    async def run(self, context): ...
    async def validate(self, result): ...
    async def rollback(self, context): ...
```

---

# 12. Script Engine

Script Engine 负责：

- 导入
- 清洗
- 规范化
- 分段
- 章节识别
- 语义分析
- 实体识别
- 时间节点识别
- 人物识别
- 地点识别
- 数据识别
- 引用识别
- 重要性评分
- 视觉机会识别

输出不是简单的文本数组。

应输出结构化语义信息，例如：

```json
{
  "text": "In 2008 Lehman Brothers collapsed...",
  "entities": [
    {
      "type": "organization",
      "value": "Lehman Brothers"
    }
  ],
  "event": {
    "type": "historical_event",
    "year": 2008
  },
  "visualOpportunities": [
    "archive",
    "building",
    "newspaper",
    "timeline"
  ]
}
```

---

# 13. TTS Engine

TTS 必须通过 Provider 抽象。

统一接口示例：

```python
class TTSProvider:
    async def list_voices(self): ...
    async def synthesize(self, request): ...
    async def estimate_cost(self, request): ...
    async def health_check(self): ...
```

支持两类：

## 13.1 Local TTS

可接入：

- IndexTTS
- CosyVoice
- MOSS TTS
- 其他本地模型

## 13.2 Cloud TTS

可接入：

- ElevenLabs
- OpenAI
- Azure TTS
- Google TTS
- 其他

TTS 功能必须支持：

- 长文本智能切段
- 语义断句
- 最短文本限制
- 最大文本限制
- Voice Profile
- Speed
- Pitch（如果 Provider 支持）
- Emotion（如果支持）
- Seed（如果支持）
- Retry
- Segment Cache
- 单段重生成
- 音量标准化
- Silence Trim
- 合并
- Segment 时间映射

不得强制采用“一行字幕一段 TTS”。

TTS 切段是为了语音自然度，不是为了字幕长度。

---

# 14. Subtitle / Alignment Engine

字幕必须与 TTS 解耦。

即：

```text
TTS Segment
≠
Subtitle Segment
```

支持：

- 按 TTS 段落实际音频时长分配基础字幕时间
- 原稿文本与可配置的字幕拆分规则
- SRT
- 内部 JSON Timeline

不再实现语音识别、Forced Alignment 或精细时间对齐。

目标：

即使一个 TTS Segment 长达：

- 10 秒
- 30 秒
- 60 秒
- 120 秒

系统仍应能够在 Segment 内生成自然的逐行字幕。

字幕规则应可配置：

- 每行最大字符数
- 每条最大时长
- 每条最小时长
- 标点优先断句
- 语义优先断句
- 单词不切断
- 中英文差异规则
- CPS 字符速度
- 最大行数

---

# 15. Storyboard Engine

Storyboard Engine 是核心能力之一。

输入：

- Script Semantic Result
- Audio Timing
- Subtitle Timing
- Channel Profile
- Visual Strategy

输出：

- Scene
- Shot
- Scene Type
- Visual Intent
- Visual Prompt
- Recommended Source
- Duration
- Transition

不要简单地：

```text
每 5 秒生成一张图
```

应该根据语义节奏决定。

可能画面类型：

```text
REAL_FOOTAGE
STOCK_VIDEO
AI_IMAGE
AI_VIDEO
ARCHIVE
PORTRAIT
DOCUMENT
SCREENSHOT
CHART
MAP
TIMELINE
QUOTE_CARD
TEXT_CARD
DIAGRAM
INFOGRAPHIC
B_ROLL
```

---

# 16. Visual Matching Engine

这是 TubeAiFolw 未来最重要的护城河之一。

输入：

- Scene 语义
- Entity
- Event
- Location
- Person
- Time
- Abstract Concept

输出：

- 视觉策略
- 素材类型
- Prompt
- 搜索关键词
- 优先级

例如：

```text
文本：
“In 2008 Lehman Brothers collapsed.”

分类：
Historical Event

推荐：
1. Archive Footage
2. Lehman Building
3. 2008 Wall Street
4. Newspaper Headline
5. Financial Crisis Timeline

不推荐：
Generic City Skyline
Random Business Office
```

Visual Matching Engine 不应完全依赖一个 LLM Prompt。

应逐渐形成：

- Rule
- Ontology
- Prompt
- Feedback
- Template
- History

混合系统。

---

# 17. Visual Diversity Engine

需要避免长视频中连续出现大量：

- 同类静态图
- 同一个人物
- 同一种构图
- 同一种动画
- 同一种素材
- 同一画面类型

建议维护滚动窗口。

例如：

```text
最近 10 个 Scene
AI_IMAGE = 8

则下一 Scene 优先：
STOCK_VIDEO
CHART
MAP
ARCHIVE
TEXT_CARD
```

可配置 Channel Visual Ratio：

```json
{
  "stockVideo": 0.35,
  "aiImage": 0.25,
  "aiVideo": 0.10,
  "chart": 0.08,
  "map": 0.05,
  "archive": 0.10,
  "textCard": 0.07
}
```

此比例不是硬限制，而是规划参考。

---

# 18. 图片生成

Image Provider 必须统一。

```python
class ImageProvider:
    async def generate(self, request): ...
```

正式支持的 Provider：

- Doubao Seedream 5.0 Flash（默认，火山方舟 BYOK）
- Doubao Seedream 5.0 Flash（火山方舟 BYOK）

禁止接入：

- 本地 FLUX
- 本地 SDXL
- 本地 ComfyUI Workflow
- 任何在用户设备上执行图片或视频生成推理的模型

支持：

- Prompt
- Negative Prompt
- Seed
- Style
- Aspect Ratio
- Resolution
- Batch Count
- Reference Image

生成图片必须记录：

- Prompt
- Model
- Seed
- Provider
- 生成时间
- 费用
- 文件 Hash

---

# 19. AI 视频生成

Video Provider 通过 Adapter 接入。

可能支持：

- Seedance
- Kling
- Runway
- Veo
- 其他

不要把具体服务写进核心 Workflow。

统一接口：

```python
class VideoGenerationProvider:
    async def generate(self, request): ...
    async def get_status(self, task_id): ...
    async def cancel(self, task_id): ...
    async def estimate_cost(self, request): ...
```

需要兼容：

- 同步 API
- 异步任务 API
- Polling
- Webhook（本地软件不强依赖）
- Task ID
- Retry

---

# 20. Stock / Local Asset Engine

支持本地素材库。

功能：

- 导入目录
- 扫描
- 建索引
- 视频时长读取
- 分辨率读取
- Hash
- 去重
- 标签
- AI Caption
- Embedding
- 语义搜索
- 关键词搜索
- 使用历史
- 重复率控制

未来可扩展：

- Pexels
- Pixabay
- Storyblocks
- Envato
- 用户私有 NAS

不要在没有明确授权和合法来源的情况下自动抓取版权不明的视频。

---

# 21. 关键帧提取

关键帧提取用于：

- 视频理解
- 素材索引
- 相似度分析
- 重复检测
- Visual Matching
- Preview

支持策略：

- 固定时间间隔
- Scene Change Detection
- SSIM
- Histogram
- CLIP Similarity
- I-frame
- 自适应关键帧

不要对所有视频每秒提取大量帧。

应根据任务进行分级。

---

# 22. Project Assembly / PRPROJ Export Engine

TubeAiFolw 不提供 Timeline 内容编辑器，也不建设多轨 NLE、关键帧编辑、拖拽剪辑或 Undo / Redo。

系统只维护生成真实剪辑工程所需的只读编排数据：

- Scene 与旁白、字幕的时间范围
- SceneAssignment 与素材文件引用
- Shot 顺序、源素材入点和出点
- 素材路径、Hash、分辨率、时长和离线状态
- 工程 FPS、画幅、分辨率和声道配置

默认交付流程：

```text
Scene / Asset Assignment
↓
FCPXML Interchange
↓
Adobe Premiere Pro Automation
↓
Real PRPROJ
```

`.prproj` 必须是 Adobe Premiere Pro 可打开的真实工程文件，不能通过修改 XML / JSON 扩展名伪造。目标剪映专业版不支持 PR 工程导入时，用户仍可使用 WAV、SRT 和素材目录手工重建。

---

# 23. Motion Metadata

Motion 只作为 Scene 的自动建议或导出元数据保留，不提供 TubeAiFolw 内的动画、关键帧或效果编辑界面。最终动画由用户在目标剪辑软件中完成。

---

# 24. Transition Metadata

Transition 只作为工程导出时的默认建议保留，不提供 TubeAiFolw 内的转场编辑器。默认使用 Cut；其他转场由用户在目标剪辑软件中完成。

---

# 25. FFmpeg Media Engine

所有 FFmpeg 调用必须集中在 Render Engine。

禁止 UI 页面直接拼接 FFmpeg 命令。

FFmpeg Media Engine 负责：

- Probe
- Decode
- Transcode
- Scale
- Crop
- Pad
- Audio Merge
- 格式兼容性转码
- 素材代理和技术预览
- 导出前媒体校验

主项目 Workflow 不以 FFmpeg Final Render 或最终 MP4 为交付目标。

必须支持硬件编码检测：

- NVENC
- QSV
- AMF

默认根据硬件能力选择。

必须保留软件编码 fallback。

---

# 26. Scene Preview

已全面移除 Scene 视频预览及对应渲染、Job 和 API。素材审阅保留原始图片与素材展示，不生成预览视频。

---

# 27. Quality Control Engine

TubeAiFolw 必须逐渐建立自动质量检查。

检查项：

## 27.1 视频

- 黑帧
- 冻结帧
- 画面分辨率异常
- 长时间无变化
- 重复素材
- 高相似度素材
- 连续静态图过多
- 连续同类 Visual Type
- 画面比例错误
- Letterbox 异常

## 27.2 音频

- 音量过低
- 音量过高
- Clip
- 静音过长
- TTS 异常
- 音频缺失
- Segment 拼接爆音

## 27.3 字幕

- 字幕超屏
- 字幕持续时间过短
- 字幕持续时间过长
- CPS 过快
- 时间轴重叠
- 字幕断裂
- 文本缺失

## 27.4 内容

- Visual 与 Text 低相关
- 相同画面多次重复
- 同一生成图重复
- 连续镜头变化过慢
- AI 视觉比例过高
- Archive 素材不足
- 图表机会未使用

最终可生成：

```text
Overall Score: 86

Visual Diversity: 82
Audio Quality: 93
Subtitle Quality: 91
Scene Matching: 84
Repetition Risk: Low
```

评分只能作为辅助，不应声明是 YouTube 官方审核结果。

---

# 28. Channel Profile / Style Bible

必须允许为不同频道保存 Profile。

例如：

```json
{
  "name": "Tomorrow Atlas",
  "language": "en-US",
  "voiceProfile": "narrator_01",
  "visualStyle": "cinematic_scifi",
  "subtitleStyle": "minimal_white",
  "shotDuration": {
    "min": 5,
    "max": 12
  },
  "visualRatio": {
    "stockVideo": 0.20,
    "aiImage": 0.30,
    "aiVideo": 0.25,
    "chart": 0.10,
    "map": 0.10,
    "textCard": 0.05
  }
}
```

Channel Profile 可包含：

- 频道名
- 目标语言
- 目标地区
- 旁白声音
- TTS Provider
- 字幕风格
- 字幕语言
- 视觉风格
- Prompt Prefix
- Prompt Negative
- 镜头节奏
- 图表样式
- 地图样式
- Motion
- Transition
- Logo
- Intro
- Outro
- 背景音乐
- 音量
- Thumbnail Profile
- Render Profile

---

# 29. Batch Production

Pro / Studio 需要支持批量。

例如：

```text
Project Queue
│
├─ Video A
├─ Video B
├─ Video C
└─ Video D
```

支持：

- 最大并行任务数
- GPU 队列
- API 并发
- Rate Limit
- 夜间渲染
- 自动重试
- Fail Fast
- Stop After Current
- Resume

Batch 不等于“一键生产垃圾内容”。

仍需质量控制。

---

# 30. Task Queue

Task Queue 是必需基础设施。

任务分类：

```text
CPU
GPU
NETWORK
FFMPEG
API
```

不同类型有独立并发限制。

示例：

```text
GPU Jobs: 1
FFmpeg Jobs: 2
API Jobs: 4
CPU Jobs: 4
```

任务必须持久化。

应用崩溃后：

```text
RUNNING
```

的任务重新标记为：

```text
INTERRUPTED
```

由用户决定：

- Resume
- Retry
- Cancel

---

# 31. Cache

所有昂贵操作尽量缓存。

缓存 Key 应基于：

```text
Input Hash
+
Provider
+
Model
+
Parameters
+
App Engine Version
```

例如：

```text
TTS Cache

hash(
text
+ voice
+ speed
+ provider
+ model
)
```

这样同样的输入不会重复花钱。

---

# 32. 成本统计

BYOK 也应帮助用户统计成本。

记录：

- LLM Token
- TTS 字符数
- 图片数量
- AI 视频秒数
- API 调用
- 估算 USD
- 项目成本

例如：

```text
Project Cost

LLM            $0.13
TTS            $1.25
Image          $0.80
AI Video       $4.50

Total          $6.68
```

Local Model：

```text
Cost: Local
```

不需要虚构 GPU 电费。

---

# 33. Provider Registry

所有 Provider 统一注册。

例如：

```python
provider_registry.register("tts.elevenlabs", provider)
provider_registry.register("tts.indextts", provider)

provider_registry.register("image.flux", provider)
provider_registry.register("image.openai", provider)

provider_registry.register("video.seedance", provider)
```

Provider Metadata：

```json
{
  "id": "tts.elevenlabs",
  "category": "tts",
  "displayName": "ElevenLabs",
  "capabilities": [
    "voice_list",
    "streaming",
    "emotion"
  ]
}
```

---

# 34. Provider Capability

不要假设所有 Provider 功能相同。

通过 Capability 判断。

例如：

```text
supportsSeed
supportsReferenceImage
supportsNegativePrompt
supportsVoiceClone
supportsStreaming
supportsAsyncTask
```

UI 根据 Capability 动态显示。

---

# 35. Model Manager

模型必须与 Desktop 安装包解耦。

功能：

- 查看已安装
- 查看版本
- 下载
- 暂停
- 恢复
- 校验
- 删除
- 移动模型目录
- 查看磁盘占用
- 检查依赖
- 检查 GPU
- 检查 VRAM

模型目录用户可指定：

```text
D:\TubeAiFolw\Models
```

不要固定在系统盘。

模型 Manifest：

```json
{
  "id": "whisper-large-v3",
  "version": "1.0",
  "size": 3100000000,
  "sha256": "...",
  "downloadUrl": "...",
  "requiredVram": 6000
}
```

---

# 36. Hardware Detection

首次启动运行 Hardware Check。

检测：

- OS
- CPU
- RAM
- GPU
- VRAM
- CUDA
- FFmpeg
- NVENC
- 可用磁盘
- Python Engine
- Model Directory

给出：

```text
Recommended
Compatible
Limited
Unsupported
```

不要仅仅因为没有 NVIDIA GPU 就禁止使用。

---

# 37. 设置

Settings 建议分：

## General

- Language
- Theme
- Project Directory
- Temp Directory
- Cache Directory

## Performance

- CPU Threads
- GPU Device
- FFmpeg Encoder
- Parallel Jobs
- VRAM Strategy

## Models

- Model Directory
- Installed Models

## Providers

- LLM
- TTS
- Image
- Video
- Stock

## Account

- Account
- License
- Device

## Update

- Stable
- Beta
- Dev

## Privacy

- Telemetry
- Crash Report

---

# 38. API Key 安全

禁止明文写入：

```text
config.json
settings.json
project.json
SQLite plaintext field
```

Windows 应优先：

- DPAPI
- Windows Credential Manager

只在配置层保存：

```text
credential_id
```

而不是：

```text
api_key
```

日志中必须过滤：

```text
sk-...
Bearer ...
Authorization
Cookie
```

---

# 39. License 架构

商业版本使用：

```text
Account
+
Device Activation
+
Signed License
+
Offline Lease
```

## 39.1 原则

- Private Key 只存在服务器
- Desktop 仅保存 Public Key
- License 使用 Ed25519 签名
- 客户端可离线验证
- 不要求每次启动联网
- 支持设备解绑
- 不追求无法破解
- 重点阻止普通复制滥用

## 39.2 License Payload

示例：

```json
{
  "licenseId": "lic_xxx",
  "userId": "usr_xxx",
  "plan": "pro",
  "licenseType": "perpetual",
  "maintenanceUntil": "2027-08-28",
  "leaseExpiresAt": "2026-09-28",
  "deviceId": "device_xxx",
  "features": [
    "batch",
    "advanced_storyboard",
    "quality_control"
  ]
}
```

## 39.3 Offline Lease

推荐：

```text
Lease = 30 days
```

客户端：

```text
每 7 天尝试刷新
```

如果网络不可用：

- 当前 Lease 未过期 -> 正常使用
- Lease 过期 -> 进入 Grace Period
- Grace Period 过期 -> 限制 Pro 功能

避免服务器短时不可用导致所有客户无法工作。

---

# 40. Device Fingerprint

不能过于严格。

可综合：

- MachineGuid
- 主板
- CPU
- 系统盘

然后 Hash。

云端只存 Hash。

用户应可以在账户页：

```text
Deactivate Device
```

建议：

```text
Creator: 1 device
Pro: 2 devices
Studio: 3~5 devices
```

---

# 41. 商业模式

优先推荐：

**Desktop Perpetual License + 1 Year Updates**

例如：

```text
Free
$0

Creator
$99

Pro
$199

Studio
$499
```

购买后：

- 当前大版本永久使用
- 12 个月免费更新
- 12 个月后旧版本继续使用
- 想继续获取新版本则购买维护期

不要默认：

```text
不续订就软件完全打不开
```

后续可以提供 Subscription，但不应成为唯一方式。

---

# 42. License Server

API：

```text
POST /auth/login
POST /auth/refresh

GET  /license
POST /license/activate
POST /license/refresh
POST /license/deactivate

GET  /devices
DELETE /devices/:id

GET /versions/latest
```

Payment：

```text
POST /payment/webhook
```

数据库：

```text
users
licenses
devices
subscriptions
payments
versions
```

---

# 43. 更新系统

更新拆为：

```text
Desktop
Engine
Models
```

不要把三者绑死。

## 43.1 Desktop Update

Version API：

```json
{
  "version": "1.4.2",
  "channel": "stable",
  "mandatory": false,
  "downloadUrl": "...",
  "sha256": "...",
  "releaseNotes": "..."
}
```

更新：

```text
Check
↓
Download
↓
SHA256
↓
Signature Verify
↓
Install
```

## 43.2 Engine Update

Engine 独立版本：

```text
Desktop: 1.4.2
Engine: 0.9.3
```

需要兼容矩阵。

## 43.3 Model Update

Model Manager 负责。

不要因为 Desktop 更新重新下载 10GB 模型。

---

# 44. Release Channel

必须支持：

```text
stable
beta
dev
```

默认用户：

```text
stable
```

Beta 用户主动选择。

Dev 不对普通客户展示。

---

# 45. 强制更新

仅以下情况：

- 严重安全问题
- License 协议不兼容
- 云端 API 完全不兼容
- 数据破坏 Bug

普通功能更新：

```text
mandatory = false
```

---

# 46. Windows 安装

V1 推荐：

```text
EXE Installer
+
Auto Updater
```

可使用：

- Inno Setup
- NSIS
- WiX

后期：

- MSIX
- Microsoft Store

不是第一优先级。

---

# 47. Code Signing

商业发行版本需要 Code Signing。

所有：

- EXE
- DLL
- Installer
- Updater

应签名。

CI/CD 中统一处理。

---

# 48. CI/CD

目标：

```text
git tag v1.3.0
```

自动：

```text
Lint
↓
Test
↓
Build Desktop
↓
Build Engine
↓
Build Installer
↓
Code Sign
↓
Generate SHA256
↓
Upload CDN
↓
Update Version API
```

不要手动修改生产版本文件。

---

# 49. 数据库迁移

SQLite 必须有 Migration。

禁止：

```text
修改表结构
然后假设用户数据库自动适配
```

每个 Schema 修改：

```text
migration_001
migration_002
migration_003
```

升级前：

- 自动备份
- 执行 Migration
- 验证
- 失败则恢复

---

# 50. 日志

日志级别：

```text
DEBUG
INFO
WARNING
ERROR
CRITICAL
```

记录：

- Job ID
- Project ID
- Scene ID
- Provider
- Model
- Duration
- Error Code

不要记录：

- API Key
- Access Token
- Password
- 完整 License Token

---

# 51. Error Code

所有 Engine 错误应有稳定 Error Code。

例如：

```text
TTS_PROVIDER_UNAVAILABLE
TTS_RATE_LIMIT
MODEL_NOT_INSTALLED
GPU_OUT_OF_MEMORY
FFMPEG_RENDER_FAILED
ASSET_NOT_FOUND
LICENSE_EXPIRED
LICENSE_DEVICE_LIMIT
```

UI 根据 Error Code 展示友好信息。

不要让用户只看到：

```text
Python traceback
```

但 Debug 页面可展示详细 Trace。

---

# 52. Crash Recovery

应用启动时检查：

- 未完成 Job
- 写入中的文件
- 不完整 Render
- 数据库事务
- 临时文件

用户看到：

```text
Previous session did not close normally.

3 interrupted tasks found.

[Resume]
[Review]
[Discard]
```

---

# 53. 临时文件管理

所有临时数据集中：

```text
Temp Directory
```

支持：

- 自动清理
- 手动清理
- 清理超过 N 天缓存
- 保留正在使用文件

不要在各个模块生成随机临时目录无法追踪。

---

# 54. 磁盘空间

执行任务前预估空间。

例如：

```text
Estimated required: 18 GB
Available: 7 GB
```

禁止直接开始渲染然后写满系统盘。

---

# 55. GPU OOM

GPU 任务必须捕获 OOM。

自动策略：

1. 清理缓存
2. 降低 Batch
3. 降低分辨率
4. CPU Offload
5. Retry
6. 提示用户

不得无限重试。

---

# 56. UI 主要页面

V1 建议：

```text
Home
Projects
Project Workspace
Jobs
Models
Providers
Settings
Account
```

Project Workspace：

```text
Script
Audio
Subtitle
Storyboard
Quality
Project Export
```

---

# 57. Project Workspace

推荐布局：

```text
左：
Scene List

中：
Scene / Visual Workspace

右：
Scene Inspector

底：
Jobs / Artifacts
```

Scene Inspector：

- Text
- Timing
- Voice
- Visual Type
- Prompt
- Asset
- Regenerate
- Lock

---

# 58. 生成按钮

不要只有：

```text
Generate Video
```

应该有：

```text
Generate Audio
Generate Subtitle
Generate Storyboard
Generate Visuals
Quality Check
Export PRPROJ
```

同时可以提供：

```text
Run Workflow
```

自动执行完整流程。

---

# 59. Undo / History

至少支持 Scene 编辑 History。

长期建议：

- Undo
- Redo
- Operation Log

AI 重新生成前应保留上一版本。

例如：

```text
scene_001
├─ visual_v1
├─ visual_v2
└─ visual_v3
```

用户可回退。

---

# 60. Lock

锁定机制非常重要。

用户手动确认一个 Scene 后：

```text
lockedVisual = true
```

再次：

```text
Run Workflow
```

不能覆盖。

同理：

- Text Lock
- Audio Lock
- Visual Lock
- Timing Lock

---

# 61. 素材重复检测

素材 Hash：

- 文件 Hash
- Perceptual Hash
- Frame Embedding

用于判断：

- 完全重复
- 高度相似
- 同一个视频不同裁剪

长视频中可设置：

```text
Avoid reuse within 10 minutes
```

---

# 62. YouTube 低质风险辅助

TubeAiFolw 可以提供：

```text
Repetition Risk
Template Risk
Visual Diversity
```

但产品文案必须说明：

- 不是 YouTube 官方检测
- 不保证获利
- 不保证审核通过
- 只作为内容质量辅助

不要宣称：

```text
100% pass monetization
```

---

# 63. Privacy

默认：

```text
Local Processing
```

如果用户调用第三方 Provider：

UI 应明确：

```text
This step will send data to Provider X.
```

可配置：

```text
Never Send Full Script
```

只发送当前 Scene。

---

# 64. Telemetry

默认只收集必要匿名数据。

建议可选：

- App Version
- OS
- Crash
- Feature Usage
- Job Success / Failure

禁止上传：

- Script
- Voice
- Images
- Video
- API Key

用户可关闭。

---

# 65. 插件系统

V1 不一定暴露插件市场。

但内部架构需插件化。

未来可允许：

```text
Provider Plugin
Workflow Plugin
Exporter Plugin
Asset Source Plugin
```

插件必须有明确 API Version。

---

# 66. Export

支持：

- PRPROJ
- SRT
- WAV Audio
- Scene JSON
- 素材清单与重链接信息

内部转换与兼容回退可保留：

- Premiere XML
- Final Cut XML

---

# 67. Render Preset

默认：

```text
YouTube 1080p
1920x1080
30fps
H.264
AAC
```

可选：

- 1080p 60fps
- 1440p
- 4K

不要默认 4K。

---

# 68. Thumbnail

Thumbnail 可作为独立模块。

但不是核心 V1。

未来：

- Thumbnail Prompt
- Thumbnail Image
- Thumbnail Text
- A/B Variants

不要让 Thumbnail 功能拖慢核心视频 Workflow。

---

# 69. SEO / Upload

未来可以支持：

- Title
- Description
- Chapters
- Keywords
- Tags
- Pinned Comment

自动上传 YouTube 不作为 V1 核心。

如果未来支持，必须使用官方 OAuth API。

---

# 70. V1 范围

V1 必须克制。

目标：

**Script → Editable Long-form Video Project**

V1 核心：

- 项目创建
- Script 导入
- TTS
- Audio Merge
- Subtitle Alignment
- Semantic Scene
- Storyboard
- AI Image
- 本地素材
- 云端视觉生成与 Provider-neutral QC
- 素材工程编排
- 真实 PRPROJ 导出
- Scene Regenerate
- Basic Quality Check
- License
- Auto Update

V1 不需要：

- 完整 NLE
- 多人协作
- 云项目同步
- Plugin Market
- 移动端
- macOS
- AI Avatar
- 直播
- Social Scheduling

---

# 71. V2

重点：

- Scene Editor
- Advanced Visual Matching 持续优化
- Stock Integration
- AI Video
- Chart
- Map
- Screenshot
- Batch Projects
- Channel Profile

---

# 72. V3

重点：

- Studio
- 多项目 Queue
- Advanced QC
- Template
- Automation
- Export Integrations
- Plugin SDK
- macOS

---

# 73. Free 工具

官网可逐渐提供免费工具用于 SEO 获客：

- SRT 修复
- SRT 时间偏移
- TXT → SRT
- SRT → TXT
- 音频合并
- 视频合并
- 视频信息读取
- 关键帧提取
- 音频时长分析
- FFmpeg GUI

这些不应破坏 Desktop 主产品定位。

---

# 74. 编码规范 — TypeScript

必须：

- TypeScript Strict
- 避免 any
- 所有跨进程对象有类型
- API Response 有 Schema
- 使用 Zod / Valibot 可选
- UI Component 不承担业务逻辑

推荐：

```text
Component
↓
Hook
↓
Service
↓
IPC Client
```

---

# 75. 编码规范 — Python

必须：

- Type Hint
- Pydantic
- 明确 Exception
- 不使用裸 except
- 不使用大量全局变量
- Provider 无状态或明确状态管理
- Job 可重试
- IO 与业务逻辑分离

推荐：

```python
async def generate(...) -> Result:
```

---

# 76. 函数设计

避免：

```text
process_everything()
```

拆分：

```text
normalize_script
segment_tts
generate_audio
align_subtitle
plan_scene
generate_visual
render_scene
```

每个函数尽量：

- 单职责
- 可测试
- 可重用
- 可缓存

---

# 77. 配置

配置分层：

```text
App Default
↓
User Settings
↓
Channel Profile
↓
Project Settings
↓
Scene Override
```

Scene Override 优先级最高。

---

# 78. 兼容性

所有 Provider 数据必须保存：

```text
provider_id
model_id
model_version
```

不能只保存：

```text
model = "pro"
```

因为 Provider 会变。

---

# 79. Provider 失效

如果第三方 Provider：

- 改 API
- 下线模型
- 限流
- 涨价

不应该导致项目无法打开。

项目应显示：

```text
Provider unavailable.
Select replacement.
```

---

# 80. 测试

至少：

## Unit

- Script
- Segment
- Subtitle
- Project Assembly
- License Verify
- Provider Adapter

## Integration

- TTS → Audio
- Audio → Subtitle
- Scene → Asset
- Scene / Asset → PRPROJ Interchange

## E2E

最少一个：

```text
short_test_script
↓
full workflow
↓
test.mp4
```

---

# 81. Golden Test

维护固定测试项目：

```text
tests/golden/
```

包含：

- 中文
- 英文
- 长句
- 短句
- 数字
- 人名
- 日期

每次核心逻辑变化执行。

---

# 82. FFmpeg Test

必须验证：

- Windows 路径
- 中文路径
- 空格路径
- 特殊字符
- 长路径

禁止假设路径只包含英文。

---

# 83. 性能

长项目不得把所有：

- Frame
- Audio
- Image

加载进内存。

应流式处理。

---

# 84. 大文件

视频文件统一通过 Path 引用。

数据库不存 Blob。

不要 Base64 存视频。

---

# 85. 文件命名

内部文件建议：

```text
scene_0001
scene_0002
```

不要直接使用用户文本作为文件名。

避免：

- 中文非法字符
- Windows 保留字符
- 超长 Path

---

# 86. 原子写入

重要 JSON：

```text
project.json
```

写入使用：

```text
temp
↓
fsync
↓
rename
```

避免崩溃导致项目文件损坏。

---

# 87. Project Backup

自动备份：

```text
.backup/
```

条件：

- Migration
- 大范围 Workflow
- 删除 Scene
- 导入 Project

---

# 88. Version

采用 Semantic Versioning：

```text
MAJOR.MINOR.PATCH
```

例如：

```text
1.3.2
```

Engine 独立版本。

---

# 89. Git

提交消息建议：

```text
feat:
fix:
refactor:
perf:
docs:
test:
build:
chore:
```

禁止一次提交同时：

- 重构
- 功能
- 格式化整个项目

除非必要。

---

# 90. Agent 工作原则

任何编码 Agent 在修改项目前：

1. 先阅读 `AGENTS.md`
2. 阅读相关目录
3. 查找现有实现
4. 不重复造已有模块
5. 不随意替换技术栈
6. 不修改无关代码
7. 不做超范围重构
8. 优先小步提交
9. 保证旧项目兼容
10. 如果修改数据结构，必须考虑 Migration

---

# 91. Agent 新增 Provider 时

必须完成：

1. Provider Interface 实现
2. Metadata
3. Capability
4. Config Schema
5. Error Mapping
6. Cost Estimate
7. Health Check
8. Unit Test
9. Documentation

禁止只在某个页面硬编码 API。

---

# 92. Agent 新增 Workflow Step 时

必须定义：

- Step ID
- Inputs
- Outputs
- Cache Key
- Retry Strategy
- Failure State
- Resume Strategy
- Progress
- Log

---

# 93. Agent 修改 Scene 时

必须检查：

- Project Assembly / Export
- Cache
- Job
- Project Serialization
- Migration
- UI
- Export

Scene 是核心数据结构。

不可轻易修改。

---

# 94. Agent 修改 License 时

严格要求：

- Private Key 不进入客户端
- 不在日志显示 Token
- 不移除签名验证
- 不将 License 逻辑仅放 UI
- Pro Feature 后端 / Engine 也要验证
- Offline Lease 可继续工作

---

# 95. Agent 修改 Update 时

必须：

- SHA256
- 签名验证
- Version Check
- Rollback
- 不自动执行未验证二进制

---

# 96. 安全边界

TubeAiFolw 不应：

- 收集用户密码
- 上传用户脚本
- 上传用户视频
- 私自上传声音
- 存储第三方 API Key 云端
- 自动抓取受版权保护素材
- 绕过平台风控
- 绕过 YouTube 审核
- 伪造原创性

---

# 97. AI 内容透明度

项目应提供：

- AI 生成标记 Metadata
- Provider 记录
- Prompt History

方便用户管理内容来源。

---

# 98. 商业优先级

如果资源有限，优先级：

```text
稳定性
>
可恢复
>
画面匹配
>
工程交付可靠性
>
质量控制
>
批量
>
模型数量
>
炫酷 UI
```

---

# 99. 一人公司原则

因为 TubeAiFolw 预期长期由极小团队维护，所以所有功能要考虑：

- 客服成本
- 服务器成本
- Bug 成本
- 依赖成本
- Provider 变更成本
- Windows 兼容成本

避免：

- 微服务过多
- 数据库过多
- 运行时过多
- 独立后台服务过多
- 自建 GPU 集群
- 自建视频 CDN
- 自建云盘
- 复杂多人权限系统

---

# 100. 产品最终目标

TubeAiFolw 最终应该做到：

```text
Script
↓
Semantic Analysis
↓
Voice
↓
Subtitle
↓
Storyboard
↓
Visual Planning
↓
Asset Generation
↓
Quality Check
↓
Project Assembly
↓
PRPROJ Export
```

同时保留：

```text
Human Review
```

即：

**AI 执行生产流程，人负责判断和确认。**

---

# 101. 核心护城河

长期重点投入：

## 第一层

```text
Workflow Engine
```

## 第二层

```text
Project Assembly / Reliable PRPROJ Delivery
```

## 第三层

```text
Script → Visual Matching
```

## 第四层

```text
Visual Diversity
```

## 第五层

```text
Quality Control
```

模型本身不是核心护城河。

---

# 102. 项目质量标准

一个功能只有满足以下条件才能视为完成：

- UI 可操作
- Engine 可运行
- 状态可保存
- 异常有提示
- 任务可重试
- 日志可定位
- 有测试
- 不破坏旧项目
- 不泄漏 API Key
- 不阻塞主 UI
- 能取消耗时任务
- 支持 Windows 路径
- README / Docs 有必要说明

---

# 103. V1 成功标准

V1 不以功能数量判断。

成功标准：

用户能将：

```text
20~30 分钟逐字稿
```

稳定完成：

```text
TTS
字幕
Scene
插图
素材
工程编排
PRPROJ
```

且：

- 中途失败可以恢复
- 单 Scene 可以重做
- 不需要人工重新从头运行
- 项目重启后可以继续
- 真实 PRPROJ 可在兼容的目标剪辑软件中打开，旁白、字幕和素材能够定位或重链接

---

# 104. 后续可探索模块

在核心稳定后才考虑：

- 自动 Chart
- 自动 Map
- Browser Screenshot
- Web Research
- Archive Search
- AI Music
- Thumbnail
- SEO
- Upload
- Analytics
- Content Planner
- Team Collaboration
- Cloud Sync

---

# 105. 产品命名约束

项目正式名称：

```text
TubeAiFolw
```

代码中：

```text
tubeaifolw
```

包名可使用：

```text
com.tubeaifolw.desktop
```

不要擅自改成：

```text
TubeAIFlow
TubeAiFlow
TubeFlow
```

除非产品负责人明确决定改名。

---

# 106. 建议初始 Milestone

## Milestone 1 — Core Project

- Desktop
- Engine IPC
- SQLite
- Project
- Scene
- Job

## Milestone 2 — Audio

- TTS Provider
- Audio Segment
- Merge
- Voice Profile

## Milestone 3 — Subtitle

- Whisper
- Alignment
- SRT

## Milestone 4 — Storyboard

- Semantic
- Scene
- Visual Type

## Milestone 5 — Visual

- Local Asset
- AI Image
- Prompt

## Milestone 6 — Project Assembly

- Scene / Asset Placement
- Audio / Subtitle Linking
- Relink Metadata

## Milestone 7 — PRPROJ Export

- FCPXML / Premiere XML Interchange
- Premiere Automation
- Real PRPROJ Verification

## Milestone 8 — QC

- Visual
- Audio
- Subtitle

## Milestone 9 — Commercial

- Login
- License
- Device
- Update
- Installer

---

# 107. 第一版建议不做的功能

Agent 如果没有明确任务，不要主动增加：

- Docker
- Kubernetes
- Redis
- Kafka
- RabbitMQ
- Microservices
- GraphQL
- Elasticsearch
- WebRTC
- Electron + Tauri 双客户端
- 多数据库
- 多云部署
- 自建 OAuth Provider

这些对一人公司早期没有必要。

---

# 108. 实现哲学

当两种方案都能满足需求：

优先：

```text
简单
稳定
可测试
可恢复
少依赖
低维护
```

而不是：

```text
最新
复杂
最炫
最抽象
```

---

# 109. 最后的 Agent 指令

当你作为 Coding Agent 参与 TubeAiFolw：

请始终记住：

这不是一个 Demo。

这不是一个 Hackathon 项目。

这是一个准备长期维护、商业化并由极小团队运营的 Windows AI 视频生产软件。

任何代码都应该尽量：

- 可维护
- 可恢复
- 可替换
- 可测试
- 可升级
- 可商业化

如果某项修改能让 Demo 更漂亮，但增加未来维护成本，应优先拒绝。

如果某项修改能降低用户 30 分钟长视频生产过程中的失败率、重复劳动或等待时间，应优先考虑。

TubeAiFolw 的最终竞争力不是“它用了什么最新模型”，而是：

> **它能不能稳定地把一个复杂的长视频，从脚本真正生产成成品。**
