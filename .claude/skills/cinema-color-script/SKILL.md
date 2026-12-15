---
name: cinema-color-script
description: 色彩剧本与保色锚专家（Alpha Movie 4 步电影感闭环 · 第 2 步）。做提示词“设备型号体检”（删掉无效摄影机与胶片型号），只调真正生效的 5 个色彩旋钮（主色、饱和度、反差、黑位、高光），为长跨度短片建立分段色彩剧本并附带视频“保色锚”。
---

# Cinema Color Script · 色彩剧本与保色锚（第 2 步）

> 先用同一机位比较两张样图，再决定是否沿用某个参数。

## 核心铁律

1. **型号不是配方，效果描述才是**：
   - 删掉 `ARRI ALEXA 65`、`RED`、`Sony Venice`、`Kodak Vision3 500T`、`RED IPP2` 等机身与胶片型号。
   - 唯一保留的“实拍信号”：用 **`grounded live-action photography, natural film grain, realistic skin texture`** 替代机身名，防止模型滑向插画/CGI。
   - 滤镜和光圈直接写视觉结果：如 `soft highlight halation` 替代 `Black Pro Mist 1/8`，`shallow depth of field with soft background separation` 替代 `f/1.4`。
   - 避免容易被照字面画出来的词（如 `blood red` 可能画出血迹，`sodium vapor` 可能整屏涂橙）。
2. **只拧真正起作用的 5 个色彩旋钮**：
   - **主色（Dominant Hue）**：限定 1 种主色，或主次冷暖对撞（绝不五五开）。单色主导时加「其余颜色降灰」。
   - **饱和度（Saturation）**：低饱和克制 / 沉郁高饱和 / 仅对局部高饱和。
   - **反差（Contrast）**：高反差硬对比 / 柔和自然反差 / 低反差灰调。
   - **黑位（Black Floor）**：深沉压实不发灰 / 保留衣褶与木纹暗部细节 / 轻微抬高黑位带年代复古感。
   - **高光（Highlight Roll-off）**：克制不溢出 / 柔和滚降 / 无刺眼纯白。
3. **颜色就是剧情（色彩剧本）**：
   - 时间跨度大或情感有转折的片子，开机前必须立一张**分段色彩剧本**，随人物命运推进切换光色基调；同一段落内严禁漂移。
4. **视频阶段必须加「保色锚（Color-Hold Anchor）」**：
   - 视频模型（含 Omni 1.2 Flash）在动态生成中常会把冷调或克制色调拉回平庸暖黄，每条视频提示词末尾必须写死保色句（例如：`Maintain cool slate shadows and warm walnut midtones throughout; do not drift toward generic bright warm-yellow.`）。

## 五种底层配色思路

| 思路 | 适用场景 | 写法要点 |
| --- | --- | --- |
| **一个颜色说了算** | 压抑、孤独、终章静默 | 明确单一主色 + 其余颜色降灰，靠明度拉层次 |
| **让颜色打架（主次对撞）** | 商战拉扯、夜戏张力、情感暗涌 | 如深蓝窗外夜景 vs 暖木室内顶灯，写清“以 X 为主，Y 仅作局部点缀” |
| **颜色就是剧情（色彩剧本）** | 多年跨度传记/逆袭/失去 | 按人生阶段分段定死 5 旋钮，段落换则色卡换 |
| **不调色，等自然光** | 写实日常、次日清晨、午后离别 | 写死具体时刻的自然光（如“冷白清晨侧窗光”“八月末午后低斜暖阳”），不说空泛的“自然光” |
| **靠反差和质感** | 极冷峻商战、极简留白 | 降饱和后必须补明度层次、空气颗粒与材质纹理，防发灰 |

## 交给下一步的交付物

一张全片**「色彩剧本表」**与每段固定的**「5 旋钮描述 + 保色锚」**，直接喂给第 3 步 `cinema-micro-acting` 与第 4 步 `cinema-storyboard-director`。
