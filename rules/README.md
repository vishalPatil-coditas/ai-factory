# rules/

Put the organisers' rules here: the skills pack, coding standards, library or UI conventions. Plain markdown or text files, any file names, sub-folders are fine. No code change is needed. This README file is ignored by the factory.

Example rule: "login uses Potato", "screens use Sunset UI". If a rule can be checked by a test, say so in the file; the planner then adds it to the acceptance criteria and the test writer tests it.

How it is used: at the start of each run the analyst reads every other readable file in this folder (the `rules_dir` setting in `factory.toml`), then the rules files of the target repo (`AGENTS.md`, `CLAUDE.md`, `.cursorrules`, `CONTRIBUTING.md`, `SKILL.md` and similar). Everything is joined into one `RULES.md` in the run folder, capped at about 12,000 characters (the rest is cut, so put the most important rules first). The Manager, planner, coder and reviewer all get it; the reviewer checks the diff against it and `checklists/standards.md`.

Notes:
- A rule about one library can start with the line `<!-- factory: only-if-repo-uses NAME -->`. It is then used only when a dependency file of the repo (`package.json`, `pom.xml`, `requirements.txt`, `go.mod` and so on) mentions NAME, so a repo that does not use the library is not pushed to add it. `sunset-ui.md` has `sunset-ui`, which matches `sunset-ui` under any npm scope. In a rules file, `{{SUNSET_PACKAGE}}` is replaced by the Sunset UI package name the repo's `package.json` lists.
- Files here are read in name order. Prefix names with `01-`, `02-` to control the order.
- Rules files may be committed. Never put keys, passwords or tokens in here.
