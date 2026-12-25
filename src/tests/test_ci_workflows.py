from __future__ import annotations

import re
from pathlib import Path


REPO_ROOT = Path(__file__).resolve().parents[2]
CI = REPO_ROOT / ".github" / "workflows" / "package-smoke.yml"


def job(workflow: Path, name: str) -> str:
    """The text of the job `name` in `workflow`, from its key to the next job's."""
    lines = workflow.read_text(encoding="utf-8").splitlines()
    assert f"  {name}:" in lines, f"{workflow.name} has no job {name}"
    start = lines.index(f"  {name}:")
    end = next((i for i in range(start + 1, len(lines)) if re.match(r"  [\w-]+:", lines[i])), len(lines))
    return "\n".join(lines[start:end])


def test_python_test_workflows_activate_a_real_virtualenv() -> None:
    for relative_path in (
        ".github/workflows/package-smoke.yml",
        ".github/workflows/publish.yml",
    ):
        workflow = (REPO_ROOT / relative_path).read_text(encoding="utf-8")
        assert "Create Python virtual environment" in workflow
        assert 'root = pathlib.Path(".venv").resolve()' in workflow
        assert 'print(f"VIRTUAL_ENV={root}", file=env_file)' in workflow
        assert 'os.environ["GITHUB_PATH"]' in workflow


def test_multi_command_windows_steps_fail_on_their_first_failed_command() -> None:
    # PowerShell, the Windows default, reports only a step's last command.
    for relative_path in (
        ".github/workflows/package-smoke.yml",
        ".github/workflows/publish.yml",
    ):
        workflow = (REPO_ROOT / relative_path).read_text(encoding="utf-8")
        for step in workflow.split("\n      - ")[1:]:
            name = step.splitlines()[0]
            windows_setup = "Windows" in name or "Python build tools" in name
            if windows_setup:
                assert "\n        shell: bash\n" in step, f"{relative_path}: {name}"


def test_the_rust_test_job_runs_cargo_test() -> None:
    """gwz-py's Rust unit tests (native/src), which the validate job does not run."""
    rust_tests = job(CI, "rust-tests")
    assert re.findall(r"^        run: *(cargo .+)$", rust_tests, re.M) == ["cargo test --locked"]
    assert "repository: owebeeone/gwz-core\n" in rust_tests
    assert "uses: actions/setup-python@" in rust_tests, "the tests link the interpreter's libpython"


def test_cargo_test_links_libpython_and_the_wheels_stay_extension_modules() -> None:
    """PyO3's `extension-module` feature stops every target linking libpython,
    so `cargo test` could not link while Cargo.toml enabled it. maturin enables
    it for the extension's builds only, from pyproject.toml's [tool.maturin]
    features, so wheels and editable builds are built as before."""
    cargo = (REPO_ROOT / "Cargo.toml").read_text(encoding="utf-8")
    [pyo3] = re.findall(r"^pyo3 = (.+)$", cargo, re.M)
    assert "extension-module" not in pyo3
    pyproject = (REPO_ROOT / "pyproject.toml").read_text(encoding="utf-8")
    maturin = pyproject.split("[tool.maturin]", 1)[1].split("\n[", 1)[0]
    assert re.findall(r"^features = (.+)$", maturin, re.M) == ['["pyo3/extension-module"]']
