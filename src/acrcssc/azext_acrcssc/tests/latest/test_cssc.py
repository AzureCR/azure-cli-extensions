# --------------------------------------------------------------------------------------------
# Copyright (c) Microsoft Corporation. All rights reserved.
# Licensed under the MIT License. See License.txt in the project root for license information.
# --------------------------------------------------------------------------------------------

import unittest
from unittest import mock
from unittest.mock import MagicMock
from azure.cli.core.azclierror import InvalidArgumentValueError
from azext_acrcssc.cssc import (
    create_acrcssc, update_acrcssc, delete_acrcssc, show_acrcssc, cancel_runs, list_scan_status, migrate_acrcssc
)
from azext_acrcssc.helper._constants import WORKFLOW_MIGRATION_DEFAULT_LOCATION

class AcrcsscTest(unittest.TestCase):
    def __init__(self, method_name):
        super().__init__(method_name)
        self.cmd = mock.MagicMock()
        self.cmd.cli_ctx = MagicMock()
        self.registry = MagicMock()
        self.registry.name = "mockregistry"
        self.registry.id = f"/subscriptions/00000000-0000-0000-0000-000000000000/resourceGroups/mockrg/providers/Microsoft.ContainerRegistry/registries/{self.registry.name}"
        self.config = MagicMock()

    @mock.patch("azext_acrcssc.cssc._perform_continuous_patch_operation")
    def test_create_acrcssc(self, mock_perform_continuous_patch_operation):
        create_acrcssc(self.cmd, "mockrg", self.registry.name, "continuouspatchv1", "mockconfig", "1d", False, False)
        mock_perform_continuous_patch_operation.assert_called_once_with(self.cmd, "mockrg", self.registry.name, "mockconfig", "1d", False, False, is_create=True)

    @mock.patch("azext_acrcssc.cssc._perform_continuous_patch_operation")
    def test_update_acrcssc(self, mock_perform_continuous_patch_operation):
        update_acrcssc(self.cmd, "mockrg", self.registry.name, "continuouspatchv1", "mockconfig", "1d", False, False)
        mock_perform_continuous_patch_operation.assert_called_once_with(self.cmd, "mockrg", self.registry.name, "mockconfig", "1d", False, False, is_create=False)

    @mock.patch("azext_acrcssc.cssc.migrate_continuous_patch_v1")
    @mock.patch("azext_acrcssc.cssc.cf_acr_registries")
    def test_migrate_acrcssc(self, mock_cf_acr_registries, mock_migrate):
        mock_client = mock_cf_acr_registries.return_value
        mock_client.get.return_value = self.registry
        args = (self.cmd, "mockrg", self.registry.name, "continuouspatchv1")
        subscription = "01234567-89ab-cdef-0123-456789abcdef"
        identity = (f"/subscriptions/{subscription}/resourceGroups/identity-rg"
                    "/providers/Microsoft.ManagedIdentity/userAssignedIdentities/patch-identity")

        result = migrate_acrcssc(*args, "patch-factory")
        self.assertIs(result, mock_migrate.return_value)
        mock_cf_acr_registries.assert_called_once_with(self.cmd.cli_ctx, None)
        mock_client.get.assert_called_once_with("mockrg", self.registry.name)
        mock_migrate.assert_called_once_with(self.cmd, self.registry, "patch-factory", None, None,
                                             WORKFLOW_MIGRATION_DEFAULT_LOCATION, None, False, False)

        mock_migrate.reset_mock()
        migrate_acrcssc(*args, "patch-factory", workflow_factory_resource_group="factory-rg",
                        workflow_factory_subscription=subscription, location="eastus", identity=identity,
                        dryrun=True, yes=True)
        mock_migrate.assert_called_once_with(self.cmd, self.registry, "patch-factory", "factory-rg", subscription,
                                             "eastus", identity, True, True)

        mock_migrate.reset_mock()
        for kwargs in ({"workflow_factory_name": "invalid-"}, {"workflow_factory_subscription": "invalid"},
                       {"identity": "invalid"}, {"workflow_type": "invalid"}):
            with self.subTest(kwargs=kwargs):
                params = {"workflow_type": "continuouspatchv1", "workflow_factory_name": "patch-factory"}
                params.update(kwargs)
                with self.assertRaises(InvalidArgumentValueError):
                    migrate_acrcssc(*args[:3], **params)
        mock_migrate.assert_not_called()

    @mock.patch("azext_acrcssc.cssc.delete_continuous_patch_v1")
    @mock.patch("azext_acrcssc.cssc.cf_acr_registries")
    @mock.patch("azure.cli.core.util.user_confirmation")
    def test_delete_acrcssc(self, mock_user_confirmation, mock_cf_acr_registries, mock_delete_continuous_patch_v1):
        mock_cf_acr_registries.return_value.get.return_value = self.registry
        delete_acrcssc(self.cmd, "mockrg", self.registry.name, "continuouspatchv1", True)
        mock_delete_continuous_patch_v1.assert_called_once_with(self.cmd, self.registry, yes=True)

    @mock.patch("azext_acrcssc.cssc.list_continuous_patch_v1")
    @mock.patch("azext_acrcssc.cssc.cf_acr_registries")
    def test_show_acrcssc(self, mock_cf_acr_registries, mock_list_continuous_patch_v1):
        mock_cf_acr_registries.return_value.get.return_value = self.registry
        show_acrcssc(self.cmd, "mockrg", self.registry.name, "continuouspatchv1")
        mock_list_continuous_patch_v1.assert_called_once_with(self.cmd, self.registry)

    @mock.patch("azext_acrcssc.cssc.cancel_continuous_patch_runs")
    def test_cancel_runs(self, mock_cancel_continuous_patch_runs):
        cancel_runs(self.cmd, "mockrg", self.registry.name, "continuouspatchv1")
        mock_cancel_continuous_patch_runs.assert_called_once_with(self.cmd, "mockrg", self.registry.name)

    @mock.patch("azext_acrcssc.cssc.track_scan_progress")
    @mock.patch("azext_acrcssc.cssc.cf_acr_registries")
    def test_list_scan_status(self, mock_cf_acr_registries, mock_track_scan_progress):
        mock_cf_acr_registries.return_value.get.return_value = self.registry
        list_scan_status(self.cmd, self.registry.name, "mockrg", workflow_type="continuouspatchv1", status="mockstatus")
        mock_track_scan_progress.assert_called_once_with(self.cmd, "mockrg", self.registry, "mockstatus")
