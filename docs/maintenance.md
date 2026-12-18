# ManboShot 维护与发布说明

本文档面向项目维护者，记录配置边界、翻译状态、资源路径和 Release 流程。

## 配置边界

Windows 默认用户配置保存在：

```text
%APPDATA%\MaoboShot\config.json
```

macOS 使用 `~/Library/Application Support/MaoboShot/config.json`，Linux 使用
`$XDG_CONFIG_HOME/MaoboShot/config.json`（默认 `~/.config/MaoboShot/config.json`）。
三者均允许用 `MAOBOSHOT_DATA_DIR` 指定独立目录。

## 桌面平台与性能验证

源代码入口为 `python main.py`。Windows 的全局热键、双击复制和通知区域鼠标钩子由
`utils/windows_desktop.py` 与 `utils/win_api.py` 提供。其他系统走 `utils/desktop.py`
的 Qt 分支，启动显示主窗，使用标题栏截图按钮、应用内快捷键或托盘菜单。
此分支没有全局双击复制和系统级快捷键。截图依赖 Qt 能否读取目标屏幕，
需在 macOS 授予录屏权限，并在各 Linux 桌面实际检查抓屏能力。
Windows 的打包和本地更新脚本不适用于其他系统。

启动入口在 NumPy 导入前设置 OpenBLAS 默认线程数，保留用户已有环境变量。
比较内存时分别记录工作集和私有提交量。AI SDK 在首次 AI 请求时加载，
性能测试应分别记录托盘就绪、OCR 预热和首次 AI 返回时间。
截图识别由 `core/ocr_engine.py` 处理，简单大字先按原尺寸识别，缺行或低置信度时再放大。
更新 ONNX Runtime 时须重新验证打包后推理是否依赖独立的 `onnxruntime.dll`。

仓库中的 `config.example.json` 只用于描述字段结构。程序不会读取项目根目录下的 `config.json`，也不应把真实密钥写入源码或构建目录。

| 字段 | 说明 |
| --- | --- |
| `SCREENSHOT_TRANSLATOR` | 截图翻译引擎，默认 `google`，可选 `ai`。仅发送 OCR 文本，失败时不切换服务。 |
| `DOUBAO_API_KEY` | AI 翻译 API Key；字段名为历史兼容保留，界面统一称为“AI 翻译” |
| `DOUBAO_MODEL_EP` | OpenAI 兼容接口使用的模型名称或接入点 |
| `AI_BASE_URL` | OpenAI 兼容接口地址 |
| `THEME` | `fluent`（默认）、`apple`、`raycast` 或 `peach` |
| `USE_LOCAL_TTS` | 是否优先使用本地 Piper TTS |
| `AI_TTS_PROVIDER` | `edge` 或 `custom`，使用选定的在线服务 |
| `TTS_API_FORMAT` | `speech` 调用 `/audio/speech`；`chat` 兼容旧的对话语音接口 |
| `TTS_API_KEY` | 按自定义语音服务要求填写 |
| `TTS_BASE_URL` | 自定义语音服务基础地址，按服务要求包含版本路径（如 `/v1`） |
| `TTS_MODEL` | 语音模型 ID |
| `TTS_VOICE` | 音色 ID |
| `TTS_STYLE` | 可选风格指令，需模型支持 |
| `AUDIO_PLAYER` | `pygame` 或 `mpv` |
| `HOTKEY_SHOW` | 显示/隐藏窗口快捷键 |
| `HOTKEY_SNIP` | 截图翻译快捷键 |

## 翻译任务模型

AI 与 Google 翻译由线程池并行执行。修改相关逻辑时需要保持以下约束：

- 两路 loading 状态必须合并保存，不能让先完成的请求覆盖另一条仍在执行的状态。
- AI 流式响应为空、连接失败或超时时，自动降级为一次非流式请求。
- API 错误通过独立的 `doubao_error` 字段传给 UI，不要把错误文本混入翻译结果。
- UI 必须对“结束但结果为空”做防御性处理，并提供手动重试入口。
- 新请求通过 task id 废弃旧请求，避免过期结果覆盖当前文本。
- 所有进入富文本标签的外部内容都必须先进行 HTML 转义。

## 外部资源

程序按以下顺序查找 `mpv`/Piper 工具目录：

1. 环境变量 `MAOBOSHOT_TOOL_DIR`
2. 程序或项目根目录下的 `mpv`
3. PyInstaller 资源目录中的 `mpv`

可选目录结构：

```text
mpv/
├── mpv.exe
├── piper.exe
├── zh_CN-huayan-medium.onnx
└── en_US-lessac-medium.onnx
```

没有该目录时，Edge TTS 与 Pygame 仍可使用；默认 Release 不包含这些可选二进制和模型。

## 本地验证

提交或发布前至少运行：

```powershell
.\.venv\Scripts\python.exe -m compileall -q core ui utils main.py build_exe.py
.\.venv\Scripts\python.exe -m unittest discover -s tests -v
git diff --check
```

涉及界面状态时，还应验证：

- AI/Google 加载、成功、部分失败与重试状态
- OCR 识别中、无文字和识别成功状态
- 四套可切换主题（Fluent 云雾、Apple 极简、Raycast 夜幕、奶杏蜜桃）
- 不同窗口宽度和多显示器缩放
- 全局快捷键与托盘退出
- 宠物拖动左右走路、闲置彩蛋、业务状态动作和禁用后保持隐藏

## 构建

```powershell
.\.venv\Scripts\python.exe .\build_exe.py
```

输出目录：

```text
dist/ManboShot/
```

`ManboShot.exe` 依赖同目录下的 `_internal`，发布时必须压缩整个文件夹。只有显式传入 `--deploy-dir` 时，构建脚本才会覆盖项目外的目标目录。

本机日常更新可以在仓库根目录运行 `powershell -NoProfile -ExecutionPolicy Bypass -File .\rebuild-local.ps1`。脚本先独立打包，再更新 `%LOCALAPPDATA%\Programs\ManboShot` 下的完整程序，并通过桌面的 `ManboShot` 快捷方式启动。后续运行同一条命令即可沿用现有快捷方式。应用以普通用户权限启动。

## Release 检查清单

1. 确认工作区干净，目标提交已推送到 `main`。
2. 完成编译检查、自动测试与核心交互验证。
3. 重新构建 `dist/ManboShot`，不要复用旧成品。
4. 检查构建目录中不存在 `.env`、`config.json`、日志或真实密钥。
5. 将完整目录压缩为 `ManboShot-windows-x64-vX.Y.Z.zip`。
6. 计算 SHA256，并在 Release 说明中提供校验值。
7. 创建 `vX.Y.Z` 标签，上传压缩包并发布非草稿 Release。
8. 下载 Release 资产进行一次解压启动验证。

## 安全注意

- 不要提交 `.env`、`config.json`、日志文件或任何真实密钥。
- 密钥若曾进入 Git 历史，应立即在服务商控制台轮换。
- TTS 临时音频写入系统临时目录，播放结束后应清理。
- 窗口退出时应注销全局热键、移除剪贴板监听并关闭翻译线程池。
