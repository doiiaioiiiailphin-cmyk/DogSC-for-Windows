# DogSC 录制前端

`windows` 为 Python import 根目录。主应用持有一个 QApplication 和一个 RecorderShell。请在主线程创建并调用。

```python
from recorder import RecorderShell

shell = RecorderShell(
    settings,          # QSettings，INI 文件
    resources,         # Path，包含 AppIconMaster.png
    recordings,        # Path，默认项目目录
    recent=recent,     # () -> list[Path]
    open_file=open_file,   # (Path | None) -> None，None 时打开文件选择
    completed=completed,   # (CaptureResult, list[float], float, bool) -> bool
    quit_app=quit_app,     # () -> None
    app_settings=app_settings,   # (page='editor') -> None，另支持 'ai' 和 'cache'
)
shell.appearance_changed.connect(refresh_theme_and_locale)
shell.start()
```

- `completed(result, markers, position, open_editor)` 在主线程执行。第二、三项以秒计。回调保存工程并按 open_editor 决定是否进入剪辑台。成功返回 True，失败返回 False 或抛出异常。失败时保留录制数据，允许重试。
- `show_home()`、`show_bar(editor_open=False)`、`toggle_bar(editor_open=True)`、`hide_bar()`、`show_settings()` 控制窗口。剪辑台上方的录制条可用 Esc 收起。
- `is_busy()` 检查是否处于录制相关操作中。收到应用退出请求时调用 `shutdown()`。返回 True 时主应用可退出。返回 False 时保留应用事件循环，等待录制流程保存完成后再次调用 quit_app。
- 界面设置键为 `ui/language`（zh、en）、`ui/theme`（system、light、dark）、`ui/reduced_motion`（布尔值）。默认值依次为 zh、system、False。
- `recorder/introduced=True` 跳过开场。测试时可另设 `recorder/show_guide=False`，直接打开录制条。原版默认参数为 HEVC、60 fps、原始尺寸、系统声音开启、麦克风与摄像头关闭，录完先回看。
- 录制时默认仅注册全局标记 Ctrl+Alt+M。被占用时本次录制依次尝试 Ctrl+Shift+F8 和 Ctrl+Alt+Shift+M，实际组合可查看「更多录制操作」中标记按钮的工具提示。用户在 INI 文件里显式配置的 recorder/key/start、stop、pause、marker 保留，空值表示禁用。录制结束后注销录制期的组合。
- 录制条获得焦点后，回车开始或结束录制，空格开始或暂停、恢复录制。倒计时可按回车跳过，按 Esc 取消。添加标记需处于录制状态，最短间隔 0.3 秒。
- 应用内 Ctrl+, 打开设置，Ctrl+0 进入首次使用引导，Ctrl+Q 请求退出。录入新快捷键和模态确认期间，由当前控件处理按键。
- 状态栏项目按最近使用顺序和修改时间补充，最多 8 项。默认项目目录为视频目录下的 DogSC/项目，导出目录为 DogSC/导出。旧版默认项目目录仍会参与最近项目查找。
- `show_home()`、`show_bar()` 默认由主应用选择。打开工程成功后调用 `shell.hide_bar()` 并设 `editor_open=True`，取消打开则保持原页。
- 从 windows 目录运行 `python tests/test_recorder.py --screenshots`，用离屏 Qt、自建测试视频和模拟设备覆盖录制交互，并生成 `docs/screenshots/home.png`、`recorder.png` 和 `review.png`。该测试不调用屏幕、麦克风或摄像头采集。
