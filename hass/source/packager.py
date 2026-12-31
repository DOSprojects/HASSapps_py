"""Generate Home Assistant packages from plain config files."""

from __future__ import annotations

import argparse
import os
import warnings
from pathlib import Path

import yaml

SOURCE_ROOT = Path(__file__).parent
DEFAULT_OUTPUT = Path(__file__).parent.parent / "_packages"

_SIMPLE_ATTRIBUTES = {
  "input_boolean": {"icon", "initial"},
  "input_number": {"icon", "min", "max", "step", "initial", "mode", "unit_of_measurement"},
  "input_select": {"icon", "options", "initial"},
  "input_text": {"icon", "max", "pattern", "initial"},
  "input_datetime": {"icon", "has_date", "has_time", "initial"},
}
_TEMPLATE_ATTRIBUTES = {
  "icon",
  "unit_of_measurement",
  "device_class",
  "state_class",
  "suggested_display_precision",
}


def _simple_entities(entity_type, entity_list):
  """Convert simple Home Assistant entities to package data.

  Args:
          entity_type: Home Assistant entity domain.
          entity_list: Entity names and attribute mappings.

  Returns:
          Filtered entity mappings accepted by the entity domain.
  """
  result = {}
  allowed = _SIMPLE_ATTRIBUTES[entity_type]
  for name, attributes in entity_list.items():
    result[name] = {}
    for key, value in attributes.items():
      if key in allowed:
        result[name][key] = value
      else:
        warnings.warn(f"Unknown attribute {key} for entity {name}", stacklevel=3)
  return result


def _attribute_names(name, value):
  """Validate the attribute names of an ``attributes`` key.

  Args:
          name: Entity name, for the error message.
          value: Value of the ``attributes`` key.

  Returns:
          The attribute names.

  Raises:
          ValueError: The value is not a list of attribute names.
  """
  if not isinstance(value, list) or not all(isinstance(item, str) and item.isidentifier() for item in value):
    raise ValueError(f"attributes of {name} must be a list of attribute names, the app writes their values")
  return value


def _template_entities(entity_type, entity_list):
  """Convert sensor entities to Home Assistant template data.

  An ``attributes`` list names attributes that the app writes at runtime. The template reads them back from its own state,
  so a re-render keeps them instead of wiping them.

  Args:
          entity_type: Home Assistant template entity domain.
          entity_list: Entity names and attribute mappings.

  Returns:
          List of Home Assistant template entity definitions.
  """
  result = []
  for name, attributes in entity_list.items():
    elem = {
      "name": name,
      "unique_id": name,
      "state": f'{{{{ states("{entity_type}.{name}") if has_value("{entity_type}.{name}") else none }}}}',
    }
    for key, value in attributes.items():
      if key == "attributes":
        elem["attributes"] = {item: f'{{{{ state_attr("{entity_type}.{name}", "{item}") }}}}' for item in _attribute_names(name, value)}
      elif key in _TEMPLATE_ATTRIBUTES:
        elem[key] = value
      else:
        warnings.warn(f"Unknown attribute {key} for entity {name}", stacklevel=3)
    result.append(elem)
  return result


def generate_package(entities: dict, package_path=".", package_name=None) -> str:
  """Generate one Home Assistant YAML package from an entity map.

  Args:
          entities: Entity definitions grouped by Home Assistant domain.
          package_path: Directory receiving the generated package file.
          package_name: Package filename without the `.yaml` extension.

  Returns:
          Path of the generated YAML package file.
  """
  if not package_name:
    raise ValueError("package_name is required")
  os.makedirs(package_path, exist_ok=True)
  filename = os.path.join(package_path, f"{package_name}.yaml")
  package = {}
  template = []

  for entity_type, entity_list in entities.items():
    if entity_type in _SIMPLE_ATTRIBUTES:
      package[entity_type] = _simple_entities(entity_type, entity_list)
    elif entity_type in ("binary_sensor", "sensor"):
      template.append({entity_type: _template_entities(entity_type, entity_list)})
    else:
      raise ValueError(f"Unknown entity type: {entity_type}")

  if template:
    package["template"] = template
  with open(filename, "w", encoding="utf-8") as stream:
    yaml.safe_dump(package, stream, default_flow_style=False, sort_keys=False, allow_unicode=True)
  return filename


def _load_config(source_file: Path):
  """Load and validate one plain YAML package config.

  Args:
          source_file: YAML configuration file to load.

  Returns:
          Validated package configuration mapping.
  """
  with source_file.open(encoding="utf-8") as stream:
    config = yaml.safe_load(stream)
  if not isinstance(config, dict):
    raise ValueError(f"Expected YAML mapping in {source_file}")
  if not isinstance(config.get("entities"), dict):
    raise ValueError(f"Expected entities mapping in {source_file}")
  return config


def main() -> None:
  """Generate packages from all discovered configs or one selected config."""
  parser = argparse.ArgumentParser(description=__doc__)
  parser.add_argument("--source", type=Path, default=None)
  parser.add_argument("--output", type=Path, default=DEFAULT_OUTPUT)
  parser.add_argument("--name", default=None)
  args = parser.parse_args()
  source_files = [args.source.resolve()] if args.source else sorted(SOURCE_ROOT.glob("a_*/*.yaml"))
  if not source_files:
    raise ValueError(f"No packager config files found in {SOURCE_ROOT}")
  # Load all configs first so an invalid file cannot leave the output folder empty.
  configs = [_load_config(source_file) for source_file in source_files]
  output = args.output.resolve()
  if not args.source:
    for stale in output.glob("*.yaml"):
      stale.unlink()
  for config in configs:
    package_name = args.name or config.get("package_name")
    filename = generate_package(
      entities=config["entities"],
      package_path=output,
      package_name=package_name,
    )
    print(filename)


if __name__ == "__main__":
  main()
