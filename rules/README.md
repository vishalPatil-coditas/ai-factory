# rules/

Put the organisers' rules here: the skills pack, coding standards, library or UI conventions. Plain markdown or text files, any file names, sub-folders are fine. No code change is needed.

Example rule: "login uses Potato", "screens use Sunset UI". If a rule can be checked by a test, say so in the file; the planner then adds it to the acceptance criteria and the test writer tests it.

How it is used: at the start of each run the analyst reads every readable file in this folder (the `rules_dir` setting in `factory.toml`), then the rules files of the target repo (`AGENTS.md`, `CLAUDE.md`, `.cursorrules`, `CONTRIBUTING.md`, `SKILL.md` and similar). Everything is joined into one `RULES.md` in the run folder, capped at about 12,000 characters (the rest is cut, so put the most important rules first). The Manager, planner, coder and reviewer all get it; the reviewer checks the diff against it and `checklists/standards.md`.

Notes:
- Files here are read in name order. Prefix names with `01-`, `02-` to control the order.
- This README is read too and uses part of the size cap. Delete it once you have dropped real rules in.
- Rules files may be committed. Never put keys, passwords or tokens in here.
