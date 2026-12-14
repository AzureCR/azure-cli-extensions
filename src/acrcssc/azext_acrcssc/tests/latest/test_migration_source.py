# --------------------------------------------------------------------------------------------
# Copyright (c) Microsoft Corporation. All rights reserved.
# Licensed under the MIT License. See License.txt in the project root for license information.
# --------------------------------------------------------------------------------------------

import json
import unittest
from types import SimpleNamespace
from unittest import mock

from azure.cli.core.azclierror import AzCLIError, InvalidArgumentValueError, ResourceNotFoundError
from azure.core.exceptions import ResourceNotFoundError as AzureResourceNotFoundError

from azext_acrcssc.helper._constants import CONTINUOUSPATCH_IMAGE_LIMIT
from azext_acrcssc.helper._migration_models import MigrationRepository, MigrationTarget, PreviewMigrationSource
from azext_acrcssc.helper._migration_source import read_preview_source, render_migration_summary
from azext_acrcssc.helper._ociartifactoperations import ContinuousPatchConfig, get_oci_artifact_continuous_patch


SOURCE_MODULE = "azext_acrcssc.helper._migration_source"


class TestReadPreviewSource(unittest.TestCase):
    def setUp(self):
        self.cmd = mock.Mock()
        self.registry = SimpleNamespace(name="sample", login_server="sample.azurecr.io", id="/registry/id")
        self.cron = "07 14 */3 * *"
        self.timer = SimpleNamespace(schedule=self.cron)
        self.task = SimpleNamespace(status="Enabled", trigger=SimpleNamespace(timer_triggers=[self.timer]))
        self.policy = {
            "version": "v1",
            "repositories": [
                {"repository": "alpine", "tags": ["3.19", "3.20"]},
                {"repository": "ubuntu", "tags": ["*"], "enabled": True},
                {"repository": "busybox", "tags": ["latest"], "enabled": False},
            ],
        }

        for attr, path in (
            ("get_task", "get_task"),
            ("get_policy", "get_oci_artifact_continuous_patch"),
            ("remove", "os.remove"),
        ):
            patcher = mock.patch(f"{SOURCE_MODULE}.{path}")
            self.addCleanup(patcher.stop)
            setattr(self, attr, patcher.start())
        self.get_task.return_value = self.task

    def test_reads_enabled_and_disabled_repositories_and_removes_policy_download(self):
        config = ContinuousPatchConfig().from_json(json.dumps(self.policy), self.task)
        self.get_policy.return_value = config, "downloaded-policy.json"

        source = read_preview_source(self.cmd, self.registry)

        self.assertEqual(config.cron_schedule, self.cron)
        self.assertEqual(config.schedule, "3")
        self.assertEqual(source, PreviewMigrationSource(
            "/registry/id", "sample", "sample.azurecr.io",
            [MigrationRepository("alpine", ["3.19", "3.20"]), MigrationRepository("ubuntu", ["*"])],
            [MigrationRepository("busybox", ["latest"])], "incremental", self.cron, True,
        ))
        self.get_task.assert_called_once_with(self.cmd, self.registry, "cssc-trigger-workflow")
        self.get_policy.assert_called_once_with(self.cmd, self.registry)
        self.remove.assert_called_once_with("downloaded-policy.json")

    def test_preserves_floating_convention_and_takes_cron_from_trigger_task(self):
        self.policy["tag-convention"] = "floating"
        self.task.status = "Disabled"
        self.get_policy.return_value = ContinuousPatchConfig().from_json(json.dumps(self.policy)), None

        source = read_preview_source(self.cmd, self.registry)

        self.assertEqual(source.tag_convention, "floating")
        self.assertEqual(source.cron_schedule, self.cron)
        self.assertFalse(source.trigger_task_enabled)

    def test_missing_trigger_recommends_show_without_pulling_policy(self):
        self.get_task.return_value = None
        with self.assertRaisesRegex(ResourceNotFoundError, "no continuous patching workflow.*workflow show"):
            read_preview_source(self.cmd, self.registry)
        self.get_task.side_effect = AzureResourceNotFoundError("Task was not found")
        with self.assertRaisesRegex(ResourceNotFoundError, "no continuous patching workflow.*workflow show"):
            read_preview_source(self.cmd, self.registry)
        self.get_policy.assert_not_called()

    def test_missing_or_malformed_schedule_is_rejected(self):
        for cron in (None, "", "not a cron", "0 40 */3 * *", "0 0 */3"):
            with self.subTest(cron=cron):
                self.timer.schedule = cron
                with self.assertRaisesRegex(InvalidArgumentValueError, "valid five-field cron schedule"):
                    read_preview_source(self.cmd, self.registry)
        self.get_policy.assert_not_called()

    def test_reports_unreadable_policy(self):
        self.get_policy.side_effect = RuntimeError("could not download config")
        with self.assertRaisesRegex(AzCLIError, "csscpolicies/patchpolicy:v1.*sample.*could not download"):
            read_preview_source(self.cmd, self.registry)

    def test_removes_download_when_policy_parsing_fails(self):
        self.get_policy.side_effect = get_oci_artifact_continuous_patch
        with mock.patch("azext_acrcssc.helper._ociartifactoperations._oras_client") as oras_client, \
                mock.patch("azext_acrcssc.helper._ociartifactoperations.get_task", return_value=self.task), \
                mock.patch("builtins.open", mock.mock_open(read_data="invalid JSON")):
            oras_client.return_value.pull.return_value = ["downloaded-policy.json"]
            with self.assertRaisesRegex(AzCLIError, "csscpolicies/patchpolicy:v1.*cannot be parsed"):
                read_preview_source(self.cmd, self.registry)
        self.remove.assert_called_once_with("downloaded-policy.json")

    def test_rejects_policy_without_enabled_repositories_and_removes_download(self):
        self.policy["repositories"] = self.policy["repositories"][-1:]
        config = ContinuousPatchConfig().from_json(json.dumps(self.policy), self.task)
        self.get_policy.return_value = config, "downloaded-policy.json"

        with self.assertRaisesRegex(InvalidArgumentValueError, "no enabled repositories"):
            read_preview_source(self.cmd, self.registry)
        self.remove.assert_called_once_with("downloaded-policy.json")


class TestMigrationSummary(unittest.TestCase):
    def setUp(self):
        self.source = PreviewMigrationSource(
            "/registry/id", "sample", "sample.azurecr.io",
            [MigrationRepository("alpine", ["3.19", "3.20"]), MigrationRepository("ubuntu", ["*"])],
            [MigrationRepository("busybox", ["latest"])], "floating", "0 6 */2 * *",
        )
        self.target = MigrationTarget("sub", "group", "factory", "eastus", "connection", "trigger", "workflow")

    def test_shows_proposed_resources_and_scan_filters(self):
        summary = render_migration_summary(self.source, self.target)

        for expected in (
            self.target.factory_id, self.target.connection_id, self.target.trigger_id, self.target.workflow_id,
            "eastus (the workflow runs in this region)", "sample.azurecr.io", "alpine: 3.19, 3.20",
            "ubuntu: all tags except previously patched tags", "Repositories dropped because disabled: busybox",
            "Tag convention: floating", "0 6 */2 * * (every 2 days in the preview)",
            "system-assigned identity of the connection", "AcrPull and AcrPush on /registry/id",
            "'cssc-trigger-workflow' will be disabled (not deleted)", "'csscpolicies' OCI artifact will be kept",
            "Wildcard tag filters prevent counting",
        ):
            self.assertIn(expected, summary)

    def test_dry_run_with_user_assigned_identity_and_disabled_preview_task(self):
        self.target.identity_id = "/identity/id"
        self.source.trigger_task_enabled = False
        self.source.cron_schedule = "0 6 * * MON"

        summary = render_migration_summary(self.source, self.target, dryrun=True)

        self.assertIn("user-assigned identity /identity/id", summary)
        self.assertIn("'cssc-trigger-workflow' is already disabled", summary)
        self.assertIn("Only ARM validation will be performed; nothing will be created or disabled.", summary)
        self.assertIn("Schedule (cron): 0 6 * * MON", summary)
        self.assertNotIn("every", summary)

    def test_warns_when_explicit_image_count_exceeds_preview_limit(self):
        tags = [f"tag{index}" for index in range(CONTINUOUSPATCH_IMAGE_LIMIT + 1)]
        self.source.repositories = [MigrationRepository("alpine", tags)]

        self.assertIn("explicitly listed images exceed the preview limit",
                      render_migration_summary(self.source, self.target))
        tags.pop()
        self.assertNotIn("Warning:", render_migration_summary(self.source, self.target))
