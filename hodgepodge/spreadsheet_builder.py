from dataclasses import dataclass
from pathlib import Path
from typing import Any, List, Optional, Union, Dict

import json

import dacite
import hodgepodge.dataframes
import hodgepodge.files
import polars as pl
import xlsxwriter

MAX_EXCEL_ROWS = 1_048_576
MAX_EXCEL_COLUMNS = 16_384

DTYPE_FORMATS = {
    pl.Date: "yyyy-mm-dd",
    pl.Datetime: "yyyy-mm-dd hh:mm:ss",
}


@dataclass(frozen=True)
class SheetConfig:
    name: str
    path: str
    enabled: bool = True
    select: Optional[Union[List[str], Dict[str, str]]] = None
    drop: Optional[List[str]] = None
    replace_nan_with_null: bool = False


@dataclass(frozen=True)
class WorkbookConfig:
    sheets: list[SheetConfig]
    trim_to_fit: bool = False
    trim_direction: str = "up"          # Most recent records first
    auto_wrap_columns: bool = True
    auto_wrap_column_width: int = 80
    drop_empty_columns: bool = False


def read_workbook_config(path: str | Path) -> WorkbookConfig:
    with open(path, "r", encoding="utf-8") as f:
        return parse_workbook_config(json.load(f))


def parse_workbook_config(data: dict[str, Any]) -> WorkbookConfig:
    return dacite.from_dict(
        data_class=WorkbookConfig,
        data=data,
        config=dacite.Config(strict=True),
    )


def build_workbook(config: WorkbookConfig, output_path: str | Path):
    output_path = Path(output_path)
    output_path.parent.mkdir(parents=True, exist_ok=True)

    sheets: list[tuple[str, pl.DataFrame]] = []
    seen_names: set[str] = set()

    for sheet in config.sheets:
        if not sheet.enabled:
            continue

        _validate_sheet_name(sheet.name, seen_names)
        df = _transform_dataframe(_load_sheet_dataframe(sheet), sheet)
    
        # Check if the number of rows exceeds Excel's limit
        if df.height > MAX_EXCEL_ROWS:
            if config.trim_to_fit:
                if config.trim_direction == "up":
                    df = df.head(MAX_EXCEL_ROWS)
                elif config.trim_direction == "down":
                    df = df.tail(MAX_EXCEL_ROWS)
                else:
                    raise ValueError(f"Invalid trim direction: {config.trim_direction}")
            else:
                raise ValueError(
                    f"Sheet {sheet.name!r} has {df.height:,} rows; "
                    f"Excel allows at most {MAX_EXCEL_ROWS:,} rows per worksheet."
                )

        # Check if the number of columns exceeds Excel's limit
        if df.width > MAX_EXCEL_COLUMNS:
            raise ValueError(
                f"Sheet {sheet.name!r} has {df.width:,} columns; "
                f"Excel allows at most {MAX_EXCEL_COLUMNS:,} columns per worksheet."
            )

        # Optionally drop empty columns
        if config.drop_empty_columns:
            df = df.drop_nulls(subset=df.columns)

        sheets.append((sheet.name, df))

    if not sheets:
        raise ValueError("Workbook configuration produced no enabled sheets.")

    with xlsxwriter.Workbook(output_path, {"nan_inf_to_errors": True}) as workbook:
        for sheet_name, df in sheets:
            column_formats = None
            if config.auto_wrap_columns:
                column_formats = _get_wrapped_column_formats(df)

            df.write_excel(
                workbook=workbook,
                worksheet=sheet_name,
                table_style="Table Style Medium 9",
                autofit=not config.auto_wrap_columns,
                float_precision=5,
                dtype_formats=DTYPE_FORMATS,
                column_formats=column_formats, # type: ignore
            )

            # Autofit, but cap column widths so that longer values wrap
            if config.auto_wrap_columns:
                worksheet = workbook.get_worksheet_by_name(sheet_name)
                if worksheet:
                    worksheet.autofit(
                        max_width=_characters_to_pixels(config.auto_wrap_column_width)
                    )


def _get_wrapped_column_formats(df: pl.DataFrame) -> dict[str, dict[str, Any]]:
    column_formats = {}
    for name, dtype in df.schema.items():
        # Supplying a format dict for a column replaces the dtype-based number
        # format that Polars would otherwise apply, and Polars can't resolve it
        # for parametric dtypes (e.g. Datetime), so set it explicitly here.
        fmt: dict[str, Any] = {"text_wrap": True}
        num_format = DTYPE_FORMATS.get(dtype.base_type())
        if num_format is not None:
            fmt["num_format"] = num_format
        column_formats[name] = fmt
    return column_formats


def _characters_to_pixels(width: int) -> int:
    # Inverse of xlsxwriter's pixel/character conversion for the default font
    # (Calibri 11: 7px per character, plus 5px of padding).
    return int(width * 7 + 5)


def _validate_sheet_name(name: str, seen_names: set[str]) -> None:
    forbidden = set(r"[]:*?/\\")

    if not name:
        raise ValueError("Worksheet name cannot be empty.")

    if len(name) > 31:
        raise ValueError(f"Worksheet name {name!r} exceeds Excel's 31-character limit.")

    if any(char in forbidden for char in name):
        raise ValueError(
            f"Worksheet name {name!r} contains an Excel-reserved character."
        )

    if name.casefold() in seen_names:
        raise ValueError(f"Duplicate worksheet name: {name!r}.")

    seen_names.add(name.casefold())


def _load_sheet_dataframe(sheet: SheetConfig) -> pl.DataFrame:
    if sheet.path is None:
        raise ValueError(f'Missing path for sheet {sheet.name!r}')

    path = hodgepodge.files.get_real_path(sheet.path)
    return hodgepodge.dataframes.read_dataframe(path)


def _transform_dataframe(df: pl.DataFrame, sheet: SheetConfig) -> pl.DataFrame:
    
    # Select and/or rename columns
    if sheet.select is not None:
        if isinstance(sheet.select, dict):
            missing = set(sheet.select) - set(df.columns)
            if missing:
                raise ValueError(f"Sheet {sheet.name!r} references missing columns: {sorted(missing)}")

            df = df.select(
                pl.col(source).alias(output) for source, output in sheet.select.items()
            )
        else:
            selected_columns = list(sheet.select)
            missing = set(selected_columns) - set(df.columns)
            if missing:
                raise ValueError(
                    f"Sheet {sheet.name!r} references missing columns: "
                    f"{sorted(missing)}"
                )

            df = df.select(selected_columns)

    # Replace NaN values with nulls in float columns
    if sheet.replace_nan_with_null:
        float_columns = [
            name
            for name, dtype in df.schema.items()
            if dtype in (pl.Float32, pl.Float64)
        ]

        if float_columns:
            df = df.with_columns(
                pl.col(name).fill_nan(None).alias(name) for name in float_columns
            )

    # Drop specified columns
    if sheet.drop is not None:
        df = df.drop(sheet.drop)

    return df


if __name__ == "__main__":
    import click

    @click.command()
    @click.option('--config-path', '-c', required=True, help=("(JSON)"))
    @click.option('--output-path', '-o', required=True, help="(XLSX)")
    def main(config_path: str, output_path: str):
        config = read_workbook_config(config_path)
        build_workbook(config=config, output_path=output_path)

    main()
