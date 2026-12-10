"""Reading and writing YAML 1.2, with ruamel.yaml's pure-Python safe loader."""
import io
from pathlib import Path
from typing import Any

from ruamel.yaml import YAML
from ruamel.yaml.error import YAMLError


class YamlError(ValueError):
    """A file that does not load as YAML."""


def _loader() -> YAML:
    yaml = YAML(typ='safe', pure=True)
    yaml.version = (1, 2)
    yaml.allow_duplicate_keys = False
    return yaml


def loads(text: str | bytes) -> Any:
    """Load YAML 1.2 text, where only `true` and `false` are booleans."""
    if isinstance(text, bytes):
        try:
            text = text.decode('utf-8')
        except UnicodeDecodeError as error:
            raise YamlError(f'not UTF-8: {error}') from error
    try:
        return _loader().load(text)
    except YAMLError as error:
        raise YamlError(' '.join(str(error).split())) from error


def load_file(path: Path) -> Any:
    """Load a YAML file."""
    return loads(path.read_bytes())


def dumps(data: Any) -> str:
    """Write data as YAML."""
    yaml = YAML(typ='safe', pure=True)
    yaml.default_flow_style = False
    stream = io.StringIO()
    yaml.dump(data, stream)
    return stream.getvalue()
