"""Activation matrix runner for the advisory skills.

Installs every skill found under the given skills directories into a temporary
project, runs each prompt headless with only the Skill tool enabled, and records
which skills the host loaded. Needs the `claude` CLI. One run per prompt.

    python run.py --skills ../../../e2a-framework/skills ../../../a2c-framework/skills \
        ../../../financial-settlement-platform/skills ../../../payment-reconciliation-engine/skills

Results go to results.json next to this file; a match table is printed.
"""
import argparse, concurrent.futures as cf, json, shutil, subprocess, tempfile, time
from pathlib import Path

HERE = Path(__file__).parent

def install(dirs, proj):
    dest = proj / ".claude" / "skills"
    dest.mkdir(parents=True)
    for d in dirs:
        for s in sorted(Path(d).glob("*/SKILL.md")):
            shutil.copytree(s.parent, dest / s.parent.name)
    return sorted(p.name for p in dest.iterdir())

def run(p, proj):
    t = time.time()
    cmd = ["claude", "-p", p["text"], "--output-format", "stream-json", "--verbose", "--max-turns", "4",
           "--tools", "Skill", "--permission-mode", "bypassPermissions"]
    try:
        out = subprocess.run(cmd, cwd=proj, capture_output=True, text=True, timeout=240).stdout
    except subprocess.TimeoutExpired as e:
        out = e.stdout.decode() if isinstance(e.stdout, bytes) else (e.stdout or "")
    activated, text, model = [], "", None
    for line in out.splitlines():
        try:
            ev = json.loads(line)
        except Exception:
            continue
        if ev.get("type") == "assistant":
            m = ev["message"]; model = model or m.get("model")
            for c in m.get("content", []):
                if c.get("type") == "tool_use" and c.get("name") == "Skill":
                    i = c.get("input") or {}
                    activated.append(i.get("skill") or i.get("command"))
                if c.get("type") == "text":
                    text = c["text"]
        if ev.get("type") == "result":
            text = ev.get("result") or text
    return {**p, "activated": activated, "model": model, "seconds": round(time.time() - t), "answer": text}

def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--skills", nargs="+", required=True, help="skills directories to install together")
    ap.add_argument("--workers", type=int, default=4)
    a = ap.parse_args()
    prompts = json.loads((HERE / "prompts.json").read_text())
    with tempfile.TemporaryDirectory() as tmp:
        proj = Path(tmp)
        installed = install(a.skills, proj)
        print(len(installed), "skills installed")
        with cf.ThreadPoolExecutor(a.workers) as ex:
            results = list(ex.map(lambda p: run(p, proj), prompts))
    (HERE / "results.json").write_text(json.dumps(results, indent=1))
    for r in results:
        ok = (r["expect"] in r["activated"]) if r["expect"] else (not r["activated"])
        print(r["id"], "OK " if ok else "DIFF", r["expect"], "->", r["activated"])

if __name__ == "__main__":
    main()
