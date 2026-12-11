#!/usr/bin/env bash
set -euo pipefail
umask 077

if [[ ${EUID:-$(id -u)} -ne 0 ]]; then
  echo "Run this one-time bootstrap with sudo: sudo $0" >&2
  exit 1
fi

arch=$(uname -m)
case "$arch" in
  x86_64|aarch64) ;;
  *) echo "Unsupported architecture: $arch (expected x86_64 or aarch64)." >&2; exit 1 ;;
esac

repo_root=$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)
source "$repo_root/scripts/platform-support.sh"
accounting_detect_platform
arch=$(uname -m)

# Never change permissions on an existing data directory during bootstrap.
# Any existing content needs an explicit, backed-up one-time migration.
if [[ -d /var/lib/accounting ]] && find /var/lib/accounting -mindepth 1 -print -quit | grep -q .; then
  echo "Existing content was found under /var/lib/accounting. Bootstrap stopped without changing it." >&2
  echo "Inspect and back it up before planning a one-time ownership/path migration." >&2
  exit 1
fi

if [[ "$ACCOUNTING_OS_FAMILY" == "oracle" ]]; then
  dnf install -y podman python3 curl tar util-linux openssl openssh-server dnf-plugins-core sudo
  curl --fail --silent --show-error --location \
    https://dl.cloudsmith.io/public/caddy/stable/rpm/caddy.repo \
    --output /etc/yum.repos.d/caddy.repo
  dnf install -y caddy
else
  apt-get update
  DEBIAN_FRONTEND=noninteractive apt-get install -y \
    ca-certificates curl gnupg podman python3 tar util-linux openssl openssh-server sudo
  install -d -m 0755 /usr/share/keyrings
  curl --fail --silent --show-error --location \
    https://dl.cloudsmith.io/public/caddy/stable/gpg.key \
    | gpg --dearmor --yes -o /usr/share/keyrings/caddy-stable-archive-keyring.gpg
  curl --fail --silent --show-error --location \
    https://dl.cloudsmith.io/public/caddy/stable/debian.deb.txt \
    -o /etc/apt/sources.list.d/caddy-stable.list
  chmod o+r /usr/share/keyrings/caddy-stable-archive-keyring.gpg /etc/apt/sources.list.d/caddy-stable.list
  apt-get update
  DEBIAN_FRONTEND=noninteractive apt-get install -y caddy
fi

getent group 10001 >/dev/null || groupadd --system --gid 10001 accounting-app
id accounting-deploy >/dev/null 2>&1 || useradd --create-home --shell /bin/bash accounting-deploy
passwd --lock accounting-deploy >/dev/null 2>&1 || true

install -d -o root -g root -m 0700 /etc/accounting
install -d -o 10001 -g 10001 -m 0750 /var/lib/accounting /var/lib/accounting/businesses
install -d -o root -g root -m 0700 /var/backups/accounting
install -d -o root -g root -m 0755 /usr/local/lib/accounting /usr/local/sbin
install -d -o accounting-deploy -g accounting-deploy -m 0700 /home/accounting-deploy/.ssh

if [[ ! -e /etc/accounting/accounting.env ]]; then
  secret=$(openssl rand -hex 48)
  cat > /etc/accounting/accounting.env <<EOF
SECRET_KEY=${secret}
COOKIE_SECURE=1
ALLOW_SIGNUPS=0
PORT=8000
ACCOUNTING_DATA_ROOT=/var/lib/accounting
ACCOUNTING_MASTER_DB_PATH=/var/lib/accounting/master.sqlite
ACCOUNTING_BUSINESS_DB_DIR=/var/lib/accounting/businesses
TRUST_PROXY=1
EOF
  chmod 600 /etc/accounting/accounting.env
  chown root:root /etc/accounting/accounting.env
fi

data_volume_suffix=""
readonly_volume_suffix=""
if [[ -r /sys/fs/selinux/enforce ]] && [[ "$(cat /sys/fs/selinux/enforce)" == "1" ]]; then
  data_volume_suffix=":Z"
  readonly_volume_suffix=",Z"
fi
cat > /etc/accounting/platform.env <<EOF
ACCOUNTING_VOLUME_SUFFIX=${data_volume_suffix}
ACCOUNTING_RO_VOLUME_SUFFIX=${readonly_volume_suffix}
EOF
chmod 600 /etc/accounting/platform.env
chown root:root /etc/accounting/platform.env

install -m 0644 "$repo_root/deployment/accounting.service" /etc/systemd/system/accounting.service
install -m 0755 "$repo_root/scripts/accounting-deploy" /usr/local/sbin/accounting-deploy
install -m 0755 "$repo_root/scripts/accounting-ssh-command" /usr/local/sbin/accounting-ssh-command
install -m 0644 "$repo_root/scripts/backup_databases.py" /usr/local/lib/accounting/backup_databases.py

if [[ ! -e /etc/accounting/github_deploy_ed25519 ]]; then
  ssh-keygen -q -t ed25519 -N '' -C 'accounting-production-github-actions' \
    -f /etc/accounting/github_deploy_ed25519
  chmod 600 /etc/accounting/github_deploy_ed25519
  chmod 644 /etc/accounting/github_deploy_ed25519.pub
  chown root:root /etc/accounting/github_deploy_ed25519*
fi

public_key=$(cat /etc/accounting/github_deploy_ed25519.pub)
printf 'restrict,command="/usr/local/sbin/accounting-ssh-command" %s\n' "$public_key" \
  > /home/accounting-deploy/.ssh/authorized_keys
chmod 600 /home/accounting-deploy/.ssh/authorized_keys
chown accounting-deploy:accounting-deploy /home/accounting-deploy/.ssh/authorized_keys

cat > /etc/sudoers.d/accounting-deploy <<'EOF'
accounting-deploy ALL=(root) NOPASSWD: /usr/local/sbin/accounting-deploy *
EOF
chmod 440 /etc/sudoers.d/accounting-deploy
visudo -cf /etc/sudoers.d/accounting-deploy

install -d -m 0755 /etc/caddy
if [[ ! -e /etc/caddy/Caddyfile ]]; then
  install -m 0644 "$repo_root/deployment/Caddyfile.example" /etc/caddy/Caddyfile
fi
install -d -m 0755 /etc/systemd/system/caddy.service.d
cat > /etc/systemd/system/caddy.service.d/accounting.conf <<'EOF'
[Service]
EnvironmentFile=-/etc/accounting/caddy.env
EOF

systemctl enable --now "$ACCOUNTING_SSH_SERVICE"
systemctl daemon-reload

echo
echo "Bootstrap complete on ${ID} ${VERSION_ID} (${ACCOUNTING_ARCH}). No application was deployed or started."
echo "Persistent databases: /var/lib/accounting"
echo "Private deployment key (copy to GitHub production secret DEPLOY_SSH_KEY):"
echo "  sudo cat /etc/accounting/github_deploy_ed25519"
echo "Deployment SSH user: accounting-deploy"
echo "Next: add GitHub production secrets, configure a DNS name and Caddy HTTPS, and allow ports 80/443 through the cloud network and host firewall."
echo "The deployment key accepts only the forced release command; no interactive shell or forwarding is permitted."
