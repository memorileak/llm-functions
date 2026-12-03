#!/usr/bin/env bash

set -euo pipefail

# @describe Fetch an Azure DevOps work item (ticket) with the `az` CLI and return it as Markdown: fields, description, acceptance criteria, repro steps, relations and comments. Requires `az` with the azure-devops extension and an existing `az login` session. Accepted URLs: https://dev.azure.com/{org}/{project}/_workitems/edit/{id} or https://{org}.visualstudio.com/{project}/_workitems/edit/{id}.
# @option --url! The Azure DevOps work item URL

# @env LLM_OUTPUT=/dev/stdout The output path

ROOT_DIR="${LLM_ROOT_DIR:-$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)}"

die() {
    echo "$1" >>"$LLM_OUTPUT"
    exit 0
}

main() {
    if ! command -v az >/dev/null 2>&1; then
        die "error: az (Azure CLI) is not installed"
    fi

    if ! command -v python3 >/dev/null 2>&1; then
        die "error: python3 is not installed"
    fi

    local extensions
    extensions="$(az extension list --query '[].name' -o tsv 2>/dev/null </dev/null)" ||
        die "error: failed to list az extensions"
    if ! grep -qx 'azure-devops' <<<"$extensions"; then
        die "error: the az 'azure-devops' extension is not installed; ask the user to run: az extension add --name azure-devops"
    fi

    if [[ -z "${argc_url:-}" ]]; then
        die "error: --url is required"
    fi

    local result
    result="$(python3 "$ROOT_DIR/utils/az_workitem_to_md.py" "$argc_url" </dev/null 2>&1)" ||
        die "${result:-error: failed to fetch the work item}"
    echo "$result" >>"$LLM_OUTPUT"
}

eval "$(argc --argc-eval "$0" "$@")"
