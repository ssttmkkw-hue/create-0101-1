# 爸爸的收音机 · 可行性验证 Demo

验证一件事：**一句话 → AI 听懂 → 找到资源 → 播放**，像小爱同学那样，而不是纯 AI 聊天。

## 怎么跑

```bash
cd demo
./run.sh            # 第一次会自动建环境、生成测试音频库
```
浏览器打开 http://localhost:8770 。页面最下方有"测试面板"，可以打字代替说话。

## 填 key（.env）

打开 `demo/.env`，填：

| 变量 | 用途 | 不填会怎样 |
|---|---|---|
| `DEEPSEEK_API_KEY` | 听懂指令（函数调用）、写新闻稿 | 改用关键词规则，只认固定说法 |
| `CLAUDE_API_KEY` | 可选：写稿；DeepSeek 不可用时也负责听懂指令。留空时自动读 `~/claude-api-key.env`（可用 `CLAUDE_KEY_FILE` 改路径），key 不必复制进项目 | 只用 DeepSeek |
| `DASHSCOPE_API_KEY` | 阿里云百炼：语音识别 Paraformer + 语音合成 CosyVoice | 只能打字；朗读用 Mac 系统语音 |
| `API_URL` | 自建的阿里云函数网关地址，不需要密钥。DeepSeek、Claude 都用不了时用它 | 不用 |
| `ACCESS_CODE` | 访问码，本机可以不设，Render 上必须设 | 本机不拦 |

填完重启 `./run.sh`，再跑一键自检：
```bash
.venv/bin/python -m tools.test_keys
```
它会用 16 句口语化的说法测试意图识别准确率（有 DeepSeek 用 DeepSeek，否则用 Claude），分别让 DeepSeek 和 Claude 各写一篇新闻稿（存在 `data/cache/news/`），再测阿里云语音合成和识别。

## 资源层（四种来源）

| 来源 | 位置 | 说明 |
|---|---|---|
| 本地音频库 | `library/分类/作者/作品/第001回.mp3` | 评书主力。把文件放进去就自动被索引，文件名里的"第N回"或数字就是集数 |
| 广播直播 | `data/stations.json` | 11 个台，已实测全部能播 |
| 新闻早报 | `data/feeds.json` → AI 写稿 → 合成语音 | 中新网 7 个 RSS，每 3 小时自动更新 |
| AI 讲堂 | 现场生成 | 库里没有的历史话题，AI 讲一期约 5 分钟的节目 |

测试用的"假评书"由 `tools/make_sample_library.sh` 用系统语音生成，换成真实音频时直接删掉 `library/` 下的内容。

## 扩展功能（app/extras.py）

| 说法示例 | 功能 | 来源 |
|---|---|---|
| 早上好 / 开始今天的节目 | 问好 + 日期 + 天气 + 接着播新闻早报 | 组合 |
| 明天要不要多穿点 / 石家庄后天下雪吗 | 天气 + 穿衣出行提醒（默认城市 `HOME_CITY`） | Open-Meteo，免 key |
| 刚才那个 C919 的新闻细说说 | 找到新闻原文，AI 改写成约 400 字口播 | 中新网原文 + AI |
| 想听段豫剧 / 来段相声 / 打开河北交通广播 | 电台列表里没有的，去开放电台目录搜，真拉流验证能播才放，并记住（`data/found_stations.json`） | radio-browser |
| 每天晚上八点提醒我吃降压药 / 我设了哪些提醒 | 定时提醒，到点压低节目声音念两遍 | 本地 |
| 你说啥？没听清 | 把刚才那句再说一遍 | 本地 |
| 我想听岳飞传 / 放点于谦的相声 / 听黄帝内经养生 | 音频库没有的，去公开播客目录搜专辑，验证能播后并入音频库（`data/podcasts.json`），续播、下一集、"第三回"都能用；点名的播讲人对不上会如实说 | Apple Podcasts 搜索 + 各平台公开 RSS |
| 今天股市怎么样 | 上证、深证、创业板收盘点数和涨跌，只报数不给建议 | 腾讯行情公开接口 |

> 网上专辑的音频地址各平台规则不同：有的只允许播客 App 访问，网页 Demo 里会播不了（安卓 App 用自己的播放器，以"播客客户端"身份访问即可）。

## 文件

```
app/server.py     接口：/api/command（一句话→动作）、/api/asr、/api/tts、/api/news/audio …
app/intent.py     DeepSeek 函数调用 + 关键词规则兜底
app/resources.py  音频库索引、电台、播放进度
app/content.py    新闻抓取 + AI 写稿、AI 讲堂
app/voice.py      阿里云 CosyVoice / Paraformer（WebSocket）
app/extras.py     天气、新闻细说、在线搜电台、定时提醒、早间节目
app/llm.py        DeepSeek（OpenAI 兼容接口）+ Claude（官方 SDK）；意图识别顺序：DeepSeek → Claude → 关键词规则
web/index.html    模拟 App 的大按钮界面（按住说话、播放器、测试面板）
tools/            电台探测、自检、测试音频生成
```

## 网页 Demo 和将来安卓 App 的区别

- 电台直播流在网页里有跨域限制，所以 Demo 经 `/api/hls` 转发一次；**安卓原生播放器（Media3/ExoPlayer）直接播原地址**，不需要转发。
- 这个后端（意图识别、资源索引、新闻生成、key 保管）将来部署到阿里云函数计算或轻量服务器，安卓 App 只负责录音、播放和界面。

## 精选清单（tools/curate.py）

爸爸常听的评书、相声、历史等，挨个去播客目录搜、实测能播后固定一个版本，避免每次随机搜。

```bash
.venv/bin/python -m tools.curate scan    # 搜索+验证 → data/curate_scan.json（有缓存，被限流会停下，下次只补没搜的）
.venv/bin/python -m tools.curate apply   # 写进 data/podcasts.json（标 curated），并生成 ../精选清单.md
```

换版本：改 `data/curate_scan.json` 里那部作品的 `pick`（候选序号，-1 不要），加 `"manual": true`，再 `apply`。
点名时本地音频库优先，其次精选版，最后才现搜。
