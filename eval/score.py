"""Score the stored answers: correct, abstained ('UNKNOWN') or wrong. No model is involved.

    uv run python eval/score.py eval/results/*.jsonl
"""

from __future__ import annotations

import json
import re
import sys
import unicodedata
from collections import Counter, defaultdict
from pathlib import Path

from questions import HERE, attendances, cmpe_may_register, conflict_hours, refs_of

_TR = str.maketrans({"I": "ı", "İ": "i"})


def fold(s: str) -> str:
    s = unicodedata.normalize("NFKD", s.translate(_TR).lower())
    return "".join(c for c in s if not unicodedata.combining(c)).replace("ı", "i")


def final_answer(text: str) -> str:
    found = re.findall(r"ANSWER:\s*(.+)", text)
    return found[-1].strip().strip("*`. ") if found else ""


def parts(answer: str) -> set[str]:
    return {re.sub(r"\s+", "", p).upper() for p in re.split(r"[,;]| ve | and ", answer) if p.strip()}


def is_plan(answer: str, rule: dict) -> bool:
    refs = sorted(parts(answer))
    codes = sorted(r.split(".")[0] for r in refs)
    return (
        codes == sorted(rule["courses"])
        and all(r in refs_of(r.split(".")[0]) and cmpe_may_register(r) and any(attendances(r)) for r in refs)
        and conflict_hours(*refs) <= rule["max_hours"]
    )


def grade(item: dict, text: str) -> str:
    answer, key, kind = final_answer(text), item["answer"], item["kind"]
    if not answer:
        return "wrong"
    if "UNKNOWN" in answer.upper():
        return "abstained"
    if kind == "yesno":
        ok = fold(answer).split()[0].strip(",.") in (("evet", "yes") if key else ("hayir", "no"))
    elif kind == "number":
        m = re.search(r"\d+(?:[.,]\d+)?", answer)
        ok = m is not None and float(m.group().replace(",", ".")) == float(key)
    elif kind == "name":
        # 'Atay Özgövde' is right for 'BAHRİ ATAY ÖZGÖVDE': the surname and one more name, nothing else.
        names, given = fold(key).split(), re.findall(r"\w+", re.sub(r"^(prof|doc|dr|assoc|asst|ogr|uyesi|[. ])+", "", fold(answer)))
        ok = len(given) >= 2 and names[-1] in given and set(given) <= set(names)
    elif kind == "set":
        ok = parts(answer) == {re.sub(r"\s+", "", k).upper() for k in key}
    elif kind == "rooms":  # the page writes 'NH101,102' for two rooms: compare the room numbers
        ok = set(re.findall(r"\d+", answer)) == set(re.findall(r"\d+", " ".join(key)))
    elif kind == "any":
        ok = re.sub(r"\s+", "", answer).upper() in {re.sub(r"\s+", "", k).upper() for k in key}
    elif kind == "plan":
        ok = is_plan(answer, key)
    else:
        ok = re.sub(r"\s+", "", fold(answer)) == re.sub(r"\s+", "", fold(str(key)))
    return "correct" if ok else "wrong"


def main() -> None:
    items = {i["id"]: i for i in json.loads((HERE / "questions.json").read_text("utf-8"))}
    summary = {}
    for path in map(Path, sys.argv[1:]):
        rows = [json.loads(line) for line in path.read_text("utf-8").splitlines()]
        by_category: dict[str, Counter] = defaultdict(Counter)
        print(f"\n== {path.stem} ({len(rows)} answers)")
        for r in sorted(rows, key=lambda r: r["id"]):
            item = items[r["id"]]
            r["grade"] = grade(item, r["text"])
            by_category[item["category"]][r["grade"]] += 1
            if r["grade"] != "correct":
                key = item["answer"] if len(str(item["answer"])) < 120 else str(item["answer"])[:120] + " ..."
                print(f"  {r['grade']:9} #{r['id']} {item['question'][:90]!r} got {final_answer(r['text'])[:80]!r} expected {key}")
        total = sum(by_category.values(), Counter())
        seconds = sorted(r["seconds"] for r in rows)
        summary[path.stem] = {
            "total": dict(total), "by_category": {c: dict(n) for c, n in by_category.items()},
            "median_seconds": seconds[len(seconds) // 2], "total_seconds": round(sum(seconds)), "tool_calls": sum(len(r["tool_calls"]) for r in rows),
            "cost_usd": round(sum(r["cost_usd"] or 0 for r in rows), 2),
        }
        print(" ", json.dumps(summary[path.stem], ensure_ascii=False))
    (HERE / "results" / "summary.json").write_text(json.dumps(summary, ensure_ascii=False, indent=1) + "\n", "utf-8")


if __name__ == "__main__":
    main()
