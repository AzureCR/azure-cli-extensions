# --------------------------------------------------------------------------------------------
# Copyright (c) Microsoft Corporation. All rights reserved.
# Licensed under the MIT License. See License.txt in the project root for license information.
# --------------------------------------------------------------------------------------------

from types import SimpleNamespace
from unittest.mock import Mock, call

import pytest
from azure.cli.core.azclierror import AzCLIError, HTTPError, InvalidArgumentValueError
from azure.core.exceptions import HttpResponseError

from azext_acrcssc.helper import _deployment as deployment
from azext_acrcssc.helper import _migrationoperations as migration
from azext_acrcssc.helper._migration_models import MigrationRepository, PreviewMigrationSource


@pytest.fixture
def migration_context(monkeypatch):
    registry = SimpleNamespace(
        id=("/subscriptions/registry-sub/resourceGroups/registry-rg/providers/"
            "Microsoft.ContainerRegistry/registries/reg"),
        name="reg",
        login_server="reg.azurecr.io",
    )
    cmd = SimpleNamespace(cli_ctx=SimpleNamespace(
        cloud=SimpleNamespace(profile="latest",
                              endpoints=SimpleNamespace(resource_manager="https://management.azure.com/")),
    ))
    source = PreviewMigrationSource(
        registry.id, registry.name, registry.login_server,
        [MigrationRepository("alpine", ["3.19"])],
        [MigrationRepository("ubuntu", ["latest"])],
        "incremental", "15 4 * * *",
    )
    monkeypatch.setattr(migration, "read_preview_source", Mock(return_value=source))
    confirm = Mock()
    monkeypatch.setattr(migration, "user_confirmation", confirm)
    clients = Mock()
    monkeypatch.setattr(deployment, "cf_resources", clients)
    monkeypatch.setattr(deployment, "LongRunningOperation", lambda *_: lambda poller: poller)
    deployments = clients.return_value.deployments
    deployments.begin_validate.return_value = SimpleNamespace(error=None)
    factory_id = ("/subscriptions/target-sub/resourceGroups/target-rg/providers/"
                  "Microsoft.ContainerRegistry/workflowFactories/factory")
    outputs = {key: {"value": value} for key, value in {
        "workflowFactoryId": factory_id,
        "connectionId": f"{factory_id}/connections/factory-conn",
        "triggerId": f"{factory_id}/triggers/factory-schedule",
        "workflowId": f"{factory_id}/workflows/factory-patch",
        "connectionPrincipalId": "system-principal",
    }.items()}
    deployments.begin_create_or_update.return_value = SimpleNamespace(
        name="migrate", id="/deployment", properties=SimpleNamespace(provisioning_state="Succeeded", outputs=outputs),
    )
    authorize, verify, tasks, identity_resources, backoff, connection = (Mock() for _ in range(6))
    verify.return_value.json.return_value = {"properties": {"provisioningState": "sUCCEEDED", "state": "Enabled"}}
    connection.side_effect = HTTPError("Not found", SimpleNamespace(status_code=404))
    trigger = Mock()
    trigger.return_value.json.return_value = {"properties": {"state": "Disabled"}}

    def get_resource(cli_ctx, method, url):
        if "/connections/" in url:
            return connection(cli_ctx, method, url)
        if "/triggers/" in url:
            return trigger(cli_ctx, method, url)
        return verify(cli_ctx, method, url)

    for name, collaborator in {
        "cf_authorization": authorize,
        "send_raw_request": get_resource,
        "cf_acr_tasks": tasks,
        "cf_resources": identity_resources,
        "sleep": backoff,
    }.items():
        monkeypatch.setattr(migration, name, collaborator)
    monkeypatch.setattr(migration, "get_acr_tasks_models", Mock(return_value=SimpleNamespace(
        TaskUpdateParameters=SimpleNamespace,
    )))
    wait = Mock(side_effect=lambda poller: poller)
    monkeypatch.setattr(migration, "LongRunningOperation", Mock(return_value=wait))
    return SimpleNamespace(cmd=cmd, registry=registry, source=source, confirm=confirm,
                           clients=clients, deployments=deployments, outputs=outputs,
                           authorize=authorize, verify=verify, tasks=tasks, wait=wait,
                           identity_resources=identity_resources, backoff=backoff, connection=connection,
                           trigger=trigger)


@pytest.mark.parametrize(("options", "sub", "rg"), [
    ({}, "registry-sub", "registry-rg"),
    ({"workflow_factory_subscription": "target-sub", "workflow_factory_resource_group": "target-rg"},
     "target-sub", "target-rg"),
])
def test_dry_run_validates_in_target_scope_without_confirming_or_writing(
        migration_context, options, sub, rg, capsys):
    ctx = migration_context

    result = migration.migrate_continuous_patch_v1(ctx.cmd, ctx.registry, "factory", dryrun=True, **options)

    factory_id = (f"/subscriptions/{sub}/resourceGroups/{rg}"
                  "/providers/Microsoft.ContainerRegistry/workflowFactories/factory")
    assert result["workflowFactoryId"] == factory_id
    assert result["workflowId"] == f"{factory_id}/workflows/factory-patch"
    assert result["validation"] == "Succeeded"
    assert result["dryRun"] is True
    assert "Dry run:" in capsys.readouterr().out
    ctx.clients.assert_called_once_with(ctx.cmd.cli_ctx, subscription_id=sub)
    ctx.deployments.begin_validate.assert_called_once()
    assert ctx.deployments.begin_validate.call_args.kwargs["resource_group_name"] == rg
    deployment_parameters = ctx.deployments.begin_validate.call_args.kwargs["parameters"].properties
    assert deployment_parameters.parameters["triggerState"] == {"value": "Disabled"}
    trigger = next(resource for resource in deployment_parameters.template["resources"]
                   if resource["type"].endswith("/triggers"))
    assert trigger["properties"]["state"] == "[parameters('triggerState')]"
    ctx.confirm.assert_not_called()
    ctx.connection.assert_called_once()
    ctx.deployments.begin_create_or_update.assert_not_called()
    ctx.authorize.assert_not_called()
    ctx.verify.assert_not_called()
    ctx.tasks.assert_not_called()


def _migrate(ctx, **kwargs):
    return migration.migrate_continuous_patch_v1(
        ctx.cmd, ctx.registry, "factory", "target-rg", "target-sub", "eastus2euap", **kwargs,
    )


def test_declining_confirmation_does_not_validate_or_write(migration_context):
    ctx = migration_context
    ctx.confirm.side_effect = AzCLIError("Declined")

    with pytest.raises(AzCLIError, match="Declined"):
        _migrate(ctx)

    ctx.clients.assert_not_called()
    ctx.authorize.assert_not_called()
    ctx.tasks.assert_not_called()


def test_system_assigned_migration_activates_new_schedule_only_after_disabling_preview(migration_context):
    ctx = migration_context
    operations = Mock()
    roles = ctx.authorize.return_value.role_assignments.create
    update = ctx.tasks.return_value.begin_update
    operations.attach_mock(ctx.confirm, "confirm")
    operations.attach_mock(ctx.deployments.begin_validate, "validate")
    operations.attach_mock(ctx.deployments.begin_create_or_update, "deploy")
    operations.attach_mock(roles, "grant")
    operations.attach_mock(ctx.verify, "verify")
    operations.attach_mock(update, "disable")
    operations.attach_mock(ctx.wait, "wait")

    result = _migrate(ctx, yes=True)

    assert [operation[0] for operation in operations.mock_calls] == [
        "confirm", "validate", "deploy", "grant", "grant", "verify", "verify().json", "disable", "wait",
        "validate", "deploy",
    ]
    ctx.confirm.assert_called_once_with("Proceed with the migration?", yes=True)
    assert ctx.clients.call_args_list == [call(ctx.cmd.cli_ctx, subscription_id="target-sub")] * 4
    for deploy_call in ctx.deployments.begin_create_or_update.call_args_list:
        assert deploy_call.kwargs["resource_group_name"] == "target-rg"
        assert deploy_call.kwargs["deployment_name"] == "continuouspatchmigration-factory"
    assert _deployed_trigger_states(ctx) == ["Disabled", "Enabled"]
    ctx.authorize.assert_called_once_with(ctx.cmd.cli_ctx, subscription_id="registry-sub")
    ctx.identity_resources.assert_not_called()
    assert result["principalId"] == "system-principal"
    assert result["workflowId"] == ctx.outputs["workflowId"]["value"]
    assert result["location"] == "eastus2euap"
    assert result["migratedRepositories"] == ["alpine"]
    assert result["droppedRepositories"] == ["ubuntu"]
    assert result["dryRun"] is False
    assert result["previewTriggerTaskDisabled"] is True
    for grant, role in zip(roles.call_args_list, result["roleAssignments"]):
        scope, assignment_name, params = grant.args
        assert scope == ctx.registry.id
        assert assignment_name == role["name"]
        assert params.principal_id == "system-principal"
        assert params.principal_type == "ServicePrincipal"
        assert params.role_definition_id.startswith("/subscriptions/registry-sub/providers/Microsoft.Authorization/")
    assert [role["role"] for role in result["roleAssignments"]] == ["AcrPull", "AcrPush"]
    assert roles.call_args_list[0].args[2].role_definition_id != roles.call_args_list[1].args[2].role_definition_id
    ctx.verify.assert_called_once_with(
        ctx.cmd.cli_ctx, "GET", f"https://management.azure.com{result['workflowId']}?api-version=2026-10-01-preview",
    )
    assert update.call_args.args[:3] == ("registry-rg", "reg", "cssc-trigger-workflow")
    assert update.call_args.args[3].status == "Disabled"


def _deployed_trigger_states(ctx):
    return [
        deploy_call.kwargs["parameters"].properties.parameters["triggerState"]["value"]
        for deploy_call in ctx.deployments.begin_create_or_update.call_args_list
    ]


@pytest.mark.parametrize(("stage", "message"), [
    ("validate", "ARM validation error"),
    ("deploy", "ARM deployment error"),
    ("grant", "Role assignment forbidden"),
    ("verify", "Workflow GET failed"),
    ("provisioning", "not ready.*provisioningState=Failed"),
    ("state", "not ready.*state=Disabled"),
])
def test_pre_cutover_failure_never_disables_preview(migration_context, stage, message):
    ctx = migration_context
    grants = ctx.authorize.return_value.role_assignments.create
    operations = {
        "validate": ctx.deployments.begin_validate,
        "deploy": ctx.deployments.begin_create_or_update,
        "grant": grants,
        "verify": ctx.verify,
    }
    if stage in operations:
        operations[stage].side_effect = HttpResponseError(message)
    elif stage == "provisioning":
        ctx.verify.return_value.json.return_value["properties"]["provisioningState"] = "Failed"
    else:
        ctx.verify.return_value.json.return_value["properties"]["state"] = "Disabled"

    with pytest.raises(AzCLIError, match=message) as error:
        _migrate(ctx)

    assert "The preview task was NOT disabled" in str(error.value)
    assert "preview workflow remains active" in str(error.value)
    assert "schedule trigger is Disabled" in str(error.value)
    assert "Rerunning the migration command is safe" in str(error.value)
    ctx.tasks.assert_not_called()
    if stage == "validate":
        ctx.deployments.begin_create_or_update.assert_not_called()
    if stage in {"validate", "deploy"}:
        ctx.authorize.assert_not_called()
    if stage in {"validate", "deploy", "grant"}:
        ctx.verify.assert_not_called()
    if stage in {"grant", "verify", "provisioning", "state"}:
        assert _deployed_trigger_states(ctx) == ["Disabled"]


def test_preview_disable_failure_leaves_staged_trigger_disabled(migration_context):
    ctx = migration_context
    ctx.tasks.return_value.begin_update.side_effect = HttpResponseError("Task update rejected")

    with pytest.raises(AzCLIError, match="Task update rejected") as error:
        _migrate(ctx)

    assert "preview workflow remains active" in str(error.value)
    assert "The new trigger is still Disabled" in str(error.value)
    assert _deployed_trigger_states(ctx) == ["Disabled"]


def test_enable_failure_with_disabled_trigger_provides_recovery_commands(migration_context):
    ctx = migration_context
    deploy = ctx.deployments.begin_create_or_update
    deploy.side_effect = [deploy.return_value] + [HttpResponseError("Enable rejected")] * 3

    with pytest.raises(AzCLIError, match="Enable rejected") as error:
        _migrate(ctx)

    message = str(error.value)
    assert "preview trigger task IS disabled" in message
    assert "new trigger is Disabled, so NO schedule is active" in message
    assert "az acr supply-chain workflow migrate ..." in message
    assert "az acr task update -r reg -g registry-rg -n cssc-trigger-workflow --status Enabled" in message
    assert _deployed_trigger_states(ctx) == ["Disabled", "Enabled", "Enabled", "Enabled"]
    ctx.tasks.return_value.begin_update.assert_called_once()


def test_ambiguous_activation_failure_does_not_suggest_unsafe_preview_restart(migration_context):
    ctx = migration_context
    deploy = ctx.deployments.begin_create_or_update
    deploy.side_effect = [deploy.return_value] + [HttpResponseError("Unrelated deployment failure")] * 3
    ctx.trigger.return_value.json.return_value = {"properties": {"state": "Enabled"}}

    with pytest.raises(AzCLIError, match="Do not re-enable the preview task") as error:
        _migrate(ctx)

    assert "az acr task update" not in str(error.value)
    assert "az acr supply-chain workflow migrate ..." in str(error.value)


@pytest.mark.parametrize("dryrun", [False, True])
def test_connection_to_different_registry_blocks_migration_before_confirmation(migration_context, dryrun):
    ctx = migration_context
    ctx.connection.side_effect = None
    ctx.connection.return_value.json.return_value = {
        "properties": {"targetResourceId": ctx.registry.id + "-different"},
    }

    with pytest.raises(InvalidArgumentValueError, match="targets a different registry"):
        _migrate(ctx, dryrun=dryrun)

    ctx.confirm.assert_not_called()
    ctx.clients.assert_not_called()
    ctx.tasks.assert_not_called()


def test_existing_connection_to_same_registry_prints_update_notice(migration_context, capsys):
    ctx = migration_context
    ctx.connection.side_effect = None
    ctx.connection.return_value.json.return_value = {"properties": {"targetResourceId": ctx.registry.id.upper()}}

    result = _migrate(ctx, dryrun=True)

    ctx.connection.assert_called_once_with(
        ctx.cmd.cli_ctx, "GET", f"https://management.azure.com{result['connectionId']}?api-version=2026-10-01-preview",
    )
    assert f"Existing workflow factory resources will be updated: {result['workflowFactoryId']}" in capsys.readouterr().out
    ctx.deployments.begin_validate.assert_called_once()


def test_preflight_propagates_permission_failure_before_confirmation(migration_context):
    ctx = migration_context
    ctx.connection.side_effect = HTTPError("Forbidden", SimpleNamespace(status_code=403))

    with pytest.raises(HTTPError, match="Forbidden"):
        _migrate(ctx)

    ctx.confirm.assert_not_called()
    ctx.clients.assert_not_called()


def test_deployment_name_is_truncated_to_arm_limit(migration_context):
    ctx = migration_context
    name = "long-factory-" + "a" * 37

    migration.migrate_continuous_patch_v1(ctx.cmd, ctx.registry, name, dryrun=True)

    deployment_name = ctx.deployments.begin_validate.call_args.kwargs["deployment_name"]
    assert deployment_name.startswith("continuouspatchmigration-long-factory-")
    assert len(deployment_name) == 64


def test_user_assigned_identity_resolves_principal_without_updating_disabled_task(migration_context):
    ctx = migration_context
    ctx.source.trigger_task_enabled = False
    ctx.outputs["connectionPrincipalId"]["value"] = ""
    identity_id = ("/subscriptions/identity-sub/resourceGroups/identity-rg/providers/"
                   "Microsoft.ManagedIdentity/userAssignedIdentities/migration")
    get_identity = ctx.identity_resources.return_value.resources.get_by_id
    get_identity.return_value = SimpleNamespace(properties={"principalId": "uami-principal"})

    result = _migrate(ctx, identity=identity_id)

    ctx.identity_resources.assert_called_once_with(ctx.cmd.cli_ctx, subscription_id="identity-sub")
    get_identity.assert_called_once_with(identity_id, "2023-01-31")
    assert result["principalId"] == "uami-principal"
    grants = ctx.authorize.return_value.role_assignments.create.call_args_list
    assert [grant.args[2].principal_id for grant in grants] == ["uami-principal", "uami-principal"]
    assert result["previewTriggerTaskDisabled"] is True
    ctx.tasks.assert_not_called()
    assert _deployed_trigger_states(ctx) == ["Disabled", "Enabled"]


def _role_error(code, status):
    error = HttpResponseError(code)
    error.error = SimpleNamespace(code=code)
    error.status_code = status
    return error


def test_existing_assignments_do_not_block_rerun(migration_context):
    ctx = migration_context
    first = _migrate(ctx)
    assign = ctx.authorize.return_value.role_assignments.create
    assign.reset_mock(side_effect=True)
    assign.side_effect = _role_error("RoleAssignmentExists", 409)
    ctx.source.trigger_task_enabled = False

    rerun = _migrate(ctx)

    assert rerun["roleAssignments"] == first["roleAssignments"]
    assert assign.call_count == 2
    assert ctx.tasks.return_value.begin_update.call_count == 1


def test_system_assigned_role_creation_retries_after_principal_replication_delay(migration_context):
    ctx = migration_context
    assign = ctx.authorize.return_value.role_assignments.create
    assign.side_effect = [_role_error("PrincipalNotFound", 400), None, None]

    _migrate(ctx)

    ctx.backoff.assert_called_once()
    assert assign.call_args_list[0] == assign.call_args_list[1]
    ctx.tasks.return_value.begin_update.assert_called_once()


@pytest.mark.parametrize("error_code", ["RoleAssignmentUpdateNotPermitted", None])
def test_conflicting_assignment_that_is_not_a_duplicate_blocks_cutover(migration_context, error_code):
    ctx = migration_context
    assign = ctx.authorize.return_value.role_assignments.create
    assign.side_effect = _role_error(error_code, 409)

    with pytest.raises(AzCLIError, match="preview task was NOT disabled"):
        _migrate(ctx)

    ctx.verify.assert_not_called()
    ctx.tasks.assert_not_called()
    assert _deployed_trigger_states(ctx) == ["Disabled"]

def test_cli_default_location_is_returned_as_plain_string(migration_context):
    from knack.validators import DefaultStr
    result = migration.migrate_continuous_patch_v1(migration_context.cmd, migration_context.registry, "factory",
                                                   location=DefaultStr("eastus2euap"), dryrun=True)
    assert type(result["location"]) is str


def test_transient_enable_failure_is_retried(migration_context):
    ctx = migration_context
    deploy = ctx.deployments.begin_create_or_update
    deploy.side_effect = [deploy.return_value, HttpResponseError("InvalidResourceType"), deploy.return_value]

    result = _migrate(ctx)

    assert result["previewTriggerTaskDisabled"] is True
    assert _deployed_trigger_states(ctx) == ["Disabled", "Enabled", "Enabled"]
