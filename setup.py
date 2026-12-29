from pathlib import Path

from setuptools import find_namespace_packages, setup

setup(
    name="firmaos-saas-cli",
    version="1.5.0",
    url="https://github.com/bbpropulse/firmaos-saas-cli",
    project_urls={
        "Downloads": "https://github.com/bbpropulse/firmaos-saas-cli/releases",
        "Issues": "https://github.com/bbpropulse/firmaos-saas-cli/issues",
    },
    classifiers=[
        "Environment :: Console",
        "Programming Language :: Python :: 3",
        "Operating System :: MacOS",
        "Operating System :: Microsoft :: Windows",
        "Operating System :: POSIX :: Linux",
    ],
    description="Cliente de terminal do FirmaOS SaaS com OAuth, MCP e operações do escritório",
    long_description=Path(__file__)
    .with_name("README.md")
    .read_text(encoding="utf-8")
    .replace("](docs/", "](https://github.com/bbpropulse/firmaos-saas-cli/blob/main/docs/")
    .replace("](src/", "](https://github.com/bbpropulse/firmaos-saas-cli/blob/main/src/"),
    long_description_content_type="text/markdown",
    python_requires=">=3.11",
    package_dir={"": "src"},
    packages=find_namespace_packages(where="src", include=["cli_anything.*"]),
    package_data={"cli_anything.firmaos": ["skills/*.md", "*.json.gz"]},
    license_files=["LICENSE", "CLI-ANYTHING-LICENSE", "NOTICE"],
    install_requires=[
        "click>=8.2,<9",
        "httpx>=0.27,<1",
        "jsonschema>=4.21,<5",
        "filelock>=3.16,<4",
        "keyring>=25,<27",
        "prompt-toolkit>=3.0,<4",
        "rich>=13,<16",
        "Pillow>=11.3",
        "tzdata>=2024.1",
        "pywin32>=308; sys_platform == 'win32'",
    ],
    extras_require={"test": ["pytest>=8", "pytest-httpx>=0.33", "ruff>=0.11"]},
    entry_points={
        "console_scripts": [
            name + "=cli_anything.firmaos.firmaos_cli:main"
            for name in ("firmaos", "firmaos-saas-cli", "firmaos-saas", "cli-anything-firmaos")
        ]
    },
)
