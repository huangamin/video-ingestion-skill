# Video Ingestion Pipeline

长期复用的 Windows 视频入库工具，用于保存你有权保存的 Bilibili、YouTube 等视频。

默认资源根目录：

```text
%USERPROFILE%\Videos\Video Ingestion
```

可用 `-Destination` 或环境变量 `VIDEO_INGESTION_DESTINATION` 指定其他位置。目标根目录必须已经存在；视频、索引和日志始终保存在该目录，不进入代码仓库。

## 作为 Codex Skill 使用

仓库根目录本身就是一个 Skill。克隆到 Codex 的 skills 目录后，可发送视频链接并调用 `$video-ingestion`。Skill 会先读取元数据，展示自动识别的序号和难度，再要求确认保存根目录、课程等级、课程名称及学科；未确认前不会下载。

```powershell
git clone https://github.com/huangamin/video-ingestion-skill.git "$env:CODEX_HOME\skills\video-ingestion"
```

## 最简单的使用方式

双击 `我要下载视频.cmd`。这是当前电脑上最简单、最可靠的入口。

如果希望从 PowerShell 启动（当前系统策略禁止直接执行未签名 `.ps1`），运行：

```powershell
powershell.exe -NoProfile -ExecutionPolicy Bypass -File '.\我要下载视频.ps1'
```

程序依次询问链接、课程等级、课程名称和学科，显示完整目标路径，并在确认后下载。课程字段永远不会从视频标题中猜测。

也可以一次提供参数：

```powershell
.\Invoke-VideoIngestion.ps1 `
  -Url 'https://www.youtube.com/watch?v=VIDEO_ID' `
  -Destination 'D:\Course Videos' `
  -Level '基础' `
  -CourseName '导数的概念' `
  -Subject '数学'
```

## 目录和文件名

从第一条视频开始采用稳定目录结构：

```text
学引力精熟学习系统
├── 数学
│   ├── 基础
│   │   └── 基础-【01】导数的概念-数学.mp4
│   └── 进阶
│       └── 进阶-【01】函数单调性的综合应用-数学.mp4
├── 英语
│   ├── 基础
│   └── 进阶
└── _system
    ├── download_archive.txt
    ├── source_index.json
    ├── downloads.csv
    ├── events.jsonl
    └── temp
```

不同学科分别建目录，每个学科再区分“基础”和“进阶”。完整文件名仍严格采用：

```text
{基础或进阶}-【课程序号】【难度】{课程名称}-{学科}.mp4
```

如果源标题、分 P 链接或元数据已有顺序号，工具会保留并统一格式化为至少两位数字，例如 `p02` → `【02】`。没有明确顺序号时，使用同一“学科 + 等级”目录中的下一可用序号。自动判断不合适时可用 `-Sequence 3` 人工覆盖。

标题末尾包含“易”“中档”“稍难”等标记时，会作为独立难度标签保留，不用于改变基础/进阶等级。例如：`基础-【04】【中档】空间中的角度问题-数学.mp4`。可用 `-Difficulty '中档'` 人工覆盖。

## 默认 1080p 与 MP4 策略

默认选择“最高不超过 1080p”的最佳质量：

```text
bv[height<=1080][ext=mp4]+ba[ext=m4a]/b[height<=1080][ext=mp4]/bv[height<=1080]+ba/b[height<=1080]
```

处理顺序：

1. 优先取得 1080p 或较低最佳 MP4 视频流和 M4A 音频流；
2. 分离流由 yt-dlp 调用 FFmpeg 合并；
3. 非 MP4 结果先用 `-c copy` 无损 remux；
4. 仅当流复制无法产生有效 MP4 时，才转为 H.264/AAC；
5. 用 ffprobe 验证最终文件确实包含视频流。

## 去重和覆盖

同时检查平台视频 ID、规范化 URL、`download_archive.txt`、结构化来源索引和最终路径。

发现同一来源时会提供：

- A：跳过；
- B：复用已有视频，生成新的课程文件；
- C：重新下载。

目标文件已存在时会提供：

- A：跳过；
- B：重新输入课程字段并重命名；
- C：明确确认覆盖。

不会静默覆盖。

## 临时文件和日志

所有 `.part`、`.webm`、`.m4a` 和封装中间文件只进入 `_system\temp\<任务ID>`。任务结束后清理该任务目录；失败诊断保留在 `events.jsonl`，不会保留大体积垃圾文件。

成功清单写入 `downloads.csv`，平台来源索引写入 `source_index.json`。yt-dlp 先写任务级临时 archive；只有 MP4 后处理和验证成功后，才合并到永久 `download_archive.txt`，避免失败任务被误记为成功。

## 登录会话与受限制资源

对本人有权访问、但平台要求登录的资源，可选择使用本人浏览器会话：

```powershell
.\Invoke-VideoIngestion.ps1 -CookiesFromBrowser 'edge'
```

也可传入 Netscape 格式 cookies 文件。cookies 是敏感凭据，不要放入项目、Google Drive 或日志。

工具会记录失败类别与平台原因，并可在交互模式下询问是否使用本人已登录浏览器 cookies 重试。它不会绕过 DRM、付费墙、会员权限、地区限制或其他访问控制。

## 环境检查

```powershell
python --version
yt-dlp --version
ffmpeg -version
ffprobe -version
```

缺少核心工具时只报告并退出，不自动安装。
