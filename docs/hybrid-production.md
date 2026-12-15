# 一份分镜如何走到审片

从[示例剧本](../examples/elevator/script.md)和[逐帧分镜](../examples/elevator/storyboard.json)开始。下文命令从仓库根目录运行。示例的楼层显示窗需要精确的数字，演员的反应需要连续的时间，两件事交给不同的工具。

## 先核对对白和剪点

```sh
board=examples/elevator/storyboard.json
python3 tools/cinema_rehearsal.py "$board"
python3 tools/cinema_plan.py "$board" --shots S03,S04 --json
```

`source` 指向相对分镜文件的 UTF-8 剧本。每句对白独占一行，写成 `**角色**　台词`，角色名后是一个全角空格。围读工具对照每句的说话人、文字、顺序与时间。可用 `--srt` 指定新的字幕文件。

| 字段 | 含义与约束 |
| --- | --- |
| `fps`、`total_frames`、`target_duration_s` | 正整数帧率、总帧数和目标秒数。第 0 帧是首帧，区间包含入点，排除出点 |
| `shots[].edit` | `start_frame`、`end_frame`、`frames` 与 `duration_s` 一致。镜头首尾相接，覆盖全片 |
| `speaker`、`zh_sub`、`voice` | 无对白时前两项填空串，省略 `voice`。有对白时给出绝对帧区间，如 `[100, 148]`。单条对白轨允许跨越画面剪点，台词不能彼此重叠 |
| `record` | `同期` 时演员须在本镜造型表中。`独录` 时台词进入 `independent_audio`，生成听者画面时保留动作 |
| `action`、`video_prompt` | 前者只写能看见的动作。后者以该动作开头，有台词时用英文双引号括住原句，供围读核对。命令生成器按动作和同期台词组装提示词 |
| `production.looks`、`setups` | 顶层定义每套造型的角色和描述、每个机位的视线与照明。每镜用代号引用 |
| `production.matches`、`clocks` | 可核对镜组中某个角色的造型、相同机位或两个时钟的分钟差。画面是否真的连贯仍要人工审片 |

例如 S03 的画面在第 144 帧结束，声音延续到第 148 帧。如果把 S02 和 S03 的生成时长同时改成 4 秒，计划工具会发现末尾的 4 帧台词无处安放。

## 决定哪些镜头需要生成

每个镜头有自己的 `production.route`。用 `gflow` 生成表演，用 `hybrid` 生成后再合成，用 `reuse` 复用素材，用 `local` 指定全本地工作。后三种都要填 `post`。

- **连续表演**可以在相邻镜头填同一个 `unit`，机位、路线、造型和 `gen_duration_s` 必须一致。按镜号选中其中一镜会包含整条素材。示例中 `--shots S03` 会选中 `door-open`。
- **复用**要填 `source` 和源素材起始帧 `in_frame`。S05 用 S01 原素材的第 48 至 95 帧。复用和本地任务都填 `gen_duration_s: 0`。计划只记录所需区间，剪辑前还要核对实际素材的长度。
- **首帧**按取材单元指定。在顶层 `production` 中加入 `"first_frames": {"door-open": "assets/door.png"}` 后，命令生成器会在分镜目录检查图片。没有指定首帧的单元使用文字提示。图像检查只确认文件存在。
- **排练参考图**可用 `production.panels`、`stills`、`costume_stills` 校验本地清单与文件摘要。示例见[临时文件测试](../tests/test_cinema_plan.py)。

## 预览命令和估算

```sh
python3 tools/sb2gflow.py examples/elevator/storyboard.json --stage final
python3 tools/sb2gflow.py templates/storyboard.template.json --stage previs
python3 tools/cinema_plan.py examples/elevator/storyboard.json \
  --round-credits 9 6 42 --confirm-at 50
```

逐帧分镜按 `omni-1.2-flash` 估算，预演为 360p，正式取材为 720p。示例最后一行将已扣 9 点、此前未结 6 点和本次上限 42 点合计为 57 点，达到设置的 50 点提醒阈值。三个数字来自使用者自己的记录。计划不会查询余额、预留点数或替你批准支出。

[精简模板](../templates/storyboard.template.json)只需要一个生成清单，适合试单镜。`engine` 选 `gflow` 或 `post`。前者可选 `t2v`、`i2v` 或 `r2v`。图生视频要填 `first_frame`，多参考图模式用 `refs` 引用顶层 `characters` 里的路径。模板使用 `prompt` 和 `suffix_base`，不需要逐帧时间码。

**只有手动执行导出的命令才会接触生成服务。** 如需执行，另行安装并配置 `gflow-cli`，检查对应子命令的 `--help`、模型可用性和实际报价。输出按 POSIX shell 转义，路径相对分镜文件所在目录。先把示例复制到本地片目，再在该目录准备 `renders/previs/` 或 `renders/final/`，逐条核对输入、输出版本和 `--max-credits`。不要将整份清单直接交给 shell 执行。

每次生成都在[本地记录](../templates/shot-log.template.md)里单列。下载失败先恢复原文件，结果不明先对账。重拍属于新素材，原来的审片意见只适用于原版本。可选升清单列估算，实际可用档位与费用需按素材核实。

## 合成与补拍

`screen-composite.py` 读取干净的绿屏底图和 UI 图片，在最大绿色连通区域内做透视变换，尽量保留遮挡屏幕的手指。需要 FFmpeg、ffprobe 和 NumPy。以下是使用自己素材时的命令，输入和输出都用 PNG。

```sh
p=productions/my-film
python3 tools/screen-composite.py "$p/plate.png" "$p/ui.png" "$p/composite.png" --debug "$p/mask.png"
```

这一步只做单帧合成。遇到反光、强遮挡和运动，检查掩膜、屏幕四角和每帧透视。用 [cinema_inserts.conform](../tools/cinema_inserts.py) 可以核对补拍片段是否填满原镜组并生成新镜表。该函数返回镜表与替换层，不写出影片。

## 用测试信号体验离线审片

没有母版也可以运行下面的示例。它在本地生成一条 12 秒的 FFmpeg 测试信号，供练习定位、画框和导出批注。只使用 H.264 编码，不请求生成服务。

```sh
p=productions/review-demo
mkdir -p "$p"
board=examples/elevator/storyboard.json
ffmpeg -v error -n -f lavfi -i testsrc2=size=640x360:rate=24:duration=12 \
  -c:v libx264 -pix_fmt yuv420p "$p/test.mp4"
python3 tools/cinema_review.py "$p/test.mp4" "$board" --out "$p/director.html"
python3 tools/check_motion.py "$p/test.mp4" --start 144 --end 216
```

打开生成的 `director.html`，移到第 150 帧，画一个框，记录问题并导出批注到片目下的 `notes.json`。在同一 shell 中继续运行。

```sh
python3 tools/check_motion.py "$p/test.mp4" --review "$board" "$p/notes.json" 150
python3 tools/cinema_review.py "$p/test.mp4" "$board" --out "$p/annotated.html" --notes "$p/notes.json"
```

批注同时绑定视频和分镜的 SHA-256。重编码或改剪之后，重新核对批注的位置。使用 `--review` 时，该帧应只有一个矩形批注。多个区域可分别用 `--roi 左,上,宽,高` 给出像素范围。

检查工具比较相邻帧的亮度变化。静止、停顿、压缩噪声都会影响结果。用局部框和全幅对照，按原速回放，再判断是否调整剪点。下一步可用[开场试剪和观众盲测](audience-loop.md)比较不同版本。
