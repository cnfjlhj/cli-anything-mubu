from __future__ import annotations

import sys


PACKAGE_NAME = "mubu-cli"
PACKAGE_VERSION = "0.1.0"


def _handle_metadata_query(argv: list[str]) -> bool:
    if len(argv) != 2:
        return False
    if argv[1] == "--name":
        print(PACKAGE_NAME)
        return True
    if argv[1] == "--version":
        print(PACKAGE_VERSION)
        return True
    return False


if __name__ == "__main__" and _handle_metadata_query(sys.argv):
    raise SystemExit(0)

try:
    from setuptools import find_namespace_packages, setup
except ModuleNotFoundError as exc:
    raise SystemExit("setuptools is required for packaging commands; use `pip install setuptools`.") from exc


setup(
    name=PACKAGE_NAME,
    version=PACKAGE_VERSION,
    description="Agent-oriented Mubu CLI with CLI-Anything-compatible harness layout",
    py_modules=["mubu_probe"],
    install_requires=["click>=8.0", "mistune>=3.0,<4", "beautifulsoup4>=4.12,<5", "Pillow>=10,<13"],
    packages=find_namespace_packages(where="agent-harness", include=["cli_anything.*"]),
    package_dir={"": "agent-harness"},
    include_package_data=True,
    package_data={
        "cli_anything.mubu": ["README.md"],
        "cli_anything.mubu.skills": ["SKILL.md", "references/*.md"],
        "cli_anything.mubu.tests": ["TEST.md"],
    },
    entry_points={
        "console_scripts": [
            "mubu-cli=cli_anything.mubu.mubu_cli:entrypoint",
            "cli-anything-mubu=cli_anything.mubu.mubu_cli:entrypoint",
        ]
    },
)
