# Technical Project Portfolio

Hand-written HTML and CSS. The deployment root is `site/`; there is no build step or runtime JavaScript.

```sh
python3 tools/check_site.py site
python3 tools/check_site.py site --external
python3 -m http.server 8765 --bind 127.0.0.1 --directory site
```

Open <http://127.0.0.1:8765/> for the local preview. The checker uses only the Python standard library. `--external` adds anonymous HTTPS requests to linked sources.

Each case study lists its pinned sources and the conditions of its evidence. The reduction schematic was drawn from the published reducer; the Sunlight curve plots the pinned controller's suggestions at integer minutes from 0 to 120 for the input described on that page.

For GitHub Pages, use **GitHub Actions** as the publishing source. The workflow checks the tree and deploys the verified `site/` artifact. Relative links support both a root mount and a repository path prefix.
