#!/usr/bin/env bash

accounting_detect_platform() {
  local os_release=${1:-/etc/os-release}
  local machine=${2:-$(uname -m)}
  if [[ ! -r "$os_release" ]]; then
    echo "Cannot read operating-system details from ${os_release}." >&2
    return 1
  fi
  # shellcheck disable=SC1090
  . "$os_release"

  case "$machine" in
    x86_64) ACCOUNTING_ARCH=amd64 ;;
    aarch64) ACCOUNTING_ARCH=arm64 ;;
    *) echo "Unsupported architecture: ${machine} (expected x86_64 or aarch64)." >&2; return 1 ;;
  esac

  case "${ID:-}:${VERSION_ID:-}" in
    ol:9|ol:9.*|ol:10|ol:10.*)
      ACCOUNTING_OS_FAMILY=oracle
      ACCOUNTING_PACKAGE_MANAGER=dnf
      ACCOUNTING_SSH_SERVICE=sshd
      ;;
    ubuntu:24.04|ubuntu:24.04.*)
      ACCOUNTING_OS_FAMILY=ubuntu
      ACCOUNTING_PACKAGE_MANAGER=apt
      ACCOUNTING_SSH_SERVICE=ssh
      ;;
    *)
      echo "Supported hosts are Oracle Linux 9/10 and Ubuntu 24.04. Found ${PRETTY_NAME:-unknown}." >&2
      return 1
      ;;
  esac
  export ACCOUNTING_ARCH ACCOUNTING_OS_FAMILY ACCOUNTING_PACKAGE_MANAGER ACCOUNTING_SSH_SERVICE
}
