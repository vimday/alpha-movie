# Alpha Movie 创作指南

先看 [README](README.md) 和[分镜手册](docs/hybrid-production.md)。从仓库根目录执行工具，按当前任务选用下面的指南。使用 Python 工具无需安装任何助手。

## 创作与制作

| 要解决的问题 | 项目指南 |
| --- | --- |
| 说完一句话，对方为什么改变动作？ | [对白审读](.claude/skills/cinema-de-ai-writing/SKILL.md) |
| 人物、职业、空间和道具如何接起来？ | [美术调度](.claude/skills/cinema-production-design/SKILL.md) |
| 画面怎样保持相同的质感？ | [风格](.claude/skills/cinema-style-anchor/SKILL.md) · [色彩剧本](.claude/skills/cinema-color-script/SKILL.md) |
| 什么时候动，切到哪一镜？ | [表演](.claude/skills/cinema-micro-acting/SKILL.md) · [分镜](.claude/skills/cinema-storyboard-director/SKILL.md) |
| 哪部分生成，哪部分留给剪辑和合成？ | [混合制作](.claude/skills/cinema-hybrid-director/SKILL.md) |
| 如何测试开场、记录反馈和准备下一集？ | [观众研究](.claude/skills/cinema-audience-loop/SKILL.md) · [标题与封面](.claude/skills/cinema-release-packaging/SKILL.md) · [幕后](.claude/skills/cinema-making-of/SKILL.md) · [系列共创](.claude/skills/cinema-series-community/SKILL.md) |

## 工作边界

- 真实项目放在 `productions/`。只把虚构、可公开复现的文本样例放入 `examples/`。不要在文档、测试、命令或提交记录里写入账号凭据和真实素材编号。
- 默认输出计划。没有明确的授权和预算就不提交生成、重跑、升清、上传素材或发布。使用者应有权使用输入的形象、声音和作品。
- 检查剧本与分镜是否一致，区分同期与独录、生成与复用。审核首帧后再取材，报价不明先核对。每次取材单独记账。既有版本的采用意见不能自动套用到新版本。
- 拿到成片才评价实际画面。没有实际观众数据时，标明创作假设、模拟数据与待验证项。审片页含影片，答卷可能含个人信息，均保留在本地。
