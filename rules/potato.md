# House standard: login with Potato

Applies when the feature adds or changes sign-in, sign-out, sessions, the current user, or calls to the organisation's internal APIs. Every app signs users in through **Potato**, the organisation's central OAuth 2.0 / OpenID Connect identity service (Google Workspace SSO, company accounts only).

## Must

- Use Potato's **Authorization Code flow with PKCE**. No other login method.
- Never write your own username/password login, password storage or hashing, sign-up form, or session/JWT issuing.
- Never add another identity provider or auth library that signs users in by itself (for example `next-auth`/Auth.js providers other than Potato, Passport strategies such as `passport-local` or `passport-google-oauth`, Firebase Auth, Auth0, Clerk, Cognito, Supabase Auth, `django-allauth`, Flask-Login with local passwords). A generic OAuth/OIDC client pointed at Potato's endpoints is fine.
- Read `client_id`, `client_secret`, the Potato base URL and the callback URL from **environment variables/config**, never hard-coded. Suggested names: `POTATO_BASE_URL` (no hard-coded default; take the URL from the problem statement or the repo's config), `POTATO_CLIENT_ID`, `POTATO_CLIENT_SECRET`, `POTATO_REDIRECT_URI`. Reuse the repo's existing names if it already has some.
- `client_secret` and the PKCE `code_verifier` stay on the **server**. The browser only ever sees the redirect URL with the `code_challenge`.
- Tests must not call the real Potato: mock the HTTP calls (token exchange, userinfo) and use fake tokens.

## The flow

1. **Start login** (user clicks the login button; use the label the problem statement gives): generate PKCE values on the server and redirect the browser to `GET {POTATO_BASE_URL}/auth` with query parameters:
   `response_type=code`, `client_id`, `redirect_uri` (must match a registered callback URL), `scope=openid profile email`, `code_challenge`, `code_challenge_method=S256`, `state` (random, for CSRF).
   ```js
   const codeVerifier = crypto.randomBytes(32).toString('base64url');           // 43-128 chars, keep on server
   const codeChallenge = crypto.createHash('sha256').update(codeVerifier).digest('base64url');
   ```
2. **Callback**: Potato redirects to `redirect_uri?code=...&state=...`. Check `state` matches what you sent.
3. **Token exchange** (server side): `POST {POTATO_BASE_URL}/auth/token`, JSON body:
   `{"grant_type":"authorization_code","code":...,"redirect_uri":...,"client_id":...,"client_secret":...,"code_verifier":...}`
   Response: `access_token` (RS256 JWT, 7 days), `id_token` (RS256 JWT with name, email, picture; 7 days), `refresh_token` (opaque, 30 days, rotates), `token_type: "Bearer"`, `expires_in: 604800`.
4. **Current user**: `GET {POTATO_BASE_URL}/auth/userinfo` with header `Authorization: Bearer <access_token>`. Response: `sub`, `name`, `email`, `picture`, `email_verified`. 401 = missing, invalid or expired token.
5. **Protect routes/APIs**: require `Authorization: Bearer <access_token>` (or the app's session that holds it). Verify either by calling `/auth/userinfo` (sees revocation and deactivated users) or locally with the JWKS at `{POTATO_BASE_URL}/.well-known/jwks.json` (RS256; does not see revocation). Prefer `/auth/userinfo` where revocation matters.
6. **Refresh**: `POST /auth/token` with `{"grant_type":"refresh_token","refresh_token":...,"client_id":...,"client_secret":...}`. The old refresh token is invalidated: always store the new one.
7. **Logout**: `POST /auth/logout` with `Authorization: Bearer <access_token>` and JSON `{"refresh_token": ...}`, then clear all three tokens from the app's storage (cookies, localStorage, session).
8. **Server-to-server calls with no user** (for example the Employee Data API): `POST /auth/token` with form body `grant_type=client_credentials&client_id=...&client_secret=...` (no refresh token, no id token).
9. **Production calls** to Potato APIs from a server send `X-Potato-Origin: <the app's registered URL>`; browsers send `Origin`. Non-production registrations can skip it.

## Reviewer checklist

- Login goes through Potato `/auth` with PKCE (`code_challenge_method=S256`) and `state` is checked.
- No local password login, no other identity provider or auth SDK.
- `client_secret` and `code_verifier` never reach the browser or the repo; config comes from env vars.
- Protected endpoints check the Bearer token; logout calls `/auth/logout` and clears tokens.
- Tests mock Potato.
