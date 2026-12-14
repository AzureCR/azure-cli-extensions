# coding=utf-8
# --------------------------------------------------------------------------------------------
# Copyright (c) Microsoft Corporation. All rights reserved.
# Licensed under the MIT License. See License.txt in the project root for license information.
# --------------------------------------------------------------------------------------------

from knack.help_files import helps  # pylint: disable=unused-import
from .helper._constants import WORKFLOW_MIGRATION_DEFAULT_LOCATION

helps['acr supply-chain'] = """
    type: group
    short-summary: Commands to manage acr supply chain resources.
"""

helps['acr supply-chain workflow'] = """
    type: group
    short-summary: Commands to manage acr supply chain workflows.
"""

helps['acr supply-chain workflow create'] = """
    type: command
    short-summary: Create acr supply chain workflow.
    examples:
        - name: Create acr supply chain workflow
          text: az acr supply-chain workflow create -r $MyRegistry -g $MyResourceGroup \
                --type continuouspatchv1 --schedule 1d --config path-to-config-file
"""
helps['acr supply-chain workflow update'] = """
    type: command
    short-summary: Update acr supply chain workflow.
    examples:
        - name: Update acr supply chain workflow
          text: az acr supply-chain workflow update -r $MyRegistry -g $MyResourceGroup --type \
                continuouspatchv1 --schedule 1d --config path-to-config-file
"""

helps['acr supply-chain workflow migrate'] = f"""
    type: command
    short-summary: Migrate a continuous patching preview workflow to ACR Workflow Service.
    long-summary: >
        Reads the configuration from the csscpolicies/patchpolicy:v1 OCI artifact and the
        schedule from the cssc-trigger-workflow task. Displays the full target resource IDs
        and repositories to scan, and asks for confirmation unless --yes is supplied.
        Validates and deploys the Workflow Service resources through Azure Resource Manager (ARM).
        The new schedule is deployed disabled. After verifying the deployment and role assignments, disables the
        cssc-trigger-workflow preview task and then enables the new schedule, so both never run at once.
        Nothing is deleted. To remove the preview workflow, explicitly run
        az acr supply-chain workflow delete. With --dry-run, the command displays the migration
        plan and runs only ARM validation. The workflow runs in the region specified by --location.
        The default ({WORKFLOW_MIGRATION_DEFAULT_LOCATION}) is temporary for testing only; --location will be required
        in the final release.
    examples:
        - name: Migrate an existing continuous patching workflow.
          text: >-
              az acr supply-chain workflow migrate -r $MyRegistry -g $MyResourceGroup
              --type continuouspatchv1 --workflow-factory-name my-workflow-factory
        - name: Validate a migration without making changes.
          text: >-
              az acr supply-chain workflow migrate -r $MyRegistry -g $MyResourceGroup
              --type continuouspatchv1 --workflow-factory-name my-workflow-factory --dry-run
        - name: Use a different factory resource group and subscription and an existing user-assigned identity.
          text: >-
              az acr supply-chain workflow migrate -r $MyRegistry -g $MyResourceGroup
              --type continuouspatchv1 --workflow-factory-name my-workflow-factory
              --workflow-factory-resource-group $FactoryResourceGroup
              --workflow-factory-subscription $FactorySubscriptionId
              --identity $UserAssignedIdentityResourceId
        - name: Migrate without an interactive confirmation prompt.
          text: >-
              az acr supply-chain workflow migrate -r $MyRegistry -g $MyResourceGroup
              --type continuouspatchv1 --workflow-factory-name my-workflow-factory --yes
"""

helps['acr supply-chain workflow show'] = """
     type: command
     short-summary: Show acr supply chain workflow tasks.
     examples:
        - name: Show all acr supply chain workflow
          text: az acr supply-chain workflow show -r $MyRegistry -g $MyResourceGroup --type continuouspatchv1
"""

helps['acr supply-chain workflow delete'] = """
    type: command
    short-summary: Delete acr supply chain workflow.
    examples:
        - name: Delete acr supply chain workflow and associated configuration files
          text: az acr supply-chain workflow delete -r $MyRegistry -g $MyResourceGroup --type continuouspatchv1
"""

helps['acr supply-chain workflow cancel-run'] = """
    type: command
    short-summary: Cancel currently running supply chain workflow.
    examples:
        - name: Cancel currently running acr supply chain workflow scans/patch
          text: az acr supply-chain workflow cancel-run -r $MyRegistry -g $MyResourceGroup --type continuouspatchv1
"""

helps['acr supply-chain workflow list'] = """
    type: command
    short-summary: List status of acr supply chain workflow images.
    examples:
        - name: List all acr supply chain workflow images based on the status provided
          text: az acr supply-chain workflow list -r $MyRegistry -g $MyResourceGroup --type continuouspatchv1 --run-status Failed
"""
