# 用 VLX-VR 评测 MINERVA

英文版：[README.md](README.md)。

这个目录把本地 MINERVA 题目和视频交给 VLX-VR 的公开流式接口，再统计选项准确率和 reasoning 一致率。需要 Python 3.10+、平台上的 API endpoint、access token，以及模型 `vlx-vr` 的调用权限。

在 VLX-VR 仓库根目录安装依赖：

```bash
python -m pip install requests
```

## 如何申请 key

打开 Om AI 开发者平台。

1. 进入 **API → Authentication**，复制 **API endpoint**。控制台里的示例形态是 `https://api.om-agent.cn`。把它设为环境变量 `OM_API_ENDPOINT`。
2. 进入 **API → Access Tokens**，点 **+ Add** 新建 access token。token 可能只显示一次，复制后设为 `OM_API_KEY`。
3. 调用时使用请求头 `Authorization: Bearer $OM_API_KEY`。同一页上的 AK/SK 用于签名流程，本脚本不使用 AK/SK。

不要把 access token 写进仓库、命令行参数、日志或截图。脚本只从环境变量读取 `OM_API_KEY`。

## 如何调用

脚本按 `notebooks/vlx_vr.ipynb` 的 Python 示例发请求：

```http
POST {OM_API_ENDPOINT}/os/v2/vlx/vr/stream
Authorization: Bearer {OM_API_KEY}
Content-Type: application/json
Accept: text/event-stream
```

请求体使用 `model: vlx-vr`、一条 `user` 消息，以及 `stream: true`、`thinking: true`。默认 `temperature` 为 `0.7`，`reasoning_effort` 为 `medium`。视频题的消息内容是文本题干加一个 `video_url`。接口返回 SSE：`choices[0].delta.reasoning_content` 拼成模型 reasoning，`choices[0].delta.content` 拼成模型答案。

答对之后，脚本用同一个模型和同一个流式接口再发一次纯文本请求，判断模型 reasoning 和 JSON 里的 reference reasoning 是否是同一套分析。这次判定的 `temperature` 固定为 `0`。

## 数据怎么准备

从 [google-deepmind/neptune](https://github.com/google-deepmind/neptune) 的 MINERVA 一节下载标注 JSON。仓库 README 给出的文件是 [minerva.json](https://storage.mtls.cloud.google.com/neptunedata/minerva.json)。JSON 必须是对象数组。每条使用这些字段：

| 字段 | 含义 |
| --- | --- |
| `key` | 题目编号 |
| `video_id` | YouTube 视频 ID，或包含该 ID 的 YouTube URL |
| `question` | 题干 |
| `answer_choice_0` … `answer_choice_4` | 五个选项全文 |
| `answer_id` | 正确选项的整数下标 |
| `answer` | 正确选项全文 |
| `question_type` | 题型，准确率按这个字段分组 |
| `split` | 数据划分 |
| `category` | 类别 |
| `reasoning` | 标注里的参考推理 |

按 `video_id` 从 YouTube 下载视频，放到一个目录里。文件名用 11 位 YouTube ID，扩展名用 `.mp4`、`.webm`、`.mkv`、`.mov` 或 `.m4v`，例如 `videos/dQw4w9WgXcQ.mp4`。`video_id` 如果本身是 YouTube URL，脚本会从中取出这个 ID 再找文件。

VLX-VR 接口要的是服务端能下载的 `video_url.url`，不会读取运行机器上的本地路径。把同一个 `videos/` 目录放到 HTTP 服务上，让 URL 前缀加上文件名就能打开对应视频。评测时用 `--video-base-url` 或环境变量 `VLX_VR_VIDEO_URL_BASE` 传入这个前缀。

## 怎么跑 run.py

在 VLX-VR 仓库根目录执行。先检查标注和本地文件，这一步不需要 key，也不会发请求：

```bash
python scripts/eval/minerva/run.py \
  --json /path/to/minerva.json \
  --videos /path/to/videos \
  --dry-run
```

确认缺视频数量后，再跑正式评测。`--output-dir` 必须是还不存在的新目录。`--limit 1` 可以先跑一条。

```bash
export OM_API_ENDPOINT='https://api.om-agent.cn'
export OM_API_KEY='在 Access Tokens 页面复制的 token'
export VLX_VR_VIDEO_URL_BASE='https://example.com/videos'

python scripts/eval/minerva/run.py \
  --json /path/to/minerva.json \
  --videos /path/to/videos \
  --output-dir /tmp/minerva-vlx-vr
```

`--model` 默认是 `vlx-vr`。`--timeout` 默认 600 秒。`--keys` 只跑列出的 `key`。

## 输出是什么

每答完一题，就把当时已完成的记录写入 `predictions.json`。每条是一个 JSON 对象，其中：

- `model_answer`：解析后的模型选项全文
- `model_answer_id`：解析后的选项下标
- `reasoning`：模型流式输出的 reasoning
- `correct`：模型答案和标注正确选项一致时为 `true`
- `reasoning_consistent`：仅在答对且评判成功时为 `true` 或 `false`
- `status`：`ok`、`missing_video`、`invalid_item`、`request_error`、`parse_error` 或 `judge_error`

模型答案和标注里的 `answer` 全文一致，或解析出的选项下标和 `answer_id` 一致，记为答对。编号和全文互相矛盾时记为 `parse_error`，不猜一个对错。

全部跑完后打印并写入 `metrics.json`：

- **总准确率**：答对题数 / 成功解析出模型答案的题数。同时打印每个 `question_type` 的同样算法。
- **答案正确且 reasoning 一致**：评判为一致的题数 / 答对题数。分母是答对的题数，不是全部题目，也不是成功解析的题数。
- 缺视频、条目无效、请求失败、答案解析失败都记在对应记录的 `status` 和 `error` 里，并继续后面的题。这些题不进入总准确率分母，脚本也不会把它们算成 0 分或 100 分。
- reasoning 评判失败时，该题已经计入答对分母，但不计入「reasoning 一致」的分子。这只说明没有得到一致性结论，脚本不会改写它的选项对错。

没有可评分作答时，总准确率打印「未计算」。没有答对的题时，reasoning 一致率打印「未计算」。中断时会保留已经写好的 `predictions.json`，`metrics.json` 里的 `complete` 为 `false`，打印的分数只覆盖已完成的条目。
