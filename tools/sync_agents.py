"""Copy agent definitions from plugin/skills/coinage/agent-prompts (source of truth) to plugin/agents
(where the plugin loads them).

The skill folder keeps its own copy so a plain clone into ~/.claude/skills still has the agent instructions.
Run after editing an agent: python tools/sync_agents.py   (--check exits 1 when out of sync)
"""

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SOURCE = ROOT / "plugin" / "skills" / "coinage" / "agent-prompts"
TARGET = ROOT / "plugin" / "agents"


def main(argv: list[str]) -> int:
    check = "--check" in argv
    TARGET.mkdir(exist_ok=True)
    stale = []
    for src in sorted(SOURCE.glob("*.md")):
        dst = TARGET / src.name
        text = src.read_text(encoding="utf-8")
        if not dst.exists() or dst.read_text(encoding="utf-8") != text:
            stale.append(src.name)
            if not check:
                dst.write_text(text, encoding="utf-8")
    extra = sorted(p.name for p in TARGET.glob("*.md") if not (SOURCE / p.name).exists())
    if check:
        if stale or extra:
            print("out of sync:", ", ".join(stale + extra))
            return 1
        print("agents in sync")
        return 0
    print(f"synced {len(stale)} agent file(s)" + (f"; extra in plugin/agents/: {', '.join(extra)}" if extra else ""))
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
