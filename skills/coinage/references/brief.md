# Brief and config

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
- Names they like or dislike, and why.
- Words, ideas or styles to avoid.
- Structure: one word or more, length, invented vs real words.
- Languages and markets beyond US English.
- Domain budget for buying a taken domain.
- Scope: standard (about 4,000 generated, 600 judged, 250 scored) or deep (about 10,000 / 1,200 / 400).

Hard constraints decide eligibility (structure rules, banned words, domain mode). Everything else is a preference.

## brief.json

```json
{
  "title": "Audio drama studio",
  "product": "One or two sentences: what it is and what it does.",
  "audience": "Primary audience and what they care about.",
  "secondary_audience": "Optional.",
  "personality": ["crafted", "warm", "power"],
  "impressions": ["crafted", "warm"],
  "desired": ["hand-made sound", "performance", "theatre of the mind"],
  "undesired": ["AI gimmick", "corporate SaaS", "kiddie"],
  "competitors": ["Jellypod", "ScriptDaddy", "VoiceSmiths", "DramaIt"],
  "references_liked": ["Slack: plain word, odd angle"],
  "references_disliked": ["Calendly: suffix formula"],
  "languages": ["en-US"],
  "literal_terms": ["audio", "drama", "script", "voice", "sound", "story", "narrat", "podcast"],
  "notes": "Anything else the namers should know."
}
```

- `impressions` must use the morphology tags where possible: elegant, premium, power, playful, warm, technical,
  natural, mythic, crafted, airy. They weight code generation.
- `literal_terms` are category words. Names that contain them pay a slop penalty. Use stems ("narrat") to catch
  variants.

## config.json (only what differs from defaults)

```json
{
  "domains": {"mode": "modifier_ok", "tlds": ["com", "app", "io", "co"],
              "prefixes": ["get", "use", "try"], "suffixes": ["app", "hq", "studio"],
              "budget": {"acquire": null, "renew": null}},
  "structure": {"min_len": 4, "max_len": 12, "max_syllables": 4, "max_words": 1, "ascii_only": true},
  "banned": ["re:^my", "voice"],
  "weights": {"memorability": 20, "phonetic": 15, "distinctiveness": 15, "resonance": 15,
              "spellability": 10, "extensibility": 10, "emotion": 10, "visual": 5},
  "budget": {"generate": 4000, "slop_gate": 600, "score": 250, "domains": 40, "research": 8, "critic": 12},
  "slop_cutoff": 60,
  "explore_share": 0.25,
  "project_overused": {"echo": 25}
}
```

Domain modes: `exact_com`, `exact_any`, `exact_preferred`, `modifier_ok`, `hacks_ok`, `ignore`.

Adjust weights to the audience: consumer apps raise memorability and spellability; premium brands raise visual and
emotion; developer tools raise distinctiveness and extensibility.
