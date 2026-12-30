# 实时字幕 · Intel NPU ASR

Windows 桌面实时转录与翻译软件。支持麦克风和桌面音频、双语字幕、透明桌面字幕、历史记录和导出。支持本地音频文件转录

已在 Intel 258v 笔记本成功运行

## 安装与使用

1. 在 [Releases](https://github.com/zzzi3087/npu_asr/releases/latest) 下载对应版本的 `LiveCaptions-<版本>-win64-setup.exe` 并安装。更新前先在托盘菜单选择“退出”。也可下载 portable ZIP，完整解压后运行 `LiveCaptions.exe`。
2. 需要 Windows 11 x64、兼容 OpenVINO 的 **Intel NPU** 和已安装的 Intel NPU 驱动。软件自带运行库，不需要另装 Python。不同型号、驱动的编译兼容性可能不同；没有 NPU 时不会改用 CPU/GPU 转录。
3. 首次启动检查模型；缺少的文件自动下载，并显示进度。可取消并在下次续传。下载后校验 SHA-256，完整模型会复用；首次 NPU 编译也需要等待。
4. 在主页或设置中选择实时字幕模型与转录语言，在设置中选择翻译语言和收音设备。两个入口同步保留，模型与源语言仅用于实时收音，下次开始收音时生效；本地文件有独立选择。顶部的音频来源可快速切换麦克风/桌面音频，点击“开始收音”开始。
5. 翻译需要在设置的云服务页面填写自己的 API 地址、模型和密钥。兼容 OpenAI Chat Completions 和 Anthropic Messages 格式。仅转录时可关闭翻译，无需 API Key。
6. 默认关闭或最小化主窗口后转入右下角系统托盘，任务栏窗口隐藏，收音、翻译和桌面字幕继续运行。点击托盘图标恢复窗口；右键可停止收音、切换桌面字幕、进入设置或完全退出。图标可能在 Windows 的隐藏图标菜单中。
7. 在“设置 → 后台与托盘”可分别关闭上述行为。再次双击程序会恢复已有窗口，不会重复启动转录进程。
8. 转录本地文件时，点击左侧“音频文件 · 队列”，先选择“文件转录模型”和“文件语言”，再添加或拖入文件；可一次添加多个，查看进度、调整顺序、暂停队列、取消和重试。双击任务或点“查看字幕”可进入历史记录并导出。

安装程序当前没有代码签名证书。仅从本仓库 Releases 获取程序，并可用同页的 `SHA256SUMS.txt` 核对文件。

## 模型与下载

**安装 EXE 和便携 ZIP 不包含任何 ASR 模型权重**（Parakeet、Qwen、Mega、Silero VAD 均按需下载到当前用户的本地应用数据目录 `ParakeetNPUSubtitles/models`）。自 `v1.0.1` 起，安装包默认内置轻量离线 Intel NPU 语义标点模型 `punctuate-all-fp16`（Apache-2.0，约 572 MB），用于“精校 · 整句优先”、左下角“重新分句”以及本地文件转录后的 4× 重叠概率融合分句，开箱即用、不上传字幕文本。

| 模型 | 用途 | 下载来源 |
|---|---|---|
| Parakeet TDT 0.6B v2 | 英语，低延迟 | 固定版本的 FluidInference Hugging Face 仓库；分词器来自独立模型资源包 |
| Parakeet TDT 0.6B v3 | 25 种欧洲语言、自动标点与大小写、词级时间戳 | 固定版本的 FluidInference OpenVINO 导出与 NVIDIA 官方分词器 |
| Qwen3-ASR 1.7B | 多语言 | 本仓库独立的 `models-v1` Release，OpenVINO 社区转换版本 |
| Mega-ASR 1.7B | 多语言、抗噪对照 | 同上，合并抗噪分支，未启用动态路由 |
| Silero VAD | 语音活动检测 | 独立模型资源包，仅约 2 MB |
| Punctuate-All FP16（默认内置） | “精校 · 整句优先”、“重新分句”与本地文件转录的 NPU 语义标点与断句 | `onnx-community/punctuate-all-ONNX`（固定提交）与 `kredor/punctuate-all` 分词器，约 572 MB（Apache-2.0） |

Parakeet 首次下载约 1.2 GB，Qwen/Mega 各约 3 GB；相同文件尽量复用。NPU 编译缓存另占磁盘空间。下载地址、原始来源、大小和 SHA-256 均列在 [model-catalog.json](resources/model-catalog.json)。Qwen 基座采用 Mega-ASR 作者发布的固定 Qwen3-ASR-1.7B 检查点副本，具体提交见清单。

四种 **ASR 神经网络** 都显式在 NPU 执行并检查执行设备，没有 CPU/GPU 转录回退。音频采集、分句、查表和文本解码使用 CPU；轻量 VAD 也在 CPU 执行。Parakeet v2 的确定性音频前处理可选 GPU，默认 CPU；v3 使用轻量 CPU FFT 与稀疏 Mel；这不改变 ASR 网络的 NPU 执行。

## 功能

- 本地音频批量转录，队列与每文件历史保存，支持 WAV、MP3、M4A/AAC、FLAC、OGG/Opus 等，也可读取视频的首条音轨。
- 系统托盘后台运行；隐藏时暂缓主页字幕排版，无动画或常驻轮询定时器。
- 设置窗口右上角显示当前程序版本，切换设置页面时始终可见，可选择复制。
- 多语言转录和翻译；Parakeet v2 仅支持英语，v3 支持 25 种欧洲语言；中文使用 Qwen/Mega。
- 动态音量增益、静音门限与分句策略；低音量提升不能恢复录音中已经缺失的信息。
- 主界面双语字幕、历史搜索、重命名、删除、重试翻译、导出；`Ctrl+F` 可对全部历史的原文和译文做精确或模糊搜索，导出支持多选批量、每条记录一个文件，以及不含标题/日期/时间戳的纯 UTF-8 TXT。
- 字幕上方的“不显示原文”“不显示译文”同时控制主页历史与桌面字幕，并记住选择；缺少译文时自动保留原文。两项都勾选则隐藏全部字幕文字。显示开关不删除历史，也不改变完整字幕的导出内容。
- 翻译服务失败时，字幕区只显示可用的文字，错误集中在右下角“翻译 API 不可用”提示中；悬停可看原因。成功重试后提示自动消失。
- 透明置顶桌面字幕：默认白字黑边、最近两句及翻译，可调整字体、颜色、字号、间距并预览。解锁后可拖动字形及描边外约 3 像素范围；锁定时从托盘选择“调整字幕位置”，拖动松手后自动恢复穿透。
- 四套完整工作台配色：雾白 / 墨夜（中性灰蓝）、米纸 / 暖岩（柔和暖色）。在“设置 → 工作台配色”点击预览卡片使用。
- 可开启“跟随系统明亮 / 深色”，在所选配色组内响应 Windows 应用颜色模式切换；无轮询或切换动画。关闭后恢复上次手动配色，点击卡片则固定该套配色。
- 支持自定义全局颜色、保存主题、配置导入/导出；跟随模式一并保存。升级保留已有手动配色，桌面字幕仍使用独立的颜色设置。
- 停止收音时不持续进行 ASR 推理；下载进度和界面刷新节流，无持续动画。
- 界面语言可在“设置 → 工作台字体 → 界面语言”切换：简体中文、English、Deutsch、Français、Italiano、Русский、日本語、한국어；保存后重新启动程序生效。

## 界面语言

界面显示文字不再写死在源码里：源码中的中文字符串是词表键，`src/i18n.py` 的 `tr()` 在运行时从 `resources/lang/<代码>.json` 查找译文，词表缺失的键回退为中文原文。默认语言为简体中文（恒等映射，不加载词表）。

- 启动时在导入界面模块之前读取设置中的 `ui_language`，因此模块级常量也能按所选语言生成；更改语言后需要重新启动程序。
- 用作标识符的字符串（字典键、下标、比较、设置值、正则与 SQL）不接入 `tr()`，保证切换语言不会改变程序逻辑。
- 维护工具：`tools/wrap_ui_strings.py`（把界面调用中的中文常量包进 `tr()`，自动跳过标识符用法，并把 f-string 改写为 `tr('模板').format(...)`）、`tools/i18n_extract.py`（导出全部键）、`tools/i18n_check_pack.py <代码> --merge`（合并并校验词表：键齐全、占位符与换行不变）、`tools/i18n_report.py`（列出尚未接入 `tr()` 的中文常量）。
- 回归测试：`tests/check_i18n.py` 校验各语言词表完整、占位符一致、配置校验，以及英文界面实际渲染结果。

## 分句与实时延迟

四种模型共用缩写、小数、数字单位、未完成短语等轻量规则；模型自身的分词器和权重不变。

- Parakeet v2/v3 可在“设置 → 收音设置 → 目标预览间隔”选择 **0.5 秒**启用更快刷新，也可选 **0.75 秒**；保存后下次收音生效。默认仍为 **1.5 秒**。小于 1 秒时，程序按推理耗时调整刷新频率，并对待确认句界最多提前复核两次（独立于翻译预译次数）；均衡分句启用低音量增强时，停顿门限约为 0.61 秒。更频繁的识别可能增加耗电，NPU 忙碌或推理较慢时会自动降频。该模式以减少本地原文提交等待为目标，不能保证所有音频或设备均在句尾后 1 秒内提交；Qwen/Mega 使用同一目标间隔但没有提前复核，首个预览仍需先累积约 3 秒音频且推理耗时另计，实际刷新会按推理耗时自动放慢；云端翻译仍取决于队列、网络和服务响应。
- `tests/check_subsecond_delivery.py` 使用已知词尾、受音频进度约束的模拟识别及非零推理耗时，分别统计临时原文和正式提交，并覆盖不同刷新相位、连续讲话、停顿与忙设备。其结果属于仿真，不是实际 NPU、界面绘制或翻译速度测量。
- 规则采用缓存和词表查询，不增加 ASR 推理或语言识别模型。68 组多语言合成正反例覆盖断句与不断句，仍保留跨窗口短语、缩写和数字单位保护。

- 停顿提交只在待提交文本以句末标点结尾时使用较短门限（精校 2.0 秒、均衡 1.2 秒、极速 0.85 秒）；否则需要 2.4 秒（精校 3.2 秒、极速 1.8 秒），避免句中停顿把半句当成完整句。
- 确认超时提交要求该句末标点已被连续两次识别确认，或该词已被确认；模型在句中误加的句号不会仅凭等待时间切开句子。
- 强制提交（“正式字幕强制提交”）默认最长等待由 4 秒放宽到 **6 秒**，词数阈值仍为 35；已保存的旧默认值会自动迁移到 6 秒。
- “设置 → 收音设置 → 旧版切分（更碎，备份）”可恢复优化前的全部行为（含 4 秒强制提交），用于对比或回退。
- Parakeet 根据词时间与连续识别结果确认句子；取消普通长句的固定字数强制拆分，语音结束后不再额外重复等待。
- Qwen/Mega 连续两次识别都确认、且已有后文的完整前句可先提交。音频窗口到达上限时保留最后短语，窗口末尾的临时句号会在接续时处理，避免把窗口边界当成句子边界。
- 缩写（如 Dr.、Eq.）、小数、数字单位、部分英文姓名，以及明显未完成的短语受到保护。词形对齐保留重音字母、俄文和希腊文，并为法语、德语、西班牙语等增加明显未完成短语的保护；这些规则不等于完整语法分析。
- “设置 → 收音设置 → 分句策略”精简为三档：**极速 · 低延迟优先**（纯轻量算法，零额外模型）、**均衡 · 延迟与完整**（默认，纯轻量算法 + 英语语法延续守卫 + 最近 2 条字幕自动回溯重划，零额外模型）、**精校 · 整句优先**（关闭强制词数/等待截断，已下载可选 `punctuate-all-fp16` 模型且 Intel NPU 可用时自动启用 NPU 语义标点复核，未下载时平滑回退到精校算法）。旧配置中的“记录模式”会自动迁移为“精校 · 整句优先”。均衡模式启用低音量增强时，语音结束判断约需 0.77 秒；Parakeet 的末句连续两次保持一致、完整且词时间覆盖最新语音时，可使用约 0.61 秒门限，无额外预览推理；有新语音、短语不完整或时间戳不可靠时保留普通门限。这只是停顿门限，实际字幕延迟还包含模型推理、稳定确认及翻译耗时。未完成短语会等待后文，停止收音则提交剩余内容。
- 移除了旧的 CPU 音高自相关估算（`prosody_hint`）和重复的标点/助词列表，减少无效 CPU 开销。
- 实时尾窗自动回溯重划仅处理最近未固定且未超过修订上限的少量字幕（算法模式 ≤2 条、NPU 精校模式 ≤3 条），通过 SQLite 原子更新与版本标签防止过期译文覆盖。
- 优先使用 TDT 的词结束时间生成字幕时间轴；时序对齐预先计算词形，减少循环内重复工作。缓存词形与标点判断，空闲时仅在期限到达后检查待定句子。Parakeet 连续讲话只移除已确认的旧音频，保留最近上下文，减少重复解码；不增加分句模型或后台轮询。
- 实时收音默认开启“临时字幕与预译 · 确认后替换”：预览出现有效句号时立即在正文临时显示并尝试预译，句号位置改变后可修订或撤销同一临时条。无句号时，自然从句在约 3 秒且前缀稳定后提前显示；没有合适标点时约 6 秒以稳定前缀兜底，不额外运行 ASR。每句最多预译次数可设为 **1–10 次，默认 2 次**；预译最短间隔可设为 **0.5–5 秒，默认 1 秒**，只限制翻译请求，不限制原文显示修订。整句确认后的翻译不计入次数，成功后原位替换临时字幕，主页和桌面字幕同步；失败时暂时保留兼容的已有临时译文，右下角提示并可重试。改写或缩短原文时清除不再匹配的临时译文，过期响应不会覆盖新原文。
- “设置 → 翻译服务 → 临时字幕与预译 · 确认后替换”可关闭此功能，下面可调整每句最多预译次数和最短间隔，保存后下次收音生效，兼容原有设置和配置导入导出。原文显示独立于翻译是否可用；翻译队列繁忙、服务已不可用或翻译关闭时仍显示临时原文，只跳过预译。次数是上限，不保证用满，实际预译还取决于识别更新和翻译服务速度。临时请求使用较短超时且不重试。临时字幕不写入历史或导出，正式确认后才保存完整原文；退出软件后可在历史中补译完整句子。本地文件转录只翻译确认的句子，不产生额外预译请求。

分句仍是启发式判断，无法保证所有口音、停顿和模型误标点都正确。Qwen/Mega 的字幕时间为估算时间。上述规则同时用于实时字幕和本地文件转录，原有历史记录不会重写。

若模型原文完全缺少句末标点，仍可能形成较长字幕，不会仅凭字数频繁强行截断。另已发现 Mega 在部分德语连续音频上会触发生成长度保护；原 NumPy 增益和 C++ 路径都可复现，并非此版本引入。此时可改用 Parakeet v3 或 Qwen，软件不会回退 CPU/GPU 转录。

## 本地文件与预处理

Windows 安装包和便携版自带 FFmpeg/ffprobe，无需额外安装。每个文件显示“检查响度 → 预处理 → NPU 转录”的阶段进度与总体进度；模型首次下载/加载也会在主页显示。

- 转录前测量时长、采样率、声道、LUFS、真峰值、RMS 和直流偏置。
- 默认按需做恒定音量缩放：目标约 −20 LUFS，偏差不足 2 dB 时通常保持原音量；提升最多 24 dB，且受 −2 dBTP 峰值余量限制。受峰值或增益限制时可能达不到目标，识别阶段仍可使用已有的动态增益设置。
- 静音不放大；已削波的文件显示提示。混合声道出现明显抵消时自动选取较强声道，避免反相立体声把语音抵消。
- 统一为 16 kHz 单声道浮点 PCM；兼容且无需调整的 WAV 直接复用。可选 80 Hz 低频过滤，默认关闭；不默认做强降噪、不剪静音、不改变播放速度或时间轴，原文件不会被改写。
- 分块读取，临时缓存每小时约 230 MB，任务结束/取消后清理。队列暂停会等待当前文件结束；“取消当前”会终止 FFmpeg，或等待正在执行的 NPU 推理结束，已生成字幕保留。
- 文件与实时收音串行使用同一个 NPU。收音时添加的文件先排队，停止收音后开始；也可暂停文件队列再收音。翻译在后台继续，显示“转录完成”不表示网络翻译已经全部结束。
- 队列只在本机保存文件路径和任务配置，重启后等待用户继续；中断项可重试，会生成新的历史记录，不覆盖上次已保存的字幕。

文件翻译按约 500 tokens 前文、2000 tokens 待译原文和 300 tokens 后文组织请求。后续批次可引用刚完成的邻近译文。同一句跨越多条字幕时，模型会收到分组信息，各条译文按原来的字幕 ID 和时间戳保存。


打开文件队列，或在左侧文件历史记录的“…”菜单选择“核对疑似译文”，可以试听对应的原音、修改译文或只重译这一条。如果原文件已经移动，可在核对窗口重新选择文件。

“设置 → 翻译服务 → 隐藏原文时，翻译完成前暂时显示原文”控制主页和桌面字幕等待译文期间的显示方式，默认关闭。

所有 ASR 网络仍仅在 NPU 执行。FFmpeg 解码、响度分析、采样转换和轻量 VAD 使用 CPU；FFmpeg 使用低优先级和受限线程，不引入常驻后台进程。

## 隐私与本地数据

- 麦克风/桌面音频在本机转录，程序不向云端发送音频，不默认保存录音。
- 开启翻译后，字幕文字及有限上下文会发送至你设置的服务地址。使用前请确认该服务符合你的需求。
- API Key 存放在 Windows 凭据管理器，不写入普通设置文件或配置导出。历史字幕与设置存在本机用户目录；导出历史时会包含所选字幕。
- 下载只访问清单所列的公开模型地址，不附带翻译服务密钥。
- 本地文件的音频内容和队列路径不上传；若启用翻译，转录后的文字仍会发给你配置的服务。
- 发布源码采用独立的干净历史，仅含程序、构建脚本和公共资源。个人配置、字幕历史、录音、缓存、日志、旧开发报告均不发布。

## 从源码运行和构建

使用 64 位 Python 3.13，创建虚拟环境后：

```powershell
python -m pip install -r requirements/runtime.txt
python main.py
```

源码运行本地文件功能还需要 `ffmpeg`、`ffprobe` 在 PATH 中，也可将 `PARAKEET_FFMPEG_DIR` 指向包含这两个程序的目录。

可选的原生增益需要先运行 `python tools/build_native.py`，生成 `build/native/audio_native.dll`。编译机需安装 Visual Studio C++ Build Tools 的 x64 工具集；终端用户无需安装。可用 `PARAKEET_NATIVE_AUDIO=0` 临时停用以进行对照。

构建 Windows 包需要同一运行环境、`packaging/requirements-build.txt` 和 Inno Setup 7：

```powershell
python -m pip install -r packaging/requirements-build.txt
python tools/build_native.py
python tools/prepare_build.py
python tools/prepare_media_tools.py
python -m PyInstaller --noconfirm packaging/LiveCaptions.spec
ISCC /DBundleDir="<absolute-path-to-dist/LiveCaptions>" /DReleaseDir="<absolute-output-folder>" packaging/installer.iss
```

模型转换开发另见 `tools/export_qwen_npu.py`、`tools/export_mega_npu.py` 和 `requirements/conversion.txt`，普通用户无需转换。`PARAKEET_DATA_DIR` 和 `PARAKEET_MODEL_ROOT` 可覆盖本地数据/模型目录，主要用于隔离测试。

## 源码目录

| 路径 | 用途 |
|---|---|
| [licenses/](licenses/) | 第三方组件的许可证与版权声明 |
| [native/](native/) | 音频自动增益的 C++ 实现 |
| [packaging/](packaging/) | Windows 安装包与便携版的构建配置 |
| [requirements/](requirements/) | 软件运行与模型转换的 Python 依赖 |
| [resources/](resources/) | 应用图标、模型下载清单与校验信息 |
| [src/](src/) | 字幕界面、音频转录、翻译与历史记录的实现 |
| [tests/](tests/) | 转录、翻译、字幕导出与界面的回归测试 |
| [tools/](tools/) | 模型转换、原生库编译与发布工具 |
| [.gitignore](.gitignore) | Git 忽略规则：本地配置、模型、缓存与构建产物 |
| [LICENSE](LICENSE) | 项目许可证：Apache License 2.0 |
| [main.py](main.py) | 从源码启动实时字幕应用的入口 |
| [README.md](README.md) | 实时字幕的安装、使用与源码目录指南 |

离线检查：

```powershell
python tests/check_model_downloads.py
python tests/check_parakeet_v3.py
python tests/check_segmentation.py
python tests/check_multilingual_boundaries.py
python tests/check_submission_latency.py
python tests/check_native_audio.py --require-native
python tests/check_progressive_captions.py
python tests/check_boundary_delivery.py
python tests/check_file_processing.py
python tests/check_file_queue.py
python tests/check_caption_visibility.py
python tests/check_tray.py
python tests/check_main_layout.py
python tests/check_model_startup.py
python tests/check_audio_ui.py
python tests/check_ui_stability.py
```

安装后的可执行文件另提供 `--smoke-test --report <local-json-path>`，用于隔离测试界面、音频运行库和 NPU。加 `--model parakeet --wav <wav-path>` 可验证真实模型转录；缺少模型会下载。测试不会启动麦克风收音。

## 命令行控制

安装后的可执行文件支持 `--cli <命令> [参数]`，可在 PowerShell 7 中直接调用，结果以 JSON 输出。

```
LiveCaptions.exe --cli status                      # 程序状态：版本、设置摘要、队列、历史、是否在运行
LiveCaptions.exe --cli state                       # 正在运行的程序的实时状态
LiveCaptions.exe --cli capture start|stop          # 开始 / 停止实时转录
LiveCaptions.exe --cli files add <路径...>          # 把本地音频加入转录队列
LiveCaptions.exe --cli files cancel|pause|resume|clear
LiveCaptions.exe --cli files retry|remove <任务ID>
LiveCaptions.exe --cli files list                  # 查看队列
LiveCaptions.exe --cli model <模型ID>              # 实时转录模型
LiveCaptions.exe --cli language <语言ID>           # 实时转录语言
LiveCaptions.exe --cli file-model <模型ID>         # 新文件默认模型
LiveCaptions.exe --cli file-language <语言ID>
LiveCaptions.exe --cli translate on|off            # 打开 / 关闭翻译
LiveCaptions.exe --cli target <语言>               # 翻译目标语言
LiveCaptions.exe --cli session list                # 列出历史会话
LiveCaptions.exe --cli session open <会话ID>       # 在程序中打开该会话
LiveCaptions.exe --cli session export <会话ID> <文件>
LiveCaptions.exe --cli session import <SRT文件>    # 把 SRT 字幕导入为新会话
LiveCaptions.exe --cli settings export <文件>      # 导出全部设置（不含密钥）
LiveCaptions.exe --cli settings import <文件>      # 导入设置（需先退出程序）
LiveCaptions.exe --cli sidebar hide|show           # 隐藏 / 显示左侧历史列表
LiveCaptions.exe --cli desktop on|off              # 打开 / 关闭桌面字幕
LiveCaptions.exe --cli quit
```

读取数据目录的命令（status、files list、session list、settings export、session export/import）不需要程序在运行；其余命令通过按数据目录隔离、仅当前用户可访问的本地命名管道发给正在运行的程序。设置导出不含 API 密钥，密钥仍保存在 Windows 凭据管理器中。完整参数、返回 JSON 结构、模型/语言 ID 与 PowerShell 示例见 [CLI.md](CLI.md) 或运行 `LiveCaptions.exe --cli help`。

## 许可与致谢

程序源码采用 Apache-2.0；改编的 MIT 代码保留原许可。感谢 FluidInference/eddy、Nerdstorm/LiveTranscribe、NVIDIA、Qwen、Mega-ASR 作者、OpenVINO、Silero 和 Qt 等项目。程序与独立下载的模型分别遵循各自许可，详见 [THIRD_PARTY_NOTICES.md](licenses/THIRD_PARTY_NOTICES.md) 和 `licenses/third-party/`。
