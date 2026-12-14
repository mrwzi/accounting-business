"""Keep production actions guarded and verify SSH without deploying."""

import os
import subprocess
import unittest
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
WORKFLOW = ROOT / ".github" / "workflows" / "production.yml"
SSH_COMMAND = ROOT / "scripts" / "accounting-ssh-command"


class DeploymentWorkflowTests(unittest.TestCase):
    def test_manual_dispatch_has_three_explicit_actions_and_defaults_to_publish(self):
        workflow = WORKFLOW.read_text(encoding="utf-8")
        dispatch = workflow.split("  workflow_dispatch:\n", 1)[1].split("\npermissions:", 1)[0]
        self.assertIn("type: choice", dispatch)
        self.assertIn("default: publish", dispatch)
        self.assertIn("- publish", dispatch)
        self.assertIn("- verify_ssh", dispatch)
        self.assertIn("- deploy", dispatch)

    def test_main_image_publication_requires_its_own_opt_in(self):
        workflow = WORKFLOW.read_text(encoding="utf-8")
        publish_job = workflow.split("  publish-image:\n", 1)[1].split("  prune-image-versions:\n", 1)[0]
        self.assertIn("github.ref == 'refs/heads/main'", publish_job)
        self.assertIn("vars.PRODUCTION_IMAGE_PUBLISH_ENABLED == 'true'", publish_job)
        self.assertIn("github.event_name == 'push'", publish_job)
        self.assertIn("inputs.operation == 'publish'", publish_job)
        self.assertIn("environment: production", publish_job)

    def test_published_images_have_bounded_registry_retention_before_deploy(self):
        workflow = WORKFLOW.read_text(encoding="utf-8")
        retention = workflow.split("  prune-image-versions:\n", 1)[1].split("  check-latest-main:\n", 1)[0]
        self.assertIn("needs: publish-image", retention)
        self.assertIn("environment: production", retention)
        self.assertIn("contents: read", retention)
        self.assertIn("packages: write", retention)
        self.assertIn("--keep-last 10", retention)
        verification = workflow.split("  check-latest-main:\n", 1)[1].split("  verify-deployment-access:\n", 1)[0]
        self.assertIn("needs: [publish-image, prune-image-versions]", verification)
        self.assertIn("vars.PRODUCTION_IMAGE_PUBLISH_ENABLED == 'true'", verification)
        self.assertIn("vars.PRODUCTION_DEPLOY_ENABLED == 'true'", verification)
        self.assertIn("docker manifest inspect", verification)

    def test_manual_ssh_check_is_main_only_and_uses_a_read_only_forced_command(self):
        workflow = WORKFLOW.read_text(encoding="utf-8")
        verify_job = workflow.split("  verify-deployment-access:\n", 1)[1].split("  deploy:\n", 1)[0]
        self.assertIn("github.event_name == 'workflow_dispatch'", verify_job)
        self.assertIn("github.ref == 'refs/heads/main'", verify_job)
        self.assertIn("inputs.operation == 'verify_ssh'", verify_job)
        self.assertIn("environment: production", verify_job)
        self.assertIn("accounting-auth-check", verify_job)

        verified = subprocess.run(
            ["bash", str(SSH_COMMAND)],
            check=False,
            capture_output=True,
            text=True,
            env={**os.environ, "SSH_ORIGINAL_COMMAND": "verify"},
        )
        self.assertEqual(verified.returncode, 0, verified.stderr)
        self.assertIn("SSH authentication is valid", verified.stdout)

        rejected = subprocess.run(
            ["bash", str(SSH_COMMAND)],
            check=False,
            capture_output=True,
            text=True,
            env={**os.environ, "SSH_ORIGINAL_COMMAND": "id"},
        )
        self.assertEqual(rejected.returncode, 64)
        self.assertIn("Accounting release", rejected.stderr)

    def test_deploy_job_requires_branch_latest_image_switch_and_manual_choice(self):
        workflow = WORKFLOW.read_text(encoding="utf-8")
        deploy_job = workflow.split("  deploy:\n", 1)[1]
        self.assertIn("!cancelled()", deploy_job)
        self.assertIn("github.ref == 'refs/heads/main'", deploy_job)
        self.assertIn("inputs.operation == 'deploy'", deploy_job)
        self.assertIn("needs: [regression-tests, check-latest-main, validate-deployment-request]", deploy_job)
        self.assertIn("needs.regression-tests.result == 'success'", deploy_job)
        self.assertIn("needs.check-latest-main.result == 'success'", deploy_job)
        self.assertIn("needs.check-latest-main.outputs.is_latest == 'true'", deploy_job)
        self.assertIn("needs.validate-deployment-request.result == 'success'", deploy_job)
        self.assertIn("vars.PRODUCTION_DEPLOY_ENABLED == 'true'", deploy_job)
        self.assertIn("DEPLOY_HOST", deploy_job)
        self.assertIn("DEPLOY_SSH_KEY", deploy_job)
        self.assertIn("DEPLOY_KNOWN_HOSTS", deploy_job)

    def test_manual_deploy_request_fails_if_branch_or_switch_is_wrong(self):
        workflow = WORKFLOW.read_text(encoding="utf-8")
        request = workflow.split("  validate-deployment-request:\n", 1)[1].split("  deploy:\n", 1)[0]
        self.assertIn("github.event_name == 'workflow_dispatch'", request)
        self.assertIn("inputs.operation == 'deploy'", request)
        self.assertIn('"$GITHUB_REF" == "refs/heads/main"', request)
        self.assertIn('"$DEPLOY_ENABLED" == "true"', request)
        self.assertIn("exit 1", request)

    def test_authorized_deployment_cannot_be_reported_successfully_when_skipped(self):
        workflow = WORKFLOW.read_text(encoding="utf-8")
        monitor = workflow.split("  confirm-requested-deployment:\n", 1)[1]
        self.assertIn("always()", monitor)
        self.assertIn("needs.deploy.result", monitor)
        self.assertIn('"$DEPLOY_RESULT" == "success"', monitor)
        self.assertIn('"$TEST_RESULT" == "success"', monitor)
        self.assertIn('"$RELEASE_RESULT" == "success"', monitor)
        self.assertIn('"$IS_LATEST" == "true"', monitor)

    def test_database_data_and_secrets_are_excluded_from_git_and_images(self):
        gitignore = (ROOT / ".gitignore").read_text(encoding="utf-8")
        dockerignore = (ROOT / ".dockerignore").read_text(encoding="utf-8")
        service = (ROOT / "deployment" / "accounting.service").read_text(encoding="utf-8")
        for pattern in (".env", "instance/", "*.db", "*.sqlite", "*.sqlite3"):
            self.assertIn(pattern, gitignore)
        for pattern in (".env", "instance", "*.db", "*.sqlite", "*.sqlite3"):
            self.assertIn(pattern, dockerignore)
        self.assertIn("/var/lib/accounting:/var/lib/accounting", service)


if __name__ == "__main__":
    unittest.main()
