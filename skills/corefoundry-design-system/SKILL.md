---
name: corefoundry-design-system
description: Use CoreFoundry's verified public exports in consuming projects.
---

Check target lockfile, exports and semantics before importing. Use documented components and tokens for the product identity. Record gaps and use a local composition where necessary. Verify import resolution and relevant browser, accessibility or SSR behavior.

Observed baseline `93d66b65404e64e1a9523230ad58b4b3aa4399`, packages `1.2.0`: `@corefoundry-labs/forge-ui` root, `/styles.css`, `/theme`; `@corefoundry-labs/forge-tokens` `/tokens.css`, `/tokens.json`, `/theme-v2`, `/theme-v2/tokens.css`; `@corefoundry-labs/forge-icons` root. Verify the target versions.
