"""Batch-localize English interview questions in MySQL using the configured LLM.

Selects rows in `interview_questions` whose `content` is predominantly English,
translates and cleans `content`, `tags`, `key_points`, `scoring_focus`,
`reference_answer_basic`, and `reference_answer_good` in parallel JSON batches
via the backend's configured OpenAI-compatible LLM (e.g. `deepseek-chat`),
validates every translated record, and writes back transactionally when
`--apply` is passed.
"""

from __future__ import annotations

import argparse
import concurrent.futures
import json
import os
import re
import sys
import time
from pathlib import Path

import httpx
from sqlalchemy import text

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
if os.getcwd() not in sys.path:
    sys.path.insert(0, os.getcwd())
from db import engine  # noqa: E402

CN_RE = re.compile(r"[\u4e00-\u9fff]")
EN_RE = re.compile(r"[A-Za-z]")

SYSTEM_PROMPT = """你是一名资深中国互联网技术面试官与中文题库编辑。
请将输入的英文技术面试题批次精准本地化为地道、自然的简体中文，并清洗其中的英文碎片词。

严格规范：
1. 必须返回严格 JSON 对象：{"items": [...]}，items 中每项包含字段：
   - id (整数，必须与输入完全一致)
   - content (中文面试题干，自然口语化/书面化技术问法)
   - tags (3~5个简洁标签，用英文逗号`,`分隔，如 "Java,面向对象,多态,编程基础")
   - key_points (4~6个核心中文考点，用中文分号`；`分隔，彻底剔除 translates/different/treated/common/bundles 等无意义英文碎片词)
   - scoring_focus (3~4条评分要点，用中文分号`；`分隔，全部使用中文并对齐 key_points)
   - reference_answer_basic (简明准确的中文基础参考回答，1~3句话)
   - reference_answer_good (结构清晰、更有深度的中文优秀参考回答，涵盖核心原理、对比差异或常见实践/注意点，80~220字)
2. 保留国内开发常用的标准英文专有名词（如 JVM、GC、Spring Boot、JavaScript、TypeScript、Promise、Event Loop、DOM、CSS、HTTP、SQL、RESTful、OOP、API、Git 等），不要生硬直译专词。
3. 严禁遗漏任何输入 id，严禁编造无关内容，严禁在字段中残留大段英文解释句子。"""


def is_english_content(value: str | None) -> bool:
    if not value or not str(value).strip():
        return False
    s = str(value)
    cn = len(CN_RE.findall(s))
    en = len(EN_RE.findall(s))
    return (en >= 12 and cn == 0) or (en >= 25 and cn < en * 0.2)


def build_endpoint(base_url: str) -> str:
    b = base_url.rstrip("/")
    if b.endswith("/chat/completions"):
        return b
    if b.endswith("/v1"):
        return b + "/chat/completions"
    return b + "/v1/chat/completions"


def validate_item(item: dict, expected_id: int) -> dict:
    if int(item.get("id", -1)) != expected_id:
        raise ValueError(f"ID mismatch: expected {expected_id}, got {item.get('id')}")
    out = {"id": expected_id}
    for field in (
        "content",
        "tags",
        "key_points",
        "scoring_focus",
        "reference_answer_basic",
        "reference_answer_good",
    ):
        val = str(item.get(field) or "").strip()
        if not val:
            raise ValueError(f"Empty field {field} for id={expected_id}")
        out[field] = val
    if not CN_RE.search(out["content"]):
        raise ValueError(f"Translated content has no Chinese chars for id={expected_id}: {out['content']}")
    if not CN_RE.search(out["reference_answer_basic"]):
        raise ValueError(f"Translated reference_answer_basic has no Chinese chars for id={expected_id}")
    if not CN_RE.search(out["key_points"]):
        raise ValueError(f"Translated key_points has no Chinese chars for id={expected_id}")
    return out


def translate_batch(
    batch: list[dict],
    endpoint: str,
    api_key: str,
    model: str,
    timeout: float = 90.0,
) -> list[dict]:
    compact_input = [
        {
            "id": r["id"],
            "role": r["role"],
            "difficulty": r["difficulty"],
            "content": r["content"],
            "tags": r["tags"],
            "key_points": r["key_points"],
            "reference_answer_basic": r["reference_answer_basic"],
            "reference_answer_good": r["reference_answer_good"],
        }
        for r in batch
    ]
    payload = {
        "model": model,
        "temperature": 0.2,
        "response_format": {"type": "json_object"},
        "messages": [
            {"role": "system", "content": SYSTEM_PROMPT},
            {
                "role": "user",
                "content": "请本地化并清洗以下面试题列表：\n"
                + json.dumps(compact_input, ensure_ascii=False),
            },
        ],
    }
    headers = {
        "Authorization": f"Bearer {api_key}",
        "Content-Type": "application/json",
    }

    last_err = None
    for attempt in range(2):
        try:
            resp = httpx.post(endpoint, headers=headers, json=payload, timeout=timeout)
            resp.raise_for_status()
            raw_content = resp.json()["choices"][0]["message"]["content"].strip()
            if raw_content.startswith("```"):
                raw_content = re.sub(r"^```(?:json)?\s*|\s*```$", "", raw_content, flags=re.S)
            parsed = json.loads(raw_content)
            items = parsed.get("items") if isinstance(parsed, dict) else parsed
            if not isinstance(items, list):
                raise ValueError("LLM response missing 'items' list")
            by_id = {int(it["id"]): it for it in items if isinstance(it, dict) and "id" in it}
            validated = []
            for row in batch:
                rid = int(row["id"])
                if rid not in by_id:
                    raise ValueError(f"Missing id={rid} in LLM batch response")
                validated.append(validate_item(by_id[rid], rid))
            return validated
        except Exception as exc:
            last_err = exc
            time.sleep(1.5 * (attempt + 1))

    # If a multi-item batch failed twice, split in half once as resilience fallback
    if len(batch) > 1:
        mid = len(batch) // 2
        return translate_batch(batch[:mid], endpoint, api_key, model, timeout) + translate_batch(
            batch[mid:], endpoint, api_key, model, timeout
        )
    raise RuntimeError(f"Failed translating id={batch[0]['id']}: {last_err}")


def load_cache(cache_path: str | None) -> dict[int, dict]:
    cached: dict[int, dict] = {}
    if not cache_path or not os.path.exists(cache_path):
        return cached
    with open(cache_path, encoding="utf-8") as f:
        for line in f:
            line = line.strip()
            if not line:
                continue
            obj = json.loads(line)
            cached[int(obj["id"])] = obj
    return cached


def append_cache(cache_path: str | None, items: list[dict]) -> None:
    if not cache_path:
        return
    with open(cache_path, "a", encoding="utf-8") as f:
        for it in items:
            f.write(json.dumps(it, ensure_ascii=False) + "\n")


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--batch-size", type=int, default=10)
    parser.add_argument("--concurrency", type=int, default=4)
    parser.add_argument("--limit", type=int, default=0, help="Process at most N English rows (0 = all)")
    parser.add_argument("--cache", default="/tmp/localized_questions_cache.jsonl")
    parser.add_argument("--dry-run", action="store_true", help="Translate and print samples without updating DB")
    parser.add_argument("--apply", action="store_true", help="Write translated rows into MySQL transactionally")
    args = parser.parse_args()

    if not args.dry_run and not args.apply:
        parser.error("Specify either --dry-run or --apply")

    base_url = os.getenv("LLM_BASE_URL", "").strip()
    api_key = os.getenv("LLM_API_KEY", "").strip()
    model = os.getenv("LLM_MODEL", "deepseek-chat").strip() or "deepseek-chat"
    if not base_url or not api_key:
        raise RuntimeError("LLM_BASE_URL and LLM_API_KEY must be set in environment")

    endpoint = build_endpoint(base_url)

    with engine.connect() as conn:
        all_rows = [
            dict(r)
            for r in conn.execute(
                text(
                    "SELECT id, role, type, difficulty, content, tags, key_points, scoring_focus, "
                    "reference_answer_basic, reference_answer_good "
                    "FROM interview_questions ORDER BY id"
                )
            ).mappings().all()
        ]

    targets = [r for r in all_rows if is_english_content(r["content"])]
    if args.limit > 0:
        targets = targets[: args.limit]
    print(f"Found {len(targets)} English-content questions to localize (model={model})", flush=True)
    if not targets:
        return

    cached = load_cache(args.cache)
    todo = [r for r in targets if int(r["id"]) not in cached]
    print(f"Cache hits={len(targets) - len(todo)}, remaining to translate={len(todo)}", flush=True)

    t0 = time.time()
    batches = [todo[i : i + args.batch_size] for i in range(0, len(todo), args.batch_size)]
    done_count = 0
    if batches:
        with concurrent.futures.ThreadPoolExecutor(max_workers=args.concurrency) as pool:
            futs = [pool.submit(translate_batch, b, endpoint, api_key, model) for b in batches]
            for fut in concurrent.futures.as_completed(futs):
                res = fut.result()
                append_cache(args.cache, res)
                for it in res:
                    cached[int(it["id"])] = it
                done_count += len(res)
                print(f"  translated {done_count}/{len(todo)} ({time.time() - t0:.1f}s)...", flush=True)

    results = [cached[int(r["id"])] for r in targets]

    if args.dry_run:
        print("\n=== DRY-RUN SAMPLE PREVIEW ===", flush=True)
        orig_by_id = {int(r["id"]): r for r in targets}
        for it in results[:5]:
            orig = orig_by_id[it["id"]]
            print(f"\n[id={it['id']} role={orig['role']}]")
            print(f"  OLD content: {orig['content']}")
            print(f"  NEW content: {it['content']}")
            print(f"  NEW tags:    {it['tags']}")
            print(f"  NEW kp:      {it['key_points']}")
            print(f"  NEW focus:   {it['scoring_focus']}")
            print(f"  NEW basic:   {it['reference_answer_basic']}")
            print(f"  NEW good:    {it['reference_answer_good']}")
        return

    if args.apply:
        with engine.begin() as conn:
            for it in results:
                conn.execute(
                    text(
                        "UPDATE interview_questions SET "
                        "content = :content, "
                        "tags = :tags, "
                        "key_points = :key_points, "
                        "scoring_focus = :scoring_focus, "
                        "reference_answer_basic = :reference_answer_basic, "
                        "reference_answer_good = :reference_answer_good "
                        "WHERE id = :id"
                    ),
                    it,
                )
        print(f"Applied {len(results)} localized questions to MySQL in {time.time() - t0:.1f}s.", flush=True)


if __name__ == "__main__":
    main()
