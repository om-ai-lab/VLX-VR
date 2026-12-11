"""Score the public VLX-VR API on a local MINERVA JSON and video directory."""

from __future__ import annotations

import argparse
import json
import os
from pathlib import Path
import re
import sys


CHOICE_FIELDS = tuple(f"answer_choice_{index}" for index in range(5))
REQUIRED_FIELDS = (
    "key",
    "video_id",
    "question",
    "answer_id",
    "answer",
    "question_type",
    "split",
    "category",
    "reasoning",
    *CHOICE_FIELDS,
)
VIDEO_EXTENSIONS = (".mp4", ".webm", ".mkv", ".mov", ".m4v")
YOUTUBE_ID = re.compile(
    r"(?:v=|vi=|youtu\.be/|shorts/|embed/)([A-Za-z0-9_-]{11})"
)


def normalize(text) -> str:
    return re.sub(r"\s+", " ", str(text)).strip().casefold()


def write_json(path: Path, value) -> None:
    temporary = path.with_suffix(path.suffix + ".tmp")
    temporary.write_text(
        json.dumps(value, ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
    )
    temporary.replace(path)


def video_stems(video_id) -> list[str]:
    raw = str(video_id).strip()
    if not raw:
        return []
    stems = [raw]
    match = YOUTUBE_ID.search(raw)
    if match:
        stems.append(match.group(1))
    elif re.fullmatch(r"[A-Za-z0-9_-]{11}", raw):
        stems.append(raw)
    ordered = []
    for stem in stems:
        if stem not in ordered:
            ordered.append(stem)
    return ordered


def find_video(videos_dir: Path, video_id) -> Path | None:
    for stem in video_stems(video_id):
        direct = videos_dir / stem
        if direct.is_file():
            return direct
        for extension in VIDEO_EXTENSIONS:
            path = videos_dir / f"{stem}{extension}"
            if path.is_file():
                return path
    return None


def video_url(base_url: str, path: Path) -> str:
    from urllib.parse import quote

    return base_url.rstrip("/") + "/" + quote(path.name)


def load_records(path: Path):
    try:
        records = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeError, json.JSONDecodeError) as exc:
        raise ValueError(f"Cannot read MINERVA JSON: {exc}") from None
    if not isinstance(records, list):
        raise ValueError("MINERVA JSON must be an array of objects.")
    return records


def gold_answer_id(value) -> int | None:
    if isinstance(value, bool):
        return None
    if isinstance(value, int):
        return value
    if isinstance(value, str) and re.fullmatch(r"-?\d+", value.strip()):
        return int(value.strip())
    return None


def item_error(record) -> str | None:
    if not isinstance(record, dict):
        return "Item is not a JSON object"
    missing = [field for field in REQUIRED_FIELDS if field not in record]
    if missing:
        return "Missing fields: " + ", ".join(missing)
    if gold_answer_id(record["answer_id"]) is None:
        return "answer_id is not an integer"
    return None


def choices_of(record) -> list[str]:
    return [str(record[field]) for field in CHOICE_FIELDS]


def extract_json_object(text: str):
    stripped = text.strip()
    if stripped.startswith("```"):
        stripped = re.sub(r"^```[A-Za-z]*\s*", "", stripped)
        stripped = re.sub(r"\s*```$", "", stripped)
    start = stripped.find("{")
    if start < 0:
        return None
    try:
        value, _ = json.JSONDecoder().raw_decode(stripped[start:])
    except json.JSONDecodeError:
        return None
    return value if isinstance(value, dict) else None


def choice_index_by_text(text: str, choices: list[str]) -> int | None:
    folded = normalize(text)
    if not folded:
        return None
    hits = [index for index, choice in enumerate(choices) if normalize(choice) == folded]
    if len(hits) == 1:
        return hits[0]
    return None


def parse_index_token(text: str) -> int | None:
    match = re.fullmatch(r"(?:option\s*|choice\s*)?([0-4])", text.strip(), re.IGNORECASE)
    if match:
        return int(match.group(1))
    match = re.fullmatch(r"(?:option\s*|choice\s*)?([A-E])", text.strip(), re.IGNORECASE)
    if match:
        return ord(match.group(1).upper()) - ord("A")
    return None


def coerce_answer_id(value) -> int | None:
    if isinstance(value, bool) or value is None:
        return None
    try:
        number = int(value)
    except (TypeError, ValueError):
        return None
    if isinstance(value, float) and not number == value:
        return None
    if isinstance(value, str) and str(number) != value.strip():
        return None
    return number


def parse_model_answer(content: str, choices: list[str]):
    """Return (answer_id, answer_text, status). status is ok, conflict, or unparsed."""
    payload = extract_json_object(content)
    answer_id = None
    answer_text = ""
    if payload is not None:
        answer_id = coerce_answer_id(payload.get("answer_id"))
        if payload.get("answer") is not None:
            answer_text = str(payload.get("answer")).strip()
    else:
        answer_text = content.strip()

    text_index = choice_index_by_text(answer_text, choices)
    if answer_id is None:
        answer_id = text_index if text_index is not None else parse_index_token(answer_text)

    if answer_id is not None and text_index is not None and answer_id != text_index:
        return None, "", "conflict"
    if answer_id is not None and 0 <= answer_id < len(choices):
        choice_text = choices[answer_id]
        if answer_text and text_index is None and parse_index_token(answer_text) != answer_id:
            if normalize(answer_text) != normalize(choice_text):
                return None, "", "conflict"
        return answer_id, choice_text, "ok"
    if text_index is not None:
        return text_index, choices[text_index], "ok"
    return None, "", "unparsed"


def answer_matches(answer_id, answer_text, gold_id: int, gold_answer: str) -> bool:
    text_ok = bool(normalize(answer_text)) and normalize(answer_text) == normalize(gold_answer)
    id_ok = answer_id is not None and answer_id == gold_id
    return text_ok or id_ok


def parse_consistent(content: str):
    payload = extract_json_object(content)
    if payload is not None and isinstance(payload.get("consistent"), bool):
        return payload["consistent"]
    match = re.search(r"\bconsistent\b\W{0,20}\b(true|false)\b", content, re.IGNORECASE)
    if match:
        return match.group(1).lower() == "true"
    return None


def answer_prompt(record) -> str:
    options = "\n".join(
        f"{index}. {record[field]}" for index, field in enumerate(CHOICE_FIELDS)
    )
    return (
        "Answer the multiple-choice question about the attached video. "
        "Use only the video and the options below.\n\n"
        f"Question:\n{record['question']}\n\n"
        f"Options:\n{options}\n\n"
        "Return a single JSON object and nothing else:\n"
        '{"answer_id": <integer index of the option you choose>, '
        '"answer": "<full text of that option>"}'
    )


def judge_prompt(record, model_answer: str, model_reasoning: str) -> str:
    return (
        "You compare two reasoning writeups for the same video question. "
        "Decide whether they make the same analysis: the same events, time spans, "
        "and evidence, in the same causal order. Wording differences are fine. "
        "Treat them as inconsistent when one contradicts the other, skips the "
        "evidence the other relies on, or reaches the choice by a different argument.\n\n"
        f"Question:\n{record['question']}\n\n"
        f"Chosen option:\n{model_answer}\n\n"
        f"Model reasoning:\n{model_reasoning}\n\n"
        f"Reference reasoning:\n{record['reasoning']}\n\n"
        "Return a single JSON object and nothing else:\n"
        '{"consistent": true} or {"consistent": false}'
    )


def stream_vlx_vr(endpoint, api_key, text, video_url, *, model, timeout, temperature, reasoning_effort):
    import requests

    url = f"{endpoint.rstrip('/')}/os/v2/vlx/vr/stream"
    headers = {
        "Authorization": f"Bearer {api_key}",
        "Content-Type": "application/json",
        "Accept": "text/event-stream",
    }
    content = [{"type": "text", "text": text}]
    if video_url:
        content.append({"type": "video_url", "video_url": {"url": video_url}})
    payload = {
        "model": model,
        "messages": [{"role": "user", "content": content}],
        "stream": True,
        "temperature": temperature,
        "thinking": True,
        "reasoning_effort": reasoning_effort,
    }
    request_id = None
    reasoning_parts = []
    answer_parts = []
    with requests.post(url, headers=headers, json=payload, stream=True, timeout=timeout) as response:
        response.raise_for_status()
        for raw_line in response.iter_lines(decode_unicode=True):
            if not raw_line or raw_line.startswith(":"):
                continue
            if not raw_line.startswith("data:"):
                continue
            data = raw_line[len("data:"):].strip()
            if data == "[DONE]":
                break
            try:
                frame = json.loads(data)
            except json.JSONDecodeError:
                continue
            request_id = request_id or frame.get("id")
            choices = frame.get("choices") or []
            if not choices:
                continue
            delta = (choices[0] or {}).get("delta") or {}
            if delta.get("reasoning_content"):
                reasoning_parts.append(delta["reasoning_content"])
            if delta.get("content"):
                answer_parts.append(delta["content"])
    return {
        "request_id": request_id,
        "reasoning": "".join(reasoning_parts),
        "content": "".join(answer_parts),
    }


def public_error(exc: Exception) -> str:
    text = f"{type(exc).__name__}: {exc}"
    text = re.sub(r"Bearer\s+\S+", "Bearer [redacted]", text)
    return text[:500]


def blank_result(record, *, status, error=None, video_file=None, video_url_value=None):
    return {
        "key": record.get("key") if isinstance(record, dict) else None,
        "video_id": record.get("video_id") if isinstance(record, dict) else None,
        "question": record.get("question") if isinstance(record, dict) else None,
        "question_type": record.get("question_type") if isinstance(record, dict) else None,
        "split": record.get("split") if isinstance(record, dict) else None,
        "category": record.get("category") if isinstance(record, dict) else None,
        "answer_id": record.get("answer_id") if isinstance(record, dict) else None,
        "answer": record.get("answer") if isinstance(record, dict) else None,
        "reference_reasoning": record.get("reasoning") if isinstance(record, dict) else None,
        "video_file": video_file,
        "video_url": video_url_value,
        "model_answer": None,
        "model_answer_id": None,
        "reasoning": None,
        "correct": None,
        "reasoning_consistent": None,
        "request_id": None,
        "status": status,
        "error": error,
    }


def evaluate_record(record, videos_dir, base_url, settings):
    problem = item_error(record)
    if problem:
        return blank_result(record if isinstance(record, dict) else {}, status="invalid_item", error=problem)
    video = find_video(videos_dir, record["video_id"])
    if video is None:
        return blank_result(record, status="missing_video", error="No matching video in the videos directory")
    url = video_url(base_url, video)
    result = blank_result(record, status="ok", video_file=str(video), video_url_value=url)
    try:
        response = stream_vlx_vr(
            settings["endpoint"],
            settings["api_key"],
            answer_prompt(record),
            url,
            model=settings["model"],
            timeout=settings["timeout"],
            temperature=settings["temperature"],
            reasoning_effort=settings["reasoning_effort"],
        )
    except Exception as exc:
        result["status"] = "request_error"
        result["error"] = public_error(exc)
        return result

    result["request_id"] = response["request_id"]
    result["reasoning"] = response["reasoning"]
    answer_id, answer_text, parsed = parse_model_answer(response["content"], choices_of(record))
    if parsed != "ok":
        result["status"] = "parse_error"
        result["error"] = (
            "Could not parse the model answer"
            if parsed == "unparsed"
            else "The model answer index and text contradict each other"
        )
        return result
    result["model_answer_id"] = answer_id
    result["model_answer"] = answer_text
    result["correct"] = answer_matches(
        answer_id, answer_text, gold_answer_id(record["answer_id"]), str(record["answer"])
    )
    if not result["correct"]:
        return result
    try:
        judged = stream_vlx_vr(
            settings["endpoint"],
            settings["api_key"],
            judge_prompt(record, answer_text, response["reasoning"]),
            None,
            model=settings["model"],
            timeout=settings["timeout"],
            temperature=0,
            reasoning_effort=settings["reasoning_effort"],
        )
    except Exception as exc:
        result["status"] = "judge_error"
        result["error"] = public_error(exc)
        return result
    consistent = parse_consistent(judged["content"])
    if consistent is None:
        consistent = parse_consistent(judged["reasoning"])
    if consistent is None:
        result["status"] = "judge_error"
        result["error"] = "Could not parse the reasoning consistency result"
        return result
    result["reasoning_consistent"] = consistent
    return result


def summarize(results):
    scored = [row for row in results if row["correct"] is not None]
    correct_rows = [row for row in scored if row["correct"]]
    consistent = sum(row["reasoning_consistent"] is True for row in correct_rows)
    by_type = {}
    for row in scored:
        bucket = by_type.setdefault(str(row["question_type"]), {"scored": 0, "correct": 0})
        bucket["scored"] += 1
        bucket["correct"] += int(row["correct"])
    for bucket in by_type.values():
        bucket["accuracy"] = bucket["correct"] / bucket["scored"]
    skip_counts = {}
    for row in results:
        if row["status"] != "ok":
            skip_counts[row["status"]] = skip_counts.get(row["status"], 0) + 1
    metrics = {
        "scored": len(scored),
        "correct": len(correct_rows),
        "accuracy": (len(correct_rows) / len(scored)) if scored else None,
        "by_question_type": dict(sorted(by_type.items())),
        "reasoning_consistent": consistent if correct_rows else None,
        "reasoning_accuracy": (consistent / len(correct_rows)) if correct_rows else None,
        "reasoning_denominator": "correct_answers",
        "unscored": skip_counts,
        "complete": True,
    }
    return metrics


def format_rate(numerator, denominator):
    if denominator == 0:
        return None
    return f"{numerator}/{denominator} = {100.0 * numerator / denominator:.2f}%"


def print_metrics(metrics):
    overall = format_rate(metrics["correct"], metrics["scored"])
    if overall is None:
        print("Overall accuracy: not computed (no scored answers)")
    else:
        print(f"Overall accuracy: {overall} (denominator is the number of answers that parsed)")
    for question_type, bucket in metrics["by_question_type"].items():
        print(f"question_type={question_type}: {format_rate(bucket['correct'], bucket['scored'])}")
    reasoning = format_rate(
        0 if metrics["reasoning_consistent"] is None else metrics["reasoning_consistent"],
        metrics["correct"],
    )
    if reasoning is None:
        print(
            "Correct answer and consistent reasoning: not computed "
            "(no correct answers; denominator is the number of correct answers)"
        )
    else:
        judge_failed = metrics["unscored"].get("judge_error", 0)
        print(
            f"Correct answer and consistent reasoning: {reasoning} "
            f"(denominator is the {metrics['correct']} correct answers; "
            f"{judge_failed} judge failures are excluded from the numerator)"
        )
    excluded = {
        name: count
        for name, count in metrics["unscored"].items()
        if name != "judge_error"
    }
    if excluded:
        details = ", ".join(f"{name} {count}" for name, count in sorted(excluded.items()))
        print(f"Excluded from the overall accuracy denominator: {details}")


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--json", required=True, type=Path, help="Path to the MINERVA JSON array.")
    parser.add_argument("--videos", required=True, type=Path, help="Directory of local videos named by video_id.")
    parser.add_argument("--video-base-url", help="HTTP(S) prefix the API can download. VLX_VR_VIDEO_URL_BASE is also accepted.")
    parser.add_argument("--output-dir", type=Path, default=Path("minerva-results"), help="New directory for this run.")
    parser.add_argument("--model", default="vlx-vr")
    parser.add_argument("--timeout", type=int, default=600, help="Per-request timeout in seconds (minimum 5).")
    parser.add_argument("--temperature", type=float, default=0.7)
    parser.add_argument(
        "--reasoning-effort",
        choices=("low", "medium", "high", "max"),
        default="medium",
    )
    parser.add_argument("--keys", nargs="+", help="Evaluate only these keys.")
    parser.add_argument("--limit", type=int, help="Evaluate only the first N selected records.")
    parser.add_argument("--dry-run", action="store_true", help="Check the JSON and local videos without calling the API.")
    args = parser.parse_args(argv)
    if args.limit is not None and args.limit < 1:
        parser.error("--limit must be a positive integer.")
    if args.timeout < 5:
        parser.error("--timeout must be at least 5 seconds.")
    if not 0 <= args.temperature <= 2:
        parser.error("--temperature must be between 0 and 2.")
    if not args.model.strip():
        parser.error("--model must be nonempty.")

    try:
        records = load_records(args.json)
    except ValueError as exc:
        parser.error(str(exc))
    if args.keys:
        present = {record.get("key") for record in records if isinstance(record, dict)}
        unknown = [key for key in args.keys if key not in present]
        if unknown:
            parser.error("Keys not found in the JSON: " + ", ".join(unknown))
        selected_keys = set(args.keys)
        records = [record for record in records if isinstance(record, dict) and record.get("key") in selected_keys]
    if args.limit is not None:
        records = records[: args.limit]
    if not records:
        parser.error("No records to evaluate.")
    videos_dir = args.videos.expanduser()
    if not videos_dir.is_dir():
        parser.error(f"Video directory does not exist: {videos_dir}")

    if args.dry_run:
        found = 0
        missing = 0
        invalid = 0
        for record in records:
            problem = item_error(record)
            if problem:
                invalid += 1
                identity = record.get("key") if isinstance(record, dict) else None
                print(f"Invalid item key={identity}: {problem}")
                continue
            if find_video(videos_dir, record.get("video_id")) is None:
                missing += 1
                print(f"Missing video key={record.get('key')} video_id={record.get('video_id')}")
            else:
                found += 1
        print(f"{len(records)} records, {found} local videos, {missing} missing, {invalid} invalid")
        return 0

    base_url = (args.video_base_url or os.environ.get("VLX_VR_VIDEO_URL_BASE", "")).strip()
    if not base_url.startswith(("http://", "https://")):
        parser.error("Set --video-base-url or VLX_VR_VIDEO_URL_BASE to an http(s) URL.")
    endpoint = os.environ.get("OM_API_ENDPOINT", "").strip()
    api_key = os.environ.get("OM_API_KEY", "").strip()
    if not endpoint or not api_key or endpoint.startswith("{") or api_key.startswith("{"):
        parser.error("Set OM_API_ENDPOINT and OM_API_KEY before evaluating.")

    try:
        args.output_dir.mkdir(parents=True, exist_ok=False)
    except OSError as exc:
        parser.error(f"Cannot create a new output directory: {exc}")

    settings = {
        "endpoint": endpoint,
        "api_key": api_key,
        "model": args.model,
        "timeout": args.timeout,
        "temperature": args.temperature,
        "reasoning_effort": args.reasoning_effort,
    }
    results = []
    predictions_path = args.output_dir / "predictions.json"
    interrupted = False
    try:
        for number, record in enumerate(records, 1):
            key = record.get("key") if isinstance(record, dict) else None
            print(f"[{number}/{len(records)}] key={key}", flush=True)
            results.append(evaluate_record(record, videos_dir, base_url, settings))
            write_json(predictions_path, results)
    except KeyboardInterrupt:
        interrupted = True
        print("Run interrupted. Completed records were saved.", file=sys.stderr)
    metrics = summarize(results)
    metrics["complete"] = not interrupted
    write_json(args.output_dir / "metrics.json", metrics)
    print_metrics(metrics)
    print(f"predictions: {predictions_path}")
    print(f"metrics: {args.output_dir / 'metrics.json'}")
    return 130 if interrupted else 0


if __name__ == "__main__":
    sys.exit(main())
