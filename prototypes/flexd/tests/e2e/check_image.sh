#!/usr/bin/env bash
# Does this image start and serve, as not root, with no network at all?
#   bash tests/e2e/check_image.sh <image> [platform]
# The CI runs it on both architectures before anything is uploaded.
set -euo pipefail
name=flexd-image-check
docker rm -f -v "$name" >/dev/null 2>&1 || true
trap 'docker rm -f -v "$name" >/dev/null 2>&1' EXIT
# with the rights docker-compose.yml leaves it
docker run -d --name "$name" --network none --read-only --tmpfs /tmp -v /data --cap-drop ALL --security-opt no-new-privileges:true \
  ${2:+--platform "$2"} -e FLEXD_TIMEZONE=Europe/Berlin "$1" >/dev/null
# flexd waits half a minute for an EMHASS before it serves; emulated it takes longer
check='
import os, platform, httpx, flexd
get = lambda path: httpx.get("http://127.0.0.1:8321" + path, timeout=30).raise_for_status()
assert os.getuid() != 0, "runs as root"
assert os.access("/data", os.W_OK), "cannot write /data"
assert get("/healthz").json()["status"] == "ok"
get("/")
print("flexd", flexd.__version__, "on", platform.machine(), "as user", os.getuid(), "serves without a network")
'
for _ in $(seq 1 90); do
  docker exec "$name" python -c "$check" 2>/dev/null && exit 0
  sleep 2
done
docker logs --tail 30 "$name"
docker exec "$name" python -c "$check"
