# --------------------------------------------------------------------------------------------
# Copyright (c) Microsoft Corporation. All rights reserved.
# Licensed under the MIT License. See License.txt in the project root for license information.
# --------------------------------------------------------------------------------------------
"""Read the continuous patching preview configuration and summarize its migration."""
import os
import re

from azure.cli.core.azclierror import AzCLIError, InvalidArgumentValueError, ResourceNotFoundError
from azure.core.exceptions import ResourceNotFoundError as AzureResourceNotFoundError
from croniter import croniter

from ._constants import (
    CONTINUOUSPATCH_IMAGE_LIMIT,
    CONTINUOUSPATCH_OCI_ARTIFACT_CONFIG,
    CONTINUOUSPATCH_OCI_ARTIFACT_CONFIG_TAG_V1,
    CONTINUOUSPATCH_TASK_SCANREGISTRY_NAME,
    CSSC_WORKFLOW_POLICY_REPOSITORY,
)
from ._migration_models import MigrationRepository, MigrationTarget, PreviewMigrationSource
from ._ociartifactoperations import get_oci_artifact_continuous_patch
from ._utility import convert_cron_to_schedule, get_task


def read_preview_source(cmd, registry) -> PreviewMigrationSource:
    task_name = CONTINUOUSPATCH_TASK_SCANREGISTRY_NAME
    try:
        task = get_task(cmd, registry, task_name)
    except (ResourceNotFoundError, AzureResourceNotFoundError):
        task = None
    if task is None:
        raise ResourceNotFoundError(
            f"Registry '{registry.name}' has no continuous patching workflow to migrate: "
            f"task '{task_name}' was not found. Run 'az acr supply-chain workflow show' to check the preview setup."
        )

    timers = task.trigger.timer_triggers if task.trigger else None
    cron = timers[0].schedule if timers else None
    if not isinstance(cron, str) or len(cron.split()) != 5 or not croniter.is_valid(cron):
        raise InvalidArgumentValueError(f"Preview task '{task_name}' does not have a valid five-field cron schedule.")

    policy = (f"{CSSC_WORKFLOW_POLICY_REPOSITORY}/{CONTINUOUSPATCH_OCI_ARTIFACT_CONFIG}"
              f":{CONTINUOUSPATCH_OCI_ARTIFACT_CONFIG_TAG_V1}")
    try:
        config, file_name = get_oci_artifact_continuous_patch(cmd, registry)
    except Exception as exc:
        raise AzCLIError(
            f"Could not read the preview OCI policy '{policy}' from registry '{registry.name}': {exc}"
        ) from exc
    if file_name:
        try:
            os.remove(file_name)
        except FileNotFoundError:
            pass
        except OSError as exc:
            raise AzCLIError(f"Could not remove the downloaded preview OCI policy file: {exc}") from exc
    if config is None:
        raise AzCLIError(f"Could not read the preview OCI policy '{policy}' from registry '{registry.name}'.")

    repositories, dropped = [], []
    for repo in config.repositories:
        (repositories if repo.enabled else dropped).append(MigrationRepository(repo.repository, repo.tags))
    if not repositories:
        raise InvalidArgumentValueError(f"Preview OCI policy '{policy}' has no enabled repositories to migrate.")

    return PreviewMigrationSource(
        registry_id=registry.id,
        registry_name=registry.name,
        registry_login_server=registry.login_server,
        repositories=repositories,
        dropped_repositories=dropped,
        tag_convention=config.tag_convention,
        cron_schedule=cron,
        trigger_task_enabled=task.status == "Enabled",
    )


def render_migration_summary(source: PreviewMigrationSource, target: MigrationTarget, dryrun=False) -> str:
    lines = [
        f"Source registry: {source.registry_name} ({source.registry_login_server})",
        f"Target location: {target.location} (the workflow runs in this region)",
        f"  Factory: {target.factory_id}",
        f"  Connection: {target.connection_id}",
        f"  Trigger: {target.trigger_id}",
        f"  Workflow: {target.workflow_id}",
        "Repositories to scan:",
    ]
    for repo in source.repositories:
        tags = ", ".join("all tags except previously patched tags" if tag == "*" else tag for tag in repo.tags)
        lines.append(f"  {repo.repository}: {tags}")
    dropped = ", ".join(repo.repository for repo in source.dropped_repositories) or "none"
    lines.append(f"Repositories dropped because disabled: {dropped}")
    lines.append(f"Tag convention: {source.tag_convention}")

    schedule = source.cron_schedule
    # Only the preview-generated cron form has a corresponding preview interval.
    if re.fullmatch(r"\s*\d+\s+\d+\s+\*/\d+\s+\*\s+\*\s*", schedule):
        days = convert_cron_to_schedule(schedule, just_days=True)
        schedule += f" (every {days} {'day' if days == '1' else 'days'} in the preview)"
    lines.append(f"Schedule (cron): {schedule}")
    identity = f"user-assigned identity {target.identity_id}" if target.identity_id else (
        "system-assigned identity of the connection"
    )
    lines.append(f"Identity: {identity}")
    lines.append(f"Role assignments to create: AcrPull and AcrPush on {source.registry_id}")

    explicit_images = sum(tag != "*" for repo in source.repositories for tag in repo.tags)
    if explicit_images > CONTINUOUSPATCH_IMAGE_LIMIT:
        lines.append(f"Warning: {explicit_images} explicitly listed images exceed the preview limit of "
                     f"{CONTINUOUSPATCH_IMAGE_LIMIT}.")
    if any("*" in repo.tags for repo in source.repositories):
        lines.append("Warning: Wildcard tag filters prevent counting all selected images in advance.")

    task_name = CONTINUOUSPATCH_TASK_SCANREGISTRY_NAME
    if not source.trigger_task_enabled:
        lines.append(f"Preview task '{task_name}' is already disabled.")
    elif dryrun:
        lines.append(f"A live migration would disable (not delete) preview task '{task_name}' after validation.")
    else:
        lines.append(f"After validation, preview task '{task_name}' will be disabled (not deleted).")
    lines.append(f"The other preview tasks and the '{CSSC_WORKFLOW_POLICY_REPOSITORY}' OCI artifact will be kept.")
    if dryrun:
        lines.append("Dry run: Only ARM validation will be performed; nothing will be created or disabled.")
    return "\n".join(lines)
