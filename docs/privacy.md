# DogSC for Windows 隐私说明

本说明适用于本仓库发布的 Windows 移植版。

## 录制和本地文件

DogSC 在本机处理录制、剪辑、语音识别和导出。根据你选择的功能，预览或录制时会使用屏幕、窗口、摄像头、麦克风或系统声音。工程还可能包含光标位置、点击记录、字幕和素材路径。

默认工程和导出目录位于 Windows「视频」下的 `DogSC` 文件夹。偏好设置、最近项目记录、日志等默认保存在 `%LOCALAPPDATA%\DogSC-Windows`。卸载程序会保留个人文件和设置。需要清除时，退出应用，备份要保留的工程，再删除对应文件。若选择了同步目录，文件还会按你的同步服务配置处理。

## 联网功能

- **检查更新**　手动检查或启用自动检查后，应用会请求 GitHub 的发布信息。v0.4.3 查询原版仓库，自动检查默认关闭。打开仓库、反馈或下载链接时，浏览器会访问对应网站。参见 [GitHub 隐私声明](https://docs.github.com/en/site-policy/privacy-policies/github-general-privacy-statement)。
- **外部助手**　选用外部助手时，请先查看发送确认框。发送内容可包括你的指令、工程摘要、对话记录和所选附件。你连接的 MCP 客户端还可按其工具权限读取工程信息、请求预览帧或执行剪辑操作。外部工具可能将这些内容发送到你配置的服务。使用前请查阅相应服务的隐私政策，例如 [OpenAI](https://openai.com/policies/privacy-policy/)、[Anthropic](https://www.anthropic.com/legal/privacy) 或 [Google](https://policies.google.com/privacy)。
- **助手管理**　查询版本、安装或更新助手时，可能访问 [npm](https://docs.npmjs.com/policies/privacy/) 或相应工具的服务。联网请求会向服务方提供 IP 地址等连接信息。

内置离线字幕识别无需连接外部助手。反馈问题时，请先移除截图、日志和工程中的私人信息。[GitHub Issues](https://github.com/doiiaioiiiailphin-cmyk/DogSC-for-Windows/issues) 对公众可见。

## Privacy summary

Recording, editing, bundled speech recognition and export run locally. Projects may include screen and camera footage, audio, cursor events, captions and file paths. Uninstalling the app preserves projects and preferences. Optional update checks contact GitHub. Managing external assistants may contact npm or the selected provider. When you send a request to an external assistant or connect an MCP client, the selected tool may process project information, conversation history, attachments or preview frames under its own privacy policy. Review the data and permissions before sharing.
