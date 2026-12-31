#!/usr/bin/env bash
set -euo pipefail

update-git-recipe() {
    local recipe_dir=$1
    local stone_file="$recipe_dir/stone.yaml"
    local upstream sha branch url upstream_sha release new_release

    upstream="$(yq -er '.upstreams[0] | keys | .[0]' "$stone_file")"
    sha="$(yq -er '.upstreams[0] | to_entries | .[0].value' "$stone_file")"
    branch="$(yq -er '.branch' "$stone_file")"
    url="${upstream#git|}"

    if ! upstream_sha=$(git ls-remote --exit-code "$url" "refs/heads/$branch" | cut -f1); then
        printf "Error: Could not retrieve branch '%s'\n" "$branch" >&2
        return 1
    fi

    if [[ $sha == "$upstream_sha" ]]; then
        echo "Already on the newest commit"
        return 0
    fi

    release="$(yq -er '.release' "$stone_file")"
    if [[ ! $release =~ ^[0-9]+$ ]]; then
        printf "Error: invalid release number '%s' in %s\n" "$release" "$stone_file" >&2
        return 1
    fi

    new_release=$((release + 1))
    sed -i \
        -e "/^release[[:space:]]*:/s/[0-9]\+/$new_release/" \
        -e "s/$sha/$upstream_sha/" \
        "$stone_file"
    echo "Updated upstream SHA to $upstream_sha"
}

main() {
    local recipe_dir="${1:?Usage: $0 <recipe-dir>}"
    local stone_file="$recipe_dir/stone.yaml"
    local upstream

    if [[ ! -f $stone_file ]]; then
        printf "Error: recipe not found: %s\n" "$stone_file" >&2
        return 1
    fi

    upstream="$(yq -er '.upstreams[0] | keys | .[0]' "$stone_file")"

    if [[ $upstream == git\|* ]]; then
        update-git-recipe "$recipe_dir"
    else
        (
            cd "$recipe_dir"
            boulder ${BOULDER_ARGS:-} recipe update --yes stone.yaml
        )
    fi
}

main "$@"
