"""Test supported cloud bootstrap OS and CPU combinations without changing hosts."""

import subprocess
import tempfile
import unittest
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
PLATFORM_LIBRARY = ROOT / "scripts" / "platform-support.sh"


class BootstrapPlatformTests(unittest.TestCase):
    def detect(self, distro, version, architecture):
        with tempfile.TemporaryDirectory(prefix="accounting-platform-test-") as folder:
            os_release = Path(folder) / "os-release"
            os_release.write_text(
                f'ID="{distro}"\nVERSION_ID="{version}"\nPRETTY_NAME="{distro} {version}"\n',
                encoding="utf-8",
            )
            return subprocess.run(
                [
                    "bash", "-c",
                    'source "$1" && accounting_detect_platform "$2" "$3" && '
                    'printf "%s %s %s %s\\n" "$ACCOUNTING_OS_FAMILY" '
                    '"$ACCOUNTING_PACKAGE_MANAGER" "$ACCOUNTING_SSH_SERVICE" "$ACCOUNTING_ARCH"',
                    "platform-test", str(PLATFORM_LIBRARY), str(os_release), architecture,
                ],
                capture_output=True,
                text=True,
                check=False,
            )

    def test_ubuntu_amd64_bootstrap_target(self):
        result = self.detect("ubuntu", "24.04", "x86_64")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(result.stdout.strip(), "ubuntu apt ssh amd64")

    def test_ubuntu_arm64_bootstrap_target(self):
        result = self.detect("ubuntu", "24.04", "aarch64")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(result.stdout.strip(), "ubuntu apt ssh arm64")

    def test_oracle_linux_9_and_10_remain_supported(self):
        for version in ("9.5", "10.0"):
            with self.subTest(version=version):
                result = self.detect("ol", version, "aarch64")
                self.assertEqual(result.returncode, 0, result.stderr)
                self.assertEqual(result.stdout.strip(), "oracle dnf sshd arm64")

    def test_unsupported_os_or_architecture_is_rejected(self):
        unsupported_os = self.detect("ubuntu", "22.04", "x86_64")
        self.assertNotEqual(unsupported_os.returncode, 0)
        unsupported_arch = self.detect("ubuntu", "24.04", "armv7l")
        self.assertNotEqual(unsupported_arch.returncode, 0)


if __name__ == "__main__":
    unittest.main()
