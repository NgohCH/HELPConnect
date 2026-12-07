"""Validate structured agent skill attestations. Cannot prove actual skill invocation."""
import argparse
import json
from pathlib import Path

REQUIRED = {"ticket", "revision", "host", "setup_transcript", "skills", "red_test", "green_test", "standards_review", "spec_review", "rollback"}
REQUIRED_SKILLS = {"implement", "tdd", "code-review"}

def validate(record):
    missing = REQUIRED - set(record)
    if missing:
        return [f"missing fields: {','.join(sorted(missing))}"]
    errors = []
    if not isinstance(record["skills"], list):
        return ["skills must be a list"]
    used = {v.get("name") for v in record["skills"] if isinstance(v, dict) and v.get("status") == "INVOKED" and v.get("transcript")}
    if not REQUIRED_SKILLS.issubset(used):
        errors.append("missing invocation+transcript for implement/tdd/code-review")
    for key in ("red_test", "green_test"):
        obj=record[key]
        if not isinstance(obj, dict) or not obj.get("command") or not isinstance(obj.get("exit_code"), int):
            errors.append(f"{key} requires command and integer exit_code")
    if isinstance(record.get("red_test"),dict) and record["red_test"].get("exit_code")==0:
        errors.append("RED test must fail")
    if isinstance(record.get("green_test"),dict) and record["green_test"].get("exit_code")!=0:
        errors.append("GREEN test must pass")
    for key in ("ticket", "revision", "host", "setup_transcript", "standards_review", "spec_review", "rollback"):
        if not isinstance(record.get(key), str) or not record[key].strip():
            errors.append(f"{key} must be nonempty")
    return errors

def main():
    ap=argparse.ArgumentParser()
    ap.add_argument("--schema-only", action="store_true")
    ap.add_argument("paths", nargs="*")
    args=ap.parse_args()
    if args.schema_only:
        print("Evidence schema checker available; skill invocation NOT VERIFIED")
        return
    paths=[Path(x) for x in args.paths] or sorted(Path("evidence/skills").glob("*.json"))
    if not paths:
        raise SystemExit("BLOCKED_SKILL_NOT_AVAILABLE: no ticket skill evidence")
    bad=[]
    for path in paths:
        try:
            problems=validate(json.loads(path.read_text()))
        except (OSError,ValueError) as e:
            problems=[str(e)]
        if problems: bad.append(f"{path}: {'; '.join(problems)}")
    if bad:
        raise SystemExit("\n".join(bad))
    print(f"STRUCTURE_PASS: {len(paths)} skill evidence record(s); transcripts still require human verification")

if __name__=='__main__': main()
