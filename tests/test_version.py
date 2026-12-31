"""The manifests must deploy the version this code calls itself."""

import tomllib
from pathlib import Path

ROOT = Path(__file__).parent.parent


def test_manifests_pin_the_project_version():
    version = tomllib.loads((ROOT / "pyproject.toml").read_text())["project"]["version"]
    kustomization = (ROOT / "deploy/base/kustomization.yaml").read_text()
    assert f'newTag: "{version}"' in kustomization
