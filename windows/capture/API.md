# DogSC Windows 采集接口

从 `windows` 作为导入根目录。打包时把编译后的 `capture/DogCapture.dll` 放到 `capture/` 中。构建执行 `pwsh -NoProfile -File windows/capture/build.ps1`。

```python
from pathlib import Path
from capture import (
    CaptureConfig, Recorder, list_displays, list_windows,
    list_microphones, list_cameras, exclude_from_capture,
)

# 录制条、菜单、悬浮窗、提词器均须在拿到原生窗口句柄后单独设置。
excluded = exclude_from_capture(int(widget.winId()), True)
device = list_displays()[0]
recorder = Recorder(CaptureConfig(
    folder=Path("Demo.dogscproject"),  # 新建项目目录
    mode="display", target_id=device.id, region=None, fps=30,
    display_name=device.display_name, display_rect=device.rect,
    system_audio=False, microphone=None, camera=None, cursor=True,
    quality="high",
))
recorder.start()   # 在线程中调用
recorder.pause()
recorder.resume()
result = recorder.stop()  # 在线程中调用
```

- `list_displays()`、`list_windows()`、`list_microphones()`、`list_cameras()` 返回设备列表，各项具备 `.id: str`、`.name: str`、`.rect: tuple[int, int, int, int]` 和 `.primary: bool`。设备列表刷新后以 id 匹配，窗口及屏幕 id 在机器重启、显示拓扑调整后可能失效，开始前重新校验。枚举不打开摄像头和麦克风。
- `mode="display"` 使用所选屏幕，空 id 自动选择主屏。窗口 `mode="window"` 需要具体窗口 id。区域 `mode="region"` 的 `region=(x,y,width,height)` 和设备 rect 均为虚拟桌面的**物理像素**，左上角可以为负数。区域必须在单块屏幕上。高 DPI 时将相对屏幕的 Qt 逻辑位置乘以该屏幕比例，再加设备物理原点。
- 选定屏幕或区域时同时传入 `Device.id`、`Device.display_name` 和 `Device.rect`，对应 `target_id`、`display_name` 和 `display_rect`。启动前、恢复时和写入帧前会核对该屏幕的 Win32 名称和物理边界。若显示器断开、编号复用或移动到其他位置，录制会停止。调用 `stop()` 取回中断前的有效片段。未指定屏幕的旧调用可继续使用默认参数。
- 录制窗口时将用户选中的 `Device.pid` 传给 `CaptureConfig(window_pid=...)`。在预检、WGC 绑定前后、启动和逐帧读取时核对窗口所属进程。若预检时窗口已关闭、最小化或窗口句柄被不同进程复用，则拒绝开始。指定了进程时必须使用含 `dc_window_open_confirmed` 的采集组件。旧接口 `dc_screen_open` 保留，默认值 `0` 仅从原生打开时起核验窗口所属进程。
- `confirmed_window(hwnd, pid)` 只核验已确认的窗口，返回 `(Device, 应用名)` 或 `None`。应用名取所属进程的可执行文件主名，无法读取名称时为空字符串。不会保存进程路径。倒计时取消或预检失败后，配置层可继续使用该窗口，切换来源、关闭配置或完成录制后丢弃。未确认窗口时，“所选窗口 App”禁用。
- `confirmed_window_icon(hwnd, pid, decode)` 仅在选窗锁定后复制该类注册图标，解码前后核对所属进程。回调接收借用的 HICON，返回独立图像。窗口失效或无类图标时用原版通用窗口图标。
- 摄像头单录时用 `mode="camera"`，主设备填 `target_id`。人像叠加用 `camera`。摄像头和麦克风选项设为 `None` 表示关闭，空字符串表示默认，字符串 id 代表指定设备。
- `fps=30|60`，`quality="standard"|"high"|"lossless"`，`cursor=True` 表示单独记录指针事件，屏幕轨始终不烧入光标。每次录制新建 Recorder。开始、停止调用会等待设备启动及容器封尾，在工作线程执行，其他方法及属性供界面直接调用。
- `recorder.elapsed` 是扣除暂停后的秒数，`.state` 为 idle、starting、recording、paused、stopping、stopped、failed 之一。监视 `.error: str | None` 与 `.warnings: list[str]`。启动错误抛出异常。录制中若主源消失或存储失败，界面看到 error 后也应调用 stop 回收并尝试保留已录项目。
- `result.screen` 为主视频绝对路径，`.pointer`、`.system_audio`、`.microphone`、`.camera` 为绝对路径或 None，`.duration` 单位秒，`.width`、`.height`、`.fps` 为实际输出尺寸和帧率，`.warnings` 为诊断信息列表。由工程层负责写入 project.json。

## 设备与进阶选项

- `mode="device"` 对应 Windows 可见的外部采集卡，须传 `list_cameras()` 的 id。主视频为 `media/device-0001.mov`。iPhone、iPad 需通过 Windows 可识别的视频输入提供画面。此模式下 `system_audio=True` 只录制视频源所在物理设备容器的唯一 WASAPI 输入，保存到 `media/system.m4a`。该输入必须与用户单独选择的麦克风不同。容器未知、整机共享、匹配缺失或歧义时，在打开音视频设备前拒绝启动。用户可关闭设备声音，单独选音频输入。
- 屏幕、窗口和区域使用 WGC。保持系统录制提示，应用自身的所有浮窗都应分别设置 `exclude_from_capture`。隐藏窗口、受保护内容和独占全屏游戏由 Windows 决定可用性。窗口缩放时保持首帧画布尺寸，按纵横比居中，独立指针坐标随内容区域变化。
- 在设备模式以外，`audio_scope="all"` 使用系统默认播放设备的 WASAPI 回录。`mode="window", audio_scope="window"` 仅采集所选进程树（需 Windows 11）。若打开失败，拒绝启动该次录制。麦克风和系统声音分别保存在 `media/microphone.m4a` 与 `media/system.m4a`。音频和视频、鼠标基于同一 QPC 时钟，暂停时累积的音频包按时间裁切。
- `codec="h264"|"hevc"|"prores"`，`resolution="native"|"4k"|"1080p"`。H.264 默认最高 4096×2304 或其纵向尺寸，HEVC 与 ProRes 422 原始模式保持原尺寸。H.264 与 HEVC 尝试 NVENC、QSV、AMF，再回退到 CPU。可用 `bitrate=16000000` 明确指定 16 Mbps，默认自动质量。H.264 与 HEVC 主屏幕轨为 `media/screen-0001.mp4`，ProRes 422 为 `media/screen-0001.mov`。
- `camera_resolution=None` 为自动档。显式传入如 `(1920,1080)` 时，摄像头模式优先匹配设备提供的同画质格式，横竖方向共用一个选项。已选格式无法解码时按分辨率、比例和帧率匹配可用格式。`camera_mirror=False`、`camera_beauty=0.0`、`camera_whitening=0.0` 为人像镜像、磨皮和亮肤。两个滑块范围均为 0..1。人像轨为 `media/camera-0001.mov`。录制中调用 `recorder.camera_frame()` 获得已处理 RGB uint8 数组 H×W×3，首次调用或无设备返回 None。使用同一设备流。
- 人像叠加和仅摄像头模式都保留原始视频。前者存于 CaptureResult.camera，后者以 CaptureResult.source_kind="camera" 标识主轨 CaptureResult.screen。镜像、磨皮和美白参数通过 CaptureResult 和恢复清单传递，回看、编辑器和导出各自在呈现时应用一次。旧清单缺少 sourceKind 时按普通主轨回放。
- 录制和暂停时，recorder.live_measurement 返回 (有效录制秒数, 主轨累计写入帧数, 主轨累计明确丢弃帧数)，其他状态返回 None。桌面静止、补帧和独立摄像头或音频轨道的状态不会增加丢弃计数。录制条将快照交给上游 RecordingQualityWarningMonitor。
- 仅在用户已明确开启摄像头或麦克风时，分别调用 `CameraPreview(device_id="", resolution=None, mirror=False, beauty=0., whitening=0.)` 和 `MicMeter(device_id="")`。预览执行 `.start()` 后异步开设备，通过 `.frame()` 取 RGB 图像、`.mic_level` 取峰值、`.error` 检查错误。更换设备、关闭预览、开始正式录制前调用 `.stop()`。正式录制用 `recorder.mic_level`、`recorder.system_level` 监视音量，均为 0..1。
- `CameraPreview.available_resolutions` 只从已开启预览的同一读取器取得格式，返回按面积、长边降序排列的 `(长边, 短边)` 元组序列。格式未就绪时为空元组。`.runtime_format` 是实际方向的 `(宽, 高, FPS)`，无有效样本时为 None。前 7 帧有时长时按时长换算，之后按最近至多 31 帧的主机时钟统计。分辨率变化立即刷新，同尺寸下间隔至少 1 秒且变化至少 0.5 FPS 时更新。

## 仅在录制输出中隐藏桌面内容

屏幕与区域模式支持 `CaptureConfig(hide_desktop=True, hide_taskbar=True, ...)`。两个开关独立，默认均关闭。应用可通过 `capture.supports_desktop_filter()` 检查 DLL 接口版本。当前桌面能否安全定位在开始录制时校验。录制或暂停中调用 `recorder.set_desktop_filter(hide_desktop=True, hide_taskbar=False)` 可提交下一帧所需的两个值。返回 `False` 时当前模式或状态不支持该操作。

Windows 的[窗口排除接口](https://learn.microsoft.com/en-us/windows/win32/api/winuser/nf-winuser-setwindowdisplayaffinity)要求窗口属于调用进程。录制器自身的窗口走该接口。对 Explorer 的桌面和任务栏，录制器只在用户启用时查询窗口位置、遮挡顺序和图标项数，通过 [UI Automation 的属性缓存](https://learn.microsoft.com/en-us/windows/win32/api/uiautomationclient/nf-uiautomationclient-iuiautomationelement-findallbuildcache)取得图标矩形。没有读取图标名称、文件路径或壁纸文件，也不会改动系统设置、移动窗口或额外采集画面。

录制器在所选范围的 BGRA 帧中保留已确认不透明的前景窗口，只用本帧可见桌面的相邻像素填充目标区域。如果区域内没有可用的桌面像素，则填充不透明黑色。复杂壁纸会出现色块，原有遮挡下的内容不作还原。窗口移动时，受影响的帧会等待新画面。若无法定位、前景存在无法确认的透明区域或布局持续不稳定超过 2.5 秒，录制器会拒绝开始或停止写入，错误经 `CaptureError` 或 `recorder.error` 反馈。调用 `stop()` 尝试收回已安全录制的部分。

## 封尾与恢复

中央时钟和各轨在所有来源、编码器都准备就绪后一起启动。各轨使用可恢复的分片容器，正常停止时转为常规 MP4/MOV 索引。恢复清单位于 `recovery/manifest.json`，含 screenFile、tracks、state、targetFrameRate、实际编码器和丢帧数等。若开机或崩溃后只剩录制目录，调用 `capture.recover_recording(folder)` 只读验证并返回可用轨道，再由项目层建立工程。仅对已停止录制的本地目录调用。若取不到完整首帧，抛出 CaptureError 并保留原文件。

初始清单在启动采集线程前写明本次启用的全部轨道。恢复时如有 tracks 字段，仅打开明确列出的可选轨道。只有旧清单缺少该字段时，才按约定文件名查找。主画面可读而附加轨道损坏时，保留可用的画面和分轨并返回警告。清单更新失败会保留上次成功写入的版本，后续仍会重试。

`events/pointer.jsonl` 使用上游的 time、kind、location、modifiers、cursorAssetID 与可选 isDragging 字段，位置是从左上角起算的 0..1 归一化值。只采样录制区域内的鼠标和左右键，退出区域写一次隐藏事件。键盘文本、剪贴板和外部坐标不读写。

## 构建与验证

在 Windows x64 上用 Visual Studio C++ 桌面工具、Windows 11 SDK 10.0.26100 和 C++20 编译。DLL 使用静态 CRT，直接导入 Windows 自带的 D3D11、Media Foundation、MMDevAPI、配置管理器、WinRT、User32、OLE 等系统组件。Windows N 版需具备媒体功能包。运行时使用 Python 3.11、PyAV 18、NumPy 和 OpenCV。打包保留 `capture/DogCapture.dll` 及 PyAV 自带 FFmpeg DLL，按 PyInstaller hook 收集 `av.libs`。原生组件不启动 FFmpeg 命令行。源目录内的 .build 只用于临时构建和测试。

```powershell
pwsh -File windows/capture/build.ps1
pwsh -File windows/tests/test_capture_desktop_native.ps1
python -B -m unittest discover -s windows/tests -p "test_capture_desktop.py" -v
python -B -m unittest discover -s windows/tests -p "test_capture*.py" -v
python -B windows/tests/test_capture_window.py --own-window
python -B windows/tests/test_capture_window.py --own-window --soak
python -B windows/tests/test_capture_hd.py --own-window
python -B windows/tests/test_capture_hd.py --own-window --fhd
python -B windows/tests/test_capture_hd.py --own-window --fhd --soak
```

桌面过滤测试只使用合成像素和测试进程自建的隐藏 Win32 列表。原生测试用替身提供窗口顺序和显示器范围，不枚举真实桌面。图形测试只录制自己创建的窗口，关闭指针、摄像头和全部音频。HD 测试另需 psutil，仅用于读取测试进程资源计数。FHD 模式将该测试进程 PATH 限制在 Windows 系统目录，检查无 ffmpeg.exe 或 ffprobe.exe。

本机 H.264 NVENC 录制 1920×1080 自建动画，30/60 fps 各两轮，分别解码 151 和 301 帧。60 fps 四次暂停长测净时长 64.091949 秒，视频文件 64.100 秒，完整解码 3846 帧，3833 个不同画面编号，暂停期间的红色画面未出现。画面绘制时间与输出时间戳差中位 12.88 毫秒，P95 为 20.76 毫秒。八组 SDR 色块 RGB 平均绝对误差 0.96，最大 2。实际更新率受硬件、内容与显示器刷新率影响。

长测期间句柄 752 至 749，停止后所有 Recorder 工作线程退出。四次连续启停测试中，进程句柄数在首次预热后为 546、551、556、561。隔离测试可在 WGC 和跨线程 NVENC 初始化中复现增长，进程退出时释放。采集卡和麦克风以合成 400 Hz、800 Hz 独立分轨测试，实际外接硬件和驱动需另行验证。

