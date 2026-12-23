# Arti-2M

[English](README.md) | **简体中文**

[![YouTube 频道](https://img.shields.io/badge/YouTube-%40Arti2MMusic-red?logo=youtube)](https://www.youtube.com/@Arti2MMusic)
[![Release](https://img.shields.io/github/v/release/shi0275206485-dev/Arti-2M?include_prereleases)](https://github.com/shi0275206485-dev/Arti-2M/releases)
[![License: MIT](https://img.shields.io/badge/license-MIT-blue)](LICENSE)

在自己的电脑上，用开源模型把一个想法变成一首歌，再把这首歌变成完整的音乐 MV——从第一句歌词一直到上传 YouTube。
全部在一块 16GB 显存的笔记本显卡上完成。

## 🎬 作品展示

用 Arti-2M 做的 MV 都发布在 **[Arti2M Music YouTube 频道](https://www.youtube.com/@Arti2MMusic)**，欢迎订阅。

- [Trap T – Midnight Neon Drive](https://youtu.be/jcGq7NZagKs)（另有 [Shorts 竖屏版](https://youtu.be/_QfkFWGgPUc)）
- [Panent ReLive – A Cinematic Journey of Rebirth](https://youtu.be/O_ABTkQAbyE)

## v0.4.2 修复

- 英文歌词字幕的撇号后面不再空出一大块（如 “didn’t”“I’ve”）。

## v0.4.1 修复

- 分镜设计恢复正常（v0.4 里会失败，本地模型和 Claude 都受影响）。
- 没有成员的 MV 可以用动物等角色当主体，分镜不再被拒收。
- 动物和人群不会再在镜头中途消失。
- 分镜没通过时，报错会写明真实原因。

## v0.4 新功能

- **ACE Music V1 Flash**：第二个本地音乐引擎（[ACE Music](https://acemusic.ai)），可以选调性、拍号、目标长度，一次最多生成 4 首。
- **LTX-2.5** 成为默认的图生视频模型（对口型仍用 LTX-2.3），每个项目也可以改选 **Wan2.2** 或 MiniMax H3。
- **长镜头**：按剧本切 7–14 秒的镜头，不再只跟节拍快切，每个镜头都朝设计好的尾帧发展。
- **画面跟着和声走**：分镜、调色、镜头呼吸都参考和弦，并把歌词里的意象拍成画面。
- **视频改编**：上传一段视频，换画风，或者把里面的人换成角色库的角色，动作和原声保留。
- **人物快剪**：新的 MV 类型，很多人物按节拍快切，每个段落的剪切密度可以自己定。
- **新的 VJ 类型**：伪 3D 房间里的**灯光秀**，以及**律动人物**（可以多人同框、环绕）。自定义场景可以用会动的图片。
- **按图片设计角色**：上传一张图，生成对应的角色参考图。
- **后期**：斜切面板转场、分屏、海报式标题、2K 导出（Real-ESRGAN 或 SeedVR2）。
- **质检只抓大问题**：真正的缺陷才重做，而且只重做一次；全白、全黑、静止画面用实测判断。
- **多平台发布素材**：除 YouTube 外，还支持微信视频号、抖音、B站、小红书。

## 功能

本地网页应用（MV Agent）担任导演：写歌、设计分镜、检查每一张首帧和每一段视频。
这些任务默认由**本地大模型**（Unsloth Studio）完成，Claude 可选，作为备用。
真正的生成也全部在本地：音乐用 YuE2，图像和视频用 ComfyUI。

**音乐**
- **音乐创作**：写一句描述，或者只选一个分类，模型就会写好歌名、曲风和歌词。
- **点选式设定**，不用写长提示词：曲风类型、人声、语言、情绪、乐器、速度、长度。
- **四种歌曲来源**：本地 **YuE2**（默认）、本地 **ACE Music**、**Suno**（可选，走官方 API），或者导入自己的音频文件。
- **纯音乐**：不需要歌词，按 YuE2 官方流程完成：先写谱，再把旋律移到乐器声部，最后生成。
- **封面**：每首新歌自动生成封面图。
- **分类**：59 个内置分类（音乐类型 / 地区 / 情绪），每个都带有为生成器写好的曲风提示。

**MV**
- **视频模式**：舞台表演、剧情（2–4 个场景）、视觉化（没有人物，有固定主体，比如车）、歌词视频、人物快剪。
- **画风预设、画幅**（16:9 / 9:16 / 1:1）和**范围**（整首、第一段副歌、前 45 秒，或任意小节）。
- **节拍与段落分析**：依据 YuE2 乐谱（没有乐谱时只用音频），并用 Demucs 分轨、识别歌手。
- **真实歌词时间**：Whisper 听人声分轨，找出每一行、每一个词实际唱出的时间。
- **分镜编辑器**：时间轴、逐个镜头修改、拆分 / 合并 / 锁定、一句话让模型改分镜、静帧预览——全部在渲染之前完成。
- **连续性规则**：人物和站位固定，相邻镜头换机位，每个镜头接着上一个镜头的结束状态。
- **角色库**：保存角色，以后的 MV 继续用同一张脸。
- **首帧**用 Qwen 图像模型；**视频**用 LTX-2.5 图生视频和 LTX-2.3 音频驱动的对口型，也可以选 Wan2.2 或 MiniMax H3。
- **自动质检**：视觉模型检查每一张首帧和每一段视频，真正的缺陷会改好提示词重做一次，仍有问题的标出来等你看。
- **后期**：卡拉 OK 字幕、跟着鼓点的闪光和推镜、转场、调色、导出 1080p 或 2K。
- **发布到 YouTube**：自动写标题、简介、标签，生成缩略图和竖屏 Shorts；可以用 API 上传，也可以手动上传。
- **两种运行模式**：每个关键节点等你确认，或者全自动。

**VJ（Blender）**
- **11 种内置画面**：粒子、环绕、螺旋、合成波山脉、方块、环形频谱、隧道、网格、激光、曲速、频谱拖尾，以及自定义场景。
- **VJ 方案编辑器**：模型按段落写方案（画面、配色、强度、速度、镜头），可以修改、拆分 / 合并，或一句话让模型改。
- **主角模型**：来自模型库，可选材质（原貌、铬、暗金属、亮面、霓虹描边）、动作和表演（张嘴、眼睛、点头、故障）。
- **方案确认后直接渲染成片尺寸**，停止后可以断点续渲；字幕、鼓点效果、调色和镜像和 MV 一样能用。

**网页**
- **导航**：音乐创作 · 音乐库 · MV 制作 · MV 库 · 角色库 · VJ 制作 · VJ 库 · 模型库 · 设置，底部有播放器。
- **语言**：界面支持中文 / 英文。

## 流程

```
想法 / 分类 ──► 模型写歌 ──► YuE2 / ACE / Suno / 上传 ──► audio/song.wav（+ score.abc）
                                                          │
          ┌───────────────────────────────────────────────┘
          ▼
  节拍、段落、歌词时间分析 ─► 概念与成员参考图 ─► 分镜（可编辑）
          │
          ▼
  首帧（Qwen）─► 视频片段（LTX-2.5 / Wan2.2 / H3）─► 按节拍剪辑 + 字幕 ─► YouTube
          │ 质检          │ 质检
          │
          └─ VJ：音频曲线 ─► VJ 方案 + 主角模型 ─► Blender 渲染 ─► 剪辑成片
```

## 环境要求

| | |
|---|---|
| 系统 | Windows 10/11 + **WSL 2**（Ubuntu） |
| 显卡 | NVIDIA，已在 **16GB 显存**上测试（RTX 5080 Laptop；Blackwell 需要 PyTorch cu128 及以上） |
| 内存 | 建议 32GB（渲染视频时约占 20GB） |
| 音乐 | 在 WSL 中安装 [YuE2](https://github.com/multimodal-art-projection/YuE)（`~/AI-Music/YuE`），用 `--low-vram --budget 8` 运行 |
| 图像 / 视频 | [ComfyUI](https://www.comfy.org/)（Desktop），装好 Qwen 图像、LTX-2.5 和 LTX-2.3 模型（Wan2.2、MiniMax H3 可选） |
| 工具 | Python 3.13，`ffmpeg` 在 PATH 中 |
| VJ | [Blender](https://www.blender.org/) 5.x（自动查找，或设置 `BLENDER_EXE`）；生成 3D 模型需要 ComfyUI 里的 TRELLIS 2 |
| 大模型 | [Unsloth Studio](https://unsloth.ai/) + 本地模型（已测试 Gemma 4 26B-A4B），**或** Anthropic API Key，也可以两个都配 |
| 可选 | Suno 账号；用 API 上传 YouTube 需要 Google Cloud OAuth 客户端 |

YuE2、ComfyUI 和本地大模型共用显卡，轮流使用：Agent 会先停掉或卸载一个，再启动下一个。

## 快速开始

```bat
git clone https://github.com/shi0275206485-dev/Arti-2M.git
cd Arti-2M
python -m venv --system-site-packages .venv
.venv\Scripts\pip install -r requirements.txt
start_webagent.bat
```

1. 浏览器会打开 **http://127.0.0.1:8700**，服务只在本机监听。
2. 进入 **设置**：连接 Unsloth Studio（地址、API Key、模型），和/或填入 Anthropic API Key。
3. **音乐创作**：选一个分类，或者写一句描述 → 让模型写歌 → 调整设定 → 生成。
4. **MV 制作**：从音乐库选一首歌，选视频模式、画风和画幅，写上画面想法（可选）→ **开始**。
5. MV 做好后：**发布到 YouTube** 会准备好标题、简介、缩略图和 Shorts。

缺少 ComfyUI 模型时，可以按官方模板的模型清单下载：
`python scripts/fetch_models.py <模板名> [--dry-run]`。

## 命令行脚本

网页能做的事情都有对应的脚本（在项目根目录运行，或者用 `--root <目录>` 指定）：

```bash
python scripts/gen_music.py --id city --style "Mandopop ballad, piano, female vocal, 76 BPM" --lyrics-file lyrics.txt
python scripts/gen_music.py --id calm --style "warm solo piano, 72 BPM" --instrumental
python scripts/suno_music.py login | status | generate ... | download <id> [--confirm] | import <文件>
python scripts/analyze_audio.py audio/song.wav [--stems]
python scripts/lyrics_align.py [--write-fix]
python scripts/singer_id.py
python scripts/build_shots.py
python scripts/gen_frames.py --range s001-s013
python scripts/gen_videos.py --range s001-s013
python scripts/captions.py --style classic
python scripts/beat_fx.py --pulse 0.5 --punch 0.5
python scripts/assemble.py --shots shots/shots.json --audio audio/song.wav --captions output/captions.ass --out output/mv.mp4
python scripts/youtube_api.py login
python scripts/comfy_server.py start | status | stop
python scripts/vj_curves.py                          # VJ 用的逐帧音频曲线
python scripts/vj_render.py [--preview] [--start 0 --end 30]
python scripts/gen_model3d.py images --prompt "..." --out-dir models/x/cands
python scripts/gen_model3d.py mesh --image models/x/source.png --out models/x/model.glb
python scripts/gen_views.py                          # 角色的侧面 / 背面图
```

## 目录结构

```
scripts/      流水线脚本（音乐、分析、歌词时间、首帧、视频、剪辑、字幕，Suno 和 YouTube 客户端，
              Blender VJ 渲染器，3D 模型生成）
webagent/     网页应用：FastAPI 服务、大模型「大脑」（本地或 Claude）、任务引擎、分镜、发布、前端页面
workflows/    ComfyUI 工作流（API 格式）和工作流库
shots/        示例分镜设计（shot_design.py）、成员定义和参考图
data/         内置分类表（genres_builtin.json）和 MV 画风预设（mv_styles.json）
CLAUDE.md     详细的工作笔记：硬件、约定、踩过的坑
```

生成的媒体文件（`songs/`、`projects/`、`models/`、`cast/`、`music/`、`audio/`、`clips/`、`output/` 等）和凭证
（`.suno/`、`.spotify/`、`.youtube/`、`.llm/`）都由 `.gitignore` 排除，不会进仓库。

## 许可证

本仓库的代码以 [MIT 许可证](LICENSE) 发布。

## 说明

- **第三方许可**：MIT 许可证只适用于本仓库的代码。各模型权重（YuE2、ACE Music、Qwen、LTX-2.3、LTX-2.5、Wan、MiniMax、TRELLIS 2、Demucs、Whisper、Gemma 等）和第三方服务（Claude、Suno、YouTube）有各自的许可与条款。商用生成内容前请先确认。
- **歌曲版权**：Suno 免费套餐生成的歌不能商用，上传的音频必须是你有权使用的。发布面板会按歌曲来源显示版权提示。
- **Suno**：只有在你逐首明确批准后才会消耗下载额度。应用遵守免费套餐的限制，不会绕过。
- **YouTube**：默认以「私享」上传，并标记为 AI 生成内容。未通过审核的 Google Cloud 项目上传的视频会一直锁定为私享，需要在 YouTube Studio 里手动公开。
- **AI 生成内容**：生成的音乐和视频可能有瑕疵，纯音乐也不保证完全没有人声。发布前请先检查。
