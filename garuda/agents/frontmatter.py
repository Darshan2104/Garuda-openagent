"""Parse YAML frontmatter from markdown agent and skill files."""

import re
from typing import Any

import yaml

# The closing ``---`` may end the file: a file whose last line is the delimiter
# (no trailing newline) still has front matter. Empty front matter has no lines.
_FRONTMATTER_RE = re.compile(r"^---[ \t]*\r?\n(?:(.*?)\r?\n)?---[ \t]*(?:\r?\n|\Z)", re.DOTALL)

#: The most YAML aliases one definition (an agent file, its front matter or a
#: ``garuda.yaml``) may use; each alias can multiply what it expands to.
MAX_ALIASES = 64


class FrontmatterError(yaml.YAMLError):
    """Front matter was opened with ``---`` but cannot be read."""


class UnhashableKeyError(yaml.constructor.ConstructorError):
    """A list or mapping used as a mapping key; ``key_path`` names the mapping."""

    def __init__(self, key_path: str, kind: str, mark):
        self.key_path = key_path
        self.kind = kind
        self.line = mark.line + 1
        super().__init__(None, None, f"{key_path}: a key must be a scalar, not a {kind}", mark)


def alias_count(text: str) -> int:
    """How many aliases (``*name``) the YAML ``text`` uses; raises on invalid YAML."""
    return sum(isinstance(event, yaml.AliasEvent) for event in yaml.parse(text))


class _UniqueKeyLoader(yaml.SafeLoader):
    """A safe loader that refuses a mapping with the same key twice.

    Plain ``safe_load`` keeps the last value silently, so a profile that says
    ``permission_mode: readonly`` and later ``permission_mode: yolo`` would run
    with whichever came last and nobody would know.
    """

    def construct_document(self, node):
        self._garuda_root = node
        return super().construct_document(node)


def _key_path(root, target) -> str:
    """The dotted path of the mapping that holds ``target`` as a key, from ``root``."""
    seen: set[int] = set()
    stack = [(root, "")]
    while stack:
        node, path = stack.pop()
        if id(node) in seen:
            continue
        seen.add(id(node))
        if isinstance(node, yaml.MappingNode):
            for key_node, value_node in node.value:
                if key_node is target:
                    return path or "(top level)"
                name = key_node.value if isinstance(key_node, yaml.ScalarNode) else "?"
                stack.append((key_node, path))
                stack.append((value_node, f"{path}.{name}" if path else str(name)))
        elif isinstance(node, yaml.SequenceNode):
            stack.extend((item, f"{path}[{i}]") for i, item in enumerate(node.value))
    return "(unknown)"


def _construct_unique_mapping(loader, node, deep=False):
    seen = set()
    for key_node, _ in node.value:
        key = loader.construct_object(key_node, deep=deep)
        try:
            hash(key)
        except TypeError:
            # A list or mapping used as a key: Python cannot key a dict by it.
            raise UnhashableKeyError(_key_path(getattr(loader, "_garuda_root", node), key_node),
                                     type(key).__name__, key_node.start_mark) from None
        if key in seen:
            raise yaml.constructor.ConstructorError(
                None, None, f"duplicate key {key!r}", key_node.start_mark
            )
        seen.add(key)
    return loader.construct_mapping(node, deep=deep)


_UniqueKeyLoader.add_constructor(
    yaml.resolver.BaseResolver.DEFAULT_MAPPING_TAG, _construct_unique_mapping
)


def load_yaml_unique(text: str) -> Any:
    """``yaml.safe_load`` that raises on duplicate mapping keys."""
    return yaml.load(text, Loader=_UniqueKeyLoader)  # noqa: S506 - SafeLoader subclass


def split_frontmatter(text: str, *, strict: bool = False) -> tuple[str | None, str]:
    """``(raw front matter or None, body markdown)``; nothing is parsed.

    ``strict`` refuses a file whose first line opens front matter (``---``)
    without a closing ``---`` line (:class:`FrontmatterError`): its fields would
    otherwise be read as body text and every one of them silently dropped.
    """
    text = text.removeprefix("\ufeff")
    match = _FRONTMATTER_RE.match(text)
    if not match:
        if strict and text.partition("\n")[0].rstrip() == "---":
            raise FrontmatterError("front matter opened with '---' has no closing '---' line")
        return None, text.strip()
    return match.group(1) or "", text[match.end() :].strip()


def parse_frontmatter(text: str, *, unique_keys: bool = False) -> tuple[dict[str, Any], str]:
    """Return (frontmatter dict, body markdown) from a markdown file.

    ``unique_keys`` refuses duplicate keys and unclosed front matter; profiles
    use it, skills keep the lenient behavior.
    """
    raw, body = split_frontmatter(text, strict=unique_keys)
    if raw is None:
        return {}, body
    meta = load_yaml_unique(raw) if unique_keys else yaml.safe_load(raw)
    if meta is None or (not unique_keys and not meta):
        meta = {}
    return meta, body
