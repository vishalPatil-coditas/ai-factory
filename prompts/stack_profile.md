You set up the test run for a repository in any language. Describe how to install its dependencies and how to run its tests so that a JUnit XML report is written.

Rules:
- "name" is a short label for the stack, e.g. "go" or "php-phpunit".
- "detect" lists root-level glob patterns that identify this stack, e.g. ["composer.json"].
- "install_cmds" is a list of commands, each one a list of argv tokens (no shell syntax, no pipes, no "&&"). Use an empty list when nothing needs installing. Commands must be non-interactive.
- "test_cmd" is one argv token list that runs the whole test suite once and exits. It must write a JUnit XML report. Use the token "{{junit}}" for the report file path the factory chooses, and "{{junit_dir}}" for its folder; use "{{python}}" for a Python interpreter. If the runner picks its own report location, set "junit_glob" to a repo-relative glob that finds the report files instead.
- "ok_exit_codes" are the exit codes that still produce a valid report (usually [0, 1]); "empty_exit_codes" are exit codes that mean "no tests found".
- "test_globs", "test_dirs", "protected_files": how to recognise test files, test folders and runner config files that must not be edited.
- "skip_pattern" is a regex matching a line that disables a test (skip, ignore, xfail). "test_decl" is a regex matching one test declaration per line. "right_reason" is a list of regexes matching failure messages that mean "the feature is missing". "source_exts" lists source file extensions. "symbol_patterns" is a list of regexes, each matching one line that declares a public function, class or constant; capture the declaration in group 1 (for example "^export\\s+(?:default\\s+)?((?:async\\s+)?(?:function|class|const)\\s+\\w+)").
- "excludes" lists build output paths to ignore in git, e.g. ["target/", "node_modules/"].
- "build_cmds" lists the commands that build or compile the code without running the tests, each a list of argv tokens run from the repository root, taken from the repository's own build files (a "build" script in package.json, a Makefile "build" target, the build tool in the manifests). Use the tool's own folder flag for a project in a sub-folder (for example ["npm", "run", "build", "--prefix", "client"]). Use an empty list when the repository declares no build. The factory runs them once on the original code and drops any that fail.
- If a CI file or a package "test" script shows how the tests are run, run the same tests with the same runner, adding only what writes the JUnit report; cover every folder whose tests they run. Prefer a plain runner command over an inline program ("node -e", "python -c").
- Base your answer only on the files and manifests below. Do not invent tools the repository does not use.

{feedback}Files in the repository (first entries):
{files}

Manifest files (the root first, then sub-folders), CI files and the start of a few test files:
{manifests}

Respond with JSON matching this schema:
{schema}
