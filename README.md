<p align="center">
  <img src="docs/images/dogsc.png" width="112" alt="DogSC 图标">
</p>

<h1 align="center">DogSC for Windows</h1>

<p align="center">
  <strong>为 Windows 打造的开源录屏与剪辑工具</strong><br>
  录屏时跟随点击自动运镜。录完可以重选取景点、剪掉口误，再配上双语字幕。
</p>

<p align="center">
  <a href="https://github.com/doiiaioiiiailphin-cmyk/DogSC-for-Windows/releases/download/v0.4.5/DogSC-Setup-0.4.5-x64.exe"><strong>下载 Windows x64 安装包</strong></a>
  &nbsp; · &nbsp;
  <a href="#开始使用">开始使用</a>
  &nbsp; · &nbsp;
  <a href="#剪辑台用法">剪辑台用法</a>
  &nbsp; · &nbsp;
  <a href="#小技巧">快捷键</a>
  &nbsp; · &nbsp;
  <a href="#从源码构建"><strong>从源码构建</strong></a>
  &nbsp; · &nbsp;
  <a href="https://github.com/doiiaioiiiailphin-cmyk/DogSC-for-Windows/issues">反馈问题</a>
  &nbsp; · &nbsp;
  <a href="https://github.com/laogou717/dogsc">macOS 原版</a>
</p>

<p align="center">Windows x64 · 简体中文 / English · MIT</p>

<p align="center">
  <img src="docs/images/editor.png" alt="Windows 版 DogSC 剪辑台。左侧是字幕列表，中间预览双语字幕，右侧编辑当前一句，下方是时间线。">
  <br>
  <sub>选中一句字幕，拖动时间线上蓝色片段的两端，调整这句话出现和消失的时间。</sub>
</p>

## 开始使用

这是基于神烦老狗的 [DogSC v0.4.5](https://github.com/laogou717/dogsc/tree/v0.4.5) 独立维护的 Windows 移植版。

从 [Releases](https://github.com/doiiaioiiiailphin-cmyk/DogSC-for-Windows/releases/latest) 下载安装程序，双击运行即可。安装包已包含离线字幕模型。想从源码运行，请先按[构建步骤](#从源码构建)准备原生组件。

1. **选择录制范围**　打开 DogSC，点击「打开录制条」。可以录整个屏幕、一个窗口，或框选一块区域。需要讲解时，选好麦克风并看一下电平。
2. **录一段操作**　一般讲解选 30 帧，快速操作可以选 60 帧。说错了就按 <kbd>Ctrl</kbd> + <kbd>Alt</kbd> + <kbd>M</kbd> 留个标记，重说一遍，继续往下录。
3. **剪掉口误**　录完进入剪辑台。在标记附近找到要删的那句话，把播放头分别移到句首和句尾，各按一次 <kbd>S</kbd>。选中切出的中间一段，按 <kbd>Delete</kbd>，后面的画面会自动接上。
4. **导出**　按 <kbd>Ctrl</kbd> + <kbd>E</kbd> 导出整片。只想分享刚才那段操作，可以选中连续的主画面片段，按 <kbd>Alt</kbd> + <kbd>X</kbd> 单独导出。

<details>
<summary>新建项目、继续剪辑或单独录制摄像头</summary>

<p align="center">
  <img src="docs/images/welcome.png" width="760" alt="Windows 版 DogSC 首页，右侧有打开录制条和打开项目，右下角可单独录制摄像头。">
</p>

按 <kbd>Ctrl</kbd> + <kbd>N</kbd> 新建空项目。首次导入的视频和图片会按顺序排到主画面轨上。按 <kbd>Ctrl</kbd> + <kbd>O</kbd> 打开已有项目，也可以在项目库里搜索项目，点「继续编辑」。

只录人像时，点右下角的「单独录制摄像头」，可以一边看提词器一边录制。提词器里的文字不会出现在成片里。

</details>

## 功能

| 想做什么 | 在 DogSC 里怎么做 |
| --- | --- |
| 录一段软件教程 | 同时录下画面、系统声音、麦克风和摄像头。录完还可以单独调整人声和系统声音的音量。 |
| 整理多个项目 | 在项目库里给文件夹配上贴纸和颜色，多选项目后拖入文件夹。切到列表视图，可以浏览最近项目的时间线。 |
| 让观众看清点击的位置 | 点击会生成自动缩放。选中镜头调整取景点、倍率和过渡，或用「屏幕 3D」改变画面角度。 |
| 把几次录制剪到一起 | 导入其他录制工程，把片段拖到主画面轨。可以重排、变速，或定格一帧留出讲解时间。 |
| 制作动态标题 | 在「标题」里悬停预览 32 款动态模板，拖到时间线后改字、调整音效。常用的组合可以存到「我的模板」，也可以导入、导出 `.dogsctitle` 文件。 |
| 标出操作步骤 | 从「贴图」里拖入箭头、划线或步骤编号，在画布上调整位置。可选极简、手绘和立体三种风格。 |
| 调平拍歪的视频 | 选中片段，在右侧「布局」里旋转 90° 或用「调平」微调角度。原文件保持不变。 |
| 做出统一的画面风格 | 调整背景、边距、圆角、阴影和窗口样机，再存为场景预设。下次录制可以直接套用。 |
| 隐藏敏感内容 | 用柔化遮住账号等信息，用聚光突出要讲的按钮。导出前可以逐帧检查遮挡范围。 |
| 给视频加字幕 | 本机识别语音，逐句校对，编辑第二语言，也可以导入或导出 SRT。 |
| 加配乐和动效 | 试听配乐与短音效，拖到时间线调整位置。还可以添加标题、图片、视频和 HTML 动效。 |
| 导出视频或声音 | 导出 MP4（H.264 / HEVC），最高可选 4K、60 fps。只需要声音时可以导出 M4A。 |

### 可选的 AI 剪辑

录屏、手动剪辑和导出都可以直接使用。在「设置 → AI」里连接本机的 Codex、Claude Code 或 Antigravity CLI 后，按 <kbd>Ctrl</kbd> + <kbd>K</kbd> 打开助手，试着告诉它你想怎么剪。

> 去掉开头等窗口打开的几秒，保留操作过程。把最后一句重复的讲解剪掉，再加上中英双语字幕。

回看结果后，可以用「撤销本轮」回退。外部助手也能通过 MCP 连接当前工程。处理敏感素材时，请先检查发送确认框里的内容。

## 剪辑台用法

- **调整一次运镜**　选中时间线上的运镜片段，在画布上拖动取景点。回放前后几秒，看看镜头有没有跟上指针，再调倍率和过渡。
- **统一几个片段的外观**　复制调整好的片段，框选其他片段，按 <kbd>Ctrl</kbd> + <kbd>Alt</kbd> + <kbd>V</kbd>。只勾选要复用的属性，就能保留各段的素材和长度。
- **校对双语字幕**　在左侧点一句字幕，右侧编辑原文和第二语言。调整某一句的样式时，先确认选中的是「本条字幕的样式」。
- **查看后台预渲染**　点「导出」左侧的状态按钮，打开「导出偏好」。显示「成片就绪」后可以直接使用已准备好的结果。需要马上交付时，也可以随时发起导出。

<details>
<summary>在 Windows 和 macOS 间交换工程</summary>

Windows 版可以读取原版第 23 至 28 版的工程，另存时会保留 Windows 编辑数据，并写入原版能读取的第 28 版字段。跨平台继续剪辑时，建议把整个 `.dogscproject` 文件夹一起复制，并保留一份 Windows 工程副本。详见[工程互通说明](windows/formats/README.md)。

Windows 版可从系统识别的视频输入设备取景。原版通过 macOS 有线直录 iPhone、iPad 的功能依赖 Apple 平台。

</details>

## 小技巧

| 操作 | 默认快捷键 |
| --- | --- |
| 新建项目，打开项目 | <kbd>Ctrl</kbd> + <kbd>N</kbd>，<kbd>Ctrl</kbd> + <kbd>O</kbd> |
| 播放或暂停，逐帧查看 | <kbd>空格</kbd>，<kbd>←</kbd> / <kbd>→</kbd> |
| 跳到上一个或下一个剪辑点 | <kbd>↑</kbd> / <kbd>↓</kbd> |
| 从片头或片尾修剪到播放头 | <kbd>Q</kbd> / <kbd>W</kbd> |
| 分割片段，删除选中项 | <kbd>S</kbd>，<kbd>D</kbd> 或 <kbd>Delete</kbd> |
| 撤销，重做 | <kbd>Ctrl</kbd> + <kbd>Z</kbd>，<kbd>Ctrl</kbd> + <kbd>Y</kbd> |
| 导入素材，导入另一段录屏 | <kbd>Ctrl</kbd> + <kbd>I</kbd>，<kbd>Ctrl</kbd> + <kbd>Alt</kbd> + <kbd>I</kbd> |
| 显示或隐藏录制条 | <kbd>Ctrl</kbd> + <kbd>R</kbd> |
| 全屏预览 | <kbd>F11</kbd> |
| 查看和修改快捷键 | <kbd>Ctrl</kbd> + <kbd>/</kbd> |

「悬停扫视」默认关闭。在设置中开启后，鼠标经过时间线片段时会临时预览对应画面。按 <kbd>S</kbd> 分割时，以播放头所在的位置为准。

## 从源码构建

<details>
<summary>Windows x64 · Python 3.11 · Visual Studio C++ · Swift 6.4.4</summary>

安装 Git、Python 3.11 x64、Visual Studio 的「使用 C++ 的桌面开发」组件和 Windows 11 SDK。准备 Swift 6.4.4 x64 工具链，然后打开 **Developer PowerShell for VS**，使用 x64 开发环境。

仓库里的 `dogsc` 是固定版本的原版子模块，提供 RecorderCore 源码、图标、翻译和内置素材。`windows` 目录包含 Windows 客户端、原生桥接、测试和打包脚本。

```powershell
git -c core.autocrlf=false clone --recurse-submodules https://github.com/doiiaioiiiailphin-cmyk/DogSC-for-Windows.git
cd DogSC-for-Windows\windows
py -3.11 -m venv .venv
.\.venv\Scripts\Activate.ps1
python -m pip install -r requirements.txt
```

把下方示例路径换成同时包含 `bin`、`Platforms` 和 `Toolchains` 的 Swift 安装目录。若已把工具链放在 `windows\.build\swift\tool`，可以跳过第一行。

```powershell
$env:DOGSC_SWIFT_ROOT = 'C:\Swift'
.\capture\build.ps1
python -B -X utf8 tools\native_optics.py
python -B -X utf8 tools\native_core.py
python -B -X utf8 bootstrap.py
```

- 已经克隆主仓库但缺少原版文件时，在仓库根目录运行 `git -c core.autocrlf=false submodule update --init --recursive`。
- 本地语音识别需要模型。可在 `windows` 目录运行 `python -B -X utf8 tools\model.py` 下载并校验，或选择已有的[本地模型](windows/speech/README.md)。
- 生成便携版时，在同一环境运行 `.\Build.ps1 -UseBuiltCapture -Output release`。输出目录需要是新目录，缺少模型时脚本会联网下载。运行成品时请保留 `DogSC` 文件夹的完整内容。
- 生成安装包时，先安装 NSIS 3，再运行 `.\Build.ps1 -UseBuiltCapture -Installer -Output release`。

</details>

## 许可

感谢 [神烦老狗](https://github.com/laogou717) 开源 [DogSC](https://github.com/laogou717/dogsc)。本仓库保留原作者的 [MIT 许可与版权声明](LICENSE)。应用内「请原作者喝杯咖啡」使用原作者的赞赏码。

随附的 [Noto Sans SC](windows/fonts/OFL.txt)、[原版字体](https://github.com/laogou717/dogsc/blob/v0.4.5/Resources/Fonts/README.md)、[Swift 运行库](windows/native-core/Swift-LICENSE.txt) 和 [Zstandard](windows/recorder/opening/Zstandard-LICENSE.txt) 各自遵循相应许可。

[Code signing policy](docs/code-signing.md) · [隐私说明](docs/privacy.md)
