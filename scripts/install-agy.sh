#!/usr/bin/env bash
set -euo pipefail

REPOSITORY="https://github.com/yezhwi/superpowers-engineering-harness.git"
RELEASE_API="https://api.github.com/repos/yezhwi/superpowers-engineering-harness/releases/latest"
PYTHON_BIN="${PYTHON_BIN:-python3}"
SKILLS_DIR="${AGY_SKILLS_DIR:-$HOME/.gemini/antigravity-cli/skills}"

if [ "$#" -gt 1 ]; then
  echo "Usage: $0 [vX.Y.Z]" >&2
  exit 2
fi

for command in curl git "$PYTHON_BIN"; do
  if ! command -v "$command" >/dev/null 2>&1; then
    echo "Required command missing: $command" >&2
    exit 1
  fi
done

validate_semver_tag() {
  local candidate="$1"
  if [[ ! "$candidate" =~ ^v?[0-9]+\.[0-9]+\.[0-9]+$ ]]; then
    echo "Invalid version tag: '$candidate' (expected vX.Y.Z or X.Y.Z)" >&2
    exit 2
  fi
}

if [ "$#" -eq 1 ]; then
  version="$1"
  validate_semver_tag "$version"
else
  version=""
fi

if ! "$PYTHON_BIN" -c 'import sys; raise SystemExit(0 if sys.version_info >= (3, 11) else 1)' >/dev/null 2>&1; then
  echo "Python 3.11 or newer is required by Engineering Harness." >&2
  exit 1
fi

if [ -z "$version" ]; then
  version="$(
    curl -fsSL "$RELEASE_API" | "$PYTHON_BIN" -c '
import json
import sys
value = json.load(sys.stdin).get("tag_name")
if not isinstance(value, str) or not value:
    raise SystemExit("Latest release has no tag_name")
print(value)
'
  )"
  validate_semver_tag "$version"
fi
version="v${version#v}"

temp_dir="$(mktemp -d)"
backup_dir=""
stage_in_target=""
rollback_needed=0
installed_names=()
backed_up_names=()

cleanup_and_rollback() {
  if [ "$rollback_needed" -eq 1 ]; then
    if [ -n "$stage_in_target" ]; then
      rm -rf "$stage_in_target" 2>/dev/null || true
    fi
    for name in "${installed_names[@]:-}"; do
      [ -n "$name" ] || continue
      rm -rf "$SKILLS_DIR/$name" 2>/dev/null || true
    done
    for name in "${backed_up_names[@]:-}"; do
      [ -n "$name" ] || continue
      if [ -n "$backup_dir" ] && { [ -e "$backup_dir/$name" ] || [ -L "$backup_dir/$name" ]; }; then
        rm -rf "$SKILLS_DIR/$name" 2>/dev/null || true
        mv "$backup_dir/$name" "$SKILLS_DIR/$name" 2>/dev/null || true
      fi
    done
  fi
  if [ -n "$stage_in_target" ]; then
    rm -rf "$stage_in_target" 2>/dev/null || true
  fi
  if [ -n "$backup_dir" ]; then
    rm -rf "$backup_dir" 2>/dev/null || true
  fi
  rm -rf "$temp_dir" 2>/dev/null || true
}
trap cleanup_and_rollback EXIT
trap 'exit 130' INT
trap 'exit 143' TERM

source_dir="$temp_dir/harness"
git clone --depth 1 --branch "$version" "$REPOSITORY" "$source_dir"

staged_skills="$temp_dir/skills"
mkdir "$staged_skills"
shopt -s nullglob
skill_dirs=("$source_dir"/skills/*)
shopt -u nullglob
if [ "${#skill_dirs[@]}" -eq 0 ]; then
  echo "Missing skill manifests under $source_dir/skills" >&2
  exit 1
fi
for skill in "${skill_dirs[@]}"; do
  name="$(basename "$skill")"
  if [ ! -d "$skill" ] || [ -L "$skill" ] || [ ! -f "$skill/SKILL.md" ]; then
    echo "Missing or unreadable skill manifest: $skill/SKILL.md" >&2
    exit 1
  fi
  cp -R "$skill" "$staged_skills/$name"
  rm -f "$staged_skills/$name/SKILL.md"
  cp "$skill/SKILL.md" "$staged_skills/$name/SKILL.md"
  if [ ! -f "$staged_skills/$name/SKILL.md" ] || [ -L "$staged_skills/$name/SKILL.md" ] || [ ! -s "$staged_skills/$name/SKILL.md" ]; then
    echo "Invalid staged skill manifest: $name/SKILL.md" >&2
    exit 1
  fi
done

"$PYTHON_BIN" -m pip install "$source_dir"

mkdir -p "$SKILLS_DIR"
stage_in_target="$SKILLS_DIR/.agy-staging-$$"
backup_dir="$SKILLS_DIR/.agy-backup-$$"
rm -rf "$stage_in_target" "$backup_dir"
mkdir "$stage_in_target" "$backup_dir"
rollback_needed=1

for skill in "$staged_skills"/*; do
  name="$(basename "$skill")"
  cp -R "$skill" "$stage_in_target/$name"
done

for skill in "$stage_in_target"/*; do
  name="$(basename "$skill")"
  if [ -e "$SKILLS_DIR/$name" ] || [ -L "$SKILLS_DIR/$name" ]; then
    mv "$SKILLS_DIR/$name" "$backup_dir/$name"
    backed_up_names+=("$name")
  fi
  installed_names+=("$name")
  mv "$stage_in_target/$name" "$SKILLS_DIR/$name"
done
rmdir "$stage_in_target"
stage_in_target=""

for name in "${installed_names[@]}"; do
  if [ ! -f "$SKILLS_DIR/$name/SKILL.md" ] || [ -L "$SKILLS_DIR/$name/SKILL.md" ] || [ ! -s "$SKILLS_DIR/$name/SKILL.md" ]; then
    echo "Post-install skill verification failed: $SKILLS_DIR/$name/SKILL.md" >&2
    exit 1
  fi
done

if ! "$PYTHON_BIN" -c 'from harness.schema_resources import schema_versions; assert schema_versions()' >/dev/null 2>&1; then
  echo "Post-install Python schema_versions() verification failed." >&2
  exit 1
fi

if ! "$PYTHON_BIN" -m harness.cli --help >/dev/null 2>&1; then
  echo "Post-install python -m harness.cli verification failed." >&2
  exit 1
fi

python_cmd_path="$(command -v "$PYTHON_BIN")"
python_bin_dir="$(cd "$(dirname "$python_cmd_path")" && pwd)"
harness_bin=""
if [ -x "$python_bin_dir/harness" ]; then
  harness_bin="$python_bin_dir/harness"
else
  user_base_bin="$("$PYTHON_BIN" -c 'import os, site; print(os.path.join(site.getuserbase(), "bin"))' 2>/dev/null || true)"
  if [ -n "$user_base_bin" ] && [ -x "$user_base_bin/harness" ]; then
    harness_bin="$user_base_bin/harness"
  fi
fi
if [ -z "$harness_bin" ] || ! "$harness_bin" --help >/dev/null 2>&1; then
  echo "Post-install harness CLI verification failed." >&2
  exit 1
fi

rollback_needed=0
rm -rf "$backup_dir"
backup_dir=""
echo "Installed Engineering Harness $version for AGY at $SKILLS_DIR."
