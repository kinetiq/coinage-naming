"""Finalist test kit: a one-page script for testing 3-5 names with real people.

Models can screen names, but only people can tell you what a name brings to mind, whether they can spell it after a
phone call, and which one they still remember the next day. The tests follow Arielle Jackson's naming process
(First Round Review, "What's in a Name? A Lot, Actually").
"""

from __future__ import annotations

from pathlib import Path

from . import rank
from .store import Project

SENTENCES = ["We're building {n}.", "I made this in {n}.", "{n} Studio", "Have you tried {n}?",
             "Hi, I'm calling from {n}.", "I'll send it to you on {n}."]


def finalists(project: Project, names: list[str] | None = None) -> list[str]:
    """Names to test: the ones given, else favorites and shortlist, else the current top four."""
    if names:
        return names
    board = rank.leaderboard(project, statuses=("favorite", "shortlisted"))
    if not board:
        board = rank.leaderboard(project, current_round=True, limit=4)
    return [r["name"] for r in board][:5]


def blurb(project: Project) -> str:
    """The positioning with the name replaced by X, for the 'which name fits' question."""
    brief = project.brief()
    text = brief.get("positioning") or brief.get("bar_test") or brief.get("product", "")
    if "[name]" in text:
        return text.replace("[name]", "X")
    return f"X: {text[0].lower() + text[1:]}" if text else "X"


def build(project: Project, names: list[str] | None = None) -> str:
    """Markdown test kit for the finalists."""
    picks = finalists(project, names)
    if not picks:
        raise ValueError("no finalists yet: favorite or shortlist 3-5 names first")
    brief = project.brief()
    title = brief.get("title") or project.slug
    langs = [lang for lang in brief.get("languages", []) if not lang.lower().startswith("en")]
    lines = [
        f"# Name test kit: {title}",
        "",
        f"**Finalists:** {', '.join(picks)}",
        "",
    ]
    if len(picks) < 3:
        lines += ["Test at least 3 names. One may fail the trademark search, and it hurts to lose your only pick.", ""]
    lines += [
        "**Positioning (with the name as X):**",
        "",
        f"> {blurb(project)}",
        "",
        "Do the tests in this order. Each one takes 10-20 minutes. Write results in the table at the end.",
        "",
        "## 1. Pick alone first",
        "",
        "Everyone who decides on the name picks their top 3 alone and writes one line on why. Share only after "
        "everyone is done. This stops the first opinion from steering the rest.",
        "",
        "## 2. Say it out loud",
        "",
        "Say each sentence aloud for each name. Note any name that sounds odd, is easy to mock or invites a bad pun.",
        "",
    ]
    for n in picks:
        lines.append(f"- **{n}:** " + " / ".join(s.format(n=n) for s in SENTENCES))
    lines += [
        "",
        "## 3. Phone test",
        "",
        "Call or leave a voice message for 3 people. Say \"Hi, I'm calling from [name].\" once. Ask them to type the "
        "name. Count how many spell it right.",
        "",
        "## 4. Blind reaction",
        "",
        "Find 5 or more people from your audience. Do not explain the product first.",
        "",
        "1. Show each name alone. Ask: \"What does this name bring to mind?\" Write down their first words.",
        "2. Then show the positioning above, with X as the name. Ask: \"Which name fits best, and why?\"",
        "",
        "## 5. Next-day memory test",
        "",
        "Day 1: mention all the finalists in a normal conversation with 5 people. Do not ask them to remember. "
        "Day 2: ask \"Which of those names do you remember?\" Count unprompted recall only.",
        "",
        "## 6. Bad meanings",
        "",
    ]
    if langs:
        lines.append(f"Ask a native speaker of each target language ({', '.join(langs)}) whether any name means "
                     "something bad, silly or rude.")
    else:
        lines.append("If you will sell outside US English, ask a native speaker of each language whether any name "
                     "means something bad, silly or rude.")
    lines += [
        "This is the one place a quick survey helps. Do not use a poll to pick the winner: voting tends to choose "
        "the name that pleases everyone and means nothing. A name some people love and some hate is a good sign.",
        "",
        "## Results",
        "",
        "| Name | Phone (spelled right / 3) | Blind reaction words | \"Fits best\" votes | Remembered next day "
        "(/ 5) | Bad meaning? |",
        "|---|---|---|---|---|---|",
    ]
    lines += [f"| {n} |  |  |  |  |  |" for n in picks]
    lines += [
        "",
        "## Send the results back",
        "",
        "Paste lines like these to Claude so Coinage records them:",
        "",
        "```",
    ]
    lines += [f"note {n}: phone ?/3, recall ?/5, fits best ?, reactions: ..." for n in picks]
    lines += ["```", ""]
    return "\n".join(lines)


def write(project: Project, names: list[str] | None = None, out: Path | None = None) -> Path:
    text = build(project, names)
    path = out or project.path / "testkit.md"
    path.write_text(text, encoding="utf-8")
    project.log("testkit", names=finalists(project, names))
    return path
