# skills/: written instruction skills for Rivia (the skillbook)

A skill is written instructions only — no code, no links, no personal addresses, no keys.
This folder ships with no skills; test skills live in temporary folders created by `tests/test_skillbook.py`.
(Separate from `mind/rivia_skills.py`, which is the trust skill tree for tool modes 1-3.)

## File format

Each skill lives in `tablet/skills/<name>/` with two files:

- `skill.json`:
  - `name`: string matching `^[a-z][a-z0-9_]{2,40}$`, equal to the folder name.
  - `label`: short title, 1–40 characters.
  - `summary`: when this skill helps, 1–160 characters.
  - `version`: version string (e.g. `"1.0.0"`).
  - `connector`: an existing connector folder name under `tablet/connectors/`, or `null` for a standalone skill.
  - `uses_tools`: list of known tool names (registry built-ins or tools in any connector manifest, on or off).
  - `author`: `"claude-code"` (the builder writes skills, never Rivia).
  - Unknown keys are rejected.
- `skill.md`: plain Markdown instructions, UTF-8, non-empty, at most 6,000 characters.

## Checker rules (`core/rivia_skillbook.py`)

Every skill is checked by plain code (never a model, never network) before loading:

- **Schema & references**: exact keys, valid types/lengths, folder-name match, valid `connector`, known `uses_tools`.
- **Banned content** (in `skill.md`, `label`, and `summary`):
  - code: fenced code blocks, `<script`, or lines starting with `import `, `from `, `def `, `class `, `curl `, `$ `, `sudo `, `rm `;
  - links: `http://`, `https://`, `www.`, or `word.tld` domains;
  - email addresses;
  - phone numbers (7+ digits ignoring spaces, dashes, dots and brackets);
  - street addresses (a number followed within 3 words by a street suffix like St, Ave, Rd, Blvd, Ln, Dr, Way, Ct, Pl, Pkwy, Hwy);
  - key-like strings (`AIza`, `sk-`, `ghp_`, `xox`, `-----BEGIN`, `Bearer `, or any 24+ char alphanumeric/`_-+/=` run containing both letters and digits);
  - any run of 6+ digits.
- **Switches & visibility**: every valid skill registers a layer-10 switch `skill.<name>` that installs **OFF** (changed only via door `app_button`). Rivia sees a skill only when `skill.<name>` is ON and, if `connector` is set, `connector.<connector>` is ON too. Invalid skills are skipped and reported in Hub status.
