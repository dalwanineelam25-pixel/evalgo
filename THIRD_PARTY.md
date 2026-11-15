# Third-party code shipped with EvalGo

The web app (`web/`) is built into `evalgo/web/static/app/` and served by EvalGo itself. Nothing is loaded from a CDN or any other host at runtime (decisions 005 and 006). Versions are pinned in `web/package-lock.json`; every one was published before 1 Nov 2026 (`npm --before`).

## Bundled into the web app

| Library | Version | Licence |
|---|---|---|
| React, React DOM | 19.3.1 | MIT |
| TanStack Router | 1.170.46 | MIT |
| TanStack Query | 5.105.0 | MIT |
| TanStack Table | 8.21.3 | MIT |
| Radix UI (`radix-ui`) | 1.8.1 | MIT |
| cmdk (⌘K menu) | 1.1.1 | MIT |
| sonner (toasts) | 2.0.8 | MIT |
| vaul (phone drawers) | 1.1.2 | MIT |
| lucide-react (icons) | 1.66.0 | ISC |
| zod | 4.6.7 | MIT |
| class-variance-authority | 0.7.1 | Apache-2.0 |
| clsx | 2.1.1 | MIT |
| tailwind-merge | 3.7.0 | MIT |

## Copied into the repository

| What | Where | Licence | Source |
|---|---|---|---|
| shadcn/ui components (21 files) | `web/src/components/ui/` | MIT | `shadcn@4.23.0 add …` (components are copied, then owned by us) |

Build and test tools (Vite, TypeScript, Tailwind CSS, Vitest, Playwright, `@hey-api/openapi-ts`) are used only to build and test; they aren't shipped.
