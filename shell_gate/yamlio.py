"""Reading and writing YAML 1.2, with ruamel.yaml's pure-Python safe loader."""
import io
from pathlib import Path
from typing import Any

from ruamel.yaml import YAML
from ruamel.yaml.error import YAMLError


class YamlError(ValueError):
    """A file that does not load as YAML."""


def _loader() -> YAML:
    """Return a safe YAML 1.2 loader and dumper that refuses duplicate keys.

    Returns:
        A new `YAML` object.
    """
    yaml = YAML(typ='safe', pure=True)
    yaml.version = (1, 2)
    yaml.allow_duplicate_keys = False
    return yaml


def loads(text: str | bytes) -> Any:
    """Load YAML 1.2 text, where only `true` and `false` are booleans.

    Args:
        text: The YAML document, as text or as UTF-8 bytes.

    Returns:
        The data: dicts, lists, text, numbers, booleans and None.

    Raises:
        YamlError: When the text is not UTF-8 or not valid YAML.
    """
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
    """Load a YAML file.

    Args:
        path: The file to read.

    Returns:
        The data: dicts, lists, text, numbers, booleans and None.

    Raises:
        OSError: When the file cannot be read.
        YamlError: When it is not UTF-8 or not valid YAML.
    """
    return loads(path.read_bytes())


def dumps(data: Any) -> str:
    """Write data as YAML.

    Args:
        data: The value to write, made of dicts, lists, text, numbers, booleans and None.

    Returns:
        The YAML text.
    """
    yaml = YAML(typ='safe', pure=True)
    yaml.default_flow_style = False
    stream = io.StringIO()
    yaml.dump(data, stream)
    return stream.getvalue()
