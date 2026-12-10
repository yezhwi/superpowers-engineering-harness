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
    _executable(bin_dir / "python3", "#!/bin/sh\nif [ \"$1\" = \"-c\" ]; then exec \"$AGY_REAL_PYTHON\" \"$@\"; fi\nprintf 'python3 %s\\n' \"$*\" >> \"$AGY_TEST_LOG\"\n")
    _executable(bin_dir / "harness", "#!/bin/sh\nprintf 'harness %s\\n' \"$*\" >> \"$AGY_TEST_LOG\"\n")
    env = {
        **os.environ,
        "HOME": str(home),
        "PATH": f"{bin_dir}:{os.environ['PATH']}",
        "PYTHONPATH": str(ROOT / "src"),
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
    bin_dir = Path(env["PATH"].split(":")[0])
    _executable(bin_dir / "harness", "#!/bin/sh\nexit 1\n")

    result = subprocess.run(
        [INSTALLER, "v0.3.2"], cwd=cwd, env=env, text=True, capture_output=True, check=False
    )

    assert result.returncode != 0
    assert (existing / "marker").read_text(encoding="utf-8") == "old"
    assert not (skills_root / "quality-gate").exists()
    assert (unrelated / "marker").read_text(encoding="utf-8") == "keep"
    assert not any(entry.name.startswith(".agy-") for entry in skills_root.iterdir())


def test_installer_fails_and_rolls_back_when_harness_cli_binary_is_missing(agy_environment):
    cwd, skills_root, _, env = agy_environment
    existing = skills_root / "engineering-harness"
    existing.mkdir(parents=True)
    (existing / "marker").write_text("old", encoding="utf-8")
    bin_dir = Path(env["PATH"].split(":")[0])
    (bin_dir / "harness").unlink()
    isolated_env = {**env, "PATH": f"{bin_dir}:/usr/bin:/bin"}

    result = subprocess.run(
        [INSTALLER, "v0.3.2"],
        cwd=cwd,
        env=isolated_env,
        text=True,
        capture_output=True,
        check=False,
    )

    assert result.returncode != 0
    assert (existing / "marker").read_text(encoding="utf-8") == "old"
    assert not any(entry.name.startswith(".agy-") for entry in skills_root.iterdir())
