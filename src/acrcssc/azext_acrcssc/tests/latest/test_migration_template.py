# --------------------------------------------------------------------------------------------
# Copyright (c) Microsoft Corporation. All rights reserved.
# Licensed under the MIT License. See License.txt in the project root for license information.
# --------------------------------------------------------------------------------------------
"""Validate the workflow migration deployment contract."""
import re

import pytest

from azext_acrcssc.helper._constants import WORKFLOW_RESOURCE_NAME_PATTERN
from azext_acrcssc.helper import _migration_template as migration
from azext_acrcssc.helper._migration_models import MigrationRepository, MigrationTarget, PreviewMigrationSource


@pytest.mark.parametrize(
    ("factory_name", "expected"),
    [
        ("factory", ("factory-conn", "factory-schedule", "factory-patch")),
        ("a" * 50, ("a" * 45 + "-conn", "a" * 41 + "-schedule", "a" * 44 + "-patch")),
        ("a" * 40 + "-bc-defghi", ("a" * 40 + "-bc-d-conn", "a" * 40 + "-schedule", "a" * 40 + "-bc-patch")),
    ],
)
def test_derive_child_names(factory_name, expected):
    names = migration.derive_child_names(factory_name)

    assert names == expected
    assert all(5 <= len(name) <= 50 and re.fullmatch(WORKFLOW_RESOURCE_NAME_PATTERN, name) for name in names)


@pytest.fixture
def source():
    return PreviewMigrationSource(
        registry_id=("/subscriptions/source-sub/resourceGroups/source-rg/providers/"
                     "Microsoft.ContainerRegistry/registries/demo"),
        registry_name="demo",
        registry_login_server="demo.azurecr.io",
        repositories=[MigrationRepository("os/alpine", ["stable", "3.*", "stable"])],
        dropped_repositories=[MigrationRepository("os/ubuntu", ["*"])],
        tag_convention="floating",
        cron_schedule="0 3 * * *",
    )


def test_build_targets_keeps_enabled_repositories_and_unique_tags_in_order(source):
    assert migration.build_targets(source) == [{"repository": "os/alpine", "tags": ["stable", "3.*"]}]


@pytest.mark.parametrize("convention", ["incremental", "floating"])
def test_build_excluded_tags_covers_both_patch_conventions(convention):
    exclusions = migration.build_excluded_tags(convention)

    assert {"*-patched", "*-1", "*-999"} <= set(exclusions)
    assert not {"*-0", "*-1000"} & set(exclusions)


@pytest.mark.parametrize(
    "identity_id",
    [None, "/subscriptions/target-sub/resourceGroups/target-rg/providers/Microsoft.ManagedIdentity/"
           "userAssignedIdentities/demo"],
)
def test_build_deployment_parameters_preserves_cross_scope_registry_and_identity(source, identity_id):
    target = MigrationTarget(
        "target-sub", "target-rg", "factory", "eastus", "factory-conn", "factory-schedule", "factory-patch",
        identity_id=identity_id,
    )

    parameters = migration.build_deployment_parameters(source, target)
    assert all(set(entry) == {"value"} for entry in parameters.values())
    assert parameters["registryId"] == {"value": source.registry_id}
    assert parameters["userAssignedIdentityId"] == {"value": identity_id or ""}
    assert parameters["targets"] == {"value": [{"repository": "os/alpine", "tags": ["stable", "3.*"]}]}
    assert parameters["schedule"] == {"value": "0 3 * * *"}
    assert parameters["tagConvention"] == {"value": "floating"}


def test_template_parameters_match_cli_parameters(source):
    target = MigrationTarget("sub", "rg", "factory", "eastus", "factory-conn", "factory-schedule", "factory-patch")
    parameters = migration.build_deployment_parameters(source, target)
    template_parameters = migration.load_migration_template()["parameters"]

    assert set(parameters) <= set(template_parameters)
    assert {name for name, spec in template_parameters.items() if "defaultValue" not in spec} <= set(parameters)


def test_workflow_scans_then_patches_the_original_tag_only_when_fixable():
    template = migration.load_migration_template()
    workflow = next(resource for resource in template["resources"] if resource["type"].endswith("/workflows"))
    actions = workflow["properties"]["definition"]["actions"]
    targets_loop = actions["ForEachTarget"]
    list_tags = targets_loop["actions"]["ListTags"]
    tags_loop = targets_loop["actions"]["ForEachTag"]
    scan = tags_loop["actions"]["ScanArtifact"]
    condition = tags_loop["actions"]["IfFixableOsVulnerabilities"]
    patch = condition["actions"]["PatchArtifact"]

    assert list_tags["inputs"]["includedTags"] == "@item()['tags']"
    assert tags_loop["foreach"] == "@outputs('ListTags')"
    assert all(action["version"] == "v1" for action in (list_tags, scan, patch))
    assert all("version" not in action for action in (actions["InitializeTargets"], targets_loop, tags_loop, condition))
    assert scan["inputs"]["tagConvention"] == "[parameters('tagConvention')]"
    assert condition["expression"] == "@greater(outputs('ScanArtifact')['fixableVulnerabilities'], '0')"
    assert condition["runAfter"] == {"ScanArtifact": ["Succeeded"]}
    assert patch["inputs"]["repository"] == "@items('ForEachTarget')['repository']"
    assert patch["inputs"]["tag"] == "@item()"

    def check_arm_strings(value):
        if isinstance(value, dict):
            for item in value.values():
                check_arm_strings(item)
        elif isinstance(value, list):
            for item in value:
                check_arm_strings(item)
        elif isinstance(value, str) and value.startswith("[") and not value.startswith("[["):
            assert re.fullmatch(r"\[(?:parameters|variables)\('[A-Za-z]+'\)\]", value), value

    check_arm_strings(workflow["properties"]["definition"])
