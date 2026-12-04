import gzip
import json
from typing import Iterator, Optional, TextIO

import polars as pl
import pyarrow as pa
import pyarrow.parquet as pq
import yaml

from hodgepodge.json_encoder import JSONEncoder
from hodgepodge.constants import CSV, JSON, JSONL, PARQUET, GZIP, YAML, FILE_EXTENSIONS_TO_FILE_TYPES
import hodgepodge.files

DEFAULT_BATCH_SIZE = 1_000_000


def iter_dataframe_partitions(
        path: str,
        file_type: Optional[str] = None,
        batch_size: int = DEFAULT_BATCH_SIZE) -> Iterator[pl.DataFrame]:
    """
    Read a Parquet, CSV, or JSONL file as a series of dataframes with up to `batch_size` rows each.

    Unlike `read_dataframe`, the whole file is never loaded into memory at once, so this works with files that are larger
    than memory. Each dataframe is the same as the matching rows of the dataframe returned by `read_dataframe` (e.g.
    Parquet dates and timestamps are converted to strings).

    If no file type is specified it will be inferred from the file extension.
    """
    if not file_type:
        file_type, _ = hodgepodge.files.get_file_and_compression_type_from_path(path)
        if not file_type:
            raise ValueError(f'Could not infer file type from path: {path}')

    if file_type == PARQUET:
        arrow_schema = pq.read_schema(path)
        for df in pl.scan_parquet(path).collect_batches(chunk_size=batch_size):
            yield convert_parquet_logical_types_to_strings(df, arrow_schema)
    elif file_type == CSV:
        yield from pl.scan_csv(path, infer_schema_length=None).collect_batches(chunk_size=batch_size)
    elif file_type == JSONL:
        yield from pl.scan_ndjson(path, infer_schema_length=None).collect_batches(chunk_size=batch_size)
    else:
        raise ValueError(f'Unsupported file type {file_type} (path: {path})')


def read_dataframe(path: str, file_type: Optional[str] = None) -> pl.DataFrame:
    """
    Read a dataframe from a file.

    If no file type or compression type is specified it will be inferred from the file extension.
    """
    if not file_type:
        file_type, compression_type = hodgepodge.files.get_file_and_compression_type_from_path(path)
        if not file_type:
            raise ValueError(f'Could not infer file type from path: {path}')
    else:
        compression_type = None

    if file_type == CSV:
        df = pl.read_csv(path, infer_schema_length=None)
    elif file_type == JSON:
        df = pl.read_json(path, infer_schema_length=None)
    elif file_type == JSONL:
        df = pl.read_ndjson(path, infer_schema_length=None)
    elif file_type == PARQUET:
        df = pl.read_parquet(path)
        df = convert_parquet_logical_types_to_strings(df, pq.read_schema(path))
    elif file_type == YAML:
        with _open_text_file(path, 'r', compression_type) as f:
            data = yaml.safe_load(f)

        # YAML parses unquoted dates and timestamps into `datetime` objects, so convert them to strings like the other
        # file types
        data = json.loads(json.dumps(data, cls=JSONEncoder))
        df = pl.DataFrame(data)
    else:
        raise ValueError(f'Unsupported file type {file_type} (path: {path})')
    return df


def write_dataframe(
        df: pl.DataFrame, 
        path: str, 
        file_type: Optional[str] = None, 
        compression_type: Optional[str] = None) -> None:
    """
    Write a dataframe to a file.

    If no file type or compression type is specified it will be inferred from the file extension.
    """
    if not file_type:
        file_type, compression_type = hodgepodge.files.get_file_and_compression_type_from_path(path)
        if not file_type:
            raise ValueError(f'Could not infer file type from path: {path}')
    
    if file_type == CSV and not compression_type:
        df.write_csv(path)
    elif file_type == CSV and compression_type == GZIP:
        df.write_csv(path, compression=compression_type)
    elif file_type == JSON and not compression_type:
        df.write_json(path)
    elif file_type == JSON and compression_type == GZIP:
        rows = df.to_dicts()
        blob = json.dumps(rows, indent=4, sort_keys=True, cls=JSONEncoder).encode('utf-8')
        with gzip.open(path, 'wt', encoding='utf-8') as f:
            f.write(blob.decode('utf-8'))
    elif file_type == JSONL and not compression_type:
        df.write_ndjson(path)
    elif file_type == JSONL and compression_type == GZIP:
        df.write_ndjson(path, compression=compression_type)
    elif file_type == PARQUET:
        df.write_parquet(path)
    elif file_type == YAML and compression_type in (None, GZIP):
        rows = df.to_dicts()
        with _open_text_file(path, 'w', compression_type) as f:
            yaml.dump(rows, f)
    else:
        raise ValueError(f'Unsupported file and compression type combo (file type: {file_type}, compression type: {compression_type}, path: {path})')


def _open_text_file(path: str, mode: str, compression_type: Optional[str] = None) -> TextIO:
    if compression_type == GZIP:
        return gzip.open(path, mode + 't', encoding='utf-8')
    elif compression_type is None:
        return open(path, mode, encoding='utf-8')
    raise ValueError(f'Unsupported compression type {compression_type} (path: {path})')


def convert_parquet_logical_types_to_strings(df: pl.DataFrame, schema: pa.Schema) -> pl.DataFrame:
    """
    Convert columns with UUID, JSON, date, timestamp, and time logical types to strings.

    Parquet stores UUID and JSON values as binary values with a logical type annotation, and DuckDB writes `UUID` and
    `JSON` columns this way. Polars has neither type, so it returns `bytes`. Polars reads dates, timestamps, and times as
    `datetime` objects, which aren't JSON-serializable. The Arrow schema of the file says which columns (including values
    nested in structs, lists, and maps) have these types:

    - UUIDs become canonical UUID strings (e.g. `134c704f-9b21-4f2e-91b3-4a467353bcc0`)
    - JSON values become JSON text (e.g. `{"engine": "Vulnogram 0.1.0-dev"}`)
    - Dates become ISO 8601 strings (e.g. `2026-01-01`)
    - Timestamps become ISO 8601 strings (e.g. `2026-01-01T06:00:00`, or `2026-01-01T06:00:00+00:00` with a time zone)
    - Times become ISO 8601 strings (e.g. `06:00:00`)
    """
    exprs = []
    for field in schema:
        if field.name in df.columns and _needs_conversion(field.type):
            expr = _to_string_expr(pl.col(field.name), field.type, df.schema[field.name])
            exprs.append(expr.alias(field.name))
    return df.with_columns(exprs) if exprs else df


def _is_extension_type(dtype: pa.DataType, name: str) -> bool:
    return isinstance(dtype, pa.BaseExtensionType) and dtype.extension_name == name


def _is_uuid_type(dtype: pa.DataType) -> bool:
    return _is_extension_type(dtype, 'arrow.uuid')


def _is_json_type(dtype: pa.DataType) -> bool:
    return _is_extension_type(dtype, 'arrow.json')


def _is_date_type(dtype: pa.DataType) -> bool:
    return pa.types.is_date(dtype)


def _is_timestamp_type(dtype: pa.DataType) -> bool:
    return pa.types.is_timestamp(dtype)


def _is_time_type(dtype: pa.DataType) -> bool:
    return pa.types.is_time(dtype)


def _is_list_type(dtype: pa.DataType) -> bool:
    return pa.types.is_list(dtype) or pa.types.is_large_list(dtype) or pa.types.is_fixed_size_list(dtype)


def _needs_conversion(dtype: pa.DataType) -> bool:
    if _is_uuid_type(dtype) or _is_json_type(dtype) or _is_date_type(dtype) or _is_timestamp_type(dtype) or \
            _is_time_type(dtype):
        return True
    if pa.types.is_struct(dtype):
        return any(_needs_conversion(dtype.field(i).type) for i in range(dtype.num_fields))
    if _is_list_type(dtype):
        return _needs_conversion(dtype.value_type)
    if pa.types.is_map(dtype):
        return _needs_conversion(dtype.key_type) or _needs_conversion(dtype.item_type)
    return False


def _to_string_expr(expr: pl.Expr, dtype: pa.DataType, pl_dtype: pl.DataType) -> pl.Expr:
    """
    Build an expression that converts the UUID, JSON, date, timestamp, and time values in `expr` to strings.

    `dtype` is the column's Arrow type and `pl_dtype` is its type in Polars. Polars reads UUID and JSON values as
    `Binary`, or as an `Extension` type when the file includes Arrow schema metadata (e.g. files written by pyarrow).
    Dates (`datetime.date`) are read as `Date` and become ISO 8601 strings (e.g. `2026-01-01`). Timestamps
    (`datetime.datetime`) and times (`datetime.time`) become ISO 8601 strings too, with fractional seconds only when
    they're non-zero and a UTC offset only when the timestamp has a time zone.
    """
    if isinstance(pl_dtype, pl.BaseExtension) and (_is_uuid_type(dtype) or _is_json_type(dtype)):
        expr = expr.ext.storage()

    if _is_uuid_type(dtype):
        h = expr.bin.encode('hex')
        return pl.concat_str([
            h.str.slice(0, 8), h.str.slice(8, 4), h.str.slice(12, 4), h.str.slice(16, 4), h.str.slice(20, 12),
        ], separator='-')
    if _is_json_type(dtype):
        # JSON is UTF-8 text, so the bytes can be cast as-is (a no-op if Polars already read it as a string)
        return expr.cast(pl.String)
    if _is_date_type(dtype):
        return expr.dt.strftime('%Y-%m-%d')
    if _is_timestamp_type(dtype):
        fmt = '%Y-%m-%dT%H:%M:%S%.f%:z' if dtype.tz else '%Y-%m-%dT%H:%M:%S%.f'
        return expr.dt.strftime(fmt)
    if _is_time_type(dtype):
        return expr.dt.strftime('%H:%M:%S%.f')
    if pa.types.is_struct(dtype):
        pl_fields = {f.name: f.dtype for f in pl_dtype.fields}
        fields = []
        for i in range(dtype.num_fields):
            child = dtype.field(i)
            field_expr = expr.struct.field(child.name)
            if _needs_conversion(child.type):
                field_expr = _to_string_expr(field_expr, child.type, pl_fields[child.name])
            fields.append(field_expr.alias(child.name))
        # Rebuilding a struct turns null structs into structs of nulls, so carry the nulls over
        return pl.when(expr.is_null()).then(None).otherwise(pl.struct(fields))
    if _is_list_type(dtype):
        # Polars reads fixed-size lists as `Array` (or as `List` when the file has no Arrow schema metadata)
        element_expr = _to_string_expr(pl.element(), dtype.value_type, pl_dtype.inner)
        return expr.arr.eval(element_expr) if isinstance(pl_dtype, pl.Array) else expr.list.eval(element_expr)
    if pa.types.is_map(dtype):
        # Convert the map's entries (a list of key-value structs), then rebuild the map
        entry_type = pa.struct([pa.field('key', dtype.key_type), pa.field('value', dtype.item_type)])
        entry_pl_dtype = pl.Struct({'key': pl_dtype.key, 'value': pl_dtype.value})
        entries = expr.map.entries().list.eval(_to_string_expr(pl.element(), entry_type, entry_pl_dtype))
        return entries.list.to_map()
    return expr


def replace_binary_dtype(dtype: pl.DataType, target: pl.DataType = pl.String) -> pl.DataType:
    if dtype == pl.Binary:
        return target
    if isinstance(dtype, pl.List):
        return pl.List(replace_binary_dtype(dtype.inner, target))
    if isinstance(dtype, pl.Array):
        return pl.Array(replace_binary_dtype(dtype.inner, target), dtype.shape)
    if isinstance(dtype, pl.Struct):
        return pl.Struct([
            pl.Field(field.name, replace_binary_dtype(field.dtype, target))
            for field in dtype.fields
        ])
    return dtype


if __name__ == "__main__":
    pass