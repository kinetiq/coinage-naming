# Coinage Naming Lite

Coinage Lite is a naming studio for products, companies, apps and brands. Start it with `/coinage-lite` and describe
what you are naming. Coinage agrees on positioning with you, shows naming directions to pick from, then has separate
agents invent, filter, judge and score a few hundred names. It removes formulaic, AI-sounding names, checks the real
domain registries for the best ones and researches collisions. Each round learns from your feedback.

Lite runs no code. Everything happens through Claude's agents, web search and web fetch. For larger runs (thousands
of names, more domain endings, a review page), use the full `coinage` plugin from the same marketplace.

Full documentation: https://kinetiq.github.io/coinage-naming/

## How it works

1. You agree on a positioning statement and pick 2–3 naming directions.
2. Six isolated generator agents invent names, each with one strategy.
3. A gatekeeper applies hard rules: length, category words, predictable names and rude words.
4. Slop judges rate how formulaic each name is. Names near the cutoff get a second, independent judge.
5. A blind scorer rates the survivors on nine criteria.
6. For the top 25, an agent checks the domain registries, and a screener checks the App Store and the web.
7. A researcher and a critic review the best names. You get a ranked table and give feedback for the next round.

Projects are saved in a `coinage/` folder in your current working directory. Nothing is deleted.

## What Coinage Lite connects to

Claude reads your brief, like anything else you type in Claude Code. Beyond that, Coinage sends only candidate names
and domain names. Your project files stay on your computer.

| Service | What Coinage sends | Why |
| --- | --- | --- |
| Verisign RDAP (`rdap.verisign.com`) | A candidate `.com` or `.net` domain | Checks whether the domain is registered. |
| Google Registry RDAP (`pubapi.registry.google`) | A candidate `.app` or `.dev` domain | Checks whether the domain is registered. |
| .CO registry RDAP (`rdap.registry.co`) | A candidate `.co` domain | Checks whether the domain is registered. |
| Apple App Store search (`itunes.apple.com`) | A candidate name | Finds apps that already use the name. |
| Web search, through Claude's own search tool | A candidate name and its category | Finds brands, products and trademarks that already use the name. |

- Claude Code asks you to allow each registry the first time Coinage uses it.
- Coinage never contacts a candidate's own website.
- Coinage reads no keys or credentials, and has no account, telemetry or server of its own.

## Limits

- Domain checks cover `.com`, `.net`, `.app`, `.dev` and `.co`. Check other endings at a registrar.
- "Likely available" means the registry had no record when checked. A registrar confirms price and availability.
- Collision research is a preliminary screen, not legal clearance. Use a trademark professional before launch.

## License

MIT. See `LICENSE`.
