# Windows 本地语音

## 便携目录

```text
DogSC.exe
_internal/speech/whisper_worker.py
DogSCSpeech/DogSCSpeech.exe
DogSCSpeech/_internal/…
models/faster-whisper-small/model.bin
models/faster-whisper-small/tokenizer.json
models/faster-whisper-small/config.json
models/faster-whisper-small/vocabulary.txt
```

主程序与推理进程使用各自的 PyInstaller 运行库。将 `windows/.build/speech/DogSCSpeech` 整个目录复制到主 EXE 旁边。单独分发模型目录，保持模型文件与其词表配套。支持主程序同级的 `models/<模型名>/`、`DogSCSpeech/models/<模型名>/`、现有 Hugging Face 缓存和手工选择的本地模型目录。识别过程中不请求网络和下载模型。

`pwsh -NoProfile -File windows/speech/build.ps1` 构建独立 worker。验证环境为 Windows x64、Python 3.11、PyInstaller 6.17、faster-whisper 1.2.1、CTranslate2 4.8.2、tokenizers 0.22.1、onnxruntime-directml 1.24.4、NumPy 2.2.6、PyAV 18.1。构建产物内含 CPU 推理、Silero VAD、音频解码和词级时间戳支持，约 217 MB。保留 `_internal/ctranslate2`、`_internal/onnxruntime/capi`、`_internal/faster_whisper/assets`、`_internal/av.libs`、`_internal/numpy.libs` 及附带的 Python、VC 运行库。主程序 spec 保留 `speech/whisper_worker.py`，供用户指定的已有 Python 环境调用。

便携版自动模式可在纯 CPU 环境执行 INT8 识别。可选 CUDA 运行库可由主机 PATH、CUDA_PATH/bin 或 `DogSCSpeech/gpu/bin` 提供，自动检测 GPU 失败时重试 CPU。电脑已配置外置 Python 和 CUDA 环境的用户也可继续选用原解释器。

未手选模型时，自动英文翻译优先使用已有的完整多语种 small，原文转录保留原先的模型选择。只翻译到英文。其他目标语言可导入译文 SRT/VTT。现有 large-v3-turbo 在本机能转录中文，翻译任务返回原文时程序保留原文并报告缺少英文译文。

## 调用

- `speech.local_action(project,cache_dir,settings_dict,command,params,progress,cancel)` 在助手工作线程执行。命令 `transcribe` 返回字幕，支持 `original`、`bilingual`、`english`。命令 `silences` 返回静音区间，由文档层提交剪辑。
- `speech.voiceover(parent,project,position,settings,cache_dir)` 在用户点击录音后使用麦克风。有效旁白文件保存在 `cache_dir/voiceover`，编辑器负责加入时间线。
- `speech.paint_voiceover(painter,timeline,rect,voiceover)` 根据可见轨道区域绘制录制中的波形，每秒采样 100 个峰值。
- `speech.analysis.analyze(project, cache_dir, settings_dict, name, params, cancel)` 在工作线程运行。配置接受带或不带 `speech/` 的 model、python、language、device、vad、reuse。解释器和模型只取编辑器设置。可选 `speechInput` 为 narration、recording。前者逐段优先使用启用的麦克风，后者同时使用源录制的输出声音。均包含后录旁白，排除背景音乐和合成音效。

MCP 的 `audio_transcribe`、`audio_analyze_edits`、`audio_preview_cuts` 只读。两种字幕操作 `subtitles_set_from_words`、`subtitles_align_to_speech` 返回 cues。`timeline_cut` 返回 ranges。调用方在检查 revision 后执行一次编辑。使用词、停顿或停顿组剪辑必须携带同一个 analysisId。来源、文件版本、剪辑时钟、音量或语音模式变化后重新分析。结果仅在内存保留，临时 PCM 混音在任务结束后回收。

## 复测

```powershell
python -B -X utf8 -m unittest discover -s windows/tests -p "test_speech*.py" -v
python -B -X utf8 windows/tests/test_speech_visual.py --screenshots
python -B -X utf8 windows/tests/test_speech_offline.py --local-sapi --portable --small
```

单元测试仅使用合成音轨、虚拟输入、离屏对话框和自建动画。集成命令使用 Windows 中文 SAPI 直接生成临时语音文件，需要 pywin32、已构建的独立 worker 和 `windows/.build/models/faster-whisper-small`。仅在测试进程中隔离系统 Python、FFmpeg 和 CUDA 的搜索路径。实测 CPU 双语处理约 10.7 秒，中文转录和英文第二行均有有效文本与时间戳。
