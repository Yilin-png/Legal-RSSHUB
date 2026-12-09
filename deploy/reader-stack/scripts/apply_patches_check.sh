#!/usr/bin/env bash
set -euo pipefail

# Verify all 3 Oksskolten patches apply cleanly against the pinned upstream commit.
OKSSKOLTEN_REPO="${OKSSKOLTEN_REPO:-https://github.com/babarot/oksskolten.git}"
OKSSKOLTEN_REF="${OKSSKOLTEN_REF:-3d1504b7ad7b80bf411a9a0a048d5d07409d0ad6}"

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
PATCH_DIR="${SCRIPT_DIR}/../oksskolten/patches"
TMP_DIR="$(mktemp -d)"
trap 'rm -rf "${TMP_DIR}"' EXIT

echo "Checking Oksskolten patches against ${OKSSKOLTEN_REF}..."
git -C "${TMP_DIR}" init -q
git -C "${TMP_DIR}" remote add origin "${OKSSKOLTEN_REPO}"
git -C "${TMP_DIR}" fetch --depth 1 -q origin "${OKSSKOLTEN_REF}"
git -C "${TMP_DIR}" checkout -q FETCH_HEAD

for patch_file in "${PATCH_DIR}"/*.patch; do
  echo "  -> git apply --check $(basename "${patch_file}")"
  git -C "${TMP_DIR}" apply --check "${patch_file}"
  git -C "${TMP_DIR}" apply "${patch_file}"
done

echo "All patches applied cleanly to ${OKSSKOLTEN_REF}."
