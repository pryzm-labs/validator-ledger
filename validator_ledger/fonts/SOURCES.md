# Fonts shipped with the dashboard

Each font is a WOFF2 file, Latin subset, stored as base64 text (`<name>.woff2.b64`) and served by the dashboard at `/fonts/<name>.woff2`. Both are licensed under the SIL Open Font License 1.1; the licence texts are beside this file. Downloaded on 13 December 2026 from Google Fonts (`https://fonts.googleapis.com/css2?family=Inter:wght@400..600&family=IBM+Plex+Mono`). Instrument Serif, used for page titles until 14 December 2026, was removed. Licence texts are from `https://github.com/google/fonts` (`ofl/<family>/OFL.txt`).

| File | Family | Weights | Source | SHA-256 of the decoded file |
|---|---|---|---|---|
| `inter-latin.woff2` | Inter (variable) | 400 to 600 | `https://fonts.gstatic.com/s/inter/v21/UcC73FwrK3iLTeHuS_nVMrMxCp50SjIa1ZL7W0Q5nw.woff2` | `b7d69bafd0704aab5f420a560e89d7d1d9794670d298c0f9c643313cc15fbe38` |
| `ibm-plex-mono-latin.woff2` | IBM Plex Mono | 400 | `https://fonts.gstatic.com/s/ibmplexmono/v23/-F63fjptAgt5VM-kVkqdyU8n1i8q131nj-o.woff2` | `52de70091213c9eab340e2a7ac59e7b6b2b94e089bf69ef38479b22cfde4274c` |

To replace a font: download the new WOFF2 file into a scratch folder, check it, encode it with `base64`, update this table, and update the name in `dashboard_http.FONT_FILES` and the `@font-face` rule in `dashboard.css`.

The licence texts are as downloaded, with line endings normalised and trailing spaces removed. Their wording is unchanged.
