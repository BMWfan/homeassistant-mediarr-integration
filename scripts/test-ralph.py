"""Exercise the verified launcher in disposable fixtures without a model login."""

import json
import shutil
import subprocess
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
LAUNCHER = next((ROOT / "scripts").glob("check-framework*.sh"))
STUB = r"""#!/usr/bin/env python3
from pathlib import Path
import os
import sys

prompt = sys.stdin.read()
issue_mode = "assigned issue owner/demo#42" in prompt
if issue_mode:
    assert "Keep existing digits" in prompt and "Issue: owner/demo#42" in prompt
    assert "Run one full Spec Kit" not in prompt
else:
    assert "docs/ralph/skills/speckit-analyze/SKILL.md" in prompt
assert "--ephemeral" in sys.argv or "--session-id" in sys.argv
identity = sys.argv[sys.argv.index("--session-id") + 1] if "--session-id" in sys.argv else str(os.getpid())
with Path(__file__).with_suffix(".log").open("a") as log:
    print(identity, file=log)
first = "Task: T001" in prompt
if issue_mode:
    assert ("Coordinator handover" in prompt) == (not first)
else:
    folder = Path("specs/001-first" if first else "specs/002-second")
    assert str(folder) in prompt
    (folder / "spec.md").write_text("Append the next digit")
    (folder / "plan.md").write_text("Check the output sequence")
    (folder / "tasks.md").write_text("- [x] T100 Append digit")
    (folder / "review.md").write_text("## Clarify\nLocal.\n## Analyze\nCovered.\n## Coherence\nConsistent.\n## Review\nChecks pending.\nOutcome: ready")
with Path("digits.txt").open("a") as out:
    out.write("1" if first else "2")
"""


def run(provider, model, approved=True, issue_mode=False):
    with tempfile.TemporaryDirectory() as tmp:
        base = Path(tmp)
        stub = base / provider
        stub.write_text(STUB)
        stub.chmod(0o700)
        root = base / "fixture"
        for name in ("docs/ralph/skills", "specs/adf"):
            if (ROOT / name).is_dir():
                shutil.copytree(ROOT / name, root / name, symlinks=True)
        for name in (
            "AGENTS.md",
            LAUNCHER.relative_to(ROOT),
            "scripts/install-dev.sh",
            ".devcontainer/Dockerfile",
            ".github/copilot-instructions.md",
            ".github/agentic-methodology-manifest.json",
            ".agents/skills/adf/SKILL.md",
        ):
            if (ROOT / name).is_file():
                (root / name).parent.mkdir(exist_ok=True, parents=True)
                shutil.copyfile(ROOT / name, root / name)
        (root / "digits.txt").touch()
        (root / "mission.md").write_text("Append 1 then 2 to digits.txt.")
        (root / "outer.md").write_text(
            "- [ ] T001 Append one.\n- [ ] T002 Append two. Depends on: T001\n"
        )
        args = [
            "bash",
            "scripts/" + LAUNCHER.name,
            "--ralph",
            "--ralph-cli",
            str(stub),
            "--context",
            "digits.txt",
            "--tasks",
            "outer.md",
            "--ralph-mission",
            "mission.md",
            "--state",
            ".specify/ralph/state.json",
            "--handover",
            ".specify/ralph/handover.json",
            "--max-iterations",
            "2",
            "--max-runtime-seconds",
            "60",
            "--permissions-reviewed",
        ]
        if issue_mode:
            feature = root / "specs/042-counter"
            feature.mkdir(parents=True)
            (feature / "spec.md").write_text("Issue: owner/demo#42\nAppend 1 then 2.")
            (feature / "plan.md").write_text(
                "Keep existing digits and append one at a time."
            )
            (root / "outer.md").rename(feature / "tasks.md")
            start = args.index("outer.md")
            args[start : start + 3] = [
                "specs/042-counter/tasks.md",
                "--issue",
                "owner/demo#42",
            ]
        if provider != "codex":
            args.extend(["--ralph-provider", provider])
        if approved:
            args.append("--authorize")
        for task, folder, expected in (
            ("T001", "001-first", "1"),
            ("T002", "002-second", "12"),
        ):
            if not issue_mode:
                args.extend(["--cycle", f"{task}=specs/{folder}"])
                directory = root / "specs" / folder
                directory.mkdir(parents=True)
                for name in ("spec", "plan", "tasks", "review"):
                    (directory / (name + ".md")).touch()
            gate = task + ".py"
            (root / gate).write_text(
                f"from pathlib import Path\nassert Path('digits.txt').read_text().startswith('{expected}')\n"
            )
            args.extend(
                [
                    "--protect",
                    gate,
                    "--gate",
                    json.dumps(
                        {
                            "name": task.lower(),
                            "argv": ["@python", gate],
                            "protected_paths": [gate],
                            "task_ids": [task],
                            "target_paths": ["digits.txt"],
                            "acceptance_paths": [
                                "specs/042-counter/spec.md"
                                if issue_mode
                                else "mission.md"
                            ],
                        }
                    ),
                ]
            )
        result = subprocess.run(
            args, check=False, cwd=root, stdout=subprocess.PIPE, text=True, timeout=180
        )
        log = stub.with_suffix(".log")
        report = json.loads(result.stdout)
        if not approved:
            assert report["stop_reason"] == "authorization_required"
            assert (
                result.returncode
                and not log.exists()
                and not (root / "digits.txt").read_text()
            )
            return
        assert result.returncode == 0, report.get("stop_reason")
        assert report["execution_model"] == model and report["status"] == "completed"
        assert (
            report["agent_invocations"] == 2
            and report["gate_summary"]["counts"]["passed"] == 4
        )
        assert len(set(log.read_text().splitlines())) == 2
        assert (root / "digits.txt").read_text() == "12"


def check_recursive_launch() -> None:
    for marker in ("ADF_RALPH_PASS", "ADF_CODEX_PASS"):
        for value in ("", "1"):
            result = subprocess.run(
                ["bash", str(LAUNCHER), "--ralph", "--help"],
                cwd=ROOT,
                env={marker: value},
                capture_output=True,
                text=True,
                check=False,
            )
            assert result.returncode == 2
            assert result.stderr.strip() == "Recursive Ralph launch blocked"


if __name__ == "__main__":
    check_recursive_launch()
    run("codex", "codex_ephemeral", approved=False)
    for name in ("codex", "copilot", "claude"):
        run(name, "codex_ephemeral" if name == "codex" else name + "_fresh")
        run(
            name,
            "codex_ephemeral" if name == "codex" else name + "_fresh",
            issue_mode=True,
        )
        print("PASS", name, "milestone and assigned-issue modes")
