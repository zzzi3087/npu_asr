# 命令行控制手册（CLI）

实时字幕（`LiveCaptions.exe`）提供 `--cli` 子命令，用于脚本或 AI 工具以 JSON 格式查询状态、管理文件队列、控制正在运行的程序及导入/导出数据。

---

## 1. 调用方式与输出格式

```powershell
LiveCaptions.exe --cli <command> [args...]
```

从源码运行时：

```powershell
python -c "import sys; sys.path.insert(0, 'src'); import command_line; sys.exit(command_line.main(sys.argv[1:]))" <command> [args...]
```

- **标准输出**：始终为 UTF-8 JSON；冻结版在 PowerShell 重定向或管道（`> out.json`、`| ConvertFrom-Json`）下会保留标准句柄，直接写入管道。
- **成功包络**（退出码 `0`）：
  ```json
  { "ok": true, "result": { ... } }
  ```
- **失败包络**（退出码 `1`）：
  ```json
  { "ok": false, "error": "错误说明" }
  ```
- **数据目录隔离**：默认使用 `%LOCALAPPDATA%\ParakeetNPUSubtitles`；设置环境变量 `PARAKEET_DATA_DIR` 后，本地读写与**命名管道**均按该目录路径哈希隔离，不会误连正在运行的另一实例。

建议自动化调用先执行 `--cli help` 获取当前版本支持的完整命令、模型 ID、语言 ID 与示例。

---

## 2. 无界面命令与实时命令

### 无界面命令（无需程序运行）

| 命令 | 说明 |
|---|---|
| `help` | 返回结构化帮助（命令清单、模型/语言 ID、包络、退出码、示例） |
| `status` | 查看版本、是否运行、数据目录、设置摘要、队列与最近 10 条历史会话 |
| `files list` | 查看文件转录队列 |
| `session list [limit]` | 列出历史会话（`limit` 范围 `1–1000`，默认 `50`） |
| `session import <SRT文件>` | 将 SRT 导入为新会话（双行及以上按“原文 + 译文”解析，与本软件双语导出一致） |
| `session export <会话ID> <文件>` | 导出会话字幕（程序未运行时直接读库；运行时转发至主进程） |
| `settings export <文件>` | 导出全部设置（不含 API 密钥，密钥仅存 Windows 凭据管理器） |
| `settings import <文件>` | 导入设置（**必须先退出程序**，通过 `application.lock` 与运行状态双重校验） |

### 实时命令（需程序正在运行，通过仅当前用户可访问的命名管道通信）

| 命令 | 说明 |
|---|---|
| `state` | 查看实时状态（收音状态、NPU 就绪状态、模型/语言、当前会话、队列、桌面字幕） |
| `capture start\|stop` | 开始 / 停止实时转录（文件任务进行中或 NPU 未就绪时返回错误） |
| `files add <路径...>` | 添加一个或多个本地音频/视频文件到队列 |
| `files cancel` | 取消当前正在转录的文件任务 |
| `files pause\|resume` | 暂停 / 继续文件队列 |
| `files retry <任务ID>` | 重试已结束的任务 |
| `files remove <任务ID>` | 移除任务 |
| `files clear` | 清除已结束的任务 |
| `model <模型ID>` | 设置实时转录模型 |
| `language <语言ID>` | 设置实时转录源语言（`parakeet-v3` 仅支持 `auto`） |
| `file-model <模型ID>` | 设置新文件默认模型 |
| `file-language <语言ID>` | 设置新文件默认源语言 |
| `translate on\|off` | 打开 / 关闭翻译 |
| `target <语言>` | 设置翻译目标语言 |
| `session open <会话ID>` | 在主窗口中打开指定会话 |
| `session export <会话ID> <文件>` | 导出指定会话字幕 |
| `sidebar hide\|show` | 隐藏 / 显示左侧历史列表 |
| `desktop on\|off` | 打开 / 关闭透明桌面字幕 |
| `quit` | 优雅退出程序 |

---

## 3. 常用取值

- **模型 ID**：`parakeet`（英语）、`parakeet-v3`（25 种欧洲语言，仅 `auto`）、`qwen3-asr-1.7b`、`mega-asr`。完整且最新的模型/语言映射以 `--cli help` 的 `models` 字段为准。
- **界面语言 ID**：`zh`、`en`、`de`、`fr`、`it`、`ru`、`ja`、`ko`。
- **导出支持格式**（按输出文件后缀自动选择）：`.srt`、`.vtt`、`.txt`、`.csv`、`.json`。

---

## 4. PowerShell 7 示例

```powershell
# 查看状态并解析 JSON
$status = LiveCaptions.exe --cli status | ConvertFrom-Json
if ($status.ok) { $status.result.version }

# 读取结构化帮助（含全部模型与语言 ID）
$help = LiveCaptions.exe --cli help | ConvertFrom-Json
$help.result.models

# 切换实时模型与源语言
LiveCaptions.exe --cli model qwen3-asr-1.7b
LiveCaptions.exe --cli language Chinese

# 添加本地文件到队列并查看实时状态
LiveCaptions.exe --cli files add "C:\path\to\lecture.wav"
LiveCaptions.exe --cli state | ConvertFrom-Json

# 备份设置（不含 API 密钥）
LiveCaptions.exe --cli settings export "$env:TEMP\livecaptions-settings.json"
```

---

## 5. 推荐自动化流程与错误排查

1. 调用前先运行 `status` 确认程序版本、数据目录与 `running` 状态。
2. 如需修改实时状态，再运行 `state` 确认 `ready: true` 且 `active_job: null`。
3. 每次修改后检查返回值 `ok` 与 `result` 字段，必要时再次运行 `state` 校验最终状态。
4. 常见错误：
   - `程序未在运行，无法执行该命令`：检查目标程序是否启动，以及 `PARAKEET_DATA_DIR` 是否与运行实例一致。
   - `程序正在运行，请先退出再导入设置`：先执行 `quit` 等待退出后再执行 `settings import`。
   - `NPU 尚未就绪`：等待模型加载完成后再调用 `capture start`。
   - `用法：...`：参数缺失或取值不在有效范围内（请参考 `--cli help`）。
