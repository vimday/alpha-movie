# 参与开发

请用能公开复现的小例子描述问题。说明运行命令、预期行为、实际输出、Python 和 FFmpeg 版本。尽量用虚构文本或测试信号复现，不附真实影片、账号、项目编号、后台截图和内嵌影片的 HTML。

## 开发环境

使用 Python 3.11 或更新版本。剪辑表和对白节奏检查只用标准库。媒体测试需要带 libx264 和 AAC 的 FFmpeg 以及 ffprobe。屏幕合成需要 NumPy，音频变速另需 SciPy，字幕、封面和对照小样用 Pillow。Linux 可安装 `fonts-dejavu-core` 做英文渲染测试，中文渲染建议加装 `fonts-noto-cjk`。播放器交互测试使用 Node.js 22。

```sh
python3 -m venv .venv
. .venv/bin/activate
python3 -m pip install numpy scipy "Pillow>=10.1"
python3 -m unittest discover -s tests -v
```

## 提交前检查

1. 改变分镜字段时，同步更新示例、文档和对应测试。时间轴从第 0 帧开始，区间不含出点。
2. 测试使用临时目录。模型调用与生成命令预览分开，测试不得依赖网络登录、付费点数或任何真实片目。
3. 运行 `git diff --cached --check` 和 `git diff --cached --stat`，检查所有新文件。审片 HTML 只提交带占位符的模板，勿用放映成品替换模板。
4. 提交可按本项目 MIT 协议发布的内容。保留引用来源，额外的第三方依赖请在变更说明中列出。
