"""Keep the top-level examples namespace limited to the files in pyproject.toml."""

from setuptools import setup
from setuptools.command.build_py import build_py


class BuildPy(build_py):
    def find_package_modules(self, package, package_dir):
        # Direct wheel builds also discover Python modules outside MANIFEST.in.
        if package == "examples":
            return []
        return super().find_package_modules(package, package_dir)


setup(cmdclass={"build_py": BuildPy})
