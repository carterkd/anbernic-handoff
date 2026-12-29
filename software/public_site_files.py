"""One allowlist for building and publishing the sealed public interface."""
FRONTEND_ASSETS=('index.html','app.js','save-packet.js','on-demand.js','style.css')
ALLOWED_PUBLIC_FILES=frozenset((*FRONTEND_ASSETS,'icon.svg','packet.json','status.json','.nojekyll'))
