# Brief and config

## Positioning first

A name is built from positioning. Before any naming questions, agree on two short texts with the user. If they
already have positioning, use theirs. Otherwise draft both from what they said and ask them to correct it.

1. **Positioning statement.** One or two sentences in this shape:
   "For [audience] who [need or situation], [name] is a [category] that [key benefit]. Unlike [main alternative],
   it [key difference]."
2. **Bar test.** Say what the product does the way you would explain it to a friend at a bar. Plain words, no
   "leverages", "empowers" or "platform". For example: "You tell it what came in and what went out, and it tells
   you what you can spend this month and what to put aside for taxes."

The meaningful words in both become raw material: the lexicographer runs synonyms, antonyms, free associations and
other-language words off each one. This step comes from Arielle Jackson's naming process at First Round. In the
first real Coinage project, a brief that leaned the wrong way cost a full round; positioning catches that early.

## Interview

Ask only what changes the work. Infer the rest and show your assumptions in one short list the user can correct.
Use AskUserQuestion for choices, at most 3 questions per round, one decision each, your pick first.

Always settle:
1. What it is and who it is for (primary audience; secondary if it matters).
2. Personality: two to four words (crafted, playful, premium, irreverent, technical, warm...).
3. Domain rule: exact .com required / exact on any approved TLD / exact preferred / modifiers OK / domain hacks OK /
   domains don't matter. Default: modifiers OK.

Always ask, in one plain line: "Any words, roots or names you already like, even half-formed?" Store the answers with
`riff` (names) and `riff --root` (roots). Users often have the best material and don't offer it unless asked.

Ask when unclear:
- Up to 5 names they admire and up to 5 they dislike (any company or product), and why. The "why" matters more than
  the names.
- Name type preference, if any: descriptive (says what it does: Internet Explorer), suggestive (hints through a
  metaphor: Chrome, Safari), evocative (a feeling or story: Maven, Patagonia), or fanciful (no prior meaning: Kodak).
  Generation still explores all four; the preference steers ranking.
- Words, ideas or styles to avoid.
- Structure: one word or more, length, invented vs real words.
- Languages and markets beyond US English, and anyone who must be able to say it (for example native Mandarin
  speakers).
- Whether they need to own the trademark or only avoid infringing.
- Domain budget for buying a taken domain.
- Scope: standard (about 4,000 generated, 600 judged, 250 scored) or deep (about 10,000 / 1,200 / 400).

Hard constraints decide eligibility (structure rules, banned words, domain mode). Everything else is a preference.

## brief.json

```json
{
  "title": "Freelancer budgeting app",
  "positioning": "For freelance designers whose income changes every month, [name] is a budgeting app that turns uneven income into a steady monthly paycheck. Unlike spreadsheets and expense trackers, it plans for slow months and sets tax money aside on its own.",
  "bar_test": "You tell it what came in and what went out, and it tells you what you can spend this month and what to put aside for taxes.",
  "product": "One or two sentences: what it is and what it does.",
  "audience": "Primary audience and what they care about.",
  "secondary_audience": "Optional.",
  "personality": ["crafted", "warm", "power"],
  "impressions": ["crafted", "warm"],
  "name_types": ["suggestive", "evocative"],
  "desired": ["calm", "steady pay", "hand-kept books"],
  "undesired": ["Wall Street", "corporate SaaS", "kiddie"],
  "competitors": ["YNAB", "QuickBooks", "Bonsai", "Wave"],
  "references_liked": ["Slack: plain word, odd angle"],
  "references_disliked": ["Calendly: suffix formula"],
  "languages": ["en-US"],
  "literal_terms": ["budget", "money", "cash", "financ", "spend", "invoice", "account", "tax"],
  "trademark_goal": "own",
  "notes": "Anything else the namers should know."
}
```

- `positioning` and `bar_test` come first. Generators, the scorer and the critic all read them.
- `name_types` is a preference, not a filter: descriptive, suggestive, evocative, fanciful.
- `impressions` must use the morphology tags where possible: elegant, premium, power, playful, warm, technical,
  natural, mythic, crafted, airy. They weight code generation.
- `literal_terms` are category words. Names that contain them pay a slop penalty. Use stems ("financ") to catch
  variants.
- `trademark_goal`: `own` (the user wants a registrable mark) or `avoid` (they only need to stay clear of others).

## config.json (only what differs from defaults)

```json
{
  "domains": {"mode": "modifier_ok", "tlds": ["com", "app", "io", "co"],
              "prefixes": ["get", "use", "try"], "suffixes": ["app", "hq", "studio"],
              "budget": {"acquire": null, "renew": null}},
  "structure": {"min_len": 4, "max_len": 12, "max_syllables": 4, "max_words": 1, "ascii_only": true},
  "banned": ["re:^my", "cash"],
  "weights": {"memorability": 18, "phonetic": 12, "distinctiveness": 14, "resonance": 14, "spellability": 10,
              "extensibility": 8, "emotion": 8, "timelessness": 8, "visual": 8},
  "budget": {"generate": 4000, "slop_gate": 600, "score": 250, "domains": 40, "screen": 40, "research": 8,
             "critic": 12},
  "slop_cutoff": 65,
  "explore_share": 0.25,
  "project_overused": {"echo": 25}
}
```

Domain modes: `exact_com`, `exact_any`, `exact_preferred`, `modifier_ok`, `hacks_ok`, `ignore`.

Adjust weights to the audience: consumer apps raise memorability and spellability; sales-led B2B raises
spellability (the phone test); premium brands raise visual and emotion; developer tools raise distinctiveness and
extensibility.
