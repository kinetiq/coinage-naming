# Coinage Naming

A naming engine for products, brands and domains, built as a Claude Code plugin.

```
/coinage a budgeting app for freelance designers
```

Ask an AI model to name your product and you get the same names everyone else gets: Lumina, Budgetify, Nexaflow.
Coinage treats naming as a search problem instead. Code generates thousands of candidates. Separate agents throw out
the formulaic ones, score the rest without knowing where they came from, and research the shortlist. Domains are
checked against the actual registries. Each round learns from what you liked and rejected.

See the steps and the ideas behind them at
[kinetiq.github.io/coinage-naming](https://kinetiq.github.io/coinage-naming/).

## What it does

- **Builds a lexicon** of 200-odd words, roots and references around your product, many of them far from the
  obvious. This is the raw material for names.
- **Generates thousands of names** in code: recombined fragments, portmanteaus, compounds, truncations and
  mutations. Separate agents add names built from metaphor, unlikely pairings, real roots and sound.
- **Measures predictability.** Three throwaway agents name your product the lazy way. Anything close to their
  output is penalized as predictable.
- **Runs an anti-slop gate.** A dedicated judge flags formula names: startup suffixes, fake Latin, forced blends,
  literal category words.
- **Scores blind.** The scorer sees only the brief, the rubric and the names. Weighted totals are computed in code.
- **Checks real domains** with RDAP, WHOIS and DNS. Results distinguish likely available, registered and active,
  parked, and for sale. A failed lookup is reported as unknown, never as available. Coinage never connects to a
  candidate domain's own servers, so antivirus does not flag parked domains on bad shared hosts.
- **Screens for collisions early.** A free App Store check and a fast screener drop taken names right after
  scoring. Full research, with source links, then covers the survivors.
- **Learns from you.** Favorite, shortlist or reject names (with a reason). The next round mutates and recombines
  what you liked, and keeps a quarter of its budget for fresh ideas.

Each name keeps five separate measures: creative, slop, taste, availability and collision risk. They are never
merged into one opaque score.

## Install

Requires Claude Code and Python 3.10 or newer. Coinage uses only the Python standard library, so there is nothing to
`pip install`.

In Claude Code:

```
/plugin marketplace add kinetiq/coinage-naming
/plugin install coinage@coinage-naming
```

Restart Claude Code (or run `/reload-plugins`) after installing.

To use the skill without the plugin, clone this repo and copy `plugin/skills/coinage` to `~/.claude/skills/coinage`. The
skill then runs its agents through the general-purpose agent type.

## Two editions

Coinage comes in two editions in the same marketplace. Install one.

| | Coinage | Coinage Lite |
| --- | --- | --- |
| Install | `/plugin install coinage@coinage-naming` | `/plugin install coinage-lite@coinage-naming` |
| Start | `/coinage` | `/coinage-lite` |
| Needs | Python 3.10+ | Nothing beyond Claude Code |
| Names per round | About 4,000 from code plus about 300 from agents | About 300 from agents |
| Domain checks | Top 40 names on 11 domains each, with RDAP, WHOIS and DNS | Top 25 names on `.com`, `.net`, `.app`, `.dev` and `.co`, with RDAP |
| Parked and for-sale domains | Yes | Yes, from the registry's nameservers |
| Review page | Yes | A ranked table in `results.md` and in chat |

Both editions run the same agents: the slop gate with second opinions, blind scoring, collision research and the
critic. Lite runs no code, so it can be listed in directories that do not accept programs. In testing, the top names
came from agents in both editions.

## Use

```
/coinage a budgeting app for freelance designers
```

If another plugin or skill also uses the name `coinage`, type the full form: `/coinage:coinage`.

Coinage asks a few questions (audience, personality, domain rules, any words you already like), then shows you 6–8
naming directions to pick from before it generates in volume. Then it runs the pipeline. A standard run makes
about 4,000 candidates, judges 600, scores 250 and checks domains for the top 40. You get a ranked table in chat and
a review page where you can mark names. Paste the page's feedback back to Claude to start the next round.

Projects are saved in `~/.coinage/projects/` (set `COINAGE_HOME` to change this). Nothing is ever deleted, rejected
names included.

## What Coinage connects to

Claude reads your brief, like anything else you type in Claude Code. Beyond that, Coinage sends only candidate names
and domain names. Your project files stay on your computer.

| Service | What Coinage sends | Why |
| --- | --- | --- |
| IANA (`data.iana.org`, `whois.iana.org`) | A top-level domain, such as `.app` | Finds the registry that runs each domain ending. |
| Domain registries (RDAP and WHOIS servers, such as `rdap.verisign.com`) | A candidate domain, such as `example.com` | Checks whether the domain is registered. |
| Public DNS (`1.1.1.1`, `8.8.8.8`) | A candidate domain | Checks whether a registered domain is in use or parked. |
| Apple App Store search (`itunes.apple.com`) | A candidate name | Finds apps that already use the name. |
| Web search, through Claude's own search tool | A candidate name and its category | Finds brands, products and trademarks that already use the name. |

- Coinage never contacts a candidate's own website.
- Coinage has no account, no telemetry and no server of its own.

## Engine commands

The skill drives these. You can also run them yourself:

```
python plugin/skills/coinage/engine/run.py status        # state of the current project and the next step
python plugin/skills/coinage/engine/run.py rank --top 20 # leaderboard
python plugin/skills/coinage/engine/run.py show 42       # full record for one name
python plugin/skills/coinage/engine/run.py stats         # slop rate and yield by strategy
python plugin/skills/coinage/engine/run.py domains --check example.com example.io
```

Run `python plugin/skills/coinage/engine/run.py --help` for the full list.

## Limits

- Domain results are evidence, not a purchase guarantee. Confirm price and availability at a registrar.
- Collision research is a preliminary screen, not legal clearance. Use a trademark professional before launch.
- Pronounceability and spelling checks are tuned for English.
- A standard run uses roughly 25 to 35 agent calls. Most of them run on small, fast models.

## Development

```
python -m unittest discover tests     # no network needed
python tools/sync_agents.py           # after editing plugin/skills/coinage/agent-prompts/*.md
claude plugin validate ./          # the marketplace
claude plugin validate ./plugin    # the plugin
```

See [DESIGN.md](DESIGN.md) for the architecture. The domain WHOIS approach borrows ideas from
[Thingsmith](https://github.com/samshennan/thingsmith) (MIT).

## License

MIT
