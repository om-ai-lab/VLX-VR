# Evaluate MINERVA with VLX-VR

Chinese version: [README_zh.md](README_zh.md).

This directory sends local MINERVA questions and videos to the public VLX-VR streaming API, then reports choice accuracy and reasoning consistency. It requires Python 3.10+, a platform API endpoint, an access token, and permission to call the `vlx-vr` model.

From the VLX-VR repository root, install the dependency:

```bash
python -m pip install requests
```

## How to get a key

Open the Om AI developer platform.

1. Go to **API → Authentication** and copy the **API endpoint**. The console example looks like `https://api.om-agent.cn`. Set it as `OM_API_ENDPOINT`.
2. Go to **API → Access Tokens** and click **+ Add** to create an access token. The token may be shown only once. Copy it and set it as `OM_API_KEY`.
3. Calls use the header `Authorization: Bearer $OM_API_KEY`. AK/SK on the same page is for signed requests. This script does not use AK/SK.

Do not put the access token in the repository, command-line arguments, logs, or screenshots. The script reads `OM_API_KEY` only from the environment.

## How a call is made

The script follows the Python example in `notebooks/vlx_vr.ipynb`:

```http
POST {OM_API_ENDPOINT}/os/v2/vlx/vr/stream
Authorization: Bearer {OM_API_KEY}
Content-Type: application/json
Accept: text/event-stream
```

The body uses `model: vlx-vr`, one `user` message, `stream: true`, and `thinking: true`. The default `temperature` is `0.7` and the default `reasoning_effort` is `medium`. A video question sends the question text plus one `video_url`. The endpoint returns SSE: `choices[0].delta.reasoning_content` is concatenated into the model reasoning, and `choices[0].delta.content` is concatenated into the model answer.

After a correct answer, the script sends one more text-only request to the same model and the same streaming endpoint. That request decides whether the model reasoning and the reference reasoning in the JSON describe the same analysis. The judge call uses `temperature` `0`.

## How to prepare the data

Download the annotation JSON from the MINERVA section of [google-deepmind/neptune](https://github.com/google-deepmind/neptune). The file linked from that README is [minerva.json](https://storage.mtls.cloud.google.com/neptunedata/minerva.json). The JSON must be an array of objects. Each object uses these fields:

| Field | Meaning |
| --- | --- |
| `key` | Question id |
| `video_id` | YouTube video id, or a YouTube URL that contains it |
| `question` | Question text |
| `answer_choice_0` … `answer_choice_4` | Full text of the five options |
| `answer_id` | Integer index of the correct option |
| `answer` | Full text of the correct option |
| `question_type` | Question type. Accuracy is grouped by this field |
| `split` | Data split |
| `category` | Category |
| `reasoning` | Reference reasoning from the annotation |

Download each video from YouTube by `video_id` and put it in one directory. Name the file with the 11-character YouTube id and use `.mp4`, `.webm`, `.mkv`, `.mov`, or `.m4v`, for example `videos/dQw4w9WgXcQ.mp4`. When `video_id` is a YouTube URL, the script extracts that id and looks up the file.

The VLX-VR API requires a `video_url.url` that the service can download. It does not read a local path on the machine running the script. Host the same `videos/` directory over HTTP so that the URL prefix plus the filename opens the matching video. Pass that prefix with `--video-base-url` or `VLX_VR_VIDEO_URL_BASE`.

## How to run run.py

Run from the VLX-VR repository root. Check the annotations and local files first. This step does not need a key and does not send requests:

```bash
python scripts/eval/minerva/run.py \
  --json /path/to/minerva.json \
  --videos /path/to/videos \
  --dry-run
```

After checking how many videos are missing, run the evaluation. `--output-dir` must be a directory that does not exist yet. `--limit 1` runs a single item first.

```bash
export OM_API_ENDPOINT='https://api.om-agent.cn'
export OM_API_KEY='token copied from the Access Tokens page'
export VLX_VR_VIDEO_URL_BASE='https://example.com/videos'

python scripts/eval/minerva/run.py \
  --json /path/to/minerva.json \
  --videos /path/to/videos \
  --output-dir /tmp/minerva-vlx-vr
```

`--model` defaults to `vlx-vr`. `--timeout` defaults to 600 seconds. `--keys` evaluates only the listed keys.

## What the output is

After each question, the script writes every finished record to `predictions.json`. Each record is a JSON object:

- `model_answer`: parsed full text of the model's chosen option
- `model_answer_id`: parsed option index
- `reasoning`: reasoning concatenated from the model stream
- `correct`: `true` when the model answer matches the annotated correct option
- `reasoning_consistent`: `true` or `false` only when the answer is correct and the judge call succeeds
- `status`: `ok`, `missing_video`, `invalid_item`, `request_error`, `parse_error`, or `judge_error`

An answer is correct when its text matches the annotated `answer`, or when the parsed option index matches `answer_id`. If the index and the text contradict each other, the record is `parse_error`. The script does not guess a verdict.

When the run finishes, the script prints the scores and writes `metrics.json`:

- **Overall accuracy**: correct answers / answers whose model choice was parsed. The same ratio is printed for each `question_type`.
- **Correct answer and consistent reasoning**: answers judged consistent / correct answers. The denominator is the number of correct answers. It is not the full set, and it is not the number of parsed answers.
- Missing videos, invalid items, request failures, and answer parse failures are stored on the record as `status` and `error`, and the run continues. Those items stay out of the overall accuracy denominator. The script does not score them as 0 or 100.
- When the reasoning judge fails, that item already counts as a correct answer, so it stays in the reasoning denominator, and it is left out of the consistent numerator. That means the consistency judgment was not obtained. The script does not change whether the option was correct.

If there are no scored answers, overall accuracy is printed as not computed. If there are no correct answers, the reasoning consistency rate is printed as not computed. An interrupt keeps the `predictions.json` written so far. `complete` in `metrics.json` is `false`, and the printed scores cover only the finished items.
