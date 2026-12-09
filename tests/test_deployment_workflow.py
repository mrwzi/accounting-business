"""Keep production deployment disabled until an operator enables its gate."""

import unittest
from pathlib import Path


WORKFLOW = Path(__file__).resolve().parents[1] / ".github" / "workflows" / "production.yml"


class DeploymentWorkflowTests(unittest.TestCase):
    def test_main_image_publication_requires_its_own_opt_in(self):
        workflow = WORKFLOW.read_text(encoding="utf-8")
        publish_job = workflow.split("  publish-image:\n", 1)[1].split("  prune-image-versions:\n", 1)[0]
        self.assertIn("github.event_name == 'push'", publish_job)
        self.assertIn("github.ref == 'refs/heads/main'", publish_job)
        self.assertIn("vars.PRODUCTION_IMAGE_PUBLISH_ENABLED == 'true'", publish_job)
        self.assertIn("environment: production", publish_job)

    def test_published_images_have_bounded_registry_retention_before_deploy(self):
        workflow = WORKFLOW.read_text(encoding="utf-8")
        retention = workflow.split("  prune-image-versions:\n", 1)[1].split("  check-latest-main:\n", 1)[0]
        self.assertIn("needs: publish-image", retention)
        self.assertIn("environment: production", retention)
        self.assertIn("contents: read", retention)
        self.assertIn("packages: write", retention)
        self.assertIn("--keep-last 10", retention)
        deployment = workflow.split("  check-latest-main:\n", 1)[1]
        self.assertIn("needs: [publish-image, prune-image-versions]", deployment)

    def test_deploy_job_requires_explicit_production_enablement(self):
        workflow = WORKFLOW.read_text(encoding="utf-8")
        deploy_job = workflow.split("  deploy:\n", 1)[1]
        self.assertIn("github.event_name == 'push'", deploy_job)
        self.assertIn("github.ref == 'refs/heads/main'", deploy_job)
        self.assertIn("needs.check-latest-main.outputs.is_latest == 'true'", deploy_job)
        self.assertIn("vars.PRODUCTION_DEPLOY_ENABLED == 'true'", deploy_job)
        self.assertIn("DEPLOY_HOST", deploy_job)
        self.assertIn("DEPLOY_SSH_KEY", deploy_job)
        self.assertIn("DEPLOY_KNOWN_HOSTS", deploy_job)

    def test_database_data_and_secrets_are_excluded_from_git_and_images(self):
        root = WORKFLOW.parents[2]
        gitignore = (root / ".gitignore").read_text(encoding="utf-8")
        dockerignore = (root / ".dockerignore").read_text(encoding="utf-8")
        service = (root / "deployment" / "accounting.service").read_text(encoding="utf-8")
        for pattern in (".env", "instance/", "*.db", "*.sqlite", "*.sqlite3"):
            self.assertIn(pattern, gitignore)
        for pattern in (".env", "instance", "*.db", "*.sqlite", "*.sqlite3"):
            self.assertIn(pattern, dockerignore)
        self.assertIn("/var/lib/accounting:/var/lib/accounting", service)


if __name__ == "__main__":
    unittest.main()
