# 选题、试剪和发布复盘

参考 [Deniz Sancar 的原文与附带提示词](https://x.com/densancar/status/2131144556624384330)。工作室借用其中的两个做法。先找明显超过创作者自己日常表现的作品，再按「实验、评估、调整、重复」（EAAR）逐轮验证。高播放只能帮我们决定先看哪条片，不能承诺下一条的表现。

**已有片子时可以直接[试剪](#只换前三秒画面)**。需要协助选题或复盘时，让项目 [cinema-audience-loop](../.claude/skills/cinema-audience-loop/SKILL.md) 按当前阶段工作。以下命令从仓库根目录运行，使用 Python 3.11+ 标准库。试剪和盲测导出需要 ffmpeg、ffprobe、libx264 和 AAC。全程本地运行，不登录、不花 Flow 点数、不发布。

## 开拍前挑三条参考片

先跑模拟数据，预期三条命中，来自两位作者。两个账号的中位数分别为 100、250，第一位有一条恰好达到 10 倍。所有 example.org 链接和数字均为测试用。

```sh
python3 tools/audience.py scout tests/fixtures/references.csv \
  --platform x --niche 短剧 --as-of 2026-11-30
```

实际操作时，把[参考片空表](../templates/audience/references.csv)复制到片子目录的 `audience/` 下，按采集日另存。用授权的数据导出或人工记录。如已接入 Virlo 等来源，先按题材找候选，再补齐这些账号近期**包括低播放在内**的作品。只收热门榜单会抬高中位数。原始表、后台数据和报告留在本地，适合共享的结论写进 `experiments/`。

| 列 | 如何填 |
| --- | --- |
| `platform,niche,creator` | 平台与内容形态用固定标识，例如 `x`、`youtube-shorts`。题材用统一短语。作者用稳定账号 ID。 |
| `published,url` | 发布日 YYYY-MM-DD、单条作品的规范 HTTP(S) 链接。去掉分享跟踪参数。一份快照中同一条作品只记一次。 |
| `followers,views` | 同一天观察的粉丝量与播放量，填完整非负整数。未知就留空。 |
| `distribution` | 明确自然流量填 `organic`。广告填 `paid`，加热填 `boosted`，无法确认填 `unknown`。 |
| `hook,format,angle` | 开场手法、叙事形式、观察角度。第一次可留空。实看后再归一标注，例如「先给结果」「正反打」「旅客视角」。 |
| `trend,stage` | 可选。只记录来源明确给出的趋势和阶段。单独列出 `fresh` 或 `rising`，不从单次播放量推算涨势。 |

默认在截止日往回 **30 个自然日**（含当天）内，按同平台、同作者的全题材自然流量批次计算中位数，含候选作品本身。再按题材选出播放量 ≥ 中位数 × 10 的作品。只用粉丝数已知且低于 20,000 的记录。缺字段值、样本不足或中位数为零会列出原因。五条最低样本是工作室起始设置，可改 `--min-posts`、`--days`、`--multiple`、`--max-followers`。窗口内新旧作品曝光时长不同，近期作品仍可能低估。

加 `--json` 可读 `picks`（优先看片链接）、`hits`、`patterns` 和排除明细。重复标签先按独立作者数、再按作品数排。看片名单优先覆盖最常见特征和不同作者，同等条件下优先多次命中的账号。不足三条就保留缺口。没有真实数据时，把灵感标为创作假设。

看片要记下何时引出问题、何时兑现，别把切得快等同于抓人。让编剧把同一手法转化为三条原创故事，每条给出第一眼、第一句、静音时能读到的线索、回收镜头与素材成本。可以用[电梯分镜](../examples/elevator/storyboard.json)练习。先看楼层数字和先看空走廊，分别会让人期待什么？

## 从一条片到下一集

把 [Tuan Le 谈观众为什么记住创作者的八种认知偏差](https://x.com/tuanle/status/2128215753988165962)按工作室的三种任务整理。它们提供待验证的创作假设，按需选用。下面三个请求都可以用自己的试剪片演练。

| 可以直接交给工作室的任务 | 选用技能 | 原文对应方法 |
| --- | --- | --- |
| 给同一段戏写三个标题。指出哪一镜支撑它，哪一句会泄底。 | [标题、封面与开场](../.claude/skills/cinema-release-packaging/SKILL.md) | 负面偏差、框架效应、光环效应 |
| 用三版试剪讲清为什么换掉第一眼，写一条有素材依据的花絮。 | [幕后短片](../.claude/skills/cinema-making-of/SKILL.md) | 劳动错觉、出丑效应 |
| 遮掉片名还认得出来吗？设计下一集的呼应，让观众选一次并看见结果。 | [系列与共创](../.claude/skills/cinema-series-community/SKILL.md) | 冯·雷斯托夫效应、内群体偏差、宜家效应 |

关注回访时另记观察窗口、谁有机会参与、能核实多少人回到下一集。下方发布表按单条播放计算，无法识别跨集观众。

## 一轮只改一处

把[实验样例](../templates/audience/experiment.json)复制到 `productions/<片>/`。先定实验编号、平台、假设、对照版、主指标、观察时长和最低播放数。每个版本只给一个变量值。可选 `title`（标题或发布首行）、`visual_hook`（第一眼）、`spoken_hook`（第一句）、`text_hook`（片内叠字）、`format` 或 `angle`。其余五项放进 `fixed`。还需人工锁定封面、剩余文案、长度和受众条件。改变假设或指标就另起编号。

用下面的命令生成实验的首轮记录空表。要试标题时，把 `variable` 换成 `title`，`variants` 填每个标题，`fixed` 中删去标题并加入不变的 `visual_hook`。只在测试画面时使用 `cut`。

```sh
python3 tools/audience.py sheet templates/audience/experiment.json
```

## 只换前三秒画面

在本地片目下复制实验模板，按实际镜号、帧率与时长加入 `cut`。下面的示例假设母版为 24 fps，开场和备选镜头各有至少 72 帧，共用正片有 240 帧。可运行[试剪测试](../tests/test_hook_cut.py)用临时生成的色块片验证整套流程。

```json
{
  "cut": {
    "master": "master.mp4",
    "edl": "edit.json",
    "fps": 24,
    "hook_frames": 72,
    "hook_audio": {"shot": "intro"},
    "openings": {"A": {"shot": "intro"}, "B": {"shot": "alternate"}},
    "body": [{"shot": "story", "frames": 240}]
  }
}
```

```sh
p=productions/my-film
plan="$p/experiment.json"
out="$p/exports/openings"
python3 tools/cut-hooks.py "$plan"
python3 tools/cut-hooks.py "$plan" --out "$out"
```

- 省略 `--out` 只检查。指定新目录后导出每版 MP4、剪辑表、重排后的非空 SRT，附一份待填的 `releases.csv`。已有目录会保留。
- `master`、`edl` 和可选 `srt` 都相对计划文件。用同版、带声、固定整数帧率、未烧字幕的母版。推荐填 `master_sha256` 锁定文件。EDL 顶层有总帧数 `frames`，在 `segments` 中每段有唯一 `shot_id`、`start_frame`、`end_frame`（不含）和 `frames`。不读 EDL 中的旧素材绝对路径。
- `hook_frames` 统一开场长度，`openings` 对应各版画面，`hook_audio` 固定声音。`body` 固定后续各段。每段按 `shot` 定位，`offset` 从该镜第 0 帧起算，正片用 `frames` 指定长度。可选 `crop` 为左、上、宽、高四个偶数像素，等比放大并补黑边。原片构图和母版文件保留。
- 若给了 SRT，开场出现字幕对白或正文剪断一句话会报错。它看不到漏标的语音，仍要听原声。声音在各段边缘短淡入淡出。输出逐版解码，校验开场画面不同、后段画面和整条声音一致。试剪只用于选版，另做竖屏构图和发布审片。

## 带对白的有声分镜怎样盲测

当首镜已有对白、字幕烧在黑边内时，用 [screen_openings.py](../tools/screen_openings.py) 比较第一镜的不同画面。它保留首镜声音、字幕区和余片。实验文件格式参见[可运行的测试](../tests/test_screening.py)。每个计划都要指定 `experiment`、`variable`、`control`、`pilot_per_variant`、`variants`、`master`、`board`、`master_sha256`、`board_sha256`、`matte` 和 `first_scene_end`。母版与分镜的路径相对计划文件，摘要取各自文件的 SHA-256。

```sh
p=productions/my-film
python3 tools/screen_openings.py "$p/screening.json"
python3 tools/screen_openings.py "$p/screening.json" --out "$p/exports/screening"
python3 tools/screen_openings.py "$p/screening.json" --review "$p/audience/answers"
```

- **准备**　使用 16:9、整数帧率、带声的横版分镜母版。画面上下黑边等高，字幕只在黑边内。`matte` 是源文件单侧黑边高度。每个候选从所选镜头第一帧起，时长等于原首镜。试读者在画外，选用无说话口型的画面。台词或画面里的关键字发生变化要另开实验。
- **导出**　默认只检查母版、分镜摘要和停点。给 `--out` 一个新目录后，输出全长 720p MP4、解码检查和内嵌影片的离线 `screening.html`。连看版复用母版音轨。网页按首镜、第一场剩余部分和余片分三段播放，各段独立编码。使用支持 H.264 和 AAC 的浏览器打开原文件，不需服务端。测试结束前别展示各版文件名或假设。
- **收集**　每人只放一个版本。同一浏览器每组随机轮换，禁用本地存储时仅在本次页面会话内轮换。答卷不会上传。将下载的 `screening-*.json` 放到同一实验的本地 `answers/` 目录。只保留主动交回的记录。已读剧本或已看过的观众要勾选首页选项。模型盲读、技术冒烟测试和真人答卷分开保存。
- **复盘**　`--review` 不需要影片。按实验、计划摘要和匿名编号去重，排除已看过的观众，重复编号内容冲突会报错。`first` 是有首段回答的人数，`yes / first` 表示自报愿意继续看的比例，`scene` 和 `full` 各自统计答到第二、三段的人数。`below_pilot` 列出首看样本未满预定数的版本。复述内容按原话判断，另记容易认错的角色和出现时刻。不要把自报意愿计入发布留存。

## 发布后复盘

没有试剪时，用 `python3 tools/audience.py sheet <计划.json>` 输出首轮表，或复制[空表](../templates/audience/releases.csv)。一份表只放同实验、同平台、同账号的记录。新一轮沿用版本号，换 `round`，每条记录自己的发布链接与实际观察时长。

| 列 | 记录口径 |
| --- | --- |
| `experiment,round,variant,platform,account` | 实验编号、轮次、版本、平台、发布账号。每轮每版一行。 |
| `published,url,distribution,window_hours,views` | 发布日期、作品链接、投放状态、发布后第几小时取数、截至该时刻的播放总数。 |
| `held_3s,completed,shares,saves` | 看过 3 秒、完播、分享、收藏的次数。均用播放量作分母，填次数，不能填百分比。未知留空，观察到零次填 0。 |

```sh
# 用虚构样本验证两轮配对和一轮广告排除
python3 tools/audience.py review templates/audience/experiment.json tests/fixtures/releases.csv
# 用本地试剪生成的发布记录复盘
python3 tools/audience.py review "$plan" "$out/releases.csv"
```

实际取数口径由平台决定。选平台确实提供的主指标，不能拿曝光量代替播放量。缺版本、有推广、观察时长不符、低于预设播放量或缺主指标时，整轮不计入比较。报告先算每轮各版相对对照的百分点差，再取差值中位数。模拟数据有两轮分别领先 7、3 个百分点，中位数为 5。第三轮有投放，不计入。

两轮方向一致只提示值得再试。每两至六周一起看表现较好的片子，复查前三秒与完播是否背离，把可复用的决定、反例和下一次要推翻的假设写回实验记录。自然发布受时段和分发影响，避免把偶然命中写成制作铁律。

## 本地自检

运行 `python3 -m unittest discover -s tests -v`。选题和复盘测试用虚构记录。剪辑测试在临时目录生成一段带声色块片，检查实际解码的切点、音轨与字幕，不依赖真实影片。缺少 ffmpeg 或 ffprobe 时会跳过剪辑测试。
