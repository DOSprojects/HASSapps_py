# Configuration file for the Sphinx documentation builder.

from __future__ import annotations

import sys
from datetime import datetime
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parents[2]

# Enable autodoc imports for the framework (base/), the project apps and the project modules.
sys.path.insert(0, str(PROJECT_ROOT / "base"))
sys.path.insert(0, str(PROJECT_ROOT / "project" / "apps"))
sys.path.insert(0, str(PROJECT_ROOT / "project" / "modules"))

project = "HASSapps_PY"
author = "DOSprojects"
copyright = f"{datetime.now():%Y}, {author}"
release = "0.1.0"

extensions = [
  "sphinx.ext.autodoc",
  "sphinx.ext.autosummary",
  "sphinx.ext.napoleon",
  "sphinx.ext.viewcode",
  "sphinx.ext.todo",
  "myst_parser",
]

templates_path = ["_templates"]
exclude_patterns = ["_build", "Thumbs.db", ".DS_Store"]

language = "en"

html_theme = "sphinx_rtd_theme"
html_theme_options = {"navigation_depth": 4, "collapse_navigation": False}
html_static_path = ["_static"]
html_css_files = ["custom.css"]

source_suffix = {
  ".rst": "restructuredtext",
  ".md": "markdown",
}

myst_heading_anchors = 3

# Pages for the API reference are generated at build time from the docstrings, so they cannot go stale.
autosummary_generate = True
autosummary_generate_overwrite = True

# Private names (leading underscore) are documented too, like in the Julia reference.
autodoc_default_options = {
  "members": True,
  "undoc-members": True,
  "private-members": True,
  "show-inheritance": True,
}

autodoc_member_order = "bysource"
napoleon_google_docstring = True
napoleon_numpy_docstring = True
napoleon_use_ivar = True
todo_include_todos = True

# Package re-exports create duplicate cross-reference targets (core.App and core.app.App).
suppress_warnings = ["ref.python"]
