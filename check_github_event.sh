#!/usr/bin/env bash
set -eu

if [[ "$GITHUB_EVENT_NAME" == pull_request && "$GITHUB_REF" == refs/pull/*/merge ]]; then
  git rev-parse --verify "${HEAD_REVISION}^2^{commit}" >/dev/null
  BASE="${HEAD_REVISION}^1"
elif [[ "$BASE" =~ ^0+$ ]]; then
  BASE="$(git hash-object -w -t tree --stdin </dev/null)"
fi

exec "$1" -EsB "$CHECK_SOURCE/check_comments.py" --base "${BASE:?missing comparison base}" --head "$HEAD_REVISION"
