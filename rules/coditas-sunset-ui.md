<!-- factory: only-if-repo-uses @coditas-ai/sunset-ui -->
# Coditas standard: web UI with Sunset UI

Applies when the feature adds or changes a web front end (React pages, components, forms, tables, dialogs, layout). Every Coditas web app builds its UI from **Sunset UI**, the package `@coditas-ai/sunset-ui` (React 19.2+, react-dom, recharts 3.8+ as peer dependencies). Source: https://sunset-ui.therixai.com/docs/getting-started

If the repo already contains `node_modules/@coditas-ai/sunset-ui/agents/`, that folder is the full reference for coding agents: `agents/sunset-full.md` (all guides and every component's API with examples) and one file per component in `agents/components/`. Follow it over anything here.

## Must

- Build UI from Sunset components imported from `@coditas-ai/sunset-ui` (or a per-component entry such as `@coditas-ai/sunset-ui/button`). Do not write your own button, input, dialog, table, menu, toast and so on.
- Never add or import another component kit or icon set: MUI (`@mui/*`), Ant Design (`antd`), Chakra (`@chakra-ui/*`), Mantine (`@mantine/*`), React Bootstrap, PrimeReact, NextUI/HeroUI, Headless UI, Radix primitives directly, Semantic UI, and never copy component source into `components/ui`.
- Never restyle a Sunset component: no `className`, `style`, `asChild` or `render` props on it (they are dropped), no `classNames`/`wrapperStyle`, no CSS that targets Sunset's internal classes or `data-slot` attributes, never set `--sunset-*` or `--sn-*` variables.
- No hard-coded colours (hex, `rgb()`): read Sunset's tokens, for example `var(--sunset-status-success)`, `--sunset-status-warning`, `--sunset-status-info`, `--sunset-destructive` (each with `-foreground`, `-subtle`, `-subtle-foreground`).
- For spacing and layout, wrap the component in your own element (`<div className="mt-4"><Button>Save</Button></div>`) or use Sunset's layout components and props.
- Controlled inputs always get both halves: `checked` + `onCheckedChange`, `value` + `onValueChange`, `open` + `onOpenChange` (or use `defaultChecked` / `defaultValue` / `defaultOpen`).
- Never put your own `<button>`, `<a>`, `<input>` or `<select>` inside a Sunset trigger (`DialogTrigger`, `PopoverTrigger`, ...): use a Sunset `Button` there. No dialog inside a dialog, no drawer inside a drawer.

## Setup (once per app)

1. `.npmrc` in the project (committed): `@coditas-ai:registry=https://npm.therixai.com/`. The auth token lives only in `~/.npmrc`, never in the repo.
2. `npm install @coditas-ai/sunset-ui recharts`
3. At the app entry point (Next.js root layout, Vite `main.tsx`), once:
   ```tsx
   import "@coditas-ai/sunset-ui/styles.css"
   import "@coditas-ai/sunset-ui/base.css"
   ```
   Use the default theme only; do not import the other theme files.
4. Wrap the app once in `SunsetProvider` (dialogs, menus, selects and toasts need it):
   ```tsx
   import { SunsetProvider } from "@coditas-ai/sunset-ui"
   <SunsetProvider theme="light">{children}</SunsetProvider>
   ```
   Next.js App Router: put it in a `"use client"` `app/providers.tsx` and pass the router: `navigate={(href) => router.push(href)}` (React Router: `navigate={(href) => navigate(href)}`).

## Layout components and props

Page structure: `Page`, `PageHeader` (title, description, actions), `Section`, `Grid` + `GridItem` (12 columns: `span`, `spanMd`, `spanLg`), `Stack` (`direction`, `gap`, `align`, `justify`, `wrap`). Other layout props: `Button` `fullWidth`, `square`, `href`; `Input` `size`; `Card` `size`; `SheetContent`/`DrawerContent` `size`; `DropdownMenuContent` `width`; `ScrollArea` `height`/`maxHeight`; `ChartContainer` `height`/`minHeight`.

## Tests

- Sunset renders in jsdom (Vitest or Jest) without a provider; wrap the test in `SunsetProvider` when it opens a dialog, menu or select.
- Jest needs, in `jest.config`: `transformIgnorePatterns: ["/node_modules/(?!(@coditas-ai/sunset-ui|@shadcn/react)/)"]`. Vitest needs nothing.

## Lint (the package's own rules)

With ESLint 9 and the typescript-eslint parser:
```js
// eslint.config.mjs
import sunset from "@coditas-ai/sunset-ui/eslint"
import tseslint from "typescript-eslint"
export default [
  { files: ["**/*.{jsx,tsx}"], languageOptions: { parser: tseslint.parser }, ...sunset.configs.recommended },
]
```
It catches restyling (`sunset/no-seal-bypass`), raw colours, foreign UI imports, a missing provider, half-controlled inputs and the trigger/overlay mistakes above. If the repo has ESLint, keep this config and make the new code pass it.

## Reviewer checklist

- Every new UI element is a Sunset component; no other UI kit or icon set was added.
- No `className`/`style` on Sunset components, no raw colours, no overrides of Sunset tokens or internals.
- `styles.css` and `base.css` imported once and `SunsetProvider` wraps the app.
- Controlled inputs have their handlers; no custom controls inside triggers.
