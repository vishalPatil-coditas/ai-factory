# Coding standards checklist

House standards (details in `rules/`; reject only when the feature touches the area):

- Login with Potato: any sign-in, session or current-user code uses Potato (`/auth` with PKCE, `/auth/token`, `/auth/userinfo`, `/auth/logout`). No own password login, no other identity provider or auth SDK. `client_secret` and the PKCE verifier stay on the server and come from environment variables.
- UI with Sunset UI, only when the repo already lists the Sunset UI package (`sunset-ui` under any npm scope) as a dependency: any web UI uses its components. A repo without Sunset keeps its own components and styling; do not ask to add Sunset. No other component kit or icon set, no `className`/`style` on Sunset components, no raw hex/rgb colours, `SunsetProvider` wraps the app.
- No secrets in code: keys, tokens and passwords come from environment variables or config, never literals.

General:

- Follow existing style: naming, formatting, imports and structure match the surrounding code.
- Types: new or changed function signatures carry the types the language and the repo use (type hints, TypeScript types).
- Docstrings or doc comments: every new public function, class and module has a short docstring (or the language's doc comment).
- No stray debug output: no leftover `print()`/`console.log` in library code; use the repo's logging.
- Tests for new behaviour: every new behaviour or bug fix is covered by at least one test.
- No destructive data operations: no dropping, truncating or resetting a database, table or column, and no delete without a WHERE clause. Add new tables or columns; leave existing data in place.

Secure coding (OWASP Top 10; reject when the diff adds the problem):

- Untrusted input (request bodies, query strings, headers, files, environment) is validated at the boundary: type, length, range and format. Invalid input gets a clear 4xx error or message, never a crash or a 500.
- Queries use parameters or the ORM; SQL, shell commands, file paths and URLs are never built by joining user input into a string.
- No `eval`, `exec`, `new Function`, `shell=True` or `child_process.exec` with user input; no unsafe deserialisation (`pickle.loads`, `yaml.load` without a safe loader) of untrusted data.
- Output is encoded: no `innerHTML`, `dangerouslySetInnerHTML` or `v-html` with user data.
- Access control: an endpoint that reads or changes a user's data checks the signed-in user and that the record belongs to them.
- Errors and logs never show stack traces, secrets, tokens or personal data to the caller.
- Cryptography: no MD5 or SHA-1 for passwords or tokens, no `Math.random`/`random` for tokens or IDs that must be unguessable, TLS certificate checks stay on.

Clean code (reject only for a clear case in the diff):

- One job per function: a new function over about 40 lines, or one that mixes I/O, business rules and formatting, is split.
- Names say what a thing is or does; no unexplained abbreviations, no one-letter names outside short loops.
- No duplicated logic: reuse the existing helper instead of copying it.
- No magic values: repeated or meaningful numbers and strings become named constants.
- No dead code, commented-out code, or TODOs left behind.
- Errors are handled, not swallowed: no empty `catch`/`except`, no bare `except:`.
- Layers stay apart the way the repo already separates them (route or controller, service, data access).
