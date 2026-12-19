# ManboShot

> Windows 桌面截图、划词与 AI/Google 双引擎翻译工具。

[![Latest release](https://img.shields.io/github/v/release/Bob1837639921/MaoboShot?display_name=tag&style=flat-square)](https://github.com/Bob1837639921/MaoboShot/releases/latest)
[![Platform](https://img.shields.io/badge/platform-Windows-2563EB?style=flat-square)](https://github.com/Bob1837639921/MaoboShot/releases/latest)
[![Python](https://img.shields.io/badge/Python-3.10%2B-3776AB?style=flat-square)](https://www.python.org/)
[![PySide6](https://img.shields.io/badge/UI-PySide6-41CD52?style=flat-square)](https://doc.qt.io/qtforpython-6/)

ManboShot 是一款常驻系统托盘的 Windows 翻译助手。它可以从剪贴板、手动输入或屏幕截图中获取文字，并行提供 AI 语境翻译与 Google 快速翻译；同时支持 OCR、原文朗读、可替换桌面宠物、四套可切换主题和自定义快捷键。

## 下载

前往 [Releases](https://github.com/Bob1837639921/MaoboShot/releases/latest) 下载最新的 Windows 压缩包。

- **安装版** 选择 `ManboShot-Setup-版本号.exe`，使用中文向导安装到当前用户目录。首次安装可以自定义安装位置、创建快捷方式及设置开机启动。再次运行安装程序时，“选择目标位置”页会自动填入原安装目录。保留该路径即可覆盖升级，也可点击“浏览”选择其他位置。需要卸载时，在 Windows 的“已安装的应用”中找到 ManboShot。
- **绿色版** 选择 `ManboShot-Portable-版本号.zip`，完整解压后运行 `ManboShot/ManboShot.exe`，保留同目录的 `_internal`。两种版本共用当前用户的设置。

## 功能

| 功能 | 说明 |
| --- | --- |
| AI + Google 双引擎 | AI 划词翻译逐句显示，手动输入实时流式显示，Google 独立返回。AI 和 Google 截图翻译均在所有区域处理结束后一次显示整张译图。 |
| OpenAI 兼容接口 | 可自定义 API Key、Base URL 和模型名称，适配常见 OpenAI 兼容服务。未配置 AI 时自动使用纯 Google 模式。 |
| 截图 OCR | 框选屏幕区域后使用 RapidOCR 在本地提取文字，并自动进入翻译流程。支持多显示器与不同缩放比例。 |
| 划词翻译 | 复制选中的文本后自动在光标附近显示翻译窗口。 |
| 可靠的请求反馈 | AI 在后台流式接收，等待时显示加载动画，支持自动重试、空响应检测和错误提示。 |
| 语音朗读 | 默认使用 Edge TTS 和 Pygame；也可配置 OpenAI 兼容的语音服务，或安装可选的 Piper 本地组件。 |
| 桌面宠物 | 狸花猫会在拖动时朝对应方向走路，并跟随识图、翻译、完成、失败和朗读状态切换动作；紧凑气泡可直接显示、复制和朗读译文。宠物采用独立资源包，可替换和扩展。 |
| 桌面体验 | 系统托盘、四套主题、可配置全局快捷键、结果复制和紧凑的 OCR 等待状态。 |

## 使用

### 常用操作

| 操作 | 默认方式 |
| --- | --- |
| 显示或隐藏窗口 | `Alt + Q` |
| 截图翻译 | `Alt + E` |
| 划词翻译 | 选中文字后快速复制两次 |
| 手动翻译 | 输入文字后按 `Enter`，`Shift + Enter` 用于换行 |
| 打开设置或退出 | 右键系统托盘图标 |
| 打开完整翻译结果 | 双击桌面宠物 |
| 移动或管理宠物 | 左键水平拖动时播放左右走路动作；右键打开宠物菜单 |

快捷键可以在“快捷键与划词”中修改。若本机已有软件占用默认组合键，请更换后重试。

### 截图、图片与实时字幕

在“设置 → 翻译与识别”选择 Google（默认）、AI 或仅识别文字。也可以将图片拖入主窗，或在输入框按 Ctrl+V 粘贴图片。识别在本机完成，翻译会将识别文本发给所选服务。仅识别模式不请求翻译服务。

- 点击预览左上角切换引擎，当前截图无需重新识别。点击“完整翻译”沿用已有结果。
- 右键文字可以复制原文、修改译文或单独重译。部分请求失败时，选择“更多 → 仅重试未译区域”保留已有译文。“更多”里可以复制全文、双语对照、保存 PNG 或钉住多张图片。
- 空格切换原图和译图，滚轮缩放，双击复位。将鼠标停留在“翻译完成”上查看耗时。
- 托盘菜单提供“实时区域字幕”和“鼠标跟随翻译”。点击开始后才会持续取图，默认间隔 1.5 秒。将字幕窗放在识别区外。鼠标跟随会等指针停稳后再识别。按 Esc 可关闭字幕。暂停或关闭会停止新请求，已发送的请求可能仍产生费用。
- 段落合并及实验性背景修复默认关闭。多栏排版、表格或复杂纹理可能影响效果。

### 本地安装和更新

程序启动约 8 秒后及运行期间每 6 小时检查一次 GitHub Releases。可在“设置 → 桌面与系统”关闭。另可启用实时更新提醒，客户端将连接 ntfy.sh 的公开频道。频道消息只触发 GitHub 检查，不提供下载链接。检查不会发送翻译文本、截图或 API 密钥。

收到提示后点击通知，或者右键托盘选择“检查更新”。安装版点击“立即更新”后显示下载进度，校验通过后自动退出、覆盖安装并重新启动。可选“跳过此版本”或“稍后提醒”，跳过后仍能手动检查。暂停下载后再次点击更新可续传。自 1.4.0 起，客户端使用内置公钥验证发布清单签名，并校验安装包大小与 SHA-256。安装版优先下载匹配的增量包，条件不符则使用完整包。安装或新版启动失败时，独立更新程序会尝试恢复旧版。绿色版选择更新时会打开安装向导，原来的解压目录保持不变。

从源码更新仅供开发者使用。在已配置开发环境的仓库运行 `update-local.ps1` 快进更新 main、执行测试并重建，或用 `rebuild-local.ps1` 重建本地修改。

### 配置 AI 翻译

打开“设置 → 翻译与识别 → AI 翻译服务”，填写：

- `API Key`
- `Base URL`
- `Model`

这些配置保存在本机 `%APPDATA%\MaoboShot\config.json`，不会写入项目目录。留空 API Key 时，AI 翻译卡片会自动隐藏，Google 翻译仍可正常使用。

### 桌面宠物

在“设置 → 桌面与系统 → 桌面宠物”中可以开关宠物、选择角色、将大小调整为 `70%–140%`，以及控制结果气泡。宠物位置会按 Windows 全局逻辑坐标保存，支持多显示器与负坐标副屏。水平拖动宠物时会按方向播放 8 帧走路动作；右键菜单可以手动触发舔爪、打招呼、眨眼或跳跃。闲置 14–30 秒后，宠物也会随机舔爪或挥手。

宠物会随翻译流程自动行动：OCR 时警觉等待，翻译时进入扫描思考循环，完成后审阅结果，失败时显示低落反馈。关闭宠物后，后续翻译任务不会让宠物或结果气泡意外重新出现。

内置宠物位于 `assets/pets`，用户宠物可安装到 `%APPDATA%\MaoboShot\pets`。每个角色都是一个包含 `pet.json` 与角色图片的独立目录；完整格式见[桌面宠物系统说明](docs/pet-system.md)。

## 从源码运行

需要 Windows 和 Python 3.10 或更高版本。

```powershell
git clone https://github.com/Bob1837639921/MaoboShot.git
cd MaoboShot
python -m venv .venv
.\.venv\Scripts\Activate.ps1
pip install -r requirements.txt
python main.py
```

## 可选语音组件

默认使用内置播放器，Edge TTS 支持边合成边播放。在「设置 → 语音朗读 → 朗读引擎」选择「Windows 自带语音（离线）」后，长短文本均使用系统已安装的语音朗读。若需要本地 Piper TTS，可在项目根目录创建 `piper` 文件夹。

```text
piper/
├── piper.exe
├── zh_CN-huayan-medium.onnx
└── en_US-lessac-medium.onnx
```

程序也支持通过环境变量 `MAOBOSHOT_TOOL_DIR` 指定该目录。可选组件不会包含在默认 Release 中。

## 构建 Windows 版本

正式打包使用 Inno Setup 7 和项目开发依赖。将 `ISCC` 环境变量指向 `ISCC.exe` 或使用默认安装位置，修改 `core/version.py` 中的版本号后执行 `python package_installer.py`。签名配置见[维护说明](docs/maintenance.md)。脚本先测试，然后生成安装版、绿色版、签名清单和 SHA-256 校验清单，输出到 `release/`。用 `--previous release/ManboShot-Portable-1.3.2.zip` 可指定增量基准。发布时使用对应的 `vX.Y.Z` 标签，保持文件名不变。

仅构建程序目录时执行以下命令。

```powershell
python build_exe.py
```

输出位于 `dist/ManboShot`。发布时必须压缩并分发整个 `ManboShot` 文件夹，因为 `_internal` 中包含运行依赖。

```text
dist/
└── ManboShot/
    ├── ManboShot.exe
    └── _internal/
```

## 隐私与安全

- OCR 在本机执行；翻译和云端语音内容会发送给对应的服务提供商。
- API Key 仅保存在当前 Windows 用户的配置目录中。
- 请勿提交 `.env`、`config.json`、日志文件或任何真实密钥。
- Release 不包含开发者的本地配置和 API Key。

## 文档

- [版本记录](CHANGELOG.md)
- [维护与发布说明](docs/maintenance.md)
- [桌面宠物系统](docs/pet-system.md)

## License

MIT License © 2026 Manbo
