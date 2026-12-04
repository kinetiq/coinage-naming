# Coinage Naming

Coinage is a naming engine for products, companies, apps and brands. Start it with `/coinage` and describe what you
are naming. Coinage agrees on positioning with you, shows naming directions to pick from, then makes thousands of
candidates. It removes formulaic, AI-sounding names, scores the rest blind, checks real domain registries and
researches collisions. Each round learns from your feedback.

Full documentation: https://kinetiq.github.io/coinage-naming/

## Requirements

- Claude Code.
- Python 3.10 or newer. The engine uses only the Python standard library, so it installs no packages.

## How it works

The skill (`skills/coinage/SKILL.md`) runs a small Python engine (`skills/coinage/engine/`) for the work that needs
no judgment: making candidates, filtering, domain lookups, ranking and the review page. Subagents (`agents/`) do the
judging: inventing names, slop scoring, blind scoring, collision screening and critique.

The engine reads no keys or credentials. It reads two optional environment variables, both folder paths:

- `COINAGE_HOME`: where projects are saved. Default: `~/.coinage`.
- `COINAGE_CACHE_DIR`: where domain-registry lookups are cached. Default: the system temp folder.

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

## License

MIT. See `LICENSE`.
