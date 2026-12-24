import re
from pathlib import Path

from setuptools import find_packages, setup


HERE = Path(__file__).resolve().parent


def requirements(name: str = "requirements-syrax.txt") -> list:
    """The requirement lines of `name` and of every file it includes with `-r`, comments removed, in file order.

    Audit 2026-12-24: this file carried a list of its own that had fallen behind the requirements files (pydantic
    ~=2.10.4 against >=2.11, pillow <11 against >=12.3). There is one source now: requirements-syrax.txt, which
    includes requirements.txt, is what the launcher installs and what the tests check (test_declared_deps.py), and
    this file reads it. Nothing installs SYRAX through setup.py today: `python syrax.py` is the way in."""
    out = []
    for raw in (HERE / name).read_text(encoding="utf-8").splitlines():
        line = re.split(r"\s+#|^#", raw, maxsplit=1)[0].strip()
        if line.startswith("-r"):
            out.extend(requirements(line[2:].strip()))
        elif line:
            out.append(line)
    return out


long_description = "SYRAX agent engine."

if __name__ == "__main__":
    setup(
        name="syrax",
        version="0.1.0",
        description="A versatile agent that can solve various tasks using multiple tools",
        long_description=long_description,
        long_description_content_type="text/markdown",
        url="https://github.com/saimunprince/son-of-ultron",
        packages=find_packages(),
        install_requires=requirements(),
        classifiers=[
            "Programming Language :: Python :: 3",
            "Programming Language :: Python :: 3.12",
            "License :: OSI Approved :: MIT License",
            "Operating System :: OS Independent",
        ],
        python_requires=">=3.12",
        entry_points={
            "console_scripts": [
                # audit 2026-12-24: this named main:main, the engine's old prompt loop (a coroutine, and a module
                # this package does not ship); the SYRAX core starts here
                "syrax=syrax.server:main",
            ],
        },
    )
