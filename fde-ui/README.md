# Bandi FDE Workspace (v0.1)

Read-only FDE delivery workspace. Four pages: Engagements, Engagement Home,
ARD, Evidence. React + TypeScript + Vite; no CDN, local-only.

## Dev

```bash
cd fde-ui
npm install
npm run dev -- --host 127.0.0.1 --port 5180
```

Vite proxies `/api` to `http://127.0.0.1:18086` by default. Point it at another
console with `VITE_API_TARGET=http://127.0.0.1:18087`.

## Build

```bash
npm run build
```

The Bandi console serves the built app at `/fde/` (static files from
`fde-ui/dist`). Rebuild after UI changes.

## Demo data

```bash
python scripts/seed_fde_demo.py
```

Seeds three synthetic engagements under `var/fde/engagements/`; no customer data.
