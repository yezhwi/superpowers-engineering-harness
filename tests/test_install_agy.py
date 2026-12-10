import os
import shutil
import stat
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
INSTALLER = ROOT / "scripts" / "install-agy.sh"


def _executable(path: Path, content: str) -> None:
    path.write_text(content)
    path.chmod(path.stat().st_mode | stat.S_IXUSR)


@pytest.fixture
def agy_environment(tmp_path):
    cwd = tmp_path / "not-a-repository"
    cwd.mkdir()
    home = tmp_path / "home"
    skills_root = home / ".gemini" / "antigravity-cli" / "skills"
    source = tmp_path / "harness-source"
    shutil.copytree(ROOT / "skills", source / "skills", symlinks=True)
    shutil.copy2(ROOT / "SKILL.md", source / "SKILL.md")
    (source / "pyproject.toml").write_text("[build-system]\nrequires = []\n")
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    log = tmp_path / "commands.log"
    _executable(bin_dir / "curl", "#!/bin/sh\nprintf '%s\\n' \"$@\" >> \"$AGY_TEST_LOG\"\nprintf '%s' '{\"tag_name\": \"v9.9.9\"}'\n")
    _executable(bin_dir / "git", "#!/bin/sh\nprintf 'git %s\\n' \"$*\" >> \"$AGY_TEST_LOG\"\ndest=\"\"; for arg in \"$@\"; do dest=\"$arg\"; done\ncp -R \"$AGY_TEST_SOURCE\" \"$dest\"\n")
    _executable(
        bin_dir / "python3",
        """#!/bin/sh
if [ "$1" = "-c" ]; then
  exec "$AGY_REAL_PYTHON" "$@"
fi
printf 'python3 %s\\n' "$*" >> "$AGY_TEST_LOG"
if [ "$1" = "-m" ] && [ "$2" = "pip" ]; then
  echo "error: externally-managed-environment (PEP 668)" >&2
  exit 66
fi
if [ "$1" = "-m" ] && [ "$2" = "venv" ]; then
  if [ -n "${AGY_TEST_LATE_REGULAR_LAUNCHER:-}" ]; then
    mkdir -p "$(dirname "$AGY_TEST_LATE_REGULAR_LAUNCHER")"
    printf '#!/bin/sh\necho late-regular\n' > "$AGY_TEST_LATE_REGULAR_LAUNCHER"
    chmod +x "$AGY_TEST_LATE_REGULAR_LAUNCHER"
  fi
  target="$3"
  mkdir -p "$target/bin"
  cat > "$target/bin/python" <<'EOF'
#!/bin/sh
printf 'venv-python %s\\n' "$*" >> "$AGY_TEST_LOG"
if [ "$1" = "-c" ]; then
  exec "$AGY_REAL_PYTHON" "$@"
fi
if [ "$1" = "-m" ] && [ "$2" = "harness.cli" ]; then
  exec "$AGY_REAL_PYTHON" "$@"
fi
EOF
  chmod +x "$target/bin/python"
  if [ "${AGY_TEST_OMIT_VENV_HARNESS:-no}" != "yes" ]; then
    cat > "$target/bin/harness" <<'EOF'
#!/bin/sh
printf 'harness %s\\n' "$*" >> "$AGY_TEST_LOG"
exit "${AGY_TEST_VENV_HARNESS_EXIT:-0}"
EOF
    chmod +x "$target/bin/harness"
  fi
fi
""",
    )
    install_root = home / ".local" / "share" / "superpowers-engineering-harness"
    launcher_bin = home / ".local" / "bin"
    env = {
        **os.environ,
        "HOME": str(home),
        "PATH": f"{bin_dir}:{os.environ['PATH']}",
        "PYTHONPATH": str(ROOT / "src"),
        "AGY_INSTALL_ROOT": str(install_root),
        "AGY_BIN_DIR": str(launcher_bin),
        "AGY_TEST_LOG": str(log),
        "AGY_TEST_SOURCE": str(source),
        "AGY_REAL_PYTHON": shutil.which("python3") or shutil.which("python"),
    }
    return cwd, skills_root, log, env


def test_installer_uses_latest_release_and_installs_global_skills(agy_environment):
    cwd, skills_root, log, env = agy_environment

    result = subprocess.run(
        [INSTALLER], cwd=cwd, env=env, text=True, capture_output=True, check=False
    )

    assert result.returncode == 0, result.stderr
    assert "git clone --depth 1 --branch v9.9.9" in log.read_text()
    assert not "harness init" in log.read_text()
    assert all(
        (skill / "SKILL.md").is_file() and not (skill / "SKILL.md").is_symlink()
        for skill in skills_root.iterdir()
    )
    assert "name: engineering-harness" in (
        skills_root / "engineering-harness" / "SKILL.md"
    ).read_text()
    assert (skills_root / "quality-gate" / "SKILL.md").is_file()


def test_installer_accepts_explicit_version_without_latest_lookup(agy_environment):
    cwd, _, log, env = agy_environment

    result = subprocess.run(
        [INSTALLER, "v0.2.9"],
        cwd=cwd,
        env=env,
        text=True,
        capture_output=True,
        check=False,
    )

    assert result.returncode == 0, result.stderr
    calls = log.read_text()
    assert "git clone --depth 1 --branch v0.2.9" in calls
    assert not calls.startswith("-fsSL")


def test_installer_rejects_broken_source_manifest_before_install(agy_environment):
    cwd, skills_root, log, env = agy_environment
    (
        Path(env["AGY_TEST_SOURCE"])
        / "skills"
        / "engineering-harness"
        / "SKILL.md"
    ).unlink()

    result = subprocess.run(
        [INSTALLER, "v0.2.9"],
        cwd=cwd,
        env=env,
        text=True,
        capture_output=True,
        check=False,
    )

    assert result.returncode != 0
    assert "SKILL.md" in result.stderr
    assert "pip install" not in log.read_text()
    assert not skills_root.exists()


def test_installer_replaces_harness_skills_and_preserves_unrelated_skills(agy_environment):
    cwd, skills_root, _, env = agy_environment
    existing = skills_root / "engineering-harness"
    existing.mkdir(parents=True)
    (existing / "marker").write_text("old")
    unrelated = skills_root / "my-skill"
    unrelated.mkdir()
    (unrelated / "marker").write_text("keep")

    result = subprocess.run(
        [INSTALLER], cwd=cwd, env=env, text=True, capture_output=True, check=False
    )

    assert result.returncode == 0, result.stderr
    assert not (existing / "marker").exists()
    assert (existing / "SKILL.md").is_file()
    assert (unrelated / "marker").read_text() == "keep"


@pytest.mark.parametrize(
    "bad_version",
    ["", "../../etc/passwd", "--upload-pack=evil", "not-semver", "v1.2"],
)
def test_installer_rejects_invalid_semver_tag_before_network_or_pip(agy_environment, bad_version):
    cwd, skills_root, log, env = agy_environment
    result = subprocess.run(
        [INSTALLER, bad_version], cwd=cwd, env=env, text=True, capture_output=True, check=False
    )
    assert result.returncode != 0
    assert "version" in result.stderr.lower()
    assert not log.exists() or "git clone" not in log.read_text()
    assert not skills_root.exists()


def test_installer_rejects_python_older_than_3_11_before_clone(agy_environment):
    cwd, skills_root, log, env = agy_environment
    bin_dir = Path(env["PATH"].split(":")[0])
    _executable(
        bin_dir / "python3",
        "#!/bin/sh\nif [ \"$1\" = \"-c\" ]; then exit 1; fi\nprintf 'python3 %s\\n' \"$*\" >> \"$AGY_TEST_LOG\"\n",
    )
    result = subprocess.run(
        [INSTALLER, "v0.3.2"], cwd=cwd, env=env, text=True, capture_output=True, check=False
    )
    assert result.returncode != 0
    assert "3.11" in result.stderr
    assert not log.exists() or "git clone" not in log.read_text()
    assert not skills_root.exists()


def test_installer_rolls_back_replaced_skills_when_post_install_cli_verification_fails(
    agy_environment,
):
    cwd, skills_root, _, env = agy_environment
    existing = skills_root / "engineering-harness"
    existing.mkdir(parents=True)
    (existing / "marker").write_text("old", encoding="utf-8")
    unrelated = skills_root / "my-skill"
    unrelated.mkdir()
    (unrelated / "marker").write_text("keep", encoding="utf-8")
    launcher_dir = Path(env["AGY_BIN_DIR"])
    launcher_dir.mkdir(parents=True, exist_ok=True)
    prior_target = launcher_dir / "prior-harness"
    _executable(prior_target, "#!/bin/sh\nexit 0\n")
    launcher = launcher_dir / "harness"
    launcher.symlink_to(prior_target)

    failing_env = {**env, "AGY_TEST_VENV_HARNESS_EXIT": "1"}
    result = subprocess.run(
        [INSTALLER, "v0.3.2"], cwd=cwd, env=failing_env, text=True, capture_output=True, check=False
    )

    assert result.returncode != 0
    assert (existing / "marker").read_text(encoding="utf-8") == "old"
    assert not (skills_root / "quality-gate").exists()
    assert (unrelated / "marker").read_text(encoding="utf-8") == "keep"
    assert not any(entry.name.startswith(".agy-") for entry in skills_root.iterdir())
    assert launcher.is_symlink() and os.readlink(launcher) == str(prior_target)


def test_installer_fails_and_rolls_back_when_harness_cli_binary_is_missing(agy_environment):
    cwd, skills_root, _, env = agy_environment
    existing = skills_root / "engineering-harness"
    existing.mkdir(parents=True)
    (existing / "marker").write_text("old", encoding="utf-8")
    isolated_env = {**env, "AGY_TEST_OMIT_VENV_HARNESS": "yes"}

    result = subprocess.run(
        [INSTALLER, "v0.3.2"],
        cwd=cwd,
        env=isolated_env,
        text=True,
        capture_output=True,
        check=False,
    )

    assert result.returncode != 0
    assert not skills_root.exists() or (existing / "marker").read_text(encoding="utf-8") == "old"


def test_installer_creates_pep668_isolated_venv_and_refuses_non_symlink_launcher(
    agy_environment,
):
    cwd, skills_root, log, env = agy_environment
    launcher = Path(env["AGY_BIN_DIR"]) / "harness"

    result = subprocess.run(
        [INSTALLER, "v0.3.2"], cwd=cwd, env=env, text=True, capture_output=True, check=False
    )
    assert result.returncode == 0, result.stderr
    assert launcher.is_symlink()
    resolved_target = launcher.resolve()
    assert Path(env["AGY_INSTALL_ROOT"]).resolve() in resolved_target.parents
    assert "python3 -m venv" in log.read_text(encoding="utf-8")
    assert "venv-python -m pip install" in log.read_text(encoding="utf-8")

    # Replace symlink launcher with a regular file -> installer must refuse to clobber
    launcher.unlink()
    _executable(launcher, "#!/bin/sh\necho custom\n")
    refused = subprocess.run(
        [INSTALLER, "v0.3.2"], cwd=cwd, env=env, text=True, capture_output=True, check=False
    )
    assert refused.returncode != 0
    assert "non-symlink" in refused.stderr.lower()
    assert "custom" in launcher.read_text(encoding="utf-8")

    # FND-004: regular file appearing at LAUNCHER during venv creation is never clobbered or deleted
    launcher.unlink()
    existing = skills_root / "engineering-harness"
    (existing / "marker").write_text("before-race", encoding="utf-8")
    race_env = {**env, "AGY_TEST_LATE_REGULAR_LAUNCHER": str(launcher)}
    raced = subprocess.run(
        [INSTALLER, "v0.3.2"], cwd=cwd, env=race_env, text=True, capture_output=True, check=False
    )
    assert raced.returncode != 0
    assert launcher.is_file() and not launcher.is_symlink()
    assert "late-regular" in launcher.read_text(encoding="utf-8")
    assert (existing / "marker").read_text(encoding="utf-8") == "before-race"

    # FND-005: active installer lock blocks concurrent runs cleanly
    launcher.unlink()
    lock_dir = Path(env["AGY_INSTALL_ROOT"]) / ".install.lock"
    lock_dir.mkdir(parents=True, exist_ok=True)
    locked = subprocess.run(
        [INSTALLER, "v0.3.2"], cwd=cwd, env=env, text=True, capture_output=True, check=False
    )
    assert locked.returncode != 0
    assert "lock" in locked.stderr.lower()
    assert (existing / "marker").read_text(encoding="utf-8") == "before-race"
