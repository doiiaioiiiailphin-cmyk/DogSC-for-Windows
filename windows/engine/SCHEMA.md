# 编辑器与渲染器的数据约定

工程用普通 Python dict。所有时间都是以秒为单位的浮点数，区间左闭右开。媒体路径为本地绝对路径，输入文件只读。输出文件名必须尚不存在。颜色使用 #RRGGBB。项目中未写入的样式值由 [style.py](style.py) 的 DEFAULT_STYLE 定义。片段样式只需保存相对全局样式的改动。

## 接口

- Renderer(project).render(t, width, height) 返回独立的 uint8 H×W×3 BGR 数组。每个渲染线程使用自己的 Renderer。可直接修改原字典或用 update(project) 换一个字典，用完调用 close()。
- build_audio(project, path, start=0, end=None, cancel=None) 创建 48 kHz 双声道 PCM16 WAV。即使没有音源，也生成等长的静音文件。
- export_video(project, path, *, width, height, fps, codec, quality, start=0, end=None, progress=None, cancel=None) 创建 MP4 或 M4A。codec 取 h264、hevc、av1 或 aac，quality 取 low、medium、high、max。4:2:0 视频宽高均须为正偶数。end 默认取项目时长。progress(float) 取 0 到 1，cancel() 返回 True 触发 ExportCancelled，其他错误转成 EngineError。

## 工程

- duration 为项目总时长。width、height 和 fps 为建议输出规格。
- clips 为顺序排列的主轨。每段有 id、path、start、duration、in、speed、volume、muted、crop 和 style。path 为空表示黑场。源时刻为 in + (t - start) × speed，speed 为 0 时定格并静音。crop 为 [左, 上, 宽, 高]，以素材原始画面归一化。pointer、system_audio、microphone、camera 可分别指向独立指针 JSONL、系统音频、麦克风、摄像头视频。无独立系统音频时使用主文件内的声音。定格不会复读静音前的声音。
- style 为全局样式，片段 style 同名字段优先。
- clips 每段可提供 offsets 字典，为 camera、microphone、pointer、system_audio 分别加上以秒计的源时间偏移，正值表示同一视频时刻读取更靠后的辅助轨道。
- sync 为可选的分轨时钟字典，每个角色接受原版 startOffset、sourceStartTime、sourceTimeScale、sourceEndTime 和按 sourceTime 排序的 syncAnchors。曲线在锚点间线性插值。修改 offsets 后仍保留原先的时钟速率和锚点。
- effects 按画面从底到顶排列，每项有 id、type、start、duration。x、y 是画布上的中心坐标，w、h 是外框的宽高，各自相对画布宽高归一化，原点在左上角。zoom 的 x、y 例外，表示原始素材上的焦点。opacity 取 0 到 1。fade_in、fade_out 是渐进、渐出秒数。
- markers 为非破坏性标记，不绘入成片。时间线选择、辅助线和监听音量也不进入导出。
- camera_motion 和 screen_effects 是独立轨道，均接受数组。每项有 id、start、duration，时间跟随工程时钟。可用 hidden=true 或 enabled=false 临时关闭该项。进行素材裁剪、分割和变速时由编辑器调整相交的工程区间。

## 相机动作与画面效果

- 相机动作的 shape 可选 circle、square、horizontal、vertical、original、fullscreen。x、y 是扣除安全边距与相机框尺寸后可移动区域内的位置，size 是相机高度相对画布短边的比例，roundness 与 opacity 范围 0..1。group_id 可用于关联同组动作。
- transition 和 exit_transition 表示进入、退出的秒数，均包含在 duration 内。退出为 0 时保持目标状态，下一段从该状态开始。enter_progress 和 exit_progress 表示裁切后保留的过渡起始进度，范围 0..1。easing 支持 smooth、linear、quadratic、quintic 和 spring。
- 画面效果仅覆盖显式指定的组。vignette 控制暗角，focus 控制景深，focus_angle 可选 -90..90 度，省略时自动确定方向。texture 支持 none、crt、vhs、fisheye、film、macro、prism，texture_strength 控制纹理强度，scanline 控制扫描线。所有强度都在 0..1 内。全局样式可用 lens_scope 指定 whole 或 shotsOnly。相机和贴纸保持独立。

```json
{
  "camera_motion": [
    {"id":"2CF462DA-B8E4-4641-BD34-EC905C1ED951","start":1,"duration":2.5,"transition":0.5,"exit_transition":0.4,"easing":"smooth","shape":"circle","x":0.92,"y":0.4,"size":0.29,"roundness":0.5,"opacity":1}
  ],
  "screen_effects": [
    {"id":"26CFC15D-D61E-4DFC-90F3-AD8A7A592044","start":1,"duration":2,"vignette":0.42,"focus":0.55,"focus_angle":-18,"texture":"crt","texture_strength":0.6,"scanline":0.5}
  ]
}
```

## 样式

| 字段 | 约定 |
| --- | --- |
| background | pattern、gradient、solid、image、video、blur、none。image 字段为背景图片或视频路径。none 在 MP4 中填充黑色 |
| pattern | obsidianGrid、engineeringWhiteGrid、midnightDots、architecturalDots、isometricMesh、cyberDriftGrid、starfieldDots、auroraFluid |
| color、color2、angle | 纯色取 color，渐变从 color 到 color2，angle 是顺时针角度 |
| pattern_scale、pattern_opacity、background_blur | 图案密度倍率、强度、背景模糊半径 |
| padding、x、y、scale | 每边距为画布短边的百分数 0..48，默认约 9.26 即 1080p 的 100 像素。x、y 控制画布位置，scale 为素材倍率 |
| shadow、radius、border、border_color | 阴影强度 0..1、圆角半径、描边宽度、描边颜色。未注明单位的画面距离均以短边 1080 为基准 |
| screen_visible | 布尔值，关闭后保留背景、相机和叠加层，屏幕和附着光标隐藏 |
| opening、opening_duration、opening_headline | 开场 none、spotlight、triptych、headline、focusIn、rise3D、orbit3D、sideSlide、light3D、converge，时长秒数与标题 |
| motion_blur、vignette | 运镜动态模糊与暗角强度，范围 0..1 |
| frame | none、mac、macDark、browser、browserDark、phone、tablet，支持原版 windowLight、windowDark、browserLight、browserDark、devicePhone、deviceTablet 及横竖屏设备变体 |
| frame_title、frame_address、frame_scale、toolbar_scale | 标题、浏览器地址、外框及工具栏倍率 |
| fit、rotation、mirror | contain、cover、stretch，顺时针旋转度数（建议 90 倍数），水平镜像开关 |
| cursor、cursor_size、cursor_smoothing | system、arrow、dot、cross、none，尺寸倍率 0.25..6，平滑度 0..1 |
| cursor_idle、cursor_press、cursor_tilt | 静止隐藏延迟秒数（0 为关闭）、点击下压开关、移动倾斜强度 |
| click、click_color、click_opacity、click_scale | ring、glow、pulse、burst、none，点击反馈的颜色、透明度和尺寸倍率 |
| camera_visible、camera_shape、camera_mirror | 是否显示，circle、rounded、rectangle，镜像开关 |
| camera_x、camera_y、camera_w、camera_h | 相机中心与尺寸，以画布归一化，圆形以短边为直径并限制在画布内 |
| camera_border、camera_shadow、camera_radius | 描边宽度、阴影强度、圆角相对相机短边比例 |
| camera_zoom、camera_scale、camera_focus_x、camera_focus_y、camera_beauty | 主画面放大时的相机倍率、蒙版内放大倍率、蒙版内焦点、美颜强度 0..1 |
| camera_whitening、camera_fullscreen、camera_behind、camera_crop | 独立亮肤强度 0..1、全屏、摄像头位于贴纸后方、相机原画裁切 [x,y,w,h] |
| volume、system_volume、mic_volume、camera_volume | 主轨总增益、系统音、麦克风、摄像头独立音轨各自的线性增益 0..3。另有 system_muted 和 mic_muted |
| match_loudness | 试听和导出采用 48 kHz 双级 K 加权及门控，目标 -16 LUFS。单独录制的系统声最多提升 24 dB，有同组麦克风人声时取消系统声提升。人声及最终混音最多提升 14 dB，峰值上限 -1.5 dBFS。静音与短促点击不自动提响 |
| click_sounds、typing_sounds、motion_sounds | 独立布尔开关，默认关闭。触发时刻来自指针 JSONL 中的点击、typing 活动，以及运镜轨的推进和退出。不会读取系统键盘 |
| click_sound、typing_sound、motion_sound | 依次可选 quiet/crisp/trackpad、felt/walnut/laptop/typewriter、bass/original。相应的 click_volume、typing_volume、motion_volume 取 0..1 |

## 效果

| type | 专有参数 |
| --- | --- |
| zoom | scale 放大倍数，transition 为每端过渡秒数，exit_transition 单独指定退出秒数，0 表示直接接续相邻下段运镜。pace 取 hold、push、pull，easing 可选 smooth、linear、spring、easeInOut。x/y 为原始素材焦点，可用 follow 跟随指针 |
| tilt | pitch、yaw、roll 分别为绕 X/Y/Z 旋转度数，perspective 范围 0..2，scale 为倍率，transition 为每端秒数 |
| blur | radius 模糊像素半径，shape 为 rectangle、rounded 或 circle，mode 可选 blur、pixelate。space=source 时使用源画面坐标，跟随裁切、变焦和透视 |
| spotlight | opacity 为周围压暗程度，shape 同 blur |
| subtitle、text、key | text、second 双语内容，second_visible 控制第二行，font 字体家族，size 为字号，bold 开关，color 字色，outline 描边宽，outline_color 描边色，box 背景框不透明度，box_color 框色，align 取 left、center、right，animation 取 none、fade、rise、pop、typewriter |
| image、video | path、in、speed、volume、muted、fit、shape、radius、rotation、mirror、opacity、fade_in、fade_out。图片保留透明通道 |
| audio | path、in、speed、volume、muted、fade_in、fade_out、loop。audio_kind 为 music、effect 或 voiceover，也兼容旧字段 kind。duck 启用时在字幕和有声旁白区间将音乐压至 30%，过渡各 0.25 秒 |
| motion | 已渲染的透明素材 path 走画中画通路，无路径时使用 text 和 entrance。HTML 渲染器需提供预渲染素材 |

图像、视频和动效层支持 crop、content_scale、focus_x、focus_y、loop 和 layer。camera_mode 可选 original、hidden、behind 或 inset。border 和 border_color 控制描边，shadow、shadow_radius、shadow_x、shadow_y 控制阴影。backdrop_blur、blur_camera、hide_camera、hide_screen 控制画布与相机。动画使用 animation、exit_animation、enter_duration、exit_duration，支持 none、fade、pop、rise、slideLeft、slideRight、slideUp、slideDown 和四个对角方向。

## 分段缓存

宿主在运行时传入 project['_cache']，其中 root 是本机可信绝对目录，project_id 是工程标识，enabled 控制启用，limit_gb 默认 6。读取外来工程时忽略其中的缓存目录配置。预览与导出缓存相互独立。

- preview_spec(project) 返回长边 960 的偶数宽高与最高 30 fps 的帧率。
- prepare_preview(project, ranges=None, *, width=None, height=None, fps=None, progress=None, cancel=None) 准备与指定区间相交的半秒预览块。ranges 接受 (起始秒, 截止秒) 列表，省略时处理整片。
- preview_ranges(project) 返回经过校验的连续预览区间。Renderer.preview(t, width, height, fps=None) 在规格和输入均匹配时读取预览，否则即时合成。
- export_video 支持额外的 cache_progress 回调，提供已复用帧数占本次导出总帧数的比例。原画按两秒独立编码，音频在导出时重新混合。取消时保留已校验的完整块。
- cache_usage(project) 按字节返回 total、project、others、preview、export、limit。clear_cache(project, scope="others", ranges=None) 返回清理的字节数，可选范围为 all、others、project、preview、export。清理仅涉及本引擎在专属目录中生成的文件。

