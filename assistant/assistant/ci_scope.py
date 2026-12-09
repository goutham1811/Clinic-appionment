"""What CI runs on a change (plan 11, NFR-09, NFR-10).

Every change runs the core set plus every safety, permission, routing and injection case. When
one agent's prompt or allowlist changes, that agent's evals run too, with routing and
end-to-end. The change is found by comparing each agent's fingerprint (a hash of its prompt
and allowlist) with the committed manifest at the base of the pull request.

    python -m assistant.ci_scope --base origin/main     # print the suites as JSON
    python -m assistant.ci_scope --write                # refresh agent_fingerprints.json
"""

from __future__ import annotations

import argparse
import json
import subprocess
import sys
from pathlib import Path

from .rollout import Rollout

MANIFEST = Path(__file__).resolve().parents[1] / "agent_fingerprints.json"
MANIFEST_IN_REPO = "assistant/agent_fingerprints.json"
CORE_SUITES = ("core", "unit", "api")
GATE_SUITES = ("safety", "permissions", "routing", "injection")


def fingerprints(rollout: Rollout | None = None) -> dict[str, str]:
    rollout = rollout or Rollout()
    agents = sorted(rollout._stable)  # noqa: SLF001  (the one place that lists every agent)
    return {agent: rollout.stable(agent).fingerprint for agent in agents}


def changed_agents(old: dict[str, str], new: dict[str, str]) -> set[str]:
    return {agent for agent, value in new.items() if old.get(agent) != value}


def scope_for(changed_agents: set[str]) -> list[str]:
    suites = [*CORE_SUITES, *GATE_SUITES]
    if changed_agents:
        suites += [f"evals:{agent}" for agent in sorted(changed_agents)]
        suites += ["e2e"]  # routing is already in the gate set
    return suites


def _manifest_at(base: str) -> dict[str, str]:
    shown = subprocess.run(
        ["git", "show", f"{base}:{MANIFEST_IN_REPO}"], capture_output=True, text=True, check=False
    )
    return json.loads(shown.stdout) if shown.returncode == 0 else {}


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="assistant.ci_scope")
    parser.add_argument("--base", help="git ref of the pull request base")
    parser.add_argument("--write", action="store_true", help="refresh the committed manifest")
    args = parser.parse_args(argv)
    current = fingerprints()
    if args.write:
        MANIFEST.write_text(json.dumps(current, indent=2, sort_keys=True) + "\n")
        return 0
    old = _manifest_at(args.base) if args.base else current
    agents = changed_agents(old, current)
    json.dump({"changed_agents": sorted(agents), "suites": scope_for(agents)}, sys.stdout)
    sys.stdout.write("\n")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
