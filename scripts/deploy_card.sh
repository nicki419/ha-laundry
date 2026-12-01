#!/usr/bin/env bash
# Deploy the Lovelace card to Home Assistant under a content-hashed filename.
#
# Why a new filename rather than ?v=…: HA serves /local/ with
# "Cache-Control: public, max-age=2678400" (31 days), and the companion app's
# webview holds onto those responses. A filename that has never been requested
# cannot be in any cache, so the new card is picked up without asking anyone to
# hunt for "reset frontend cache".
#
# Usage: scripts/deploy_card.sh [host]
set -euo pipefail

HOST=${1:-${HA_HOST:-192.168.87.196}}
KEY=${HA_KEY:-$HOME/.ssh/id_ed25519_ha}
SRC=custom_components/laundry_hub/www/laundry-hub-card.js
VERSION=$(sha256sum "$SRC" | cut -c1-8)
NAME="laundry-hub-card-${VERSION}.js"
REMOTE="/config/www/community/laundry-hub-card/${NAME}"

# Two copies matter: the component's own www/ (served by the integration via
# add_extra_js_url) and the /local/ path used by a manual Lovelace resource.
scp -q -i "$KEY" "$SRC" "root@${HOST}:/config/custom_components/laundry_hub/www/laundry-hub-card.js"
scp -q -i "$KEY" "$SRC" "root@${HOST}:${REMOTE}"
echo "uploaded ${NAME}"

.venv/bin/python - "$NAME" "$HOST" <<'PY'
"""Point the Lovelace resource at the freshly uploaded card."""
import sys

sys.path.insert(0, "scripts")
from ha_lovelace import WS, TOKEN_PATH  # noqa: E402

name, host = sys.argv[1], sys.argv[2]
ws = WS(host, 8123, TOKEN_PATH.read_text().strip())
for resource in ws.call(type="lovelace/resources").get("result", []):
    if "laundry-hub-card" in (resource.get("url") or ""):
        ws.call(type="lovelace/resources/delete", resource_id=resource["id"])
created = ws.call(
    type="lovelace/resources/create",
    url=f"/local/community/laundry-hub-card/{name}",
    res_type="module",
)
print("resource:", created.get("success"), name)
PY

# Drop older copies so /config/www does not collect every build forever.
ssh -i "$KEY" "root@${HOST}" \
  "ls -1t /config/www/community/laundry-hub-card/laundry-hub-card*.js | tail -n +3 | xargs -r rm -f"
echo "done; reload the dashboard to pick up ${NAME}"
