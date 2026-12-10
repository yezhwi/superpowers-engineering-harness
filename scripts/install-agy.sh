#!/usr/bin/env bash
set -euo pipefail

PACKAGE="superpowers-engineering-harness"
REPOSITORY="https://github.com/yezhwi/superpowers-engineering-harness.git"
RELEASE_API="https://api.github.com/repos/yezhwi/superpowers-engineering-harness/releases/latest"
PYTHON_BIN="${PYTHON_BIN:-python3}"
SKILLS_DIR="${AGY_SKILLS_DIR:-$HOME/.gemini/antigravity-cli/skills}"
INSTALL_ROOT="${AGY_INSTALL_ROOT:-$HOME/.local/share/$PACKAGE}"
BIN_DIR="${AGY_BIN_DIR:-$HOME/.local/bin}"
LAUNCHER="$BIN_DIR/harness"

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

if [ -e "$LAUNCHER" ] && [ ! -L "$LAUNCHER" ]; then
  echo "Refusing to replace non-symlink launcher: $LAUNCHER" >&2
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
staged_launcher=""
new_venv=""
install_lock=""
lock_owned=0
prior_launcher_target=""
had_prior_launcher=0
launcher_swapped=0
rollback_needed=0
venv_committed=0
installed_names=()
backed_up_names=()

cleanup_and_rollback() {
  local exit_status=$?
  trap '' HUP INT TERM
  trap - EXIT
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
    if [ "$launcher_swapped" -eq 1 ] && [ -L "$LAUNCHER" ]; then
      if [ "$had_prior_launcher" -eq 1 ]; then
        restore_link="$BIN_DIR/.harness-restore-$$"
        rm -f "$restore_link" 2>/dev/null || true
        ln -s "$prior_launcher_target" "$restore_link" 2>/dev/null || true
        "$PYTHON_BIN" -c 'import os, sys; os.replace(sys.argv[1], sys.argv[2])' "$restore_link" "$LAUNCHER" 2>/dev/null || true
      else
        rm -f "$LAUNCHER" 2>/dev/null || true
      fi
    fi
  fi
  if [ "$venv_committed" -eq 0 ] && [ -n "$new_venv" ]; then
    rm -rf "$new_venv" 2>/dev/null || true
  fi
  if [ -n "$staged_launcher" ]; then
    rm -f "$staged_launcher" 2>/dev/null || true
  fi
  if [ -n "$stage_in_target" ]; then
    rm -rf "$stage_in_target" 2>/dev/null || true
  fi
  if [ -n "$backup_dir" ]; then
    rm -rf "$backup_dir" 2>/dev/null || true
  fi
  if [ "$lock_owned" -eq 1 ] && [ -n "$install_lock" ]; then
    rmdir "$install_lock" 2>/dev/null || echo "Installer lock retained; inspect before recovery: $install_lock" >&2
  fi
  rm -rf "$temp_dir" 2>/dev/null || true
  exit "$exit_status"
}
trap cleanup_and_rollback EXIT
trap 'exit 129' HUP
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

mkdir -p "$INSTALL_ROOT/versions" "$BIN_DIR"
INSTALL_ROOT="$(cd "$INSTALL_ROOT" && pwd -P)"
BIN_DIR="$(cd "$BIN_DIR" && pwd -P)"
LAUNCHER="$BIN_DIR/harness"
install_lock="$INSTALL_ROOT/.install.lock"
if ! mkdir "$install_lock" 2>/dev/null; then
  echo "Installer lock exists: $install_lock. Inspect prior installer; no automatic lock stealing." >&2
  exit 1
fi
lock_owned=1

if [ -e "$LAUNCHER" ] && [ ! -L "$LAUNCHER" ]; then
  echo "Refusing to replace non-symlink launcher: $LAUNCHER" >&2
  exit 1
fi

new_venv="$(mktemp -d "$INSTALL_ROOT/versions/${version#v}.XXXXXXXX")"
"$PYTHON_BIN" -m venv "$new_venv" </dev/null
"$new_venv/bin/python" -m pip install --disable-pip-version-check --no-input "$source_dir" </dev/null

if [ ! -x "$new_venv/bin/python" ] || [ ! -x "$new_venv/bin/harness" ]; then
  echo "Post-install venv executables missing in $new_venv/bin" >&2
  exit 1
fi

if ! "$new_venv/bin/python" -c '
from harness.schema_resources import schema_versions
versions = schema_versions()
if not isinstance(versions, dict) or not versions:
    raise SystemExit(1)
' </dev/null >/dev/null 2>&1; then
  echo "Post-install Python schema_versions() verification failed." >&2
  exit 1
fi

if ! "$new_venv/bin/python" -m harness.cli --help </dev/null >/dev/null 2>&1; then
  echo "Post-install venv python -m harness.cli verification failed." >&2
  exit 1
fi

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

staged_launcher="$BIN_DIR/.harness-launcher-$$"
rm -f "$staged_launcher"
ln -s "$new_venv/bin/harness" "$staged_launcher"
prior_info="$("$PYTHON_BIN" -c '
import os
import sys

staged, launcher = sys.argv[1], sys.argv[2]
if os.path.lexists(launcher) and not os.path.islink(launcher):
    print(f"Refusing to replace non-symlink launcher: {launcher}", file=sys.stderr)
    raise SystemExit(1)
if os.path.islink(launcher):
    prior = os.readlink(launcher)
    os.replace(staged, launcher)
    print("1:" + prior)
else:
    os.replace(staged, launcher)
    print("0:")
' "$staged_launcher" "$LAUNCHER")"
staged_launcher=""
launcher_swapped=1
if [ "${prior_info%%:*}" = "1" ]; then
  had_prior_launcher=1
  prior_launcher_target="${prior_info#1:}"
else
  had_prior_launcher=0
  prior_launcher_target=""
fi

for name in "${installed_names[@]}"; do
  if [ ! -f "$SKILLS_DIR/$name/SKILL.md" ] || [ -L "$SKILLS_DIR/$name/SKILL.md" ] || [ ! -s "$SKILLS_DIR/$name/SKILL.md" ]; then
    echo "Post-install skill verification failed: $SKILLS_DIR/$name/SKILL.md" >&2
    exit 1
  fi
done

if ! "$LAUNCHER" --help </dev/null >/dev/null 2>&1; then
  echo "Post-install harness CLI launcher verification failed." >&2
  exit 1
fi

venv_committed=1
rollback_needed=0
rm -rf "$backup_dir"
backup_dir=""
echo "Installed Engineering Harness $version for AGY at $SKILLS_DIR (CLI launcher: $LAUNCHER)."
