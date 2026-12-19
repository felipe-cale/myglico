"""Copy the shared Python source into this project's serverless bundle."""

from pathlib import Path
import shutil


root = Path(__file__).resolve().parent
shutil.copytree(
    root.parents[1] / "app", root / "app", dirs_exist_ok=True,
    ignore=shutil.ignore_patterns("__pycache__", "*.pyc"),
)
(root / "public").mkdir(exist_ok=True)
