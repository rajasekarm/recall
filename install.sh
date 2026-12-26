#!/bin/sh
# Installs Recall and connects it to Claude Code and Codex.
#
#   curl -LsSf https://raw.githubusercontent.com/rajasekarm/recall/main/install.sh | sh
#
# Run it again to update Recall. To undo it: recall uninstall
set -eu

# Everything is inside a function, so that a download cut off halfway runs nothing.
main() {
    source="${RECALL_SOURCE:-git+https://github.com/rajasekarm/recall}"

    if ! command -v git >/dev/null 2>&1; then
        echo "Recall needs git. Install it, then run this again." >&2
        exit 1
    fi

    # uv installs Python programs, each with its own Python and libraries.
    PATH="$PATH:$HOME/.local/bin"
    if ! command -v uv >/dev/null 2>&1; then
        echo "Installing uv, which Recall uses to manage Python..."
        curl -LsSf https://astral.sh/uv/install.sh | sh
    fi

    echo "Installing Recall..."
    uv tool install --quiet --reinstall --managed-python --python 3.13 "$source"
    "$(uv tool dir --bin)/recall" install
}

main
