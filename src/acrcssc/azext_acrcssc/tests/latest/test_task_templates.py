# --------------------------------------------------------------------------------------------
# Copyright (c) Microsoft Corporation. All rights reserved.
# Licensed under the MIT License. See License.txt in the project root for license information.
# --------------------------------------------------------------------------------------------

import base64
from types import SimpleNamespace
from unittest import mock

import pytest
import yaml

from azext_acrcssc.helper import _taskoperations
from azext_acrcssc.helper._constants import CONTINUOUSPATCH_TASK_DEFINITION


@pytest.mark.parametrize("task_name", CONTINUOUSPATCH_TASK_DEFINITION)
def test_create_workflow_encodes_pinned_cssc_commands(task_name):
    cmd = SimpleNamespace(cli_ctx=mock.sentinel.cli_ctx)
    registry = SimpleNamespace(name="registry", location="westus")

    with mock.patch.object(_taskoperations, "validate_and_deploy_template") as deploy:
        _taskoperations._create_cssc_workflow(
            cmd, registry, "0 0 * * *", "resource-group", False)

    definition = CONTINUOUSPATCH_TASK_DEFINITION[task_name]
    parameters = deploy.call_args.args[5]
    encoded_task = parameters[definition["parameter_name"]]["value"]
    task = yaml.safe_load(base64.b64decode(encoded_task, validate=True))
    cssc_commands = [
        step["cmd"] for step in task["steps"]
        if step.get("cmd", "").split()[0] == "cssc"
    ]

    assert cssc_commands
    for command in cssc_commands:
        image_alias = command.split()[0]
        assert task["alias"]["values"][image_alias] == "mcr.microsoft.com/acr/cssc:44c112f"


@pytest.mark.parametrize("task_name", CONTINUOUSPATCH_TASK_DEFINITION)
def test_update_workflow_replaces_implicit_cssc_image_once(task_name):
    definition = CONTINUOUSPATCH_TASK_DEFINITION[task_name]
    encoded_task = _taskoperations._create_encoded_task(definition["template_file"])
    template = base64.b64decode(encoded_task, validate=True)
    implicit_template = template.replace(
        b"    cssc: mcr.microsoft.com/acr/cssc:44c112f\n", b"")
    task = SimpleNamespace(
        name=task_name,
        step=SimpleNamespace(
            encoded_task_content=base64.b64encode(implicit_template).decode("utf-8")))
    cmd = SimpleNamespace(cli_ctx=mock.sentinel.cli_ctx)
    registry = mock.sentinel.registry

    with mock.patch.object(_taskoperations, "cf_acr_tasks") as client, \
            mock.patch.object(_taskoperations, "get_acr_tasks_models") as models, \
            mock.patch.object(_taskoperations, "_update_task_yaml") as update:
        _taskoperations._update_cssc_workflow(
            cmd, registry, None, "resource-group", False, [task])

        update.assert_called_once_with(
            cmd, client.return_value, models.return_value, registry,
            "resource-group", task, encoded_task)

        update.reset_mock()
        task.step.encoded_task_content = encoded_task
        _taskoperations._update_cssc_workflow(
            cmd, registry, None, "resource-group", False, [task])

        update.assert_not_called()
