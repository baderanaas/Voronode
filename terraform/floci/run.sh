#!/bin/sh
set -eu

SRC=/src
STATE=/state
WORK=/tmp/work
EMU=localhost:4577

apk add --no-cache socat curl >/dev/null

curl -sf "http://$EMU/_floci/tls-cert" -o /usr/local/share/ca-certificates/floci-az.crt
cat /usr/local/share/ca-certificates/floci-az.crt >> /etc/ssl/certs/ca-certificates.crt

for port in 443 80; do
  if ! nc -z 127.0.0.1 "$port" 2>/dev/null; then
    socat TCP-LISTEN:"$port",fork,reuseaddr TCP:$EMU &
  fi
done
sleep 1
for port in 443 80; do
  nc -z 127.0.0.1 "$port" || { echo "nothing listening on port $port for Azure data-plane hosts" >&2; exit 1; }
done

mkdir -p "$WORK"
cp "$SRC"/*.tf "$SRC"/floci.tfvars "$WORK"/
cd "$WORK"

export TF_DATA_DIR="$STATE/.terraform"
export TF_IN_AUTOMATION=1
VARS="-var-file=floci.tfvars"

terraform init -input=false >/dev/null

add_host() {
  grep -q " $1\$" /etc/hosts || echo "127.0.0.1 $1" >> /etc/hosts
}

terraform apply -input=false -auto-approve $VARS \
  -state="$STATE/terraform.tfstate" \
  -target=random_string.acr_suffix -target=random_string.storage_suffix >/dev/null

SUFFIX_ACR=$(terraform state show -state="$STATE/terraform.tfstate" random_string.acr_suffix | awk -F'"' '/ result /{print $2}')
SUFFIX_ST=$(terraform state show -state="$STATE/terraform.tfstate" random_string.storage_suffix | awk -F'"' '/ result /{print $2}')

add_host "kv-voronode-$SUFFIX_ACR.vault.azure.net"
for svc in blob queue table file web dfs; do
  add_host "stvoronode$SUFFIX_ST.$svc.core.windows.net"
done
add_host "voronodeacr$SUFFIX_ACR.azurecr.io"

case "$1" in
  plan|apply|destroy|refresh|import|console)
    cmd=$1; shift
    terraform "$cmd" -input=false $VARS -state="$STATE/terraform.tfstate" "$@" ;;
  validate|fmt|providers|version|graph)
    terraform "$@" ;;
  *)
    cmd=$1; shift
    terraform "$cmd" -state="$STATE/terraform.tfstate" "$@" ;;
esac
