#!/bin/sh
# Create Kestrel's self-signed TLS certificate, if there isn't one already.
#
# Never overwrites an existing certificate, so you can put your own (for example
# from your CA or Let's Encrypt) at the same paths and updates will keep it.
#   --renew   replace the self-signed certificate (e.g. after changing the IP address)
set -eu
DIR=${KESTREL_TLS_DIR:-/etc/ssl/kestrel}
CERT="$DIR/kestrel.crt"
KEY="$DIR/kestrel.key"

if [ "${1:-}" = "--renew" ]; then rm -f "$CERT" "$KEY"; fi
if [ -s "$CERT" ] && [ -s "$KEY" ]; then
    echo "TLS certificate: keeping the existing one at $CERT"
    exit 0
fi
command -v openssl >/dev/null 2>&1 || apt-get install -y openssl >/dev/null

# Names and addresses the certificate is valid for: this machine's name and every IPv4 address
HOST=$(hostname)
SAN="DNS:$HOST,DNS:localhost,IP:127.0.0.1"
FQDN=$(hostname -f 2>/dev/null || true)
if [ -n "$FQDN" ] && [ "$FQDN" != "$HOST" ]; then SAN="$SAN,DNS:$FQDN"; fi
for ip in $(hostname -I 2>/dev/null); do
    case "$ip" in *:*|127.*) continue;; esac
    SAN="$SAN,IP:$ip"
done

mkdir -p "$DIR"
chmod 755 "$DIR"
umask 077
openssl req -x509 -newkey ec -pkeyopt ec_paramgen_curve:prime256v1 -sha256 -days 3650 -nodes \
    -keyout "$KEY" -out "$CERT" -subj "/CN=$HOST/O=Kestrel self-signed" \
    -addext "subjectAltName=$SAN" -addext "keyUsage=digitalSignature" \
    -addext "extendedKeyUsage=serverAuth" -addext "basicConstraints=critical,CA:FALSE" 2>/dev/null
chmod 600 "$KEY"
chmod 644 "$CERT"
echo "Created a self-signed TLS certificate (valid 10 years) for: $SAN"
echo "Browsers will warn that it isn't trusted until you accept it once or install $CERT on your devices."
