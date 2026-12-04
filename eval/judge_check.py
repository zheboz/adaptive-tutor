"""Check the QA judge: re-grade every judged run with a second model, then compare both with people.

Step 1 (calls OpenAI):
    uv run --no-project --env-file .env -- .venv/bin/python -m eval.judge_check rejudge --model gpt-6.2-sol
    Re-grades every run that eval/run_eval.py sent to its LLM judge, with the same instructions, question,
    rubric and answer; only the model differs. Safe to stop and rerun: finished runs are kept.
    Writes eval/results/judge_check/rejudged.jsonl and summary.md.

Step 2 (no OpenAI calls):
    .venv/bin/python -m eval.judge_check sheet
    Writes human_check.csv for blind labelling: every run the two judges disagree on, plus random runs
    they agree on (half passed, half failed), shuffled, with no judge verdicts in it. key.jsonl maps
    each item back to its run.

Step 3, after both people fill in human_a and human_b (1 = passes, 0 = fails) and settle disagreements
in final (no OpenAI calls):
    .venv/bin/python -m eval.judge_check score
    Adds agreement with people to summary.md.
"""

import argparse
import csv
import json
import os
import random
import sys
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
RESULTS = ROOT / "eval" / "results"
OUT = RESULTS / "judge_check"
ORIGINAL_JUDGE = "gpt-6-luna"


def key(row):
    return f"{row['system']}|{row['run']}|{row['id']}"


def load_jsonl(path):
    return [json.loads(line) for line in Path(path).read_text().splitlines() if line.strip()]


def judged_runs(runs, tasks):
    """The runs eval/run_eval.py sent to its LLM judge: rubric tasks the tutor answered."""
    picked, skipped = [], Counter()
    for row in runs:
        task = tasks.get(row["id"])
        if task is None or task["type"] != "rubric":
            continue  # diagnosis is exact match; unanswerable only checks that the tutor declined
        if not row.get("reply") or row["reply"]["kind"] != "answer":
            skipped["declined or failed (graded without the judge)"] += 1
            continue
        if row["reason"].startswith(("judge error", "error:")):
            skipped["judge error"] += 1
            continue
        picked.append(row)
    return picked, skipped


def kappa(pairs):
    """Cohen's kappa for a list of (bool, bool)."""
    n = len(pairs)
    if not n:
        return float("nan")
    observed = sum(a == b for a, b in pairs) / n
    pa = sum(a for a, _ in pairs) / n
    pb = sum(b for _, b in pairs) / n
    expected = pa * pb + (1 - pa) * (1 - pb)
    return 1.0 if expected == 1 else (observed - expected) / (1 - expected)


def pct(x):
    return f"{100 * x:.1f}%"


# ---------- step 1 ----------

def rejudge(args):
    sys.path.insert(0, str(ROOT))
    from eval.run_eval import JUDGE, Verdict
    from tutor import llm
    from tutor.llm import LLMError, generate_structured, using

    if args.timeout:
        llm.REQUEST_TIMEOUT = args.timeout
    tasks = {t["id"]: t for t in load_jsonl(args.tasks)}
    picked, skipped = judged_runs(load_jsonl(args.runs), tasks)
    OUT.mkdir(parents=True, exist_ok=True)
    out = OUT / "rejudged.jsonl"
    done = {r["key"]: r for r in load_jsonl(out)} if out.exists() else {}
    done = {k: r for k, r in done.items() if r.get("error") is None and r.get("model") == args.model}
    todo = [r for r in picked if key(r) not in done][:args.limit]
    print(f"{len(picked)} judged runs; {len(done)} already re-graded with {args.model}; {len(todo)} to do.")

    def work(row):
        task = tasks[row["id"]]
        content = json.dumps({"question": task["question"], "rubric": task["rubric"],
                              "answer": row["reply"]["text"]}, ensure_ascii=False)
        result = {"key": key(row), "model": args.model, "passed": None, "reason": "", "error": None}
        try:
            with using(os.environ["OPENAI_API_KEY"], args.model):
                verdict = generate_structured(instructions=JUDGE, schema=Verdict, content=content)
            result.update(passed=verdict.passed, reason=verdict.reason)
        except LLMError as exc:
            result["error"] = str(exc)
        return result

    with ThreadPoolExecutor(args.workers) as pool, out.open("a") as f:
        for i, result in enumerate(pool.map(work, todo), 1):
            f.write(json.dumps(result, ensure_ascii=False) + "\n")
            f.flush()
            mark = "!" if result["error"] else ("✓" if result["passed"] else "✗")
            print(f"{i}/{len(todo)} {mark} {result['key']}", flush=True)

    # Keep only the latest good verdict per run, so reruns do not leave duplicates behind.
    latest = {}
    for r in load_jsonl(out):
        if r["key"] not in latest or r.get("error") is None:
            latest[r["key"]] = r
    out.write_text("".join(json.dumps(r, ensure_ascii=False) + "\n" for r in latest.values()))
    errors = sum(1 for r in latest.values() if r.get("error"))
    if errors:
        print(f"{errors} runs ended with an API error; rerun the same command to retry them.")
    write_summary(args)


def load_second(model=None):
    path = OUT / "rejudged.jsonl"
    rows = [r for r in load_jsonl(path) if r.get("error") is None] if path.exists() else []
    if model:
        rows = [r for r in rows if r["model"] == model]
    return {r["key"]: r for r in rows}


def accuracy(runs, tasks, second=None):
    """QA accuracy and pass^3 per system; with `second`, judged runs use the second judge's verdict."""
    qa = [r for r in runs if tasks.get(r["id"], {}).get("category") != "diagnosis" and r["id"] in tasks]
    out = {}
    for system in ("baseline", "agent"):
        rows = [r for r in qa if r["system"] == system]
        verdict = {}
        for r in rows:
            k = key(r)
            verdict[k] = second[k]["passed"] if second is not None and k in second else r["passed"]
        by_task = {}
        for r in rows:
            by_task.setdefault(r["id"], []).append(verdict[key(r)])
        out[system] = (sum(verdict.values()) / len(verdict),
                       sum(all(v) for v in by_task.values()) / len(by_task), len(by_task))
    return out


def write_summary(args):
    tasks = {t["id"]: t for t in load_jsonl(args.tasks)}
    runs = load_jsonl(args.runs)
    picked, skipped = judged_runs(runs, tasks)
    second = load_second()
    model = next(iter(second.values()))["model"] if second else "?"
    both = [r for r in picked if key(r) in second]
    pairs = [(r["passed"], second[key(r)]["passed"]) for r in both]
    table = Counter((a, b) for a, b in pairs)
    lines = [
        "# Checking the QA judge",
        "",
        f"Original judge `{ORIGINAL_JUDGE}` (the model under test) · second judge `{model}` · "
        "same instructions, question, rubric and answer; only the model differs.",
        "",
        f"Runs graded by the LLM judge: {len(picked)} of the QA runs "
        f"(left out, graded without the judge: {', '.join(f'{v} {k}' for k, v in skipped.items()) or 'none'}).",
        f"Re-graded by the second judge: {len(both)}.",
        "",
        "## Agreement between the two judges",
        "",
        f"| | {model}: pass | {model}: fail |",
        "|---|---|---|",
        f"| {ORIGINAL_JUDGE}: pass | {table[(True, True)]} | {table[(True, False)]} |",
        f"| {ORIGINAL_JUDGE}: fail | {table[(False, True)]} | {table[(False, False)]} |",
        "",
    ]
    if pairs:
        agree = sum(a == b for a, b in pairs) / len(pairs)
        lines += [f"Agreement **{pct(agree)}**, Cohen's kappa **{kappa(pairs):.2f}** "
                  f"({len(pairs) - sum(a == b for a, b in pairs)} disagreements).", ""]
        for system in ("baseline", "agent"):
            sp = [(r["passed"], second[key(r)]["passed"]) for r in both if r["system"] == system]
            if sp:
                lines.append(f"- {system}: agreement {pct(sum(a == b for a, b in sp) / len(sp))}, "
                             f"kappa {kappa(sp):.2f}, original passed {sum(a for a, _ in sp)}, "
                             f"second passed {sum(b for _, b in sp)} of {len(sp)}")
        lines.append("")
    first_acc, second_acc = accuracy(runs, tasks), accuracy(runs, tasks, second)
    lines += [
        "## QA results under each judge",
        "",
        "Runs the judge did not grade (declined, unanswerable) keep their original outcome.",
        "",
        "| Judge | Baseline accuracy | Agent accuracy | Lead | Baseline pass^3 | Agent pass^3 |",
        "|---|---|---|---|---|---|",
    ]
    for name, acc in ((ORIGINAL_JUDGE, first_acc), (model, second_acc)):
        b, a = acc["baseline"], acc["agent"]
        lines.append(f"| {name} | {pct(b[0])} | {pct(a[0])} | {100 * (a[0] - b[0]):+.1f} pts | "
                     f"{pct(b[1])} | {pct(a[1])} |")
    lines.append("")
    if len(both) < len(picked):
        lines += [f"Note: {len(picked) - len(both)} runs have no second verdict yet; "
                  "they keep the original verdict above.", ""]
    human = OUT / "human_summary.md"
    if human.exists():
        lines += [human.read_text()]
    (OUT / "summary.md").write_text("\n".join(lines))
    print(f"Wrote {OUT / 'summary.md'}")


# ---------- step 2 ----------

def sheet(args):
    tasks = {t["id"]: t for t in load_jsonl(args.tasks)}
    picked, _ = judged_runs(load_jsonl(args.runs), tasks)
    second = load_second()
    both = [r for r in picked if key(r) in second]
    if not both:
        sys.exit("Run step 1 (rejudge) first.")
    rng = random.Random(args.seed)
    disagree = [r for r in both if r["passed"] != second[key(r)]["passed"]]
    agree_pass = [r for r in both if r["passed"] and second[key(r)]["passed"]]
    agree_fail = [r for r in both if not r["passed"] and not second[key(r)]["passed"]]
    half = args.agree // 2
    sample = (disagree + rng.sample(agree_pass, min(half, len(agree_pass)))
              + rng.sample(agree_fail, min(args.agree - half, len(agree_fail))))
    rng.shuffle(sample)
    groups = {key(r): "disagree" for r in disagree}
    OUT.mkdir(parents=True, exist_ok=True)
    with (OUT / "human_check.csv").open("w", newline="", encoding="utf-8-sig") as f:
        w = csv.writer(f)
        w.writerow(["item", "question", "rubric", "answer", "human_a", "human_b", "final", "note"])
        for i, r in enumerate(sample, 1):
            task = tasks[r["id"]]
            rubric = "\n".join(f"{n}. {p}" for n, p in enumerate(task["rubric"], 1))
            w.writerow([i, task["question"], rubric, r["reply"]["text"], "", "", "", ""])
    with (OUT / "key.jsonl").open("w") as f:
        for i, r in enumerate(sample, 1):
            k = key(r)
            f.write(json.dumps({"item": i, "key": k, "group": groups.get(k, "agree"),
                                "original": r["passed"], "second": second[k]["passed"]}) + "\n")
    print(f"Wrote {OUT / 'human_check.csv'}: {len(sample)} items "
          f"({len(disagree)} the judges disagree on, {len(sample) - len(disagree)} they agree on), shuffled.")


# ---------- step 3 ----------

def score(args):
    keys = {k["item"]: k for k in load_jsonl(OUT / "key.jsonl")}
    with (OUT / "human_check.csv").open(encoding="utf-8-sig") as f:
        rows = list(csv.DictReader(f))

    def flag(value):
        value = (value or "").strip().lower()
        return {"1": True, "y": True, "yes": True, "pass": True,
                "0": False, "n": False, "no": False, "fail": False}.get(value)

    labelled, between = [], []
    for row in rows:
        k = keys[int(row["item"])]
        a, b, final = flag(row["human_a"]), flag(row["human_b"]), flag(row["final"])
        if a is not None and b is not None:
            between.append((a, b))
        if final is None and a is not None and a == b:
            final = a
        if final is not None:
            labelled.append((k, final))
    if not labelled:
        sys.exit("No labels yet: fill in human_a and human_b (1 or 0), and final where they differ.")
    model = next(iter(load_second().values()))["model"]

    def compare(subset, field):
        pairs = [(k[field], h) for k, h in subset]
        n = len(pairs)
        agree = sum(a == b for a, b in pairs)
        too_strict = sum(1 for a, h in pairs if not a and h)
        too_lenient = sum(1 for a, h in pairs if a and not h)
        return f"{agree}/{n} ({pct(agree / n)}) · kappa {kappa(pairs):.2f} · " \
               f"failed runs people passed: {too_strict} · passed runs people failed: {too_lenient}"

    agree_group = [x for x in labelled if x[0]["group"] == "agree"]
    disagree_group = [x for x in labelled if x[0]["group"] == "disagree"]
    lines = ["## Agreement with people", "",
             f"{len(labelled)} runs {args.label_method} "
             f"({len(disagree_group)} the judges disagreed on, {len(agree_group)} sampled where they agreed).", ""]
    if between:
        lines.append(f"- Between the two people, before discussion: "
                     f"{sum(a == b for a, b in between)}/{len(between)} "
                     f"({pct(sum(a == b for a, b in between) / len(between))}), "
                     f"kappa {kappa(between):.2f}")
    lines += [f"- {ORIGINAL_JUDGE} vs people, all labelled runs: {compare(labelled, 'original')}",
              f"- {model} vs people, all labelled runs: {compare(labelled, 'second')}"]
    if disagree_group:
        orig = sum(k["original"] == h for k, h in disagree_group)
        lines.append(f"- Where the judges disagreed, people sided with {ORIGINAL_JUDGE} on {orig} "
                     f"and with {model} on {len(disagree_group) - orig} of {len(disagree_group)}")
    if agree_group:
        ok = sum(k["original"] == h for k, h in agree_group)
        lines.append(f"- Where the judges agreed, people agreed with them on {ok}/{len(agree_group)} "
                     f"({pct(ok / len(agree_group))})")
    lines.append("")
    (OUT / "human_summary.md").write_text("\n".join(lines))
    write_summary(args)


def main():
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("step", choices=["rejudge", "sheet", "score", "summary"])
    parser.add_argument("--runs", type=Path, default=RESULTS / "runs.jsonl")
    parser.add_argument("--tasks", type=Path, default=ROOT / "tasks.jsonl")
    parser.add_argument("--model", default="gpt-6.2-sol", help="the second judge")
    parser.add_argument("--workers", type=int, default=8)
    parser.add_argument("--timeout", type=float, default=60, help="seconds per OpenAI request")
    parser.add_argument("--limit", type=int, help="only the first N runs still to do, for a trial")
    parser.add_argument("--agree", type=int, default=30, help="runs the judges agree on to add to the sheet")
    parser.add_argument("--seed", type=int, default=500)
    parser.add_argument("--label-method", default="labelled by two people without seeing either judge's verdict",
                        help="how the human labels were made, as written in the score summary")
    args = parser.parse_args()
    {"rejudge": rejudge, "sheet": sheet, "score": score, "summary": write_summary}[args.step](args)


if __name__ == "__main__":
    main()
