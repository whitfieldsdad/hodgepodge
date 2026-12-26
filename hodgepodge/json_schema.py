import contextlib
import functools

import click

from hodgepodge.concurrency import DEFAULT_MAX_THREADS, map_with_threads
from hodgepodge.constants import JSON_INDENT
from hodgepodge.dataframes import DEFAULT_BATCH_SIZE
from dataclasses import dataclass
import gzip
import json
import os
import signal
import subprocess
import tempfile
import hodgepodge.files
import hodgepodge.dataframes
import hodgepodge.iterators
from typing import Any, Iterable, Iterator, Optional, Set, Union
import networkx as nx
import polars as pl
import concurrent.futures
import genson
import logging
import yaml

from hodgepodge.json_encoder import JSONEncoder


DEFAULT_DOT_INDENT = 4

# Setting the DPI of an SVG file crops it, since Graphviz scales the drawing without scaling the `viewBox`
_GRAPHVIZ_OPTIONS = {
    'png': ['-Tpng', '-Gdpi=300'],
    'svg': ['-Tsvg'],
}

logger = logging.getLogger(__name__)


def get_keys_from_files(paths: Union[str, Iterable[str]]) -> Set[str]:
    """
    Extract all unique keys from the JSON schemas generated from the documents 
    stored in the specified files.

    The following input file formats and extensions are supported:

    - JSON (.json, .json.gz)
    - JSON Lines (JSONL) (.jsonl, .jsonl.gz)
    - YAML (.yaml, .yml, .yaml.gz, .yml.gz)
    - Parquet (.parquet)
    - CSV (.csv, .csv.gz)
    """
    if isinstance(paths, str):
        paths = [paths]
    
    schema = get_json_schema_from_files(paths)
    return set(get_keys_from_json_schema(schema))


def get_keys_from_json_schema(schema: dict[str, Any]) -> Iterator[str]:
    """
    Extract property paths from a JSON Schema, including nested objects, 
    arrays, and  `anyOf` branches.

    Array properties use `[]` notation (e.g. `users[].profile.name`).
    
    A property that is an array in some documents and another type in others 
    (e.g. `{"anyOf": [{"type": "string"}, {"type": "array"}]}`) 
    has a key for each form (e.g. `credit` and `credit[]`).
    """
    return iter(sorted(".".join(path) for path in _get_property_paths(schema)))


def _get_property_paths(schema: dict[str, Any]) -> Set[tuple[str, ...]]:
    """
    Get the path of each property in a JSON schema (e.g. `("users[]", "profile", "name")`). Unlike keys, it's always clear
    which properties are nested, even if there are dots in their names.
    """
    paths: set[tuple[str, ...]] = set()

    def walk(node: dict[str, Any], parent_keys: list[str]) -> None:
        # Values that can be one of several types (e.g. an object or null)
        for branch in node.get("anyOf", []):
            if isinstance(branch, dict):
                walk(branch, parent_keys)

        for key, value in node.get("properties", {}).items():
            branches = [(branch, _get_json_schema_node_types(branch)) for branch in _get_json_schema_node_branches(value)]

            # Nullable values (e.g. an array or null) only get keys for their non-null forms (e.g. `tags[]`)
            nullable = any(types - {'null'} for _, types in branches)
            for branch, types in branches:
                if nullable:
                    if types == {'null'}:
                        continue
                    types = types - {'null'}

                # Keys with array values (e.g. arrays of integers, arrays of objects)
                if 'array' in types:
                    path = parent_keys + [f"{key}[]"]
                    paths.add(tuple(path))

                    items = branch.get("items", {})
                    if isinstance(items, dict):
                        walk(items, path)

                # Keys with object values (e.g. objects representing files, processes, users, etc.) and scalar values
                # (i.e. strings, booleans, integers, etc.)
                if types != {'array'}:
                    path = parent_keys + [key]
                    paths.add(tuple(path))
                    if 'object' in types:
                        walk(branch, path)

    walk(schema, [])
    return paths


def _get_json_schema_node_branches(node: dict) -> list[dict]:
    """
    Get the alternatives for a value in a JSON schema (e.g. `{"anyOf": [{"type": "null"}, {"type": "object"}]}`).
    """
    return [branch for branch in node['anyOf'] if isinstance(branch, dict)] if 'anyOf' in node else [node]


def _get_json_schema_node_types(node: dict) -> Set[str]:
    """
    Get the types of a value in a JSON schema (e.g. `{"type": ["object", "null"]}`).
    """
    types = node.get('type', [])
    return {types} if isinstance(types, str) else set(types)


def get_json_schema(o: Any, json_encoder_cls: type = JSONEncoder) -> dict:
    """
    Generate a JSON schema from a JSON serializable object (e.g. a dictionary, dataclass, or scalar)
    """
    builder = genson.SchemaBuilder()
    data = json.loads(json.dumps(o, cls=json_encoder_cls))
    builder.add_object(data)
    return builder.to_schema()


# TODO
def get_json_schema_from_file(
        path: str,
        batch_size: int = DEFAULT_BATCH_SIZE,
        ignored_properties: Optional[Iterable[str]] = None) -> dict:
    """
    Generate a JSON schema from the documents in the specified input file.

    The following input file formats and extensions are supported:

    - JSON (.json, .json.gz)
    - JSON Lines (JSONL) (.jsonl, .jsonl.gz)
    - YAML (.yaml, .yml, .yaml.gz, .yml.gz)
    - Parquet (.parquet)
    - CSV (.csv, .csv.gz)

    JSON and YAML files can contain either a list of documents or a single document.

    Parquet and CSV files are read `batch_size` rows at a time, and JSONL files are read one line at a time, so these
    files can be larger than memory. JSON and YAML files are read into memory all at once.

    Any `ignored_properties` (e.g. `user.name`, `users[].name`) are left out of the schema.
    """
    if path.endswith(('.parquet', '.csv', '.csv.gz')):
        schema = get_json_schema_from_dataframes(hodgepodge.dataframes.iter_dataframe_partitions(path, batch_size=batch_size))
    
    elif path.endswith(('.jsonl', '.jsonl.gz')):
        schemas = []
        rows = _iter_jsonl_file(path)
        schemas = [
            get_json_schema_from_objects(c) for c in hodgepodge.iterators.iter_chunks(rows, batch_size)
        ]
        schema = merge_json_schemas(schemas)
        
    elif path.endswith(('.json', '.json.gz')):
        data = _read_json_file(path)
        schema = get_json_schema_from_objects(data if isinstance(data, list) else [data])
    
    elif path.endswith(('.yaml', '.yml', '.yaml.gz', '.yml.gz')):
        data = _read_yaml_file(path)
        schema = get_json_schema_from_objects(data if isinstance(data, list) else [data])
    
    else:
        raise ValueError(f'Unsupported file type (path: {path})')

    return _drop_properties_from_json_schema(schema, ignored_properties)


def is_json_like_file(path: str) -> bool:
    """
    Checks if the file is JSON-like (i.e. we can convert to JSON or JSONL)
    """
    extensions = {
        '.json', '.json.gz',
        '.jsonl', '.jsonl.gz',
        '.yaml', '.yml', '.yaml.gz', '.yml.gz',
        '.parquet',
        '.csv', '.csv.gz'
    }
    return any(path.endswith(ext) for ext in extensions)


def get_json_schema_from_objects(objects: Iterable[Any], ignored_properties: Optional[Iterable[str]] = None) -> dict:
    """
    Generate a JSON schema that describes each of the provided objects
    (e.g. a list of dictionaries).

    Only JSON types are supported
    (e.g. dates and timestamps must be converted to strings first).

    Any `ignored_properties` (e.g. `user.name`, `users[].name`) are left out of the schema.
    """
    builder = genson.SchemaBuilder()
    for o in objects:
        builder.add_object(o)
    return _drop_properties_from_json_schema(builder.to_schema(), ignored_properties)


def _drop_properties_from_json_schema(schema: dict, ignored_properties: Optional[Iterable[str]]) -> dict:
    """
    Copy a JSON schema without the specified properties or anything nested in them.

    Properties use the same notation as `get_keys_from_json_schema`, but the `[]` after array properties is optional
    (i.e. `tags` and `tags[]` both drop the `tags` property). Properties that aren't in the schema have no effect.
    """
    ignored = {key.replace('[]', '') for key in ignored_properties or ()}
    if not ignored:
        return schema

    def walk(node: Any, prefix: str) -> Any:
        if not isinstance(node, dict):
            return node

        node = dict(node)
        if 'anyOf' in node:
            node['anyOf'] = [walk(branch, prefix) for branch in node['anyOf']]
        if 'items' in node:
            node['items'] = walk(node['items'], prefix)
        if 'properties' in node:
            node['properties'] = {
                key: walk(value, f'{prefix}{key}.')
                for key, value in node['properties'].items() if prefix + key not in ignored
            }
        if 'required' in node:
            node['required'] = [key for key in node['required'] if prefix + key not in ignored]

        # Objects without any (required) properties don't have these keywords
        for keyword in ('properties', 'required'):
            if keyword in node and not node[keyword]:
                del node[keyword]
        return node

    return walk(schema, '')


def get_json_schema_from_dataframes(dfs: Iterable[pl.DataFrame]) -> dict:
    """
    Generate a JSON schema that describes each row of the provided dataframes (e.g. batches of rows from a file).
    """
    builder = genson.SchemaBuilder()
    for df in dfs:
        builder.add_schema(get_json_schema_from_dataframe(df))
    return builder.to_schema()


def get_json_schema_from_dataframe(df: pl.DataFrame) -> dict:
    """
    Generate a JSON schema that describes each row of the provided dataframe.

    The result is the same as `get_json_schema_from_objects(df.to_dicts())`, but rows aren't converted into
    dictionaries. Every row has the same keys, so each column's schema is generated separately. A column of scalars
    (e.g. strings or numbers) has the same JSON type in every row, so its schema only depends on its dtype and whether it
    has nulls. Only columns with nested values (e.g. structs or lists) are read value by value.
    """
    builder = genson.SchemaBuilder()
    if df.height == 0:
        return builder.to_schema()

    properties = {series.name: _get_json_schema_from_series(series) for series in df.iter_columns()}
    builder.add_schema({'type': 'object', 'properties': properties, 'required': df.columns})
    return builder.to_schema()


def _get_json_schema_from_series(series: pl.Series) -> dict:
    builder = genson.SchemaBuilder(schema_uri=None)
    json_type = _get_scalar_json_type(series.dtype)
    if json_type is None:
        for value in series.to_list():
            builder.add_object(value)
        return builder.to_schema()

    null_count = series.null_count()
    if null_count < series.len():
        builder.add_schema({'type': json_type})
    if null_count > 0:
        builder.add_schema({'type': 'null'})
    return builder.to_schema()


def _get_scalar_json_type(dtype: pl.DataType) -> Optional[str]:
    """
    Get the JSON type of every non-null value in a column of the specified dtype, or `None` if values of the dtype can
    have different JSON types (e.g. structs, lists) or aren't JSON types (e.g. dates, decimals).
    """
    if dtype in (pl.String, pl.Categorical, pl.Enum):
        return 'string'
    if dtype == pl.Boolean:
        return 'boolean'
    if dtype.is_integer():
        return 'integer'
    if dtype.is_float():
        return 'number'
    return None


def get_json_schema_from_files(
        paths: Union[str, Iterable[str]],
        max_workers: Optional[int] = DEFAULT_MAX_THREADS,
        ignored_properties: Optional[Iterable[str]] = None) -> dict:
    """
    Generate a JSON schema using data from multiple files.

    The following input file formats and extensions are supported:

    - JSON (.json, .json.gz)
    - JSON Lines (JSONL) (.jsonl, .jsonl.gz)
    - YAML (.yaml, .yml, .yaml.gz, .yml.gz)
    - Parquet (.parquet)
    - CSV (.csv, .csv.gz)

    A `ValueError` is raised if any of the files have an unsupported type.

    Any `ignored_properties` (e.g. `user.name`, `users[].name`) are left out of the schema.
    """
    if isinstance(paths, str):
        paths = [paths]

    with concurrent.futures.ThreadPoolExecutor(max_workers=max_workers) as executor:
        schemas = list(executor.map(get_json_schema_from_file, paths))

    schema = merge_json_schemas(schemas)
    return _drop_properties_from_json_schema(schema, ignored_properties)


def _open_text_file_for_reading(path: str, encoding: str = 'utf-8'):
    if path.endswith('.gz'):
        return gzip.open(path, 'rt', encoding=encoding)
    return open(path, 'r', encoding=encoding)


def _open_text_file_for_writing(path: str, encoding: str = 'utf-8'):
    if path.endswith('.gz'):
        return gzip.open(path, 'wt', encoding=encoding)
    return open(path, 'w', encoding=encoding)


def _read_json_file(path: str) -> Any:
    with _open_text_file_for_reading(path) as f:
        return json.load(f)


def _iter_jsonl_file(path: str) -> Iterator[Any]:
    with _open_text_file_for_reading(path) as f:
        for line in f:
            if line.strip():
                yield json.loads(line)


def _read_yaml_file(path: str) -> Any:
    with _open_text_file_for_reading(path) as f:
        data = yaml.safe_load(f)

    # YAML parses unquoted dates and timestamps into `datetime` objects (which aren't valid JSON types)
    return json.loads(json.dumps(data, cls=JSONEncoder))


def to_json_file(
        o: Any, 
        path: str,
        encoding: str = 'utf-8',
        json_encoder_cls: type[JSONEncoder] = JSONEncoder, 
        indent: Optional[int] = None):
    """
    Save the provided object to a JSON file while automatically serializing the 
    object using the specified JSON encoder class.
    """
    with _open_text_file_for_writing(path, encoding=encoding) as f:
        json.dump(o, f, cls=json_encoder_cls, indent=indent)


def merge_json_schemas(schemas: Iterable[dict]) -> dict:
    """
    Merge the provided JSON schemas into a single unified schema.
    """
    schemas = tuple(schemas)
    n = len(schemas)
    if n == 0:
        raise ValueError("No JSON schemas provided")
    elif n == 1:
        return next(iter(schemas))

    builder = genson.SchemaBuilder()
    for schema in schemas:
        builder.add_schema(schema)
    return builder.to_schema()


# TODO: improve documentation
def json_schema_to_nx_digraph(schema: dict) -> nx.DiGraph:
    """
    Generate a directed acyclic graph from the provided JSON schema.
    """
    g = nx.DiGraph()
    for parts in sorted(_get_property_paths(schema), key='.'.join):
        # Escape dots in property names, so that each property has its own node
        names = [part.replace('\\', '\\\\').replace('.', '\\.') for part in parts]
        for i in range(len(parts)):
            node = '.'.join(names[:i + 1])
            if node not in g:
                g.add_node(node, label=parts[i])

            if i > 0:
                parent_node = '.'.join(names[:i])
                g.add_edge(parent_node, node)

    return g


@dataclass(frozen=True)
class JSONSchemaGraphConfig:
    """
    Configuration options for visualizing JSON schemas as graphs
    """
    vertical_spacing: float = 1
    horizontal_spacing: float = 0.25


# TODO: add support for customizing node color, edge color
# TODO: add edge weight colouring (e.g. to show how often a key was present)
def json_schema_to_dot(
        schema: dict, 
        config: Optional[JSONSchemaGraphConfig] = None, 
        indent: int = DEFAULT_DOT_INDENT) -> str:
    """
    Convert a JSON schema into a Graphviz DOT string.
    """
    config = config or JSONSchemaGraphConfig()
    g = json_schema_to_nx_digraph(schema)

    # Build the DOT file line-by-line
    sep = ' ' * indent
    lines = [
        'digraph G {',
        f'{sep}rankdir=LR;',
        f'{sep}splines=polyline;',
        f'{sep}ranksep=0.75;',
        f'{sep}nodesep=0.15;',        
        f'{sep}node [shape=box];',
        f'{sep}edge [color=blue, arrowhead=vee, headport=w, tailport=e];',
        '',
    ]

    # Perform a topological sort to ensure parent nodes are added before child nodes
    for node in nx.topological_sort(g):
        lines.append(f'{sep}{_quote_dot_string(node)} [label={_quote_dot_string(g.nodes[node]["label"])}];')
            
    # Add edges
    lines.append('')
    for source, target in g.edges():
        lines.append(f'{sep}{_quote_dot_string(source)} -> {_quote_dot_string(target)};')
    lines.append('')

    lines.append('}')
    return "\n".join(lines)


def _quote_dot_string(value: str) -> str:
    """
    Quote and escape a value for use as a DOT identifier or attribute value.
    """
    value = value.replace('\\', '\\\\').replace('"', '\\"').replace('\n', '\\n')
    return f'"{value}"'


def json_schema_to_dot_file(schema: dict, output_file: str, indent: int = DEFAULT_DOT_INDENT):
    """
    Save the provided JSON schema as a Graphviz DOT file.
    """
    dot = json_schema_to_dot(schema, indent=indent)
    with open(output_file, 'w') as f:
        f.write(dot)


def json_schema_to_image_file(schema: dict, output_file: str, indent: int = DEFAULT_DOT_INDENT):
    """
    Save the provided JSON schema as an image file (PNG or SVG).

    Supported output formats:

    - PNG
    - SVG
    """
    output_filename = os.path.basename(output_file)
    output_format = output_filename.split('.')[-1]
    if output_format not in ['png', 'svg']:
        raise ValueError(f"Unsupported output format: {output_format}")

    dot = json_schema_to_dot(schema, indent=indent)
    with tempfile.NamedTemporaryFile() as fp:
        fp.write(dot.encode())
        fp.flush()

        # If interrupted (e.g. CTRL+C), Graphviz renders the image again and writes it to stdout despite `-o`
        subprocess.run(
            ['dot', *_GRAPHVIZ_OPTIONS[output_format], fp.name, '-o', output_file],
            stdout=subprocess.DEVNULL,
            check=True,
        )


def json_schema_to_image(schema: dict, output_format: str, indent: int = DEFAULT_DOT_INDENT) -> bytes:
    """
    Convert the provided JSON schema into an image in the specified format and return it as bytes.

    Supported output formats: 

    - PNG
    - SVG
    """
    if output_format not in ['png', 'svg']:
        raise ValueError(f"Unsupported output format: {output_format}")

    dot = json_schema_to_dot(schema, indent=indent)
    with tempfile.NamedTemporaryFile() as fp:
        fp.write(dot.encode())
        fp.flush()
        p = subprocess.run(['dot', *_GRAPHVIZ_OPTIONS[output_format], fp.name], capture_output=True, check=True)
        return p.stdout


def json_schema_file_to_dot_file(input_file: str, output_file: str, indent: int = DEFAULT_DOT_INDENT):
    """
    Convert a JSON schema file into a Graphviz DOT file.
    """
    schema = _read_json_file(input_file)
    json_schema_to_dot_file(schema, output_file, indent=indent)


def json_schema_file_to_image_file(input_file: str, output_file: str, indent: int = DEFAULT_DOT_INDENT):
    """
    Convert a JSON schema file into an image file (PNG or SVG).
    """
    schema = _read_json_file(input_file)
    json_schema_to_image_file(schema, output_file, indent=indent)


@click.group()
def _main():
    """
    Generate JSON schemas
    """

@_main.command('generate')
@click.option('--input-path', '-i', 'input_paths', multiple=True, help='File, directory, or glob pattern (quote globs to stop the shell from expanding them)')
@click.option('-p', '--filename-pattern', 'filename_patterns', multiple=True)
@click.option('-x', '--exclude-filename-pattern', 'exclude_filename_patterns', multiple=True)
@click.option('--generate-all', is_flag=True, default=False)
@click.option('--generate-json-schema-file', is_flag=True, default=False)
@click.option('--generate-dot-file', is_flag=True, default=False)
@click.option('--generate-png-file', is_flag=True, default=False)
@click.option('--generate-svg-file', is_flag=True, default=False)
@click.option('--max-threads', type=click.IntRange(min=1), default=DEFAULT_MAX_THREADS, show_default=True, help='Maximum number of files to process at once (lower values use less memory)')
@click.option('--overwrite/--no-overwrite', default=True, show_default=True, help='Regenerate output files that already exist, or skip them')
def _generate_json_schema_views(
    input_paths: list[str], 
    filename_patterns: list[str],
    exclude_filename_patterns: list[str],
    generate_all: bool,
    generate_json_schema_file: bool, 
    generate_dot_file: bool, 
    generate_png_file: bool, 
    generate_svg_file: bool,
    max_threads: int,
    overwrite: bool):
    """
    Generate and visualize the structure of any JSON-like file (e.g. JSON, JSONL, YAML, CSV, Parquet)
    """
    if generate_all:
        generate_json_schema_file = True
        generate_dot_file = True
        generate_png_file = True
        generate_svg_file = True

    elif not any((generate_json_schema_file, generate_dot_file, generate_png_file, generate_svg_file)):
        generate_json_schema_file = True

    input_files = sorted(hodgepodge.files.iter_file_paths(
        input_paths,
        filename_patterns=filename_patterns,
        excluded_filename_patterns=exclude_filename_patterns,
        include_files=True,
        include_directories=False,
    ))
    input_files = [f for f in input_files if is_json_like_file(f)]
    input_files = [f for f in input_files if '.json-schema.json' not in f]
    if not input_files:
        raise click.ClickException(f"No matching files found for: {', '.join(input_paths) or '(no input paths provided)'}")

    failed = 0
    f = functools.partial(
        generate_json_schema_views_of_file,
        generate_all=generate_all,
        generate_json_schema_file=generate_json_schema_file,
        generate_dot_file=generate_dot_file,
        generate_png_file=generate_png_file,
        generate_svg_file=generate_svg_file,
        overwrite=overwrite,
    )
    with _exit_immediately_on_ctrl_c():
        for result in map_with_threads(f, input_files, max_threads=max_threads):
            if result.error:
                failed += 1
                click.echo(f'Failed to generate JSON schema views for {result.item} - {result.error}', err=True)

    if failed:
        raise click.ClickException(f'Failed to process {failed} of {len(input_files)} files')


@contextlib.contextmanager
def _exit_immediately_on_ctrl_c() -> Iterator[None]:
    """
    Let the operating system kill the process on CTRL+C, including any running threads.

    Python threads can't be cancelled, and `KeyboardInterrupt` is only raised once the main thread gets the GIL, which
    can take a long time while worker threads are parsing large files.
    """
    # Leave SIGINT alone if it's ignored (e.g. background jobs) or has a custom handler
    if signal.getsignal(signal.SIGINT) is not signal.default_int_handler:
        yield
        return

    signal.signal(signal.SIGINT, signal.SIG_DFL)
    try:
        yield
    finally:
        signal.signal(signal.SIGINT, signal.default_int_handler)


@contextlib.contextmanager
def _remove_file_on_failure(path: str) -> Iterator[None]:
    """
    Remove a file if it couldn't be written, so that it isn't mistaken for a complete file.
    """
    try:
        yield
    except BaseException:
        with contextlib.suppress(FileNotFoundError):
            os.remove(path)
        raise


def generate_json_schema_views_of_file(
        input_file: str,
        generate_all: bool = False,
        generate_json_schema_file: bool = False,
        generate_dot_file: bool = False,
        generate_png_file: bool = False,
        generate_svg_file: bool = False,
        overwrite: bool = True,
        quiet: bool = False) -> list[str]:
    """
    Write the JSON schema of a JSON-like file, and graph views of it, next to the input file.

    Output files that already exist are skipped unless `overwrite` is set. Returns the paths of the files written.
    """
    if generate_all:
        generate_json_schema_file = True
        generate_dot_file = True
        generate_png_file = True
        generate_svg_file = True

    echo = (lambda message: None) if quiet else click.echo
    written = []

    json_schema_path = input_file + '.json-schema.json'
    dot_path = input_file + '.json-schema.dot'
    png_path = input_file + '.json-schema.dot.png'
    svg_path = input_file + '.json-schema.dot.svg'

    def should_write(enabled: bool, path: str) -> bool:
        if enabled and not overwrite and os.path.exists(path):
            echo(f"Skipping existing file: {path}")
            return False
        return enabled

    generate_json_schema_file = should_write(generate_json_schema_file, json_schema_path)
    generate_dot_file = should_write(generate_dot_file, dot_path)
    generate_png_file = should_write(generate_png_file, png_path)
    generate_svg_file = should_write(generate_svg_file, svg_path)

    # Avoid parsing the input file if there's nothing to write
    if not any((generate_json_schema_file, generate_dot_file, generate_png_file, generate_svg_file)):
        return written

    echo(f'Generating JSON schema from `{input_file}`')
    schema = get_json_schema_from_file(input_file)

    # Write the JSON schema to a file
    if generate_json_schema_file:
        echo(f"Writing JSON schema to: {json_schema_path}")
        with _remove_file_on_failure(json_schema_path):
            with open(json_schema_path, 'w') as f:
                json.dump(schema, f, indent=JSON_INDENT)
        written.append(json_schema_path)

    # Write the JSON schema to a DOT file
    if generate_dot_file:
        echo(f"Writing graph view of JSON schema to DOT file: {dot_path}")
        with _remove_file_on_failure(dot_path):
            json_schema_to_dot_file(schema, dot_path)
        written.append(dot_path)

    # Write the JSON schema to a PNG file
    if generate_png_file:
        echo(f"Writing graph view of JSON schema to PNG file: {png_path}")
        with _remove_file_on_failure(png_path):
            json_schema_to_image_file(schema, png_path)
        written.append(png_path)

    # Write the JSON schema to a SVG file
    if generate_svg_file:
        echo(f"Writing graph view of JSON schema to SVG file: {svg_path}")
        with _remove_file_on_failure(svg_path):
            json_schema_to_image_file(schema, svg_path)
        written.append(svg_path)

    return written


if __name__ == "__main__":
    _main()
