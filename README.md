# Alpha Movie

**一站式 AI 短片生成基础设施** · 从剧本、分镜和取材计划，到逐帧审片、开场试剪和观众反馈。

Alpha Movie 用一份 JSON 分镜串起制作流程。剪辑按帧记录，生成按连续动作计费。两镜可以共用一次取材，一个镜头也可以拆成表演、独录对白和本地合成。改动时能看出哪些画面需要重拍，哪些只要重排字幕或改一层数字。

当前版本提供 Python 命令行工具、可离线打开的审片与盲测页面，以及 11 份可选的[创作指南](CLAUDE.md)。生成端先支持导出 Google Flow 的 `gflow` 命令。提交、选片和发布由创作者决定。

## 跑通一部 12 秒短片的计划

需要 **Python 3.11+**。以下命令只用标准库，无需模型、账号、素材或网络。

```sh
git clone https://github.com/vimday/alpha-movie.git
cd alpha-movie
board=examples/elevator/storyboard.json

python3 tools/cinema_rehearsal.py "$board"
python3 tools/cinema_plan.py "$board"
python3 tools/sb2gflow.py "$board" --stage previs --shots S03
```

[《十七楼的快递》](examples/elevator/script.md)里，电梯到了，门外却没人。快递员把箱子往外推，又收回来。打开[分镜](examples/elevator/storyboard.json)，可以看到一个连续动作如何分给两个镜头。

| 镜号 | 画面与声音 | 取材安排 |
| --- | --- | --- |
| S01 | 楼层灯停在 17 | 生成 4 秒底片，本地合成数字 |
| S02、S03 | 门开，快递员收回箱子，说出第一句 | 共用一条 6 秒素材，保留同期对白 |
| S04 | 快递员捏皱箱角，对讲机里有人说话 | 生成 4 秒反应，另录画外音 |
| S05、S06 | 再看楼层灯，黑场中响起签收提示 | 复用 S01 的后两秒，本地处理声音 |

围读应得到 **6 镜、288 帧、2 句对白**。计划只需 3 条生成素材，共 14 秒。按[示例费率](tools/flow_rates.py)估算，720p 一轮为 42 点。最后一条命令只打印 S03 所在的整条素材的预演命令，**不会执行或扣费**。实际费用以提交前的报价为准。

## 选择工作入口

| 任务 | 工具 | 产物 |
| --- | --- | --- |
| 写剧本、准备拍摄 | [围读](tools/cinema_rehearsal.py) · [取材计划](tools/cinema_plan.py) | 台词与时间轴核对、SRT、分工和估算 |
| 导出生成命令 | [sb2gflow](tools/sb2gflow.py) | 文生视频、首帧或参考图命令预览 |
| 做画内屏显、替换局部镜头 | [屏幕合成](tools/screen-composite.py) · [补拍映射](tools/cinema_inserts.py) | 透视合成图、保留原时长的替换镜表 |
| 看样片、定位卡顿 | [逐帧审片](tools/cinema_review.py) · [运动检查](tools/check_motion.py) | 单文件 HTML、带版本校验的批注、局部帧差 |
| 复听接话、收短停顿 | [对白剪辑与审片](docs/finecut.md) · [节奏表](tools/dialogue_timing.py) · [音频](tools/dialogue_audio.py) | 帧映射、保音高混音、新旧对白对照小样 |
| 逐镜比较两版成片 | [复剪](tools/cinema_finecut.py) · [逐镜测量](tools/shot_evidence.py) · [离线对照](tools/finecut_review.py) | A/B 播放器、五帧联系表、OTIO、EDL |
| 从横版剪竖版 | [竖版剪辑](tools/cinema_short.py) | 单画面或上下分屏、逐镜字幕位置、封面与质检报告 |
| 比较两版开场 | [开场试剪](tools/cut-hooks.py) · [线下盲测](tools/screen_openings.py) | 共用声音和正片的多版剪辑、匿名答卷 |
| 选题和复盘 | [audience](tools/audience.py) | 同作者基线、按轮配对的发布数据分析 |

按[分镜与后期手册](docs/hybrid-production.md)建自己的片目。只想试一个镜头，可以从[精简模板](templates/storyboard.template.json)开始。已有母版可以直接看[试剪与复盘手册](docs/audience-loop.md)。

## 建一个本地片目

```sh
mkdir -p productions
cp -R examples/elevator productions/my-film
cp templates/shot-log.template.md productions/my-film/shot-log.md
python3 tools/cinema_rehearsal.py productions/my-film/storyboard.json \
  --srt productions/my-film/rehearsal.srt
```

真实的剧本、提示词、授权、音视频、报表与审片页都留在 `productions/`，整个目录默认忽略。单片审片和盲测 HTML 内嵌完整视频，分享前按原片处理。双版本审片页用相对路径读取两部 MP4，移动时保留原目录结构。仓库只附虚构文本样例和模拟数据。

## 开发与测试

```sh
python3 -m unittest discover -s tests -v
```

媒体测试需要 `ffmpeg` 和 `ffprobe`，编码需要 libx264、AAC。完整测试还需 NumPy、SciPy 和 Pillow。测试在临时目录生成测试信号，缺少媒体依赖时会跳过对应测试。详见[参与开发](CONTRIBUTING.md)。

## 接下来的方向

- 让同一份取材计划能交给不同的视频、语音和音乐生成工具。
- 用素材清单串起任务状态、预算、失败恢复和每次采用的版本。
- 从剪辑表自动组装粗剪，再按横竖画幅分别完成字幕、混音和交付。

## License

[MIT](LICENSE) © 2026 vimday
