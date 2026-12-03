# AI 音乐 MV 本地流水线

用开源模型在本地把一首歌做成音乐 MV。Claude Code 负责：写/改脚本、生成 ComfyUI 工作流参数、批量提交生成任务、按节拍剪辑成片。

## 硬件与环境
- RTX 5080 Laptop GPU，16GB GDDR7（Blackwell）。笔记本功耗受限：生成时插电 + 性能模式。
- PyTorch 必须是 cu128 或更新的 wheel（Blackwell 要求）。不要安装 cu121/cu124 版本。
- ComfyUI Desktop 安装在 `D:\Comfy-Desktop\ComfyUI-Installs\ComfyUI`（v0.45.4，自带 Python 3.13 + torch cu130）。**模型目录是 `E:\models`**（配置在 `%APPDATA%\Comfy Desktop\instance-model-paths\inst-*.yaml`，不是 ComfyUI-Shared\models）；输入图片目录 `D:\Comfy-Desktop\ComfyUI-Shared\input`。
  - 已有：LTX-2.3（i2v 与 ia2v 对口型共用同一套文件）、MiniMax H3 i2v。官方模板及其模型清单在 ComfyUI `.venv\Lib\site-packages\comfyui_workflow_templates_json\templates\`。
- **由 Claude 自行启停 ComfyUI**（用户已授权）：`python scripts/comfy_server.py start|status|stop`，无界面 headless 启动 Desktop 安装的 ComfyUI，模型路径/输入输出目录/端口与 Desktop 相同。跑 YuE2 前先 `stop` 释放显存。日志 `logs/comfy_server.log`。
- 缺模型时：`python scripts/fetch_models.py <官方模板名> [--dry-run]` 按模板清单下载到 `E:\models`（跳过已有，断点续传）。
- Chrome 扩展访问不到本机 127.0.0.1:8188，无法用前端 Export (API)；API 工作流按模板连线 + `/object_info` 手工构建，提交时由 `/prompt` 校验。
- 现有 API 工作流：`qwen21_t2i_api.json`（提示词 900.value、种子 458.seed、分辨率 456）、`qwen21_edit_api.json` / `qwen21_edit2_api.json`（1/2 张参考图 470/476.image，468.switch=True 用 456 的尺寸，False 用参考图尺寸）；提示词增强 474.switch（默认关）。
- ComfyUI Desktop 在本机运行，API 地址默认 `http://127.0.0.1:8188`（若端口不同，改 `scripts/comfy_client.py` 的 `--host`）。
- Python 依赖见 `requirements.txt`；ffmpeg 需在 PATH 中。

## 目录约定
```
music/      YuE2 每次生成的完整产物（music/<id>_<时间戳>/），requests/ 存请求 JSON；不要删除
audio/      原始歌曲（song.wav / song.mp3）
stems/      Demucs 分轨输出
analysis/   beats.json（节拍、强拍、段落、能量）
workflows/  ComfyUI 工作流，必须是 API 格式（ComfyUI 菜单 Export (API)）
shots/      shots.json 镜头表（每个镜头的提示词、时长、所属段落）
clips/      ComfyUI 生成的片段
output/     最终成片
scripts/    analyze_audio.py, comfy_client.py, assemble.py
```

## 音乐生成（YuE2，在 WSL 里）
- 位置：WSL Ubuntu `~/AI-Music/YuE`（YuE2 v0.1.6，`.venv/bin/yue2`），模型已缓存在 `~/.cache/huggingface/hub`。
- 16GB 显卡必须用 `--low-vram --budget 8`（cfg_scale≠1 时 `gen_music.py` 自动用 budget 12：cfg 多跑一路无条件分支，budget 8 的 6GiB 上限会在生成第一个 token 时 OOM；OOM 重试不能用 `--resume`——它只复用已完成的结果，失败目录改名 `*_oom_b8` 后从头重跑）；`--offline` 跳过联网解析（校验从 ~157s 降到 ~7s）。实测 65s 歌曲约 76s 生成。
- YuE2 和 ComfyUI 共用显卡，**不能同时运行**：生成音乐前关闭 ComfyUI。
- 请求格式：`style`（曲风、乐器、人声、语言、BPM）+ `lyrics`（带 `[Verse]`/`[Chorus]` 等段落标签的真实歌词），可选 `seed`、`cot`（full/melody/off）。
- `score.abc` 含速度 `Q:`、拍号 `M:`、段落标记 `% verse` 等，是 MV 分段的可靠依据。

## 歌曲来源：Suno / 上传文件（可选，替代 YuE2）
- `python scripts/suno_music.py [--root <项目>] login|status|generate|download <id> [--confirm]|import <文件>`。`generate` 一次出 2 首（扣 Suno 积分），存 `music/suno_<时间>/clips.json`，再尝试下载第一首；下载/导入的歌转成 `audio/song.wav`，并把旧的 `analysis/score.abc` 改名为 `score_old_*.abc`（Suno 没有乐谱，分析走纯音频路径）。退出码 3 = 需要用户（未登录 / 下载要消耗下载额度 / 套餐不能下载）。
- 认证：`scripts/suno_api.py` 自己做 OAuth（动态注册客户端 + PKCE，回调 `http://127.0.0.1:8700/api/suno/callback` 或 CLI 的 `:8701/callback`），令牌存 `.suno/`（本机，勿外传）。**Suno 会让动态注册的客户端过期**（实测注册约 2 天后 `/authorize` 返回 400 "Invalid client ID"）：`login_url()` 先探测缓存的 `client.json`，无效就重新注册（旧令牌随之失效，需重新登录）；通过 `https://api.suno.com/mcp` 的 JSON-RPC `tools/call` 调用与 Claude Code Suno 连接器相同的工具。
- **Free 套餐限制（2026-11 实测）**：MP3 下载每首扣 1 个下载额度（用户当时 0 个），WAV 需付费套餐。不要用播放流/CDN 链接绕过下载规则；没额度时让用户在 suno.com 自己下载后用"上传"导入。扣下载额度前必须用户明确批准（网页上是单独的确认按钮）。
- **音乐工作室里的 Suno 流程（2026-11 起）**：一次生成固定出 2 首（MCP 下 suno.com 登录每次调用 2 首，无数量参数），生成后**不自动下载**，状态 `needs` + `reason: "pick"`。clip 对象只有 `song_url`（suno.com 页面）没有可播放音频，试听就在 suno.com 上（不要自己拼 CDN/播放流地址）。有下载额度：「用这首」确认后 `suno_download confirm=True`；没有（Free 计划 0 额度）：「选这首」存 `suno.pick`，页面给出在 suno.com 下载 MP3 的步骤和文件选择框 → `POST /api/songs/<id>/import?clip_id=` → `song_import(path, clip_id)`，记为 `{"source": "suno", "clip_id", "manual": true}`。MV 项目里的旧 Suno 路径（`music_suno`）仍自动下载第一首。
- **Suno 工具返回格式**：文本是 JSON 后面紧跟一句给模型的英文提示（如 audio-create 返回 `{"clip_ids":[...]}This made 2 songs...`），`suno_api._parse_text` 用 `raw_decode` 取开头的 JSON，提示存 `_note`。曾因整体 `json.loads` 失败丢了 clip_ids（10 积分已扣、两首已在 Suno 库里）。生成中途出错时用 `suno_music.py generate --run music/suno_<ts>` 续上：同一请求 + 同一 idempotency key，Suno 返回原来的歌、不再扣费。
- 网页：新建项目时选"歌曲来源"，或在歌曲阶段切换（本地 YuE2 / Suno / 上传音频文件）。需要用户时阶段停在"等待确认"（即使全自动模式），音乐阶段在没有可用歌曲时不能确认。Suno 歌曲的逐词时间（lyrics alignment）随下载存为 `<clip>_alignment.json`，尚未用于分析。

## 流水线
0. `python scripts/gen_music.py --id <name> --style "..." --lyrics-file <txt>` → `music/<id>_<时间戳>/`，并复制为 `audio/song.wav` + `analysis/score.abc`（`--stage plan` 只出乐谱预览）
1. `python scripts/analyze_audio.py audio/song.wav` → `analysis/beats.json`
   - 有 `analysis/score.abc` 时：小节/段落/和弦/人声小节来自乐谱（`scripts/abc_score.py` 解析），以第一个发声音符为锚点、拟合 librosa 节拍对齐到音频；歌词按 `[Verse]` 等标签挂到对应段落。
   - 对齐用 onset 包络上的节拍网格搜索（乐谱速度 ±4%），不依赖 librosa beat tracker（它在 breakbeat/DnB 鼓上会测错速度；YuE2 实际渲染速度也可能与 `Q:` 略有出入）。matched_beats 只是参考，看 WARNING 和 end_check。
   - 可疑时用 Demucs 人声分轨核对：乐谱 vocal 小节与分轨人声能量应一致（YuE2 偶尔不完全遵循自己的乐谱）。
   - 乐谱段落标记有误时（如 pre-chorus 并进 verse、乐谱休止但音频有内容），写 `analysis/structure.json` 按小节重定义段落，可加 `delivery`（rap / dance break 等）供分镜使用；带 `score_sha256` 绑定乐谱，换歌后自动失效。
   - 无乐谱（上传/外部歌曲）或 `--no-score` 时走纯音频分析：onset 包络网格搜索出稳定小节网格（不用 librosa beat tracker），最强拍位 = 每小节第一拍，段落边界吸附到小节（≥4 小节），每小节能量，人声小节来自 Demucs 人声分轨（引擎在分轨生成后再分析一次）；段落按人声 + 能量命名（几乎纯音乐时按能量：安静的首尾 intro/outro、中间 break，高能量 chorus）。以前纯音频路径不产出 `bars`，上传歌曲做 MV 在分析阶段就崩了（`KeyError: 'bars'`）。`--stems` 另跑 Demucs 分轨。
1a. `python scripts/lyrics_align.py [--write-fix]` → `analysis/lyrics_timing.json`：Whisper（`openai/whisper-large-v3-turbo`，transformers，CPU 约 2.5 分钟/首，词缓存 `analysis/asr_words.json`）听 Demucs 人声分轨，和歌词表逐行匹配（允许重复/跳行，如 "Fate wakes up in my hands" 唱 3 遍），得到每行、每词的真实演唱时间。**2026-11 发现：YuE2 渲染的长度可能和自己的乐谱不一致**（Pernant 前奏比乐谱短 8 小节，整首分析晚 13.7s，`end_check_s` = −13.70 = 正好 8 小节；字幕、段落、对口型音频全错位）。各段实际演唱和 beats.json 差同一个整数小节时报 `bar_shift`，`--write-fix` 写 `analysis/align_fix.json`（绑定乐谱 sha256），`analyze_audio.py` 据此平移小节网格。引擎分析阶段自动跑（纯音乐/无歌词/无分轨跳过，失败只记日志）。`captions.py` 有 timing 时按真实时间逐词 `\kf`、同屏只有一行；`build_shots.bar_lyrics` 按每小节实际唱的行分配歌词。只能用 transformers 的顺序长音频解码：`chunk_length_s` 分块会把词时间吸到块边界（20.0/100.0s）。sections 没有歌词（上传/Suno 歌曲走纯音频分析）时读项目的 `lyrics.txt`（`--lyrics`，跳过 `[Chorus]` 等标签行）——以前这类歌引擎直接跳过对齐，字幕 0 行。按歌词文字选 Whisper 语言（中/日/韩按字切分）；匹配到的行 <60% 时不信任（字幕、分镜退回均匀分配，也不报平移）；已平移过的网格再跑会报剩余偏移并累加。**平移后 `beats["bars"]` 可能不从第 0 小节开始：按小节号（`b["index"]`，分镜接口里是 `i`）查，不要按列表位置。**
1b. `python scripts/singer_id.py` → `analysis/voices.json`：用 Demucs 人声分轨 + Sony CSL singer-identity 嵌入（HF `BernardoTorres/singer-identity`，TorchScript，CPU 即可）估计有几个不同声音、谁唱哪段。规则：**一个声音 = 一个成员 = 一张固定的脸**。
   - 参考标定：单人歌曲内部相似度 ≈0.91–0.94，不同歌曲（不同歌手）≈0.69–0.80。段落间质心相似度 >0.9 视为同一声音。
   - 局限：音色会被唱法/效果处理影响（如 vocal chop），rap 与演唱可能被判为同一人；结论需用户用耳朵确认。
2. 创意写在 `shots/shot_design.py`（每行：起止小节、成员、对口型成员、景别、首帧提示词、运动提示词；`{NOVA}`/`{ECHO}` 占位），`python scripts/build_shots.py` 按 beats.json 小节网格算时间、分配歌词 → `shots/shots.json`（校验小节全覆盖、对口型成员必须在画面里）。成员定义与参考图在 `shots/members.json`、`shots/refs/NOVA.png`/`ECHO.png`。
   根据 beats.json 的段落与能量写 `shots/shots.json`（Claude 负责起草，用户审核提示词）
3a. 首帧：`python scripts/gen_frames.py --range s001-s013 [--seed-offset N]` → `shots/frames/`（Qwen 2.1：无成员 t2i / 1 人 edit1 / 2 人 edit2，约 20–40s/张）；`shots/frames/index.json` 记录各版本与 chosen（可设 `"pinned": true` 锁定）。
3b. 视频：`python scripts/gen_videos.py --range s001-s013` → `clips/`（LTX-2.3：`workflows/ltx23_i2v_api.json`；对口型 `ltx23_ia2v_api.json`，自动切该镜头的人声分轨片段驱动口型）。**有人物的非对口型镜头也走 ia2v，喂该段去人声伴奏（Demucs 除 vocals 外各轨混合）**：LTX 声画联合生成，空音频 latent 时会自己编一段歌声、人物跟着张嘴（2026-11 s059 换 4 个种子都在唱）；cfg=1 负面提示词无效。`--no-real-audio` 关闭；i2v 角色不是 LTX 联合音频工作流（如 H3）时自动跳过。clip 自带的声音成片不用（assemble `-an`），网页预览也静音并同步播放原曲。1280×704@24fps，约 90–115s/镜头；生成时系统内存只剩 ~4GB，长跑前关掉大程序。ComfyUI 跑久了会占住 ~15GB 内存不释放，长跑前先 `comfy_server.py stop && start`（实测空闲可用内存 4.4GB→19.5GB）；内存过低时 Claude Code 会杀掉后台任务，clips/index.json 每个镜头即时写入，可用 `--range sNNN-s081` 续跑。`clips/index.json` 同上。
4. `python scripts/assemble.py --shots shots/shots.json --audio audio/song.wav [--start 0 --end 44.61] --out output/<name>.mp4`：每镜头按绝对时间轴取帧数填满自己的小节槽位（不漂移），无视频的镜头用首帧静帧占位。没有镜头覆盖的时间（第 1 小节前的前奏、空隙、尾奏）用舞台底图 `--filler shots/plates/stage.png` 补帧——以前不补，前奏 12.9s 的歌整片画面提前 12.9s，口型和节拍全错位（曾被误以为是混用 H3/LTX 导致）。
   - 提示词经验：别写 "signs"/招牌，模型会画乱码字母；要文字感用"屏幕上的波形/光"代替。
   - **连续性规则（用户反馈"有分裂感、故事不连续"后确立）**：每个镜头必须属于 `shot_design.py` 里的一个固定场景（`LOCATIONS` + `LOCATION_BY_BAR`）；场景底图 `shots/plates/<loc>.png`（`gen_frames.py --plates` 生成）作为最后一张参考图传给 Qwen 编辑（成员图在前，所以可能是 edit1/2/3）。同一段落内人物尽量留在同一场景；保持地理与方向一致（塔永远在 NOVA 街景画面右侧、NOVA 向右走）；交叉剪辑处用手势/方向做匹配剪辑。
   - **故事状态与因果（用户反馈"ECHO 已经出来了怎么又回去了 / NOVA 片段意义不明"后确立）**：角色状态要单调推进，不能倒退——ECHO 在 `ECHO_CAPTIVE_UNTIL`（舞蹈间奏胶囊破碎）之前的每个镜头都由 build_shots 自动加"被封在完好胶囊内、从玻璃外拍"；只写"手贴玻璃"模型会把她画到胶囊外面。每个 NOVA 镜头要有可读的因果（听见→逆人流走→看见 ECHO 被抹除→伸手→奔跑→声波传到塔→被挡在门外→爬邻楼），不要放纯装饰动作（燃烧广告牌、无关的广告牌下唱歌）。
   - **第三轮反馈（远景脸糊 / 麦克风漂浮 / 无理由跳舞 / 只有一人唱）后的规则**：有人物的镜头最远到 medium（腰部以上），LTX 1280×704 下远景人脸只有几十像素必糊；唱/rap 镜头写明 no microphone、手离开脸（模型会自己加麦克风然后漂走）；舞蹈动作必须有剧情动机（对抗警报激光、释放光波、庆祝人群），不要单独的 dance move；歌曲实际只有一个主声线（voices.json），用户选择按剧情分配口型：ECHO 唱前奏、bridge（她的歌声震裂玻璃）、间奏 86–87 小节（分析出的第二声线正好在这里）、最终副歌交替/齐唱（双人镜头 lipsync=ECHO，运动提示写 both sing together）。
   - **不要同时跑两个 gen_frames/gen_videos 进程**：它们各自读写 index.json，会互相覆盖 chosen（文件不丢，可按文件名重建 index）。
   - **表演版（用户在第三轮后决定改为固定场景唱跳）**：独立目录，不动故事版。设计 `shots/stage/shot_design.py`（单一霓虹街头舞台，靠灯光状态推进段落），产物 `shots/stage/{shots.json,plates,frames}`、`clips/stage/`，成片 `output/mv_stage_v*.mp4`。各脚本用 `--shots/--out/--frames/--clips-index/--frames-index/--plates` 指向这些路径。人群前景会把人物推远：双人舞蹈镜头写 "close to the camera, framed from the thighs up"。
   - **表演版 v2（`shots/stage2/`、`clips/stage2/`、`output/mv_stage_v2.mp4`）**：用户反馈后改为不跳舞（小模型跳舞肢体变形）、两人站在舞台上（底图从观众席台口拍，舞台地板和 LED 墙紧贴身后）、唱歌加互动（对视、靠肩、搭肩、背靠背）、手部规则（近景手出画，中景手臂自然下垂/插兜，不做伸手/指尖相触/手部特写）。LTX 经验：运动提示里写 "no faces" 反而会在 LED 屏上画人脸，改写"屏幕是纯色光"；双人中景容易自己拉远或走出画面，写 "static tripod shot, stay in place"；"push in" 会推得过近。
   - 前台分块跑视频：每块按预计耗时 ≤400s（1 小节镜头 ~70s，2 小节 ~85s），超过 600s 会被转后台、在内存紧张时被杀。
   - （旧）`comfy_client.py --workflow ... --shots ...` 通用提交器仍可用于一次性任务。

## Web 端 Agent（`webagent/`）
- 启动：`start_webagent.bat`（或 `.venv\Scripts\python -m webagent`）→ http://127.0.0.1:8700，只监听本机。`.venv` 是本项目的虚拟环境（`--system-site-packages` + `anthropic` SDK），不要往全局装包。
- 大脑是 Claude API（`webagent/brain.py`，`claude-opus-5-5`，流式 + 结构化 JSON 输出 + server-side refusal fallback）：写概念/歌词/成员形象、按 beats.json 写分镜行、挑成员参考图、首帧与视频质检（视觉，失败自动加修正提示词换种子重做，最多 2 次）。凭证：环境变量 `ANTHROPIC_API_KEY`，或网页里填（只存内存）。
- 每个项目是 `projects/<id>/` 下一份独立的流水线目录（audio/analysis/stems/shots/clips/output/workflows），引擎（`webagent/engine.py`）以该目录为工作目录调用 `scripts/` 里的同一套脚本；单 worker 串行跑（GPU 独占、避免 index.json 冲突），视频按 ≤400s 分块并在块间重启 ComfyUI。
- **界面布局**：左侧只是导航，分两组：音乐（音乐创作 Music maker `#create` / 音乐库 Music Lib `#library`）和 MV（MV 制作 MV maker `#mv` / MV 库 MV Lib `#mvlib`），下面是设置 `#settings`，底部 Claude 状态、GPU 队列、语言。内容按 URL hash 路由（`webagent/static/nav.js`；另有 `#song/<id>`、`#mv/<项目>`，项目页属于 MV 库；浏览器后退可用）。音乐创作页是中间大输入框 + 分类卡片墙 + 最近的歌；MV 制作页是新建表单 + 最近 4 个 MV；音乐库/MV 库是卡片（封面是按 id 生成的渐变，无图片）；底部播放器 `playSong()`。轮询用的 `tab` 变量：歌曲页 = "music"，项目页 = "mv"。静态文件带 `Cache-Control: no-cache`，改 `static/` 不用重启服务器。
- **本地 LLM（Unsloth Studio，`webagent/llm_local.py`）**：设置页按任务（song/cover/concept/design/pick/qc）选 Claude 或本地模型；`brain._call(..., task=)` 路由，本地走 Studio 的 OpenAI 兼容 `/v1/chat/completions`（`response_format` json_schema strict、`enable_thinking`、`enable_tools: false`，图片转 base64 `image_url`，解析时去掉 `<think>` 和 ```json 围栏）。Studio 桌面版装在 `G:\Unsloth`，端口 8888；API Key 由用户在 Studio Settings → API 创建，和地址/模型一起存在 `.llm/unsloth.json`（不进 git）。**和 ComfyUI/YuE2 共用显卡**：Studio 有未写进文档的 `/v1/load`（`model_path`、`gguf_variant`、`max_seq_length: 0`）、`/v1/unload`、`/v1/status`（`loaded` / `model_identifier`）——本地任务前 `ensure_loaded()` 先停 ComfyUI（`BEFORE_LOAD` 钩子）再加载；`engine.comfy()` / `ensure_comfy()`（包括 YuE2 前的 stop）先 `release()` 卸载。日志写进当前任务（`llm_local.LOG`）。**自动启动（2026-12）**：`ensure_loaded` 连不上 Studio（`NotRunning`）且 `autostart`（默认开）时，用和桌面版相同的命令后台启动 `<studio>\bin\unsloth.cmd studio --api-only -H 127.0.0.1 -p 8888`（分离进程，服务器重启不影响；输出 `logs/unsloth_studio.log`；启动器取 `.llm/unsloth.json` 的 `launch` 或默认 `G:\Unsloth\studio\bin\unsloth.cmd`），约 8s 起来。质检连续 3 次出错（`QC_GIVE_UP`）就停止本轮，未查镜头留到下次。**上下文**：在 Studio 界面里手动加载的模型默认只有 8192 上下文、4 个并行槽（每槽约 2k），`ensure_loaded` 发现单槽上下文 < 配置的 `context`（默认 32768）就用 `max_seq_length`、`n_parallel: 1`、`cache_type_kv: q8_0`、`force_reload` 重新加载（Gemma 4 26B-A4B UD-Q3_K_XL 32k：约 22s、全部层在 GPU、约 15GB 显存）。开了 thinking 时推理也算 max_tokens，测试给 4000。`brain.ready(task)` 代替只看 Claude 的检查（质检、写歌草稿按钮）。**本地优先（用户 2026-11 决定，省 Claude token）**：所有任务默认 `local`；Studio 没开 / Key 被拒 / 模型加载失败时抛 `llm_local.Unavailable`，`brain._call` 在有 Claude key 时这一次改用 Claude 并写日志，没有就报错。模型输出质量问题（截断、坏 JSON）不回退。2026-11-26 全流程测试（Neon Harbor Drive，21 镜头）：概念 24s、分镜 1m45s（结构合规但动作单调）、首帧质检 ~40s/张、视频质检 ~43s/段（抓到了真问题）。
- **两部分**：
  - **音乐工作室**：曲库 `songs/<id>/`（`webagent/studio.py`，`song.json` 状态 + `song.log`），每首歌目录与流水线布局相同（audio/song.wav、analysis/score.abc + song_source.json、music/ 各次生成），`gen_music.py`/`suno_music.py` 以 `--root .` 在里面运行。新建：写描述让 Claude 写歌名/曲风/歌词（`brain.song_draft`），或自己写；引擎 YuE2 / Suno；也可导入音频文件。歌曲任务排在同一个 GPU worker（队列目标写作 `song:<id>`）。
  - **分类（只用内置）**：`data/genres_builtin.json`（59 个，id `b_*`，group genre/region/mood，自带曲风提示和「通常为纯音乐」标记）。新建歌曲可选分类：Claude 写歌时 `song_draft(..., genre)` 按分类写（描述可空）；「自己写歌词」时曲风预填分类提示；选「通常纯音乐」的分类会自动勾纯音乐；歌曲 `song.json` 存 `genre` 副本。**Spotify 分类已从界面去掉（2026-11）**：Spotify 2026 年 2 月起对开发模式应用移除了 `/browse/categories`、`/browse/new-releases`、`/markets`、音频特征/分析、推荐、相似歌手等（凭证有效也 403/404），剩下的 search/artist/track 也不再返回曲风、热度，对写歌没有用。`scripts/spotify_genres.py` 留作命令行工具（拿到 Extended Quota 才能用），`spotify_genres.all_categories()` 仍会合并它拉到的 `data/genres.json`（如果有）。
  - **点选式音乐设定**：YuE2 请求只认 `style/lyrics/cot/seed/abc/cfg_scale/id` + 每请求的 `abc_sampling`/`semantic_sampling`（temperature/top_p/top_k/repetition_penalty/max_tokens；默认 abc 0.7/0.9/30/1.005/4096，semantic 1.0/0.95/100/1.2/9000≈6 分钟）——没有 bpm/人声/负面提示字段，这些都写在 style 文本里。所以：歌曲 `settings`（曲风类型、人声、语言、情绪≤3、乐器≤6、BPM、长度；可选值在 `studio.OPTIONS`，页面和 Claude 结构化输出共用）由页面拼成英文 style（`composeStyle`，手改过的 style 标 `style_custom`，再改设定前先确认）；Claude 写歌时按已选设定写并回填 settings；长度只影响歌词长短。YuE2 选项 `yue`（`studio.YUE_CHOICES` → `gen_music.py` 参数）：作曲方式 cot full/melody/off（纯音乐强制 full）、创意度（abc temperature 0.55/默认/0.9）、风格贴合度（cfg 默认/1.2/1.5，cfg≠1 跑两路更慢更占显存）、加长乐谱（abc max_tokens 6144 + semantic 13000，防长歌截断）、种子（手填的种子原样用，否则重新生成自动 +1）。`gen_music.py` 对应参数 `--cot --cfg-scale --abc-temperature --abc-top-p --abc-max-tokens --max-tokens`；cot=off 没有乐谱时把旧 `analysis/score.abc` 改名，避免分析用到上一首的谱。
  - **封面**：歌曲第一次变成「可用」（YuE2 生成 / Suno 下载或导入 / 上传）且还没有封面时，自动排一个 `cover` 任务：`brain.cover_prompt` 按歌名/曲风/歌词/分类写图像提示词（没 Claude key 时用曲风拼一个简单提示词），`scripts/gen_cover.py` 用 t2i 工作流出 1024×1024 → `songs/<id>/covers/cover_<时间>.png`（保留历史）+ `cover.png`；`song.json` 存 `cover {file,prompt,idea,seed,t}`。ComfyUI 原本没开就用完关掉。封面失败只记 `cover_error`，不改歌曲状态。提示词里不要写 "album cover"/歌名（Qwen 会画标题 + 乱码小字）。歌曲页可「重新生成封面」（种子 +1）或自己写提示词。
  - **纯音乐**：歌曲勾选"纯音乐"（`instrumental`）就不需要歌词；Claude 写歌时描述里说纯音乐也会自动判定。Suno 用 `instrumental: true`；YuE2 用 `gen_music.py --instrumental`，按 YuE2 官方纯音乐流程分三步：空歌词 `--stage plan` 写谱 → `skills/yue2-music/instrumental/scripts/instrumental.py run --abc ... --prepare-only`（CPU，把 Vocal 旋律移到 Ins）→ 用 prepared 请求（带 `abc` 字段）以 `--low-vram` 渲染。不直接跑 instrumental.py 的生成：它没有 low-vram 选项、按 24GB 显卡写的。用纯音乐做 MV 时 concept 告诉 Claude 没人唱，分镜强制不对口型。
  - **MV 制作**：新建项目时从曲库选一首有音频的歌（`music.source="library"` + `song_id`），描述变为可选（画面想法）。concept 阶段 `brain.concept(brief, song)` 保留歌的标题/曲风/歌词，只设计画面；music 阶段 `import_song` 把音频、乐谱（YuE2 才有）、song_source.json、歌词复制进项目。项目歌曲步骤可"换一首"（`use_song`：概念画面不变，换歌词，分析起重置）。不选歌 = 旧方式（项目内 YuE2）；旧项目照旧。
- **分镜连续性规则（2026-11 借鉴开源短剧项目 Toonflow 的导演方法）**：`brain.design` 每行多了 `angle`（front/three-quarter/side/low/high，对口型只能 front/three-quarter/low）和 `gaze`（camera/partner/crowd/down/up）。`design.fix_cuts`：相邻两个镜头必须在「主体（kind+成员）/ 景别差 ≥2 档 / 机位角度族」里至少变一项，否则两段独立生成的视频接在一起像跳帧——只改拍法（solo 特写↔中景，否则换角度），不改动作内容，写进日志（GTA6 旧分镜 40 个切点里有 5 个这种问题）。站位固定：概念里第一个成员永远在观众左侧，提示词自动写画面左右（背影镜头左右镜像）。首帧锁定：solo 写「X is the only person in the frame」、双人写「exactly two people / two separate bodies」，动作里没写视线时补 gaze。旧的 design_rows 缺字段时按 front/camera 补。
  - **多样性（本地模型分镜"全是看镜头微笑"后加，2026-11）**：`brain.design` 现在收到概念上下文（歌名/曲风/画面想法/舞台描述/灯光描述/成员形象，以前只有名字和灯光 key，模型不知道舞台上有车）；规则加了 VARIETY（动作 = 姿势 + 舞台位置 + 表情，舞台道具承担约 1/3 人物镜头，允许的姿势清单，不重复措辞，插入镜头也要不同，动作里不写景别/机位）。本地模型时 schema 在 rows 前多一个 `plan` 字段（先按段落规划）。`design.variety` 软检查（空泛动作 >25%、措辞重复、舞台道具几乎没用）→ 带反馈重做一次，仍有问题就接受并记日志。实测同一首歌：道具镜头 0→7，空泛动作 18/18→约 6/16，每次 ~107s。
  - **分镜编辑器（`static/board.js`，2026-11，参考 Freebeat / Neural Frames 的"先改分镜再渲染"）**：分镜阶段面板 = 时间轴（按秒宽度、段落条、首帧缩略图）+ 单镜头编辑（类型/成员/口型/景别/机位/视线/灯光/动作/运动/结束状态）+ 拆分/合并/锁定 + 一句话让模型改（`brain.revise_design`，返回完整分镜，锁定行由 `design.restore_locked` 强制还原，存为 `st["board_proposal"]` 供对比后应用/放弃）+ 静帧预览（`task_animatic` → `assemble.py --stills --width 640 --height 360`，~10s）。保存走 `POST /api/projects/<id>/board`（`design.clean_board_row` 校验输入 + `validate`）→ 引擎 `board_apply`：按内容键（`design.frame_key`/`clip_key`）把未改镜头的首帧/视频/质检/提示词覆盖搬到新 id（id 按位置编号，拆分后会移位），只有改过的镜头要重做；旧 index 备份为 `index_old_<时间>.json`；有缺的阶段改回 pending。质检只查还没查过的镜头。没首帧的镜头在拼接时用舞台底图代替黑屏。
  - **创建选项（`st["opts"]`，引擎 `opts()`）**：`vmode` stage（舞台表演，原来的）/ story（概念多 `locations` 2–4 个，每个一张场景底图 `shots/plates/<key>.png`，分镜行多 `location` 字段，首帧提示词不写舞台；`brain.VMODE_CONCEPT/VMODE_DESIGN` 追加规则）/ visualizer（成员为空，全部空镜；只排除人。概念多 `subjects` 1–3 个固定外观的主体（如 brief「霓虹都市 赛车飙车」→ 黑色超跑、白色漂移车），分镜 ≥2/3 镜头要在动作里写出主体，`design.variety` 不到一半就带反馈重做一次；`brain._keep_subjects` 去掉底图里模型照「空舞台」习惯写的 "no cars"——2026-11 Trap GTA 测试里就是这句让整支 MV 没有车）/ lyric（画面同 stage，`scene_mode()` 映射，字幕默认开）；`style`：`data/mv_styles.json` 的画风预设（concept 后用预设的 frame_style/video_style 覆盖）；`aspect` 16:9 / 9:16 / 1:1（`ASPECTS`：Qwen 帧、LTX 视频、成片尺寸，16:9 不传参数保持旧默认）；`range` full / chorus（第一段副歌）/ first45 / `{"bars":[a,b]}`（`bar_range()`：分镜只覆盖这些小节，`build_shots.py --bars a-b`，拼接 `--start/--end`）。分镜编辑器顶部可改范围/画幅（`POST /api/projects/<id>/opts` 后重新设计分镜）。底图提示词文件 `<key>.prompt.txt` 末尾带 `[画幅]`，变了就重新生成（旧图改名保留）。
  - **后期（`st["post"]`，`post_args()`）**：卡拉 OK 字幕 `scripts/captions.py`（ASS；有 `analysis/lyrics_timing.json` 时按 Whisper 对齐的真实演唱时间逐词高亮，否则按小节均匀分配；样式 classic/bold/minimal）；鼓点效果 `scripts/beat_fx.py`（Demucs 鼓轨低频 onset ≈ 底鼓，没有鼓轨退回节拍网格；亮度闪 pulse、推镜 punch，可限副歌/高能量段）→ `analysis/fx.json`；调色预设（`assemble.GRADES`）；放大 1080p（lanczos，不是 AI 超分）。`assemble.py` 新参数 `--edits --fx --captions --grade --upscale`：效果在每段里按绝对时间算（ffmpeg 表达式，`eq`/`scale eval=frame`），转场是"进入本镜头"的 fade-in（白闪/黑场/淡入，在自己的时间槽里，不移动切点），收尾一次重编码。每镜头剪辑（起始偏移、转场）存在 `overrides[sid]` 的 `offset`/`trans`，写成 `shots/edits.json`；对口型镜头不偏移。镜头弹窗可选首帧/视频的历史版本（`POST /choose`，换版本清掉该镜头的 QC）。
  - **状态链**：每行还有 `end_state`（镜头结束时成员的姿势/站位，用名字写）；规则要求同一成员的下一个镜头从这里接上（服装/配饰不凭空变化，只在段落切换时合理地重置姿势）。`design.state_chain` 给每行算 `prev_state`（每个成员最近一次出场的 end_state，多人用 " / " 连接），存在 design_rows.json；运动提示词末尾加 "the shot ends with …"（名字换成 the woman/the man，同性别时用 video_desc）；首帧质检带上 prev_state，只在明显矛盾（换装、左右互换）时判失败。分镜表在有状态时多两列「接上一镜 / 结束状态」。
- **角色库（`cast/<id>/cast.json` + `ref.png`，`webagent/cast.py`，不进 git）**：成员参考图步骤里每个已选图的成员有「存入角色库」（同一项目同名成员再存 = 更新）。新建 MV 可选最多 2 个角色（`cast_ids`，存为项目 `st["cast"]`）：concept 阶段 Claude 只围绕他们设计舞台/灯光，成员数据由代码直接覆盖（不信任模型照抄）并带 `cast_id`；refs 阶段直接复制角色库的 ref.png 为 `<名>_cand0.png` + `<名>.png`（不生成、不用 ComfyUI），其余成员照常生成。删除移到 `trash/cast/`。导航「角色库」`#cast`。
- 阶段：concept → music(YuE2) → analysis(--stems) → refs(`scripts/gen_refs.py`) → design(`webagent/design.py` 把 Claude 的分镜行套上表演版 v2 规则模板写成 shot_design.py → build_shots → 舞台底图) → frames(+QC) → videos(+QC) → assemble。模式：review（每个关键节点等用户确认，可改提示词、单镜头重做）/ auto（一路跑完）。
- 为支持任意项目，脚本加了可选覆盖：`gen_music.py --root`，`gen_frames.py` 读 `MV_FRAME_STYLE`/`MV_KEEP_NEUTRAL`，`gen_videos.py` 读 `MV_VIDEO_STYLE` 和 members.json 的 `video_desc`，`build_shots.py` 用 members.json 的 `noun`。不设这些时行为与原来一致。
- **发布到 YouTube（2026-11，`webagent/publish.py` + `scripts/youtube_api.py`）**：成片阶段下方「发布到 YouTube」面板 → 「准备发布素材」（独立线程，不占 GPU 队列）：模型写标题/简介/标签/Shorts 标题（`brain.publish_meta`，任务 `publish`；GPU 队列正在跑时本地模型会停掉 ComfyUI，所以这时改用 Claude，没 key 就用模板）、缩略图（副歌里有人物/近景的已选首帧，1280×720）、竖屏 Shorts（第一段副歌，按小节切 ≤59s，1080×1920；16:9/1:1 叠在自身模糊背景上，9:16 直接裁剪）→ `<项目>/publish/`，状态在 `st["publish"]`。用户检查修改文案、勾选权利确认后点上传（`POST /publish/upload` 必须 `confirm_rights`；**上传 = 公开发布，只能由用户在网页点击，Claude 不要替用户调用**）。上传默认「私享」，`containsSyntheticMedia: true`（AI 内容声明），分类 10 Music；可续传分块上传；Shorts 不设缩略图（API 不支持），自定义缩略图需频道已验证手机（失败只记日志）。账号：设置页「YouTube 发布」选 Google Cloud 下载的 OAuth 客户端 JSON（桌面应用）→ `.youtube/client_secret.json`（不进 git）→ 登录（回调 `:8700/api/youtube/callback`，CLI `youtube_api.py login` 用 `:8701/`）。**平台限制**：未通过 YouTube API 审核的 Cloud 项目上传的视频一律锁定私享（要在 YouTube Studio 手动公开，或申请审核）；同意屏幕在「测试」状态时 refresh token 7 天过期；`videos.insert` 每天约 100 次。面板显示歌曲版权提示（`publish.rights`：YuE2 = 你是创作者；Suno 免费套餐的歌不能商用；上传音频要自己有版权）。TikTok 尚未做（开发者应用审核前也只能发私密）。**两种发布方式**（面板顶部切换，记在 localStorage `mv_pubmode`）：「API 自动上传」（上面这套，需要 Google Cloud OAuth 客户端）和「手动上传」（不需要 Google Cloud：下载成片/缩略图/Shorts、打开 YouTube Studio、一键复制标题/简介/标签，提示在 Studio 里勾「经过修改或合成的内容」；发布后贴链接 `POST /publish/record` 记到「已上传」，`manual: true`）。手动上传不受未审核项目锁私享的限制。
- **多平台发布（2026-11）**：发布面板顶部是平台标签（YouTube / 微信视频号 / 抖音 / B站 / 小红书，「⚙ 平台」勾选显示哪些，localStorage `mv_pubpfs`/`mv_pubpf`）。YouTube 照旧（顶层 meta/shorts_meta/assets）；其他平台定义在 `publish.PLATFORMS`（字段名与字数上限、话题写进描述 `hash` 还是单独标签 `list`（B站）、封面尺寸 3:4 1080×1440 / B站 16:10 1920×1200、发布页链接、AI 声明等步骤），状态在 `st["publish"]["pf"][平台] = {meta, assets}`。`prepare_platform`：`brain.platform_meta`（简体中文，按平台风格，任务 `publish`；失败用模板）+ 封面 `publish/<平台>_cover.jpg` + 共用竖屏副歌片段 `publish/vertical.mp4`（成片不变就复用）。国内平台没有个人可用的上传 API，全部手动发布：下载、打开创作者后台、复制文案，贴链接 `POST /publish/record {platform}` 记录。接口 `prepare/meta/record` 多了 `platform` 参数（默认 youtube）。
- **删除**：音乐库/MV 库卡片悬停的 🗑 和歌曲页/项目页的「删除」→ `POST /api/songs/<id>/delete`、`/api/projects/<id>/delete`，把整个目录移到 `trash/songs|projects/<id>_<时间>/`（不真删，手动移回即可恢复；`trash/` 不进 git）。有任务在跑或排队时拒绝（409）。删歌不影响已用它做的 MV（项目里有音频/乐谱副本）。
- 重跑 music/refs/design 会把旧的 frames/clips index.json 改名为 `index_old_<时间>.json`（文件都保留）。
- **可选 ComfyUI 工作流**：角色 t2i / edit1 / edit2 / edit3 / i2v / lipsync。`scripts/wf_bindings.py` 定义内置默认（原来写死的节点号）和“参数 → [节点, 输入]”映射；脚本从项目的 `workflows/bindings.json` 读取覆盖，没有该文件时行为与原来完全一致。网页“工作流”按钮：每个角色选库里的工作流，或导入 API 格式 JSON（自动猜节点，用户在下拉框核对；视频可映射秒数或帧数+帧率+N×k+1 规则）。用户工作流库在 `workflows/user/` + `workflows/library.json`，项目里存一份副本。
- **MiniMax H3（库里两条，只用于 i2v，无对口型）**：20 步版 ~15 分钟/镜头，内存紧张时会崩；“8 步加速”版（105:126=True）实测 284s/镜头（含冷加载），运镜比 LTX 稳（LTX 常自己推近）、人群更有动感，需 ~20GB 空闲内存。库条目可带 `est_seconds`（每镜头预计秒数）和 `chunk_budget`（每次 ComfyUI 会话的秒数预算），引擎据此分块；视频阶段按角色分组（先全部 i2v 再全部 lipsync），一个块里不混两个模型。
- **内存检查（2026-11，本地模型全流程测试时服务器因内存不足被 Claude Code 杀掉后加的）**：本机 32GB 内存，LTX 渲染时 ComfyUI 占 ~19.5GB。`engine.need_ram`：首帧前要 ≥10GB（`RAM_FRAMES_GB`）、每个视频块启动 ComfyUI 前 ≥16GB（`RAM_VIDEOS_GB`，库条目可设 `min_free_ram_gb`，H3 约 20）空闲内存；不够时先卸载本地 LLM、停 ComfyUI，仍不够就 `NeedsUser` 暂停（提示关闭大程序后继续），而不是硬跑到进程被杀。`ram_watch` 在脚本运行中每 10s 采样，空闲 <2.5GB 时写日志。另外：Claude Code 在空闲且内存紧张时会杀掉它启动的后台进程（包括用 Bash 后台启动的 webagent 服务器）——长跑时最好用 `start_webagent.bat` 自己启动服务器。
- **停止与断点续跑（2026-12）**：「停止当前任务」立即结束进程（正在生成的镜头作废）；「本镜头完成后停止」（`POST /api/cancel {"soft": true}`）写 `<项目>/.stop_after_shot`，`gen_frames.py`/`gen_videos.py` 每个镜头开始前看环境变量 `MV_STOP_FILE` 指向的这个文件，有就退出，引擎随后按取消处理（阶段 `error` + `cancelled`）。首帧/视频阶段只做 index 里还没有的镜头，按钮显示「从断点继续（已完成 X/N）」；其他阶段整步重跑。质检不通过、正在重做时被停：结果里带 `redo`（当时的版本数），续跑时 `qc_loop` 先补渲染（已出新版本的不重做，修正提示词已在 overrides 里不再追加）再复查。视频块中途失败（内存不足时 ComfyUI 报 `HostBuffer.read_file_slice failed`）会重启 ComfyUI 重试一次这一块里没出来的镜头。
- **空镜里冒出人（2026-12，Double S s005 换 8 个种子都有个女孩跳进来）**：LTX cfg=1 不认否定词，"no people" 反而把人带进来；运动提示词要首帧里没有的东西「跳进画面」，模型就自己造一个会跳的（多半是人）；画风后缀里 "hair" 也暗示有人。现在：空镜运动提示词用正面描述（只有场景和首帧里已有的物体在动），质检修正去掉 no/without 片段（`engine.positive_fix`），无成员镜头的视频风格去掉 hair 字样。要物体入画，先把它画进首帧。
- 服务器不会热加载代码：改了 `webagent/` 必须重启服务器（`scripts/` 是子进程，立即生效）。端口 8700 被旧进程占着时 `python -m webagent` 会提示并退出。

## 模型选择（按镜头类型）
| 镜头 | 模型/工作流 | 备注 |
|---|---|---|
| 抽象、音频反应 | LTX 2.3 + Audio-Reactive LoRA；或 AnimateDiff + Yvann-Nodes | 16GB 轻松 |
| 一般场景空镜 | Wan 2.2 5B（720p）或 14B fp8/GGUF（480p 起步） | 14B 需内存卸载，较慢 |
| 人物唱歌 | Wan2.2-S2V 或 InfiniteTalk（fp8） | 先用 480p、短段落测试 |
| 修口型 | LatentSync | 后处理 |
| 跳舞 | Wan Dancer | |

## Git / GitHub
- 公开仓库 https://github.com/shi0275206485-dev/Arti-2M（分支 `main`）。只提交代码和设计源文件；`.gitignore` 排除所有生成的媒体（projects/ songs/ music/ audio/ stems/ clips/ output/ analysis/ shots 下的 frames/plates/stage*）、`.venv/`、`logs/`，以及凭证 `.suno/`、`.spotify/`。公开仓库：提交前确认没有密钥、令牌或个人信息。
- 分支：`main` = 稳定版本（打标签，`v0.1` 起），`dev` = 日常开发。新改动提交到 `dev`；合并回 `main` 和打新标签只在用户要求时做。
- 本仓库提交身份是 GitHub noreply 邮箱（仓库级 `git config user.email`），不要改回个人邮箱。只在用户要求时提交/推送。

## 工作规则
- 先低分辨率、短时长测试构图和节奏，用户确认后再出高清。
- 镜头时长对齐到节拍：切点优先落在 downbeat（小节第一拍），副歌加快切换频率。
- 提交大批量生成前，先告知用户镜头数和预计耗时，并确认。
- 不要删除 `clips/` 中已生成的片段；重新生成时用新文件名。
- 修改工作流时只改 API JSON 里的参数节点（提示词、种子、帧数、分辨率），不要重排节点 ID。
