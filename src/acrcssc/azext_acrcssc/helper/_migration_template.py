# --------------------------------------------------------------------------------------------
# Copyright (c) Microsoft Corporation. All rights reserved.
# Licensed under the MIT License. See License.txt in the project root for license information.
# --------------------------------------------------------------------------------------------
"""Build ARM deployment inputs for a continuous patching workflow migration."""
import os
import re
from typing import List, Tuple

from azure.cli.core.util import get_file_json

from ._constants import (
    WORKFLOW_MIGRATION_TEMPLATE,
    WORKFLOW_RESOURCE_NAME_MAX_LENGTH,
    WORKFLOW_RESOURCE_NAME_MIN_LENGTH,
    WORKFLOW_RESOURCE_NAME_PATTERN,
)
from ._migration_models import MigrationTarget, PreviewMigrationSource


def derive_child_names(factory_name: str) -> Tuple[str, str, str]:
    def with_suffix(suffix):
        name = factory_name[:WORKFLOW_RESOURCE_NAME_MAX_LENGTH - len(suffix)].rstrip("-") + suffix
        if len(name) < WORKFLOW_RESOURCE_NAME_MIN_LENGTH or not re.fullmatch(WORKFLOW_RESOURCE_NAME_PATTERN, name):
            raise ValueError(f"Cannot derive a valid workflow resource name from '{factory_name}'.")
        return name

    return with_suffix("-conn"), with_suffix("-schedule"), with_suffix("-patch")


def build_excluded_tags(tag_convention: str) -> List[str]:  # pylint: disable=unused-argument
    """Exclude patched suffixes for both conventions, regardless of the active convention.

    As in preview, this heuristic also excludes original tags ending in -patched or -1 through -999.
    """
    return ["*-patched"] + [f"*-{number}" for number in range(1, 1000)]


def build_targets(source: PreviewMigrationSource) -> List[dict]:
    return [{"repository": repo.repository, "tags": list(dict.fromkeys(repo.tags))} for repo in source.repositories]


def build_deployment_parameters(source: PreviewMigrationSource, target: MigrationTarget,
                                trigger_state: str = "Disabled") -> dict:
    values = {
        "workflowFactoryName": target.factory_name,
        "location": target.location,
        "connectionName": target.connection_name,
        "triggerName": target.trigger_name,
        "triggerState": trigger_state,
        "workflowName": target.workflow_name,
        "registryId": source.registry_id,
        "userAssignedIdentityId": target.identity_id or "",
        "schedule": source.cron_schedule,
        "tagConvention": source.tag_convention,
        "targets": build_targets(source),
        "excludedTags": build_excluded_tags(source.tag_convention),
    }
    return {name: {"value": value} for name, value in values.items()}


def load_migration_template() -> dict:
    template_path = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "templates", "arm",
                                 WORKFLOW_MIGRATION_TEMPLATE)
    return get_file_json(template_path)
