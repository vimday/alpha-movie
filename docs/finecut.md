# 复听对白与逐镜比较

先听相邻两句，再看动作。用《十七楼的快递》试剪时，快递员刚说完「这回你自己来拿」，对讲机就响了。先缩短两句之间的空白，再听是否还需要加快字速。最后开画面，核对他捏住纸箱的时机。

## 不用素材就能试算的剪辑

在仓库根目录，用 Python 3.11 或更新版本运行。Windows 可用 `python bin/am` 代替 `bin/am`。

```sh
bin/am pace examples/elevator/segments.json --frames 288 --out output/timing.json
bin/am pace output/timing.json
```

[示例](../examples/elevator/segments.json)使用[分镜](../examples/elevator/storyboard.json)的 24 fps 原始帧号，从零开始，含起点、不含终点。两句之间的停顿由 8 帧缩到 5 帧，两个语音片段共缩短 9 帧。输出 276 帧，共 11.5 秒。这是一种试剪方案，实际剪点应按录音调整。

每段的 `frames` 是保留帧数。所有段按原版时间升序排列，不能交叠。区间外保持原速。输出顶层的 `frames` 数组把每个原版帧边界换算为新版帧边界。第二条命令从头复算并验证映射。修改时编辑输入文件，重新导出。

## 用自己的素材复剪

在[制片环境](../CONTRIBUTING.md)中准备 `productions/my-film/`，将真实视频、录音和剪辑表放在里面。以下命令假设已备好对应文件。`bin/am` 的各子命令也可通过 `python3 tools/脚本名.py` 单独运行。

```sh
p=productions/my-film
t="$p/experiments/revision"
a="$p/exports/v1/cut"
b="$p/exports/v2/cut"
bin/am evidence "$a.mp4" "$a.board.json" --out "$a.evidence.json" --sheet "$a.shots.jpg"
bin/am finecut "$t/plan.json" --verify
bin/am finecut "$t/plan.json" --picture "$b.mp4"
bin/am dialogue-audio "$p/mix.wav" "$t/timing.json" --out "$t/paced.wav"
```

- [逐镜测量](../tools/shot_evidence.py)提取每镜五帧、画面变化、声道峰值和均方根。用这些位置回听、回看，尤其检查跨切点的尾音。
- [剪辑计划](../tests/test_finecut_session.py)有可运行的最小样例。初版提供画幅、帧率、素材路径及散列、剪点、取景和旧版 MP4 及其同名 `.board.json` 的散列。每个原镜头都要记录剧情、表演、衔接、声音、节奏和处理决定。
- 修订计划用 `version` 2、`parent`、`parent_sha256` 锁定上版。`edits` 用原镜号调整素材入点、裁幅或拆镜。`timing` 和 `timing_sha256` 指向本轮节奏表。用改动前的帧号填写观察点。`--picture` 输出静音画面与同名剪辑表，请使用新文件名。
- [音频处理](../tools/dialogue_audio.py)接收与原版等长的 48 kHz、24 位双声道 PCM WAV。`pause` 从中间剪去等待并交叉淡化，`speech` 用双声道同步的波形匹配保持音高。输入整条混音时也会改变同期环境声，需复听。区间外的 PCM 直接复制。

将静音画面与新混音合并，使用独立的新文件名。把新版字幕放在成片旁，时间点可通过 [remap_cues](../tools/dialogue_timing.py) 换算。使用旧版帧号指定复听片段，下例取示例中两句对白所在区间。

```sh
ffmpeg -n -i "$b.mp4" -i "$t/paced.wav" -map 0:v:0 -map 1:a:0 -c:v copy -c:a aac "$b-final.mp4"
cp "$b.board.json" "$b-final.board.json"
bin/am finecut "$t/plan.json" --verify --review "$b-final.mp4"
bin/am dialogue-reel "$b-final.finecut.json" --ranges 96-216 --out "$t/exchange.mp4"
```

## 如何审片

打开 `cut-final.finecut.html`。A、B 切换画面与原声，左右方向键逐帧查看，方括号换镜，F 回到对照点，L 循环剪点。两版长度不同也可以对照。页内用相对路径读取本地 H.264 MP4，两个文件放在同目录或相邻版本目录。审片页保留导演观察和处理决定，分享前先检查。

按 R 原速循环听当前句和紧接的下一句。相隔超过 1.75 秒时只听当前句。导出时先读同名前缀的 `.zh.srt`，再找 `.srt`、`.en.srt`、`.bilingual.srt` 等。缺少可用字幕时可按镜循环。对白小样按每段先 A 后 B 的顺序播放。已标注的语音和字幕可以帮助拦截截断台词的剪点，仍需人工听检。

`.otio` 把新版成片拆成画面剪点，保留连续的主混音轨和原素材取景信息。`.edl` 只含画面事件。影片和剪辑表匹配时可导出。若已有同名质检报告，还会检查状态和散列。

## 在竖版里给动作留位置

`bin/am short recipe.json` 只检查剪辑表。按[示例配方](../tests/test_cinema_short.py)设置单画面或上下分屏，给个别镜头设置 `caption_y`，单位是从画面顶部起算的偶数像素。字幕条高 156 像素。渲染时另需源文件、SHA-256、标题和封面资料，使用 `bin/am short recipe.json --out output/short.mp4`。逐镜核对手势、小字和字幕有无重叠。
