# Coding standards checklist

Coditas standards (details in `rules/`; reject only when the feature touches the area):

- Login with Potato: any sign-in, session or current-user code uses Potato (`/auth` with PKCE, `/auth/token`, `/auth/userinfo`, `/auth/logout`). No own password login, no other identity provider or auth SDK. `client_secret` and the PKCE verifier stay on the server and come from environment variables.
- UI with Sunset UI: any web UI uses components from `@coditas-ai/sunset-ui`. No other component kit or icon set, no `className`/`style` on Sunset components, no raw hex/rgb colours, `SunsetProvider` wraps the app.
- No secrets in code: keys, tokens and passwords come from environment variables or config, never literals.

General:

- Follow existing style: naming, formatting, imports and structure match the surrounding code.
- Types: new or changed function signatures carry the types the language and the repo use (type hints, TypeScript types).
- Docstrings or doc comments: every new public function, class and module has a short docstring (or the language's doc comment).
- No stray debug output: no leftover `print()`/`console.log` in library code; use the repo's logging.
- Tests for new behaviour: every new behaviour or bug fix is covered by at least one test.
