#!/bin/bash
# Local Prometheus + Grafana for mojing-server :8011 and mojing-worker :8012.
# Does not scrape the gateway. Grafana is http://127.0.0.1:3001 (admin / admin).
set -euo pipefail
cd "$(dirname "$0")/.."
root=$PWD
name=mojing-metrics
prom_name=mojing-prometheus
graf_name=mojing-grafana

down() {
  docker rm -f "$prom_name" "$graf_name" >/dev/null 2>&1 || true
  echo "stopped prometheus and grafana"
}

case "${1:-up}" in
  down) down; exit 0 ;;
  up) ;;
  *) echo "usage: $0 up|down" >&2; exit 2 ;;
esac

host_ip=$(docker run --rm nginx:1.27-alpine getent ahostsv4 host.docker.internal | awk 'NR==1{print $1}')
[ -n "$host_ip" ] || { echo "cannot resolve host.docker.internal to IPv4" >&2; exit 1; }

cfg=$(mktemp)
sed "s/\${SCRAPE_HOST}/$host_ip/" "$root/deploy/observability/prometheus.yml" > "$cfg"
chmod 644 "$cfg"

down
docker run -d --name "$prom_name" --restart unless-stopped -p 127.0.0.1:9090:9090 \
  -v "$cfg:/etc/prometheus/prometheus.yml:ro" \
  prom/prometheus:v2.55.1 --config.file=/etc/prometheus/prometheus.yml >/dev/null
docker run -d --name "$graf_name" --restart unless-stopped -p 127.0.0.1:3001:3000 \
  --link "$prom_name:prometheus" \
  -e GF_SECURITY_ADMIN_USER=admin \
  -e GF_SECURITY_ADMIN_PASSWORD=admin \
  -e GF_USERS_ALLOW_SIGN_UP=false \
  -e GF_AUTH_ANONYMOUS_ENABLED=false \
  -v "$root/deploy/observability/grafana/provisioning:/etc/grafana/provisioning:ro" \
  -v "$root/deploy/observability/grafana/dashboards:/var/lib/grafana/dashboards:ro" \
  grafana/grafana:11.3.0 >/dev/null

echo "ok   prometheus  http://127.0.0.1:9090   targets $host_ip:8011 :8012 :8003"
echo "ok   grafana     http://127.0.0.1:3001   admin / admin   dashboard Mojing / Mojing API"
echo "首字延迟和 Token 在 Agent 的 /metrics，以及 Langfuse 每轮 generation。事实对错要跑 eval，不在这张图上。"
