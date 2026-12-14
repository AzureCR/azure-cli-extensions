# --------------------------------------------------------------------------------------------
# Copyright (c) Microsoft Corporation. All rights reserved.
# Licensed under the MIT License. See License.txt in the project root for license information.
# --------------------------------------------------------------------------------------------
"""Data models shared by the continuous patching to Workflow Service migration."""
import dataclasses
from typing import List, Optional


@dataclasses.dataclass
class MigrationRepository:
    repository: str
    tags: List[str]


@dataclasses.dataclass
class PreviewMigrationSource:  # pylint: disable=too-many-instance-attributes
    """Continuous patching preview state read from the registry.

    Repositories, tags and tag convention come from the acrcssc-managed OCI artifact
    (csscpolicies/patchpolicy:v1); the schedule comes from the cssc-trigger-workflow task.
    """
    registry_id: str
    registry_name: str
    registry_login_server: str
    repositories: List[MigrationRepository]
    dropped_repositories: List[MigrationRepository]
    tag_convention: str
    cron_schedule: str
    trigger_task_enabled: bool = True


@dataclasses.dataclass
class MigrationTarget:  # pylint: disable=too-many-instance-attributes
    """Where the Workflow Service resources will be created."""
    subscription_id: str
    resource_group: str
    factory_name: str
    location: str
    connection_name: str
    trigger_name: str
    workflow_name: str
    identity_id: Optional[str] = None

    @property
    def factory_id(self) -> str:
        return (f"/subscriptions/{self.subscription_id}/resourceGroups/{self.resource_group}"
                f"/providers/Microsoft.ContainerRegistry/workflowFactories/{self.factory_name}")

    @property
    def connection_id(self) -> str:
        return f"{self.factory_id}/connections/{self.connection_name}"

    @property
    def trigger_id(self) -> str:
        return f"{self.factory_id}/triggers/{self.trigger_name}"

    @property
    def workflow_id(self) -> str:
        return f"{self.factory_id}/workflows/{self.workflow_name}"


# Interfaces implemented by the migration sections:
#   helper/_migration_source.py:   read_preview_source(cmd, registry) -> PreviewMigrationSource
#                                  render_migration_summary(source, target, dryrun=False) -> str
#   helper/_migration_template.py: derive_child_names(factory_name) -> (connection, trigger, workflow)
#                                  build_deployment_parameters(source, target) -> dict
#   helper/_migrationoperations.py: migrate_continuous_patch_v1(cmd, registry, workflow_factory_name, ...) -> dict
