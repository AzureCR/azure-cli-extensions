# --------------------------------------------------------------------------------------------
# Copyright (c) Microsoft Corporation. All rights reserved.
# Licensed under the MIT License. See License.txt in the project root for license information.
# --------------------------------------------------------------------------------------------
"""Migrates a continuous patching preview workflow to the ACR Workflow Service."""

from time import sleep
from uuid import NAMESPACE_URL, uuid5

from azure.cli.core.azclierror import AzCLIError, HTTPError, InvalidArgumentValueError
from azure.cli.core.commands import LongRunningOperation
from azure.cli.core.profiles import ResourceType, get_sdk
from azure.cli.core.util import send_raw_request, user_confirmation
from azure.core.exceptions import HttpResponseError
from azure.mgmt.core.tools import parse_resource_id
from knack.log import get_logger

from .._client_factory import cf_acr_tasks, cf_authorization, cf_resources, get_acr_tasks_models
from ._constants import (
    ACR_PULL_ROLE_DEFINITION_ID,
    ACR_PUSH_ROLE_DEFINITION_ID,
    CONTINUOUSPATCH_TASK_SCANREGISTRY_NAME,
    WORKFLOW_MIGRATION_DEFAULT_LOCATION,
    WORKFLOW_MIGRATION_DEPLOYMENT_NAME,
    WORKFLOW_MIGRATION_TEMPLATE,
    WORKFLOW_SERVICE_API_VERSION,
)
from ._deployment import validate_and_deploy_template
from ._migration_models import MigrationTarget
from ._migration_source import read_preview_source, render_migration_summary
from ._migration_template import build_deployment_parameters, derive_child_names
from ._taskoperations import _get_task_operation

logger = get_logger(__name__)


def migrate_continuous_patch_v1(cmd,
                                registry,
                                workflow_factory_name,
                                workflow_factory_resource_group=None,
                                workflow_factory_subscription=None,
                                location=None,
                                identity=None,
                                dryrun=False,
                                yes=False):
    """Validate or migrate a preview workflow, leaving the trigger unchanged until cutover."""
    registry_resource = parse_resource_id(registry.id)
    connection_name, trigger_name, workflow_name = derive_child_names(workflow_factory_name)
    target = MigrationTarget(
        subscription_id=workflow_factory_subscription or registry_resource["subscription"],
        resource_group=workflow_factory_resource_group or registry_resource["resource_group"],
        factory_name=workflow_factory_name,
        location=str(location or WORKFLOW_MIGRATION_DEFAULT_LOCATION),  # CLI defaults arrive as DefaultStr
        connection_name=connection_name,
        trigger_name=trigger_name,
        workflow_name=workflow_name,
        identity_id=identity,
    )
    source = read_preview_source(cmd, registry)
    existing = _check_connection_ownership(cmd.cli_ctx, target, registry.id)
    print(render_migration_summary(source, target, dryrun))
    if existing:
        print(f"Existing workflow factory resources will be updated: {target.factory_id}")
    if not dryrun:
        user_confirmation("Proceed with the migration?", yes=yes)

    resource_group = registry_resource["resource_group"]
    try:
        outputs = _deploy_stage(cmd.cli_ctx, source, target, "Disabled", dryrun=dryrun)
        result = {
            "workflowFactoryId": target.factory_id,
            "connectionId": target.connection_id,
            "triggerId": target.trigger_id,
            "workflowId": target.workflow_id,
            "location": target.location,
            "dryRun": dryrun,
        }
        if dryrun:
            return {**result, "validation": "Succeeded"}

        for key in ("workflowFactoryId", "connectionId", "triggerId", "workflowId"):
            result[key] = outputs[key]["value"]
        principal_id = _resolve_principal_id(cmd.cli_ctx, target.identity_id, outputs)
        role_assignments = _grant_registry_roles(cmd.cli_ctx, registry.id, registry_resource["subscription"],
                                                 principal_id, system_assigned=not target.identity_id)
        _verify_workflow(cmd.cli_ctx, result["workflowId"])
    except Exception as exc:  # pylint: disable=broad-except
        preview_state = ("The preview workflow remains active." if source.trigger_task_enabled
                         else "The preview task was already disabled before migration.")
        raise AzCLIError(
            f"Migration failed before cutover: {exc}\nThe preview task was NOT disabled by migration. {preview_state} "
            "Any newly staged schedule trigger is Disabled; migration did not activate a duplicate schedule. "
            "Rerunning the migration command is safe."
        ) from exc

    _cut_over_schedule(cmd.cli_ctx, registry.name, resource_group, source, target)

    return {
        **result,
        "principalId": principal_id,
        "roleAssignments": role_assignments,
        "previewTriggerTaskDisabled": True,
        "migratedRepositories": [repo.repository for repo in source.repositories],
        "droppedRepositories": [repo.repository for repo in source.dropped_repositories],
    }


def _deploy_stage(cli_ctx, source, target, trigger_state, dryrun=False):
    deployment_name = f"{WORKFLOW_MIGRATION_DEPLOYMENT_NAME}-{target.factory_name}"[:64]
    return validate_and_deploy_template(
        cli_ctx, source.registry_name, target.resource_group, deployment_name, WORKFLOW_MIGRATION_TEMPLATE,
        build_deployment_parameters(source, target, trigger_state=trigger_state),
        dryrun=dryrun, subscription_id=target.subscription_id,
    )


def _check_connection_ownership(cli_ctx, target, registry_id):
    try:
        properties = _get_workflow_resource_properties(cli_ctx, target.connection_id)
    except (HTTPError, HttpResponseError) as exc:
        status_code = getattr(exc, "status_code", None) or getattr(exc.response, "status_code", None)
        if status_code == 404:
            # ARM may report either that the connection or its parent factory was not found.
            return False
        raise
    if str(properties.get("targetResourceId")).casefold() != registry_id.casefold():
        raise InvalidArgumentValueError(
            f"The workflow factory's connection '{target.connection_id}' targets a different registry "
            f"(targetResourceId={properties.get('targetResourceId')!r}). Choose a different workflow factory name."
        )
    return True


def _resolve_principal_id(cli_ctx, identity_id, outputs):
    if identity_id:
        identity_sub = parse_resource_id(identity_id)["subscription"]
        identity = cf_resources(cli_ctx, subscription_id=identity_sub).resources.get_by_id(identity_id, "2023-01-31")
        principal_id = (identity.properties or {}).get("principalId")
    else:
        principal_id = outputs["connectionPrincipalId"]["value"]
    if not principal_id:
        raise AzCLIError("The connection identity does not have a principal ID.")
    return principal_id


def _grant_registry_roles(cli_ctx, registry_id, subscription_id, principal_id, system_assigned):
    assignments = cf_authorization(cli_ctx, subscription_id=subscription_id).role_assignments
    assignment_parameters = get_sdk(cli_ctx, ResourceType.MGMT_AUTHORIZATION, "RoleAssignmentCreateParameters",
                                    mod="models", operation_group="role_assignments")
    result = []
    for role, role_guid in (("AcrPull", ACR_PULL_ROLE_DEFINITION_ID), ("AcrPush", ACR_PUSH_ROLE_DEFINITION_ID)):
        assignment_name = str(uuid5(NAMESPACE_URL, f"{registry_id}/{principal_id}/{role_guid}".lower()))
        params = assignment_parameters(
            role_definition_id=f"/subscriptions/{subscription_id}/providers/Microsoft.Authorization"
                               f"/roleDefinitions/{role_guid}",
            principal_id=principal_id,
            principal_type="ServicePrincipal",
        )
        _create_role_assignment(assignments, registry_id, assignment_name, params, system_assigned)
        result.append({"name": assignment_name, "role": role})
    return result


def _create_role_assignment(assignments, scope, name, params, system_assigned):
    for delay in (5, 10, 20, 30, None):
        try:
            assignments.create(scope, name, params)
            return
        except HttpResponseError as exc:
            code = getattr(exc.error, "code", None)
            if code == "RoleAssignmentExists":
                return
            if code != "PrincipalNotFound" or not system_assigned or delay is None:
                raise
            sleep(delay)


def _get_workflow_resource_properties(cli_ctx, resource_id):
    endpoint = cli_ctx.cloud.endpoints.resource_manager.rstrip("/")
    url = f"{endpoint}{resource_id}?api-version={WORKFLOW_SERVICE_API_VERSION}"
    return send_raw_request(cli_ctx, "GET", url).json().get("properties") or {}


def _verify_workflow(cli_ctx, workflow_id):
    properties = _get_workflow_resource_properties(cli_ctx, workflow_id)
    provisioning_state = properties.get("provisioningState")
    state = properties.get("state")
    if str(provisioning_state).casefold() != "succeeded" or state != "Enabled":
        raise AzCLIError(f"Workflow '{workflow_id}' is not ready "
                         f"(provisioningState={provisioning_state}, state={state}).")


def _cut_over_schedule(cli_ctx, registry_name, resource_group, source, target):
    if source.trigger_task_enabled:
        try:
            _disable_preview_task(cli_ctx, registry_name, resource_group)
        except Exception as exc:  # pylint: disable=broad-except
            raise AzCLIError(
                f"Failed to disable the preview task: {exc}\nThe preview task was NOT confirmed disabled. "
                "The preview workflow remains active if the update did not take effect. "
                "The new trigger is still Disabled; no duplicate schedule was activated. "
                "Rerunning the migration command is safe."
            ) from exc
    else:
        logger.info("Preview task '%s' is already disabled.", CONTINUOUSPATCH_TASK_SCANREGISTRY_NAME)

    # Retry because a failure here leaves no schedule active; ARM has returned transient errors for this step.
    for delay in (10, 20, None):
        try:
            _deploy_stage(cli_ctx, source, target, "Enabled")
            return
        except Exception as exc:  # pylint: disable=broad-except
            if delay is None:
                raise AzCLIError(_activation_failure_message(cli_ctx, registry_name, resource_group, target, exc)) from exc
            logger.warning("Enabling the new schedule failed, retrying in %s seconds: %s", delay, exc)
            sleep(delay)


def _activation_failure_message(cli_ctx, registry_name, resource_group, target, error):
    # An ARM deployment can fail after applying the trigger update but before finishing other operations.
    try:
        trigger_state = _get_workflow_resource_properties(cli_ctx, target.trigger_id).get("state")
    except Exception as exc:  # pylint: disable=broad-except
        logger.debug("Failed to check the new trigger after an activation error: %s", exc)
        trigger_state = None

    message = (f"Failed to enable the new schedule: {error}\nThe preview trigger task IS disabled. "
               "It is safe to rerun 'az acr supply-chain workflow migrate ...'.")
    if trigger_state == "Disabled":
        return (f"{message} The new trigger is Disabled, so NO schedule is active. "
                f"Or restore the preview schedule with 'az acr task update -r {registry_name} -g {resource_group} "
                f"-n {CONTINUOUSPATCH_TASK_SCANREGISTRY_NAME} --status Enabled'.")
    return (f"{message} The new trigger may already be enabled. "
            "Do not re-enable the preview task until you confirm the new trigger is Disabled.")


def _disable_preview_task(cli_ctx, registry_name, resource_group):
    update, is_long_running = _get_task_operation(cf_acr_tasks(cli_ctx), "update")
    params = get_acr_tasks_models(cli_ctx).TaskUpdateParameters(status="Disabled")
    result = update(resource_group, registry_name, CONTINUOUSPATCH_TASK_SCANREGISTRY_NAME, params)
    if is_long_running:
        LongRunningOperation(cli_ctx)(result)
