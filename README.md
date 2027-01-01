# create-0101-1

爸爸的收音机：按住说一句话，就能听评书、广播、新闻。平板上装一次 APK，以后的界面和功能都在服务器上更新。

| 目录 | 内容 |
| --- | --- |
| `demo/` | 后端（FastAPI）：听懂指令、找节目、写新闻稿、语音 |
| `ui/` | 界面，由后端挂在 `/app/` |
| `android/` | 安卓外壳，打开服务器上的界面 |
| `render.yaml` | Render 部署配置 |

## 放到 Render

1. 打开 https://dashboard.render.com/blueprints ，点 New Blueprint Instance，选这个仓库（会读取 `render.yaml`）。
2. 按提示填变量：

| 变量 | 要不要填 | 说明 |
| --- | --- | --- |
| `ACCESS_CODE` | 必填，至少 10 位 | 访问码。不填的话整个网站都打不开，防止陌生人花掉额度 |
| `DASHSCOPE_API_KEY` | 要语音就必填 | 阿里云百炼：听懂说话和朗读 |
| `ANTHROPIC_API_KEY` | 和下一个至少填一个 | Claude 的密钥 |
| `API_URL` | 同上 | 阿里云函数网关地址，不需要密钥。两个都填时先用 Claude，用不了再换网关 |

3. 部署完打开 Render 给的网址，输入一次访问码就能用。以后 main 有新提交会自动更新。

密钥、网关地址、访问码都只在 Render 上，仓库里没有。

| 其他变量 | 默认 | 作用 |
| --- | --- | --- |
| `CLAUDE_MODEL` | `claude-opus-5-5` | 用哪个 Claude |
| `AI_MODEL` / `AI_MODEL_FAST` | `qwen4-max` / `qwen-plus` | 网关写稿 / 听指令用的模型 |
| `WRITER` | `claude` | 写稿先用谁：`claude` 或 `deepseek`（要另填 `DEEPSEEK_API_KEY`） |
| `HOME_CITY` | `北京` | 问天气时的默认城市 |
| `AI_DAILY_CALLS` | 500 | 每天最多调用几次大模型（服务重启后重新数） |
| `NEWS_PREWARM` | 0 | 提前生成新闻。免费档会反复休眠醒来，开着会重复花钱 |
| `SYNC_MIN` | 180 | 平板熄屏时隔多久来对一次表（分钟） |
| `DATA_DIR` | 不设 | 付费档挂了持久磁盘时，指到磁盘路径 |

## 免费档要知道的

- 15 分钟没人用会休眠，再打开要等约 1 分钟。
- 休眠后服务器上的数据会清空。提醒和收听进度平板上存着一份，服务器醒来后会自动恢复；新闻缓存会重新生成。
- 提醒由平板自己的闹钟响，服务器睡着也不影响。

## 改界面

改 `ui/` 里的文件，把 `ui/version.json` 的版本号改大，推到 main。平板会自己换成新的。
