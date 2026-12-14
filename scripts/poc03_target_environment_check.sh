#!/bin/sh
set -eu

repo_root=$(CDPATH= cd -- "$(dirname -- "$0")/.." && pwd)
poc_root="$repo_root/poc/POC-03"
output_dir=${1:-"/private/tmp/finintel-poc03-target-env-$(date -u +%Y%m%dT%H%M%SZ)"}
platform=${POC03_PLATFORM:-linux/arm64}
image=${POC03_IMAGE:-finintel-poc03:target-env}

command -v docker >/dev/null 2>&1 || {
  echo "BLOCKED: docker CLI is required" >&2
  exit 2
}

case "$platform" in
  linux/arm64|linux/amd64) ;;
  *)
    echo "BLOCKED: unsupported POC03_PLATFORM=$platform" >&2
    exit 2
    ;;
esac

if [ -e "$output_dir" ]; then
  echo "refusing to overwrite existing output directory: $output_dir" >&2
  exit 2
fi
mkdir -p "$output_dir"
output_dir=$(CDPATH= cd -- "$output_dir" && pwd)
chmod 0777 "$output_dir"

uname -a >"$output_dir/host-uname.txt"
sw_vers >"$output_dir/host-os.txt" 2>/dev/null || true
sysctl -n hw.ncpu hw.memsize >"$output_dir/host-resources.txt" 2>/dev/null || true
df -Pk / >"$output_dir/host-disk.txt"
{
  printf 'dns_resolver_count='
  scutil --dns 2>/dev/null | awk '/resolver #[0-9]+/ {count++} END {print count+0}'
  printf 'ipv6_interface_address_count='
  ifconfig -a 2>/dev/null | awk '/inet6 / && $2 !~ /^fe80:/ {count++} END {print count+0}'
  for proxy_name in HTTP_PROXY HTTPS_PROXY ALL_PROXY NO_PROXY http_proxy https_proxy all_proxy no_proxy; do
    if printenv "$proxy_name" >/dev/null 2>&1; then
      printf '%s=SET\n' "$proxy_name"
    else
      printf '%s=UNSET\n' "$proxy_name"
    fi
  done
} >"$output_dir/host-network-summary.txt"

docker version >"$output_dir/docker-version.txt"
docker info \
  --format 'server={{.ServerVersion}} os={{.OSType}} arch={{.Architecture}} cpus={{.NCPU}} memory={{.MemTotal}} driver={{.Driver}}' \
  >"$output_dir/docker-info.txt"
docker network ls >"$output_dir/docker-networks.txt"

if ! docker image inspect "$image" >/dev/null 2>&1; then
  docker build \
    --platform "$platform" \
    --pull=false \
    --file "$poc_root/container/Dockerfile" \
    --tag "$image" \
    "$poc_root"
fi

docker image inspect "$image" \
  --format '{{.Id}} {{.Os}}/{{.Architecture}}' \
  >"$output_dir/image-identity.txt"

network_probe='import ipaddress, json, socket, ssl, platform

host = "example.com"
records = socket.getaddrinfo(host, 443, type=socket.SOCK_STREAM)
addresses = sorted({str(record[4][0]) for record in records})
if not addresses or any(not ipaddress.ip_address(item).is_global for item in addresses):
    raise SystemExit("probe DNS returned a non-public or empty address set")
selected = addresses[0]
context = ssl.create_default_context()
raw = socket.create_connection((selected, 443), timeout=15)
with context.wrap_socket(raw, server_hostname=host) as tls:
    tls.sendall(b"HEAD / HTTP/1.1\r\nHost: example.com\r\nConnection: close\r\n\r\n")
    status_line = tls.recv(256).split(b"\r\n", 1)[0].decode("ascii", "replace")
    tls_version = tls.version()
print(json.dumps({
    "container_architecture": platform.machine(),
    "dns_address_count": len(addresses),
    "dns_families": sorted({"ipv6" if ":" in item else "ipv4" for item in addresses}),
    "dns_all_public_probe_target": True,
    "pinned_connection_address": selected,
    "tls_server_hostname": host,
    "tls_version": tls_version,
    "http_status_line": status_line,
}, sort_keys=True))'

docker run --rm \
  --platform "$platform" \
  --network bridge \
  --read-only \
  --tmpfs /tmp:rw,noexec,nosuid,size=64m \
  --cap-drop ALL \
  --security-opt no-new-privileges \
  --user 10001:10001 \
  "$image" \
  python -c "$network_probe" \
  >"$output_dir/container-network.json"

docker run --rm \
  --platform "$platform" \
  --network none \
  --read-only \
  --tmpfs /tmp:rw,noexec,nosuid,size=64m \
  --mount "type=bind,source=$output_dir,target=/output" \
  --cap-drop ALL \
  --security-opt no-new-privileges \
  --user 10001:10001 \
  "$image" \
  python -c \
  'from pathlib import Path
p = Path("/output/container-volume-write.txt")
p.write_text("uid-gid-volume-write-ok\n", encoding="utf-8")
print(p.read_text(encoding="utf-8").strip())' \
  >"$output_dir/container-volume-write.stdout"

echo "PASS: target environment checks completed; evidence=$output_dir"
